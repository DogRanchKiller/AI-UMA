"""盘后只读核对。日档是事后留存的版本，不能证明收盘当刻已经取得。

可选事件文件为 UTF-8 CSV 或 JSON 数组，每行 day,code,source,access,published_at,reason。
access 为 public_sample / authorized_export，发布时间缺时区按北京时间解释。
样本只补充逐来源原因，不能证明全市场覆盖，也不改写原池和板数。
"""
from __future__ import annotations

import csv
import json
import math
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

from . import board, exchange_calendar, paths
from .patterns import MIN_BARS

CN = timezone(timedelta(hours=8))
KINDS = ('zt', 'zb', 'dt')


def _number(value):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) else None


def _boards(row, key='boards'):
    n = _number(row.get(key))
    return int(n) if n and n > 0 and n.is_integer() else None


def _archive(path, day, source, evidence, *, key='code'):
    """保留原件位置和口径。只有采集端核实过的空池才表示零家。"""
    meta = {'path': path.relative_to(paths.DATA).as_posix(), 'source': source,
            'status': 'missing', 'count': None}
    evidence[path.name] = meta
    if not path.is_file():
        return None
    try:
        with path.open(encoding='utf-8-sig', newline='') as stream:
            reader = csv.DictReader(stream, strict=True)
            fields = set(reader.fieldnames or [])
            rows = list(reader)
    except (OSError, UnicodeError, csv.Error):
        meta['status'] = 'unreadable'
        return None
    # 旧版重建档没有标记文件，也没有首封、末封、炸板次数和封单列。
    if path.name == 'zt.csv' and ((path.parent/'zt_rebuilt').exists() or
            {'pct', 'amount', 'boards'} <= fields and 'first_seal' not in fields):
        meta.update(status='next_session_rebuild', source='次日昨日涨停池重建')
        return None
    if not rows and not path.with_suffix('.empty').is_file():
        meta['status'] = 'unconfirmed_empty'
        return None
    result, seen = {}, set()
    for row in rows:
        code = (row.get(key) or '').strip()
        if (not code or code in seen or None in row or None in row.values() or
                any(row[k] != day for k in ('day', 'date', 'trade_date') if k in row) or
                (path.name == 'market.csv' and 'trade_date' not in row)):
            meta['status'] = 'invalid_or_duplicate'
            return None
        seen.add(code)
        if key == 'code' and (not board.is_main(code) or (path.name != 'market.csv' and
                              row.get('name') and not board.tradable_name(row['name']))):
            continue
        result[code] = row
    meta.update(status='observed', count=len(result), raw_count=len(rows))
    return result


def _bars(day, days):
    path = paths.DATA/'bars.csv.gz'
    if not path.is_file():
        return {}, 'missing'
    try:
        frame = pd.read_csv(path, usecols=['date', 'code', 'preclose', 'high', 'low', 'close', 'volume'])
        frame = frame.loc[frame.date <= day].sort_values('date')
        if frame.duplicated(['date', 'code']).any():
            return {}, 'duplicate'
        frame['age'] = frame.volume.gt(0).groupby(frame.code).cumsum()
        # 历史窗口本身不足时，首条记录不等于上市日。
        if frame.date.nunique() < MIN_BARS:
            frame['age'] = None
        return {d: group.set_index('code').to_dict('index')
                for d, group in frame[frame.date.isin(days)].groupby('date')}, 'observed'
    except (ValueError, OSError, EOFError, TypeError):
        return {}, 'unreadable'


def _price(row):
    volume = _number(row.get('volume'))
    if volume == 0:
        return 'no_trade'
    pre, high, low, close = [_number(row.get(k)) for k in ('preclose', 'high', 'low', 'close')]
    if not volume or volume < 0 or not all(v and v > 0 for v in (pre, high, low, close)):
        return 'unknown'
    # 日线回存含浮点尾差，例如 9.670000000000002。昨收也要先还原到分再计算限价。
    if any(abs(v - round(v, 2)) > 1e-6 for v in (pre, high, low, close)):
        return 'special_or_invalid'
    pre, high, low, close = (round(v, 2) for v in (pre, high, low, close))
    up, down = board.limit_up(pre), board.limit_down(pre)
    if not down <= low <= close <= high <= up or down >= up:
        return 'special_or_invalid'
    # 同一只股票可以先触涨停、再收在跌停价。
    return {k for k, hit in zip(KINDS, (close == up, high == up > close, close == down)) if hit}


