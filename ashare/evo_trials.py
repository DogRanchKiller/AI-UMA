"""收盘后只读实验。换档后调用 refresh()，同一批策略共享截至指定日的快照。

每个信号日等权一篮子，次日开盘进入，再过 hold 个交易日收盘退出。
net/base/market/stress 是按篮子复利的百分数，回撤按每日收盘净值计算。
nav 从首个买入日开始，相对初始 1。trimmed 剔除收益最高的 5% 篮子，只剔盈利，向上取整。
原四榜和主板对照在策略实际退出日按收盘估值，跌停标记未卖出。
"""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
import json
import math
from pathlib import Path
import re
from statistics import fmean

from . import board, exchange_calendar, paths, sources


_LISTS = ('first', 'ladder', 'pullback', 'breakout')
_BOUNDS = {'pct': (-100, 100), 'amount': (0, 1e13), 'flow_pct': (-100, 100),
           'boards': (1, 100), 'breaks': (0, 1000), 'auction_pct': (-100, 100),
           'breadth': (0, 100), 'repair': (-100, 100), 'prior_leader': (0, 100),
           'sector_return': (0, 100), 'rebreak': (-100, 100), 'dip': (0, 100),
           'recovery': (-100, 100), 'tier': (0, 100), 'inflow_days': (0, 10000),
           'flat_2d': (0, 100), 'event_verified': (1, 1)}
_FEE = .30          # 往返成本，百分点
_SLIP = .10         # 单边，压力情景按三倍滑点


def templates(tags: list[str]) -> list[dict]:
    """环境标签只决定待验证参数，历史各日的情绪条件由当日及前一日行情计算。"""
    text = ' '.join(tags).lower()
    weak = any(t in text for t in ('偏弱', '弱势', '退潮', '冰点', '风险', 'weak'))
    strong = any(t in text for t in ('强势', '偏强', '普涨', 'strong')) and not weak
    floor = 5e8 if weak else 1e8 if strong else 2e8
    flow = 8 if weak else 3 if strong else 5
    variants = [
        ('S001-A', '情绪修复·首板', '上涨家数占比回升，按成交额比较首板', 'first',
         {'repair': [10 if weak else 5, 100], 'boards': [1, 1]}, 'amount'),
        ('S001-B', '强势股·连板', '市场有承接时比较连板高度', 'ladder',
         {'breadth': [40 if weak else 30, 100], 'boards': [2, 100]}, 'boards'),
        ('S001-C', '情绪修复·回调', '上涨面改善后比较回调股的净流入占比', 'pullback',
         {'repair': [0, 100], 'flow_pct': [flow, 100]}, 'flow_pct'),
        ('S001-D', '强势股·突破', '比较放量突破榜中收盘仍走强的股票', 'breakout',
         {'pct': [2, 10]}, 'pct'),
        ('S001-E', '强势股·封板质量', '比较开板少且有资金流入的涨停股', 'zt',
         {'breaks': [0, 0 if weak else 1], 'flow_pct': [flow, 100]}, 'flow_pct'),
        ('S001-F', '情绪修复·竞价承接', '同日平开或低开后走强，按收盘涨幅比较', 'picks',
         {'auction_pct': [-5, 1], 'pct': [2, 12]}, 'pct'),
        ('S002', '资金提前布局', '主板温和涨幅且净流入占成交额高，排除已封板股票', 'market',
         {'pct': [-1, 3 if weak else 5], 'flow_pct': [flow, 100]}, 'flow_pct'),
    ]
    return [validate({'id': sid, 'name': name, 'reason': reason,
                      'rule': {'pool': pool, 'ranges': {'amount': [floor, 1e13], **ranges},
                               'rank': rank, 'top': 2 if weak else 3, 'hold': 1}})
            for sid, name, reason, pool, ranges, rank in variants]