def _snapshot(day, bars):
    folder = paths.DATA/'daily'/day
    evidence, pools = {}, {}
    for kind in (*KINDS, 'yzt'):
        path = folder/f'{kind}.csv'
        source = '同花顺' if path.with_suffix('.ths').exists() else '东财'
        pools[kind] = _archive(path, day, source, evidence)
    themes = paths.DATA/'themes'
    ths = _archive(themes/f'{day}.csv', day, '同花顺', evidence)
    blocks = _archive(themes/f'{day}_blocks.csv', day, '同花顺强概念榜', evidence, key='block')
    market = _archive(folder/'market.csv', day, '收盘快照', evidence) or {}
    names = {code: row.get('name') for group in [*pools.values(), ths, market]
             for code, row in (group or {}).items() if row.get('name')}
    prices, excluded = {}, defaultdict(list)
    for code in sorted(bars.keys() | market.keys()):
        if not board.is_main(code):
            continue
        bar = bars.get(code, {})
        row = market.get(code, bar)
        state = _price(row)
        if bar and code in market and isinstance(state, set) and _price(bar) != state:
            state = 'quote_conflict'
        age = _number(bar.get('age', row.get('n')))
        if row.get('name') and not board.tradable_name(row['name']):
            state = 'excluded_name'
        elif age is not None and 0 < age < MIN_BARS:
            state = 'short_history'
        if isinstance(state, set) and code not in names:
            if state:
                excluded['missing_name'].append(code)
            continue
        if not isinstance(state, set):
            excluded[state].append(code)
        else:
            prices[code] = state
    return dict(day=day, evidence=evidence, pools=pools, ths=ths, blocks=blocks,
                prices=prices, excluded=dict(excluded), names=names)


def _compare(snap, kind):
    pool, ths = snap['pools'][kind], snap['ths'] if kind == 'zt' else None
    prices = snap['prices']
    hits = {c for c, states in prices.items() if kind in states}
    source = snap['evidence'][kind+'.csv']['source']
    result = {'source': source, 'count': len(pool) if pool is not None else None,
              'codes': sorted(pool) if pool is not None else None,
              'price_count': len(hits) if prices else None, 'price_checked': len(prices),
              'price_codes': sorted(hits) if prices else None, 'price_only': None,
              'pool_only': None, 'unverified': None, 'ths': None}
    if pool is not None:
        result.update(price_only=sorted(hits - pool.keys()) if prices else None,
                      pool_only=sorted((pool.keys() & prices.keys()) - hits),
                      unverified=sorted(pool.keys() - prices.keys()))
    if ths is not None:
        result['ths'] = {'count': len(ths), 'codes': sorted(ths),
                         'independent': pool is not None and source != '同花顺',
                         'price_disagrees': sorted((ths.keys() & prices.keys()) - hits),
                         'price_unknown': sorted(ths.keys() - prices.keys()),
                         'only_ths': sorted(ths.keys() - pool.keys()) if pool is not None else None,
                         'only_pool': sorted(pool.keys() - ths.keys()) if pool is not None else None}
    return result


def _yesterday(previous, today):
    """yzt 的行情属于今天，只借名单和昨日板数，须有昨日成交及涨停价佐证。"""
    pool = previous['pools']['zt']
    yzt = today['pools']['yzt']
    restored, rejected = {}, []
    for code, row in (yzt or {}).items():
        if 'zt' in previous['prices'].get(code, set()):
            restored[code] = {'boards': _boards(row, 'y_boards')}
        else:
            rejected.append(code)
    if pool is not None:
        base, source = pool, '昨日原池'
    elif restored or yzt == {}:
        base, source = restored, '今日昨日涨停池与昨日价量复原'
    else:
        base, source = previous['ths'], '同花顺' if previous['ths'] is not None else None
    conflicts = [code for code in restored.keys() & (pool or {}).keys()
                 if _boards(pool[code]) and _boards(restored[code]) and _boards(pool[code]) != _boards(restored[code])]
    unresolved = set(rejected) - set(previous['excluded'].get('no_trade', []))
    meta = {'day': previous['day'], 'source': source, 'board_conflicts': sorted(conflicts),
            'partial_recovery': bool(unresolved) if base is restored else bool(pool is not None and restored.keys()-pool.keys()),
            'count': len(base) if base is not None else None,
            'restored': sorted(restored) if yzt is not None else None,
            'unverified': sorted(rejected) if yzt is not None else None,
            'only_restored': sorted(restored.keys() - pool.keys()) if pool is not None and yzt is not None else None,
            'only_pool': sorted(pool.keys() - restored.keys()) if pool is not None and yzt is not None else None}
    return base, meta