def variants(tags: list[str]) -> list[dict]:
    """同一研究编号的第二组规则。所有筛选在信号日收盘后执行。"""
    env = ' '.join(tags).lower()
    weak = any(t in env for t in ('普跌', '情绪弱', '偏弱', '弱势', '退潮', '冰点', '风险', 'weak'))
    strong = not weak and any(t in env for t in ('普涨', '情绪强', '偏强', '强势', 'strong'))
    floor = 5e8 if weak else 1e8 if strong else 2e8
    flow = 8 if weak else 3 if strong else 5
    rules = [
        ('S001-A', '前龙头回调', '前五个交易日曾并列或独占最高连板，今天进入回调榜',
         'pullback', {'prior_leader': [2, 100]}, 'prior_leader'),
        ('S001-B', '行业资金回流', '连续两日同源同成员行业净额由非正转正，个股也有净流入',
         'market', {'sector_return': [.01, 100], 'flow_pct': [flow, 100]}, 'sector_return'),
        ('S001-C', '回落后重新突破', '昨日回落，今日收盘重新突破前两日高点，按突破幅度比较',
         'market', {'rebreak': [.01, 100]}, 'rebreak'),
        ('S001-D', '竞价过滤与回踩企稳', '当日竞价排除大幅高开，盘中回踩后收盘收复开盘价和昨收，次日开盘进入',
         'picks', {'auction_pct': [-5, 1 if weak else 3], 'dip': [1, 10],
                   'recovery': [0, 100], 'pct': [0, 12]}, 'recovery'),
        ('S001-E', '主线梯队与补涨对照', '涨停家数领先行业内，比较连板梯队与温和上涨且净流入的未封板同行',
         'market', {'tier': [0, 100], 'flow_pct': [.01, 100]}, 'flow_pct'),
        ('S001-F', '资金连续性与企业事件核验', '同源资金连续净流入，企业事件须有当时原文核验记录，缺证据待核',
         'market', {'inflow_days': [3 if weak else 2, 10000], 'event_verified': [1, 1]}, 'flow_pct'),
        ('S002', '连续同源流入横盘', '连续两个交易日同源净流入，两日各自及累计收盘涨跌幅均处于窄幅区间',
         'market', {'inflow_days': [2, 10000], 'flat_2d': [0, 2 if weak else 3],
                    'flow_pct': [flow, 100]}, 'flow_pct'),
    ]
    return [validate(dict(id=sid, name=name, reason=reason,
                          rule=dict(pool=pool, ranges={'amount': [floor, 1e13], **ranges},
                                    rank=rank, top=2 if weak else 3, hold=1)))
            for sid, name, reason, pool, ranges, rank in rules]


def validate(spec: dict) -> dict:
    """范围为闭区间，按 rank 降序、代码升序取前 top 只。只接受 JSON 原生类型。"""
    if type(spec) is not dict or set(spec) != {'id', 'name', 'reason', 'rule'}:
        raise ValueError('策略字段应为 id、name、reason、rule')
    for key, limit in [('id', 16), ('name', 80), ('reason', 500)]:
        value = spec[key]
        if type(value) is not str or not value.strip() or len(value) > limit or not value.isprintable():
            raise ValueError(f'{key} 需要非空短文本')
    if not re.fullmatch(r'S[0-9]{3}(?:-[A-Z])?', spec['id']):
        raise ValueError('策略编号应为 S001 或 S001-A 格式')
    rule = spec['rule']
    if type(rule) is not dict or set(rule) != {'pool', 'ranges', 'rank', 'top', 'hold'}:
        raise ValueError('规则字段应为 pool、ranges、rank、top、hold')
    if type(rule['pool']) is not str or rule['pool'] not in (*_LISTS, 'picks', 'zt', 'market'):
        raise ValueError('未知候选池')
    if type(rule['rank']) is not str or rule['rank'] not in _BOUNDS.keys() - {'repair', 'breadth'}:
        raise ValueError('未知排序指标')
    for key, limit in [('top', 20), ('hold', 3)]:
        if type(rule[key]) is not int or not 1 <= rule[key] <= limit:
            raise ValueError(f'{key} 需要 1 到 {limit} 的整数')
    ranges = rule['ranges']
    if type(ranges) is not dict or not ranges or not ranges.keys() <= _BOUNDS.keys():
        raise ValueError('缺少区间或指标不在白名单')
    for key, pair in ranges.items():
        low, high = _BOUNDS[key]
        if (type(pair) is not list or len(pair) != 2
                or any(type(x) not in (float, int) or not low <= x <= high for x in pair)
                or pair[0] > pair[1]):
            raise ValueError(f'{key} 区间无效')
    return spec