def _ladder(today, previous, base, yesterday):
    pool = today['pools']['zt']
    levels, changes = defaultdict(list), []
    for code, row in sorted((pool or {}).items()):
        n = _boards(row)
        levels[str(n) if n else 'unknown'].append(code)
    for code, row in sorted((base or {}).items()):
        before = _boards(row)
        after = _boards((pool or {}).get(code, {}))
        hits = today['prices'].get(code)
        ths = today['ths']
        status = 'unknown'
        if code in today['excluded'].get('no_trade', []):
            status = 'no_trade'
        elif (hits is not None and pool is not None and ('zt' in hits) == (code in pool)
              and (ths is None or (code in ths) == (code in pool))
              and code not in yesterday['board_conflicts']
              and (previous['ths'] is None or code in previous['ths'])
              and 'zt' in previous['prices'].get(code, set())):
            if code not in pool:
                status = 'broken'
            elif before and after == before + 1:
                status = 'promoted'
        changes.append({'code': code, 'before': before, 'after': after, 'status': status,
                        'price_events': sorted(hits) if hits is not None else None})
    progression = []
    for level in sorted({item['before'] for item in changes}, key=lambda n: n or 0):
        counts = Counter(item['status'] for item in changes if item['before'] == level)
        total = sum(counts.values())
        verified = counts['promoted'] + counts['broken']
        progression.append({'before': level, 'total': total, 'verified': verified,
                            'promoted': counts['promoted'] if verified else None,
                            'broken': counts['broken'] if verified else None, 'unknown': counts['unknown'],
                            'no_trade': counts['no_trade'], 'rate': counts['promoted']/total
                            if level and not counts['unknown'] and not counts['no_trade']
                            and not yesterday['partial_recovery'] else None})
    return {'levels': dict(levels) if pool is not None else None,
            'changes': changes if base is not None else None,
            'progression': progression if base is not None else None}


def _heat(today, previous, ladder):
    """强概念榜只含上榜概念及其涨停成分，落榜不等于零家。"""
    def groups(snap):
        out = {'industry': {}, 'theme': {}}
        for kind in KINDS:
            pool = snap['pools'][kind]
            if pool is None:
                continue
            counts = Counter(row['industry'] for row in pool.values() if row.get('industry'))
            out['industry'][kind] = counts
            if len(pool) > sum(counts.values()):
                counts[None] = len(pool) - sum(counts.values())
        if snap['blocks'] is not None and snap['ths'] is not None:
            out['theme']['zt'] = {name: len(set(row['main_codes'].split()) & snap['ths'].keys())
                                  for name, row in snap['blocks'].items() if row.get('main_codes')}
        return out

    now, old = groups(today), groups(previous)
    changes = {row['code']: row for row in ladder['changes'] or []}
    result = {}
    for group in now:
        labels = {label for side in (now, old) for counts in side[group].values() for label in counts if label}
        items = []
        for label in sorted(labels):
            item = {'name': label}
            for kind in KINDS if group == 'industry' else ('zt',):
                values = []
                for side in (now, old):
                    counts = side[group].get(kind)
                    default = 0 if group == 'industry' else None
                    values.append(None if counts is None or None in counts else counts.get(label, default))
                a, b = values
                item[kind] = {'today': a, 'previous': b, 'change': a-b if None not in values else None}
            if group == 'theme' and item['zt']['previous'] is not None:
                cohort = set(previous['blocks'][label]['main_codes'].split()) & previous['ths'].keys()
                feedback = Counter(changes.get(c, {}).get('status', 'unknown') for c in cohort)
                if not (feedback['promoted'] or feedback['broken']):
                    feedback['promoted'] = feedback['broken'] = None
                item['yesterday_feedback'] = {k: feedback[k] for k in ('promoted', 'broken', 'no_trade', 'unknown')}
            items.append(item)
        result[group] = items if now[group] or old[group] else None
    return result


def _events(file, today, now):
    reasons = defaultdict(list)
    for code, row in (today['ths'] or {}).items():
        if row.get('reason', '').strip():
            reasons[code].append({'source': '同花顺', 'reason': row['reason'], 'published_at': None})
    meta = {'coverage': '未导入', 'accepted': 0, 'rejected': {}, 'full_market': None,
            'ths_reasons': len(reasons) if today['ths'] is not None else None,
            'ths_stocks': len(today['ths']) if today['ths'] is not None else None,
            'kaipanla_codes': None}
    if file is None:
        return dict(reasons), meta
    with file.open(encoding='utf-8-sig', newline='') as stream:
        rows = json.load(stream) if file.suffix.lower() == '.json' else list(csv.DictReader(stream))
    if not isinstance(rows, list):
        raise ValueError('事件 JSON 应为数组')
    rejected = Counter()
    matched, kaipanla = set(), set()
    for row in rows:
        if not isinstance(row, dict) or not all(isinstance(row.get(k), str) and row[k].strip()
                for k in ('day', 'code', 'source', 'access', 'published_at', 'reason')):
            rejected['invalid'] += 1
            continue
        if row['access'] not in ('public_sample', 'authorized_export'):
            rejected['access'] += 1
            continue
        try:
            stamp = datetime.fromisoformat(row['published_at'])
            local = stamp.astimezone(CN) if stamp.tzinfo else stamp.replace(tzinfo=CN)
        except (ValueError, OverflowError):
            rejected['invalid_time'] += 1
            continue
        if (row['day'] != today['day'] or local.date().isoformat() != today['day'] or
                local > now or len(row['published_at']) < 16):
            rejected['outside_day'] += 1
            continue
        code = row['code'].lower()
        if len(code) == 6 and code.isdigit():
            code = ('sh' if code.startswith('6') else 'sz') + code
        if code not in today['names'] or not board.tradable_name(today['names'][code]):
            rejected['outside_scope'] += 1
            continue
        event = {'source': row['source'], 'reason': row['reason'], 'published_at': local.isoformat(),
                 'access': row['access']}
        if event in reasons[code]:
            rejected['duplicate'] += 1
            continue
        matched.add(code)
        if row['source'].strip().lower() in ('开盘啦', 'kaipanla', 'kpl'):
            kaipanla.add(code)
        reasons[code].append(event)
    meta.update(coverage='仅导入样本，授权性质由导出方声明', accepted=len(rows)-sum(rejected.values()),
                rejected=dict(rejected), unique_codes=len(matched), kaipanla_codes=len(kaipanla))
    return dict(reasons), meta


def run(day: str, *, file: Path | None = None) -> dict:
    """按北京时间读取指定交易日和紧邻的前一交易日，不回退到最近有文件的日期。"""
    target = date.fromisoformat(day)
    if day != target.isoformat():
        raise ValueError('日期应为 YYYY-MM-DD')
    now = datetime.now(CN)
    session = exchange_calendar.is_session(target)
    if not session:
        return {'day': day, 'status': 'closed' if session is False else 'calendar_unknown', 'pools': None}
    if target > now.date() or target == now.date() and now.hour < 15:
        return {'day': day, 'status': 'before_close', 'pools': None}
    prev = target - timedelta(days=1)
    while exchange_calendar.is_session(prev) is False:
        prev -= timedelta(days=1)
    prior = prev.isoformat() if exchange_calendar.is_session(prev) else None
    bars, bars_status = _bars(day, [day, prior])
    today = _snapshot(day, bars.get(day, {}))
    previous = _snapshot(prior, bars.get(prior, {})) if prior else dict(
        day=None, evidence={}, pools=dict.fromkeys((*KINDS, 'yzt')), ths=None, blocks=None, prices={}, excluded={})
    base, yesterday = _yesterday(previous, today)
    ladder = _ladder(today, previous, base, yesterday)
    reasons, events = _events(file, today, now)
    pools = {kind: _compare(today, kind) for kind in KINDS}
    observed = sum(pools[k]['count'] is not None for k in KINDS)
    status = 'observed' if observed == 3 else 'partial' if observed or today['prices'] or today['ths'] else 'missing'
    return {'day': day, 'status': status, 'pools': pools, 'yesterday': yesterday,
            'ladder': ladder, 'heat': _heat(today, previous, ladder),
            'reasons': reasons, 'events': events,
            'coverage': {'bars.csv.gz': bars_status, 'today': today['evidence'], 'previous': previous['evidence'],
                         'excluded': today['excluded'], 'previous_excluded': previous['excluded']},
            'notes': ['北京时间盘后日档，留档时间未知，可能含事后补录。次日重建档不参与当日核对。',
                      '价量按非ST主板10%和昨收取整到分，触价不代表封单。无当日名称、特殊价格或短历史不推断。',
                      '晋级须同代码恰升一板，分母为昨日该层全体，未核齐不报晋级率。',
                      '行业按日池统计涨停、炸板、跌停。概念仅统计同花顺强概念榜与涨停池交集，落榜留空。',
                      '原因按来源并列，开盘啦仅限公开样本或授权导出，不代表全量。']}