def _number(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _rows(folder, name):
    try:
        with (folder / name).open(encoding='utf-8-sig', newline='') as stream:
            reader = csv.DictReader(stream, strict=True)
            if 'code' not in (reader.fieldnames or []):
                return None
            rows = list(reader)
            if any(not r['code'] or r.get('trade_date', folder.name) != folder.name for r in rows):
                return None
            return rows
    except (OSError, UnicodeError, csv.Error):
        return None


@dataclass
class _Day:
    day: str
    quotes: dict = field(default_factory=dict)
    pools: dict = field(default_factory=dict)
    environment: dict = field(default_factory=dict)
    gaps: list = field(default_factory=list)
    source: str | None = None
    industries: dict = field(default_factory=dict)
    market_industries: dict = field(default_factory=dict)
    sealed_industries: dict = field(default_factory=dict)


def _load(folder: Path, previous: _Day | None) -> _Day:
    d = _Day(folder.name)
    try:
        summary = json.loads((folder / 'summary.json').read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        summary = None
    rows = _rows(folder, 'market.csv')
    if (not rows or not isinstance(summary, dict) or summary.get('day') != d.day
            or summary.get('partial_snapshot') or '快照只取到' in str(summary.get('source'))
            or (folder / 'rebuild_snapshot.pending').exists()
            or any(r.get('trade_date') != d.day for r in rows)
            or len({r['code'] for r in rows}) != len(rows)):
        d.gaps.append('收盘快照或摘要缺失、不完整或日期不符')
        return d
    try:
        label = (folder / 'source.txt').read_text(encoding='utf-8-sig').strip()
        source = sources.FLOW_NAMES.get(sources.source_kind(label))
    except (OSError, UnicodeError):
        source = None
    if not source or source != (summary.get('flow_source') or '东财'):
        source = None
        d.gaps.append('资金来源待核')
    d.source = source
    for row in rows:
        code = row['code']
        if not board.is_main(code) or not board.tradable_name(row.get('name') or ''):
            continue
        op, close, pre, amount = (_number(row.get(k)) for k in ('open', 'close', 'preclose', 'amount'))
        if (not all(n and n > 0 for n in (op, close, pre, amount))
                or ('volume' in row and (_number(row['volume']) or 0) <= 0)):
            continue
        net = _number(row.get('net_main')) if source else None
        high, low = _number(row.get('high')), _number(row.get('low'))
        d.quotes[code] = {'open': op, 'close': close, 'pre': pre, 'amount': amount,
                          'high': high if high and high >= max(op, close) else None,
                          'dip': round(100 * (1 - low / op), 8) if low and 0 < low <= min(op, close) else None,
                          'recovery': round(100 * (close / op - 1), 8),
                          'up': board.limit_up(pre), 'down': board.limit_down(pre),
                          'pct': round(100 * (close / pre - 1), 8),
                          'flow_pct': 100 * net / amount if net is not None and abs(net) <= amount else None}
    if not d.quotes or summary.get('flow_total', len(d.quotes)) != len(d.quotes):
        d.quotes.clear()
        d.gaps.append('无有效主板行情或摘要覆盖不符')
        return d
    d.pools['market'] = set(d.quotes)
    breadth = 100 * sum(q['pct'] > 0 for q in d.quotes.values()) / len(d.quotes)
    d.environment['breadth'] = breadth
    if previous and previous.quotes:
        d.environment['repair'] = breadth - previous.environment['breadth']
    picks = _rows(folder, 'picks.csv')
    zt = _rows(folder, 'zt.csv')
    if (folder / 'zt_rebuilt').exists() or summary.get('zt_rebuilt'):
        # 次日重建的昨日涨停池也会影响当日四榜，不可用来还原事前选择。
        picks = zt = None
    if picks is not None and all(r.get('list') in _LISTS for r in picks):
        for pool in _LISTS:
            d.pools[pool] = {r['code'] for r in picks if r['list'] == pool} & d.quotes.keys()
        d.pools['picks'] = set().union(*(d.pools[k] for k in _LISTS))
    else:
        d.gaps.append('原四榜缺档或事后重建')
    if (zt is not None and len({r['code'] for r in zt}) == len(zt)
            and summary.get('zt', len(zt)) == len(zt)):
        d.pools['zt'] = set()
        for row in zt:
            code = row['code']
            q = d.quotes.get(code)
            if q and q['close'] == q['up']:
                d.pools['zt'].add(code)
                q.update(boards=_number(row.get('boards')), breaks=_number(row.get('breaks')))
    else:
        d.gaps.append('涨停池缺档、重建或数量不符')
    auction = _rows(folder, 'auction.csv')
    valid_auction = 0
    if auction and len({r['code'] for r in auction}) == len(auction):
        for row in auction:
            q = d.quotes.get(row['code'])
            pct = _number(row.get('pct'))
            if (q and _number(row.get('close')) == q['open'] and pct is not None
                    and abs(pct - 100 * (q['open'] / q['pre'] - 1)) <= .02):
                q['auction_pct'] = pct
                valid_auction += 1
    if not valid_auction:
        d.gaps.append('竞价缺档、重复或未通过开盘核价')
    # 四榜、原涨停池可补个股标签，不能当作完整行业截面计算净额。
    for table, pool in ((rows, 'market'), (picks, 'picks'), (zt, 'zt')):
        for row in table or ():
            code = row['code']
            label = (row.get('industry') or '').strip()
            if code not in d.pools.get(pool, ()) or label.lower() in ('', '-', '—', 'nan', '未知', '暂无', '其他'):
                continue
            if pool == 'market':
                d.market_industries[code] = label
            if pool == 'zt':
                d.sealed_industries[code] = label
                # 涨停池行业常截为四字（例如「汽车零部」），同股同日有对应全称时沿用全称。
                full = d.industries.get(code)
                if full and len(label) == 4 and full.startswith(label):
                    continue
            d.industries[code] = label if d.industries.get(code, label) == label else None
    if None in d.industries.values():
        d.gaps.append('同日行业标记冲突，相关个股行业待核')
    # 只读可选的当日企业事件核验收据。时间为北京时间，公告标题、链接单独出现均不足以放行。
    reviews = defaultdict(list)
    for row in _rows(folder, 'event_checks.csv') or ():
        code = row['code']
        if code not in d.quotes:
            continue
        try:
            published = datetime.fromisoformat(row['published_at'])
            verified = datetime.fromisoformat(row['verified_at'])
            valid = (row['trade_date'] == d.day == str(verified.date())
                     and published <= verified <= datetime.fromisoformat(d.day + 'T15:00')
                     and 'T' in row['published_at'] and 'T' in row['verified_at']
                     and row['status'] == '原文核验通过' and bool(row['document_id'].strip()))
        except (KeyError, TypeError, ValueError, AttributeError):
            valid = False
        reviews[code].append(valid)
    for code, checks in reviews.items():
        if all(checks):
            d.quotes[code]['event_verified'] = 1
    return d


def _date(text):
    if type(text) is not str or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', text):
        raise ValueError('日期应为 YYYY-MM-DD')
    return date.fromisoformat(text)


def _sector_features(d, previous):
    sealed = d.pools.get('zt', set())
    # 全池统一选用一种当日行业来源，主线排名不因单只标签冲突而漏计家数。
    source = next((table for table in (d.market_industries, d.sealed_industries, d.industries)
                   if sealed <= table.keys()), {})
    labels = Counter(source.get(c) for c in sealed)
    if labels and None not in labels:
        peak = max(labels.values())
        leaders = {d.industries.get(c) for c in sealed if labels[source[c]] == peak}
        for code, group in d.industries.items():
            if not group or group not in leaders:
                continue
            q = d.quotes[code]
            if (q.get('boards') or 0) >= 2:
                q['tier'] = q['boards']
            elif code not in sealed and 0 < q['pct'] <= 5 and q['close'] < q['up']:
                q['tier'] = 0
    if not previous or not d.source or d.source != previous.source:
        return
    by_day = []
    for snap in (previous, d):
        members = defaultdict(set)
        for code, group in snap.market_industries.items():
            members[group].add(code)
        by_day.append(members)
    before, now = by_day
    for group, members in now.items():
        if (len(members) < 2 or members != before.get(group)
                or any(snap.industries.get(c) != group for c in members for snap in (previous, d))):
            continue
        pair = [[snap.quotes[c] for c in sorted(members)] for snap in (previous, d)]
        if any(q['flow_pct'] is None for rows in pair for q in rows):
            continue
        old, new = (math.fsum(q['flow_pct'] * q['amount'] for q in rows) /
                    math.fsum(q['amount'] for q in rows) for rows in pair)
        for q in pair[1]:
            q['sector_return'] = new if old <= 0 < new else 0.


def _features(d, history):
    """history 严格止于上一交易日，日历缺档占位，跨来源不续计流入天数。"""
    previous = history[-1] if history else None
    _sector_features(d, previous)
    leaders = {}
    for prior in history[-5:]:
        sealed = prior.pools.get('zt', ())
        heights = {c: prior.quotes[c].get('boards') for c in sealed}
        if not heights or None in heights.values():
            continue
        peak = max(heights.values())
        for code, n in heights.items():
            if n == peak and n >= 2:
                leaders[code] = max(n, leaders.get(code, 0))
    for code, q in d.quotes.items():
        if code in leaders:
            q['prior_leader'] = leaders[code]
        elif len(history) >= 5 and all('zt' in prior.pools for prior in history[-5:]):
            q['prior_leader'] = 0
        prev = previous.quotes.get(code) if previous else None
        if q['flow_pct'] is not None:
            streak = (prev.get('inflow_days', 0) if prev and d.source == previous.source else 0)
            q['inflow_days'] = streak + 1 if q['flow_pct'] > 0 else 0
        if not prev:
            continue
        combined = q['close'] / q['pre'] * prev['close'] / prev['pre']
        q['flat_2d'] = max(abs(q['pct']), abs(prev['pct']), round(abs(100 * (combined - 1)), 8))
        older = history[-2].quotes.get(code) if len(history) >= 2 else None
        if older and older['high'] and prev['high']:
            # 两个高点按各日昨收链换到今天的报价口径。
            high = max(prev['high'], older['high'] * prev['pre'] / older['close'])
            level = high * q['pre'] / prev['close']
            q['rebreak'] = round(100 * (q['close'] / level - 1), 8) if prev['pct'] < 0 else 0.


@lru_cache(maxsize=1)
def _window(root: Path, day: str):
    until = _date(day)
    dates = sorted(p.name for p in root.glob('????-??-??') if p.name <= day
                   and re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', p.name) and p.is_dir())
    start = next((s for s in dates if (root / s / 'market.csv').is_file()), None)
    days, gaps = [], []
    if not start or until.year not in exchange_calendar.HOLIDAYS:
        return days, ['缺市场快照或交易日历未覆盖截止日']
    if dates[0] < start:
        gaps.append(f'{dates[0]} 至 {dates[dates.index(start)-1]} 缺市场快照')
    for when in exchange_calendar.confirmed_sessions(_date(start), until):
        d = _load(root / str(when), days[-1] if days else None)
        _features(d, days)
        days.append(d)
        gaps.extend(f'{d.day} {issue}' for issue in d.gaps)
    return days, gaps


def refresh() -> None:
    """同一截止日补档或修订后，下一批评估前调用一次。"""
    _window.cache_clear()
    _benchmark.cache_clear()


def groups(codes: list[str], day: str) -> list[str]:
    """只有整篮子在信号日逐股可核时才返回去重行业，不能漏报未知的共同风险。"""
    days, _ = _window(paths.DAILY, day)
    if not days or days[-1].day != day:
        return []
    labels = {days[-1].industries.get(code) for code in codes}
    return sorted(labels) if None not in labels else []


def _select(rule, d, gaps):
    rank = rule['rank']
    candidates = []
    missing = set()
    for code in d.pools.get(rule['pool'], ()):
        q = d.quotes[code]
        for key, (lo, hi) in rule['ranges'].items():
            value = d.environment.get(key, q.get(key))
            if value is None:
                missing.add(key)
                break
            if not lo <= value <= hi:
                break
        else:
            if q.get(rank) is None:
                missing.add(rank)
            else:
                candidates.append((-q[rank], code))
    if 'event_verified' in rule['ranges'] and not any(q.get('event_verified') for q in d.quotes.values()):
        missing.add('event_verified')
    if 'event_verified' in missing:
        gaps.append(f'{d.day} 企业事件原文核验凭据缺失或时点不符，待核个股不入选')
        missing.remove('event_verified')
    if 'sector_return' in missing:
        gaps.append(f'{d.day} 部分行业缺连续同源同成员资金截面，行业回流待核')
        missing.remove('sector_return')
    if missing:
        gaps.append(f'{d.day} 部分候选缺 {", ".join(sorted(missing))}')
    if 'tier' in rule['ranges']:
        # 同行业两侧均有合格候选才配对，避免仅比较到梯队或仅比较到补涨。
        sides = defaultdict(dict)
        for score, code in sorted(candidates):
            sides[d.industries[code]].setdefault(d.quotes[code]['tier'] > 0, (score, code))
        pairs = sorted((side[True], side[False]) for side in sides.values() if len(side) == 2)
        return [code for pair in pairs[:rule['top']//2] for _, code in pair]
    return [code for _, code in sorted(candidates)[:rule['top']]]


def _path(days, code, hold, *, mark=False):
    """从开盘买入日逐日估值。买不进的份额留现金，跌停卖不出逐日顺延至可卖开盘。"""
    values = []
    for i, d in enumerate(days):
        q = d.quotes.get(code)
        if not q:
            return None
        if i == 0:
            if q['open'] >= q['up']:
                return [], False
            units = 1 / q['open']
        else:
            # 以当日昨收为基准逐日链接，除权除息不当作价格损失。
            units = value / q['pre']
        value = units * q['close']
        if not mark and i > hold and q['open'] > q['down']:
            values.append(units * q['open'])
            return values, False
        values.append(value)
        if not mark and i == hold and q['close'] > q['down']:
            return values, False
    return (values, q['close'] <= q['down']) if mark else None


@lru_cache(maxsize=128)
def _benchmark(root, cutoff, index, length):
    days, _ = _window(root, cutoff)
    signal = days[index]
    window = days[index+1:index+1+length]
    values = {}
    locked = missing = 0
    for code in sorted(signal.quotes):
        result = _path(window, code, length, mark=True)
        if result is None:
            missing += 1
            continue
        path, blocked = result
        locked += blocked
        values[code] = path[-1] - (_FEE + 2 * _SLIP) / 100 if path else 1.
    picks = signal.pools.get('picks', set())
    base = [values[c] for c in sorted(picks)] if picks <= values.keys() else []
    return (fmean(base) if base else None, fmean(values.values()) if values else None, locked, missing)


def _trial(days, i, codes, hold, stop, cutoff):
    if i + 1 + hold >= stop or not codes or any(c not in days[i].quotes for c in codes):
        return None
    legs = []
    for code in codes:
        result = _path(days[i+1:stop], code, hold)
        if result is None:
            return None
        legs.append(result[0])
    length = max(hold + 1, max(map(len, legs)))
    if any(not d.quotes for d in days[i+1:i+1+length]):
        return None
    filled = sum(bool(p) for p in legs)
    cost = (_FEE + 2 * _SLIP) / 100 * filled / len(codes)
    nav = [fmean(p[min(t, len(p)-1)] if p else 1. for p in legs) - cost for t in range(length)]
    base, market, locked, missing = _benchmark(paths.DAILY, cutoff, i, length)
    return {'start': days[i].day, 'end': days[i+length].day, 'codes': codes, 'nav': nav,
            'filled': filled, 'net': nav[-1], 'base': base, 'market': market,
            'stress': nav[-1] - 4 * _SLIP / 100 * filled / len(codes),
            'marked_locked': locked, 'market_missing': missing}


def _metrics(trials):
    out = {'n': len(trials), 'cash': 0. if trials else None,
           'start': trials[0]['start'] if trials else None, 'end': trials[-1]['end'] if trials else None,
           'filled': sum(t['filled'] for t in trials),
           'market_missing': sum(t['market_missing'] for t in trials),
           'marked_locked': sum(t['marked_locked'] for t in trials)}
    for key in ('net', 'stress', 'base', 'market'):
        out[key] = (round(100 * (math.prod(t[key] for t in trials) - 1), 6)
                    if trials and all(t[key] is not None for t in trials) else None)
    # 以同一篮子为单位剔除，避免用事后胜负重排篮子内的个股权重。
    returns = sorted(t['net'] for t in trials)
    drop = min(math.ceil(len(returns) / 20), sum(r > 1 for r in returns))
    kept = returns[:len(returns)-drop]
    out['trimmed'] = round(100 * (math.prod(kept) - 1), 6) if kept else None
    out['trimmed_n'] = len(kept)
    out['nav'] = []
    wealth = peak = 1.
    drawdown = 0.
    for t in trials:
        for relative in t['nav']:
            current = wealth * relative
            out['nav'].append(current)
            peak = max(peak, current)
            drawdown = max(drawdown, 1 - current / peak)
        wealth *= t['net']
    out['drawdown'] = round(100 * drawdown, 6) if trials else None
    return out


def evaluate(spec, day: str) -> dict:
    """交易日按前 2/3 与后 1/3 分段。跨界、持有期重叠和未成熟的样本不计。"""
    rule = validate(spec)['rule']
    days, issues = _window(paths.DAILY, day)
    gaps = list(issues)
    split = len(days) * 2 // 3
    out = {'gaps': gaps, 'signals': [], 'holdout_start': days[split].day if days else None,
           'samples': [], 'overlap': 0}
    for name, start, stop in [('history', 0, split), ('holdout', split, len(days))]:
        trials = []
        unresolved = False
        for i in range(start, stop):
            d = days[i]
            codes = _select(rule, d, gaps)
            if d.day == day:
                out['signals'] = codes
            if not codes:
                continue
            if unresolved or (trials and d.day <= trials[-1]['end']):
                out['overlap'] += 1
                continue
            trial = _trial(days, i, codes, rule['hold'], stop, day)
            if trial is None:
                # 无法确认退出时点时，同一段不再假定这笔资金可用。留出段独立起算。
                unresolved = True
                gaps.append(f'{d.day} 跨段、尚未到期、跌停待卖或缺行情，本段后续不复用资金')
                continue
            trials.append(trial)
            if trial['market_missing'] or trial['base'] is None:
                gaps.append(f"{d.day} 对照缺行情 {trial['market_missing']} 只" +
                            ('，四榜无有效对照' if trial['base'] is None else ''))
            out['samples'].append({'part': name, 'codes': codes, **_metrics([trial])})
        out[name] = _metrics(trials)
    return out


def settle(spec, signal_day: str, codes: list[str], day: str) -> dict | None:
    """只结算传入的完整封存篮子，既不重选，也不以可核子集替代缺档个股。"""
    rule = validate(spec)['rule']
    if (_date(signal_day) >= _date(day) or type(codes) is not list or not codes
            or any(type(c) is not str or not board.is_main(c) for c in codes)
            or len(set(codes)) != len(codes)):
        return None
    days, _ = _window(paths.DAILY, day)
    for i, d in enumerate(days):
        if d.day == signal_day:
            trial = _trial(days, i, codes, rule['hold'], len(days), day)
            if trial and trial['base'] is not None and trial['market'] is not None:
                return _metrics([trial])
            return None
    return None
