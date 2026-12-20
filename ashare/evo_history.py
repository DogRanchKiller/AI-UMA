"""在研究目录用历史主板截面重放登记策略；不写正式日档或进化账。"""
from __future__ import annotations

import gzip
import hashlib
import json
from collections import defaultdict
from math import prod
from statistics import fmean

import numpy as np
import pandas as pd

from . import archive_identity, board, evo_governance, evo_store, evo_trials as engine, paths, patterns
from .lab import archives


ROOT = paths.DATA / 'research' / 'evo-history'
FLOW = {'flow_pct', 'sector_return', 'inflow_days', 'tier'}


def load_bars(root):
    import pyarrow.parquet as pq

    for name in ('meta.csv', 'daily_bs.parquet'):
        file = root / name
        receipt = json.loads(file.with_suffix('.receipt.json').read_bytes())
        with file.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        if receipt['name'] != name or receipt['digest'] != 'sha256:' + digest:
            raise ValueError(f'原档与下载回执不符：{name}')
    listing = archive_identity._listing(root / 'meta.csv')
    columns = archive_identity.BAR_COLUMNS + ['isST', 'tradestatus']
    raw = pq.read_table(root / 'daily_bs.parquet', columns=columns).to_pandas(ignore_metadata=True)
    if (raw.duplicated(['code', 'date']).any() or not raw.code.isin(listing).all()
            or not raw.tradestatus.isin([0, 1]).all()):
        raise ValueError('日线主键、名册或交易状态异常')
    listed = ((raw.date >= raw.code.map({c: t[0] for c, t in listing.items()}))
              & (raw.date < raw.code.map({c: t[1] for c, t in listing.items()})))
    if (raw.tradestatus.eq(1) & ~listed).any():
        raise ValueError('上市区间外有成交')
    raw['code'] = raw.code.map({c: c.replace('.', '') for c in listing})
    suspended = raw.loc[listed & raw.tradestatus.eq(0), ['date', 'code']]
    b = raw.loc[raw.tradestatus.eq(1)].sort_values(['code', 'date']).reset_index(drop=True)
    prices = b[archive_identity.BAR_COLUMNS[2:]].to_numpy()
    if (not np.isfinite(prices).all() or (prices <= 0).any() or not b.isST.isin([0, 1]).all()
            or (b.low > np.minimum(b.open, b.close)).any() or (b.high < np.maximum(b.open, b.close)).any()
            or not (b.amount / b.volume).between(b.low - .011, b.high + .011).all()):
        raise ValueError('日线价量或逐日身份异常')
    del prices, raw
    prior = b.groupby('code', sort=False).close.shift()
    b['adj'] = (prior / b.preclose).fillna(1.).groupby(b.code, sort=False).cumprod()
    b['volume'] /= 100
    f = patterns.signals(patterns.features(b))
    # features 同时提供卖出辅助列。只保留收盘前已知的字段。
    keep = [*archive_identity.BAR_COLUMNS, 'isST', 'n', 'lu', 'ld', 'boards', *patterns.PATTERNS]
    return f[keep].sort_values(['date', 'code']).reset_index(drop=True), suspended


def read_ft(root, day):
    """只接收整日分页，不能用净流入前几页给全市场排名。"""
    prefix = root / 'ft' / (day + '-eastmoney-stock-flow-')
    rows = {}
    for page in range(1, 21):
        file = prefix.with_name(prefix.name + f'{page}.json.gz')
        if not file.exists():
            return {}, {}
        with gzip.open(file) as stream:
            batch = json.load(stream)['data']
        if page == 1:
            total = batch['total']
        if (batch['pageNum'] != page or batch['pageSize'] != 500 or batch['total'] != total
                or batch['pages'] != (total + 499) // 500):
            raise ValueError(f'{day} 资金分页不符')
        for r in batch['records']:
            code = board.to_code(r['code'], r['market'])
            if r['trade_date'] != day or code in rows:
                raise ValueError(f'{day} 资金日期或代码重复：{code}')
            rows[code] = r
        if page >= batch['pages']:
            break
    if len(rows) != total:
        raise ValueError(f'{day} 资金记录数不符')
    limits = {}
    file = root / 'ft' / f'{day}-limit-list-1.json.gz'
    if file.exists():
        with gzip.open(file) as stream:
            for r in json.load(stream)['data']:
                code = r['symbol'][7:].lower() + r['symbol'][:6]
                if (r['trade_date'] != day.replace('-', '') or code in limits
                        or r['limit_up_break_count'] != len(r['limit_up_break'])):
                    raise ValueError(f'{day} 涨停记录不符：{code}')
                if r['ready'] and r['status'] == 'limit_up':
                    limits[code] = (float(r['limit_up_price']), r['limit_up_break_count'])
    return rows, limits


def snapshot(day, frame, history, flows, limits, industry):
    d = engine._Day(day, source='FTShare日额' if flows else None)
    pools = {key: set() for key in patterns.PATTERNS}
    for r in frame.itertuples(index=False):
        if r.isST or r.n < patterns.MIN_BARS:
            continue
        code = r.code
        q = dict(close=r.close, pre=r.preclose, high=r.high, amount=r.amount, up=r.lu,
                 pct=round(100 * (r.close / r.preclose - 1), 8), boards=r.boards, flow_pct=None,
                 auction_pct=round(100 * (r.open / r.preclose - 1), 8),
                 dip=round(100 * (1 - r.low / r.open), 8), recovery=round(100 * (r.close / r.open - 1), 8))
        if code in flows:
            row = flows[code]
            net, large, extra, price, pct = (engine._number(row.get(k)) for k in
                                            ('main_net', 'large_net', 'super_large_net', 'close_price', 'main_pct'))
            if (None not in (net, large, extra, pct) and price == r.close and abs(net) <= r.amount
                    and abs(net - large - extra) <= .01 and abs(100 * net / r.amount - pct) <= .011):
                q['flow_pct'] = 100 * net / r.amount
        if r.boards and code in limits and limits[code][0] == r.close:
            q['breaks'] = limits[code][1]
        d.quotes[code] = q
        for key in pools:
            if getattr(r, key):
                pools[key].add(code)
    d.pools = dict(pools, market=set(d.quotes), picks=set.union(*pools.values()),
                   zt=pools['first'] | pools['ladder'])
    if d.quotes:
        d.environment['breadth'] = 100 * sum(q['pct'] > 0 for q in d.quotes.values()) / len(d.quotes)
        if history and history[-1].quotes:
            d.environment['repair'] = d.environment['breadth'] - history[-1].environment['breadth']
    if flows:
        d.industries = d.market_industries = {c: industry[c] for c in d.quotes if c in industry}
    engine._features(d, history)
    return d


def signals(root, frame, versions, calendar):
    sectors = archives.industries(root.parent / 'model-lab' / 'sources', calendar)
    history, coverage = [], []
    selections = defaultdict(dict)
    for i, (day, rows) in enumerate(frame.groupby('date', sort=True)):
        flows, limits = read_ft(root, day)
        sector = sectors[day].get('BaoStock历史行业')
        labels = sector.to_dict() if flows and sector is not None else {}
        d = snapshot(day, rows, history, flows, limits, labels)
        coverage.append(dict(day=day, market=len(d.quotes), picks=len(d.pools['picks']),
                             zt=len(d.pools['zt']),
                             breaks=sum('breaks' in q for q in d.quotes.values()) if limits else None,
                             flow=sum(q['flow_pct'] is not None for q in d.quotes.values()) if flows else None,
                             industry=len(d.industries) if labels else None, source=d.source))
        for version, v in versions.items():
            rule = v['spec']['rule']
            fields = rule['ranges'].keys() | {rule['rank']}
            if not d.quotes or (fields & FLOW and not flows):
                continue
            if fields & {'inflow_days', 'sector_return'} and (not history or not history[-1].source):
                continue
            if 'breaks' in fields and not limits:
                continue
            gaps = []
            codes = engine._select(rule, d, gaps)
            selections[version][i] = (codes, gaps)
        history = history[-4:] + [d]
    return selections, coverage


class Prices:
    """按全市场交易日对齐。缺行与确认停牌分开，后者持有时净值不动。"""

    def __init__(self, frame, suspended):
        self.days = sorted(frame.date.unique())
        stocks = sorted(frame.code.unique())
        self.index = {code: j for j, code in enumerate(stocks)}
        dates = {day: i for i, day in enumerate(self.days)}
        shape = (len(dates), len(stocks))
        rows = frame.date.map(dates).to_numpy(), frame.code.map(self.index).to_numpy()
        for field in ('open', 'close', 'preclose', 'lu', 'ld'):
            data = np.full(shape, np.nan)
            data[rows] = frame[field]
            setattr(self, field, data)
        self.market = np.zeros(shape, bool)
        self.market[rows] = frame.isST.eq(0) & frame.n.ge(patterns.MIN_BARS)
        self.picks = np.zeros(shape, bool)
        self.picks[rows] = frame[list(patterns.PATTERNS)].any(axis=1)
        self.picks &= self.market
        self.halt = np.zeros(shape, bool)
        self.halt[suspended.date.map(dates).to_numpy(), suspended.code.map(self.index).to_numpy()] = True
        self.st = np.zeros(shape, bool)
        self.st[rows] = frame.isST.eq(1)
        # 持仓在停牌后转 ST 时仍须按当时限价退出，不能删掉后面的连续跌停。
        legacy = self.st & (np.asarray(self.days)[:, None] < '2026-07-06')
        self.ld[legacy] = patterns._limit(self.preclose[legacy], .95)

    def quotes(self, code, start, stop):
        j = self.index[code]
        for i in range(start, stop):
            if self.halt[i, j]:
                # 单位净值原地延续；不允许收盘或次日开盘卖出。
                q = dict(open=1., close=1., pre=1., down=1., up=1.)
            elif np.isnan(self.open[i, j]):
                return
            else:
                q = dict(open=float(self.open[i, j]), close=float(self.close[i, j]),
                         pre=float(self.preclose[i, j]), up=float(self.lu[i, j]), down=float(self.ld[i, j]))
            yield engine._Day(self.days[i], quotes={code: q})

    def benchmark(self, i, length):
        # 与登记引擎相同，比较持有相同天数的期末估值，单列尚不能卖的份额。
        start, end = i + 1, i + length
        cash = self.halt[start] | self.st[start] | (self.open[start] >= self.lu[start])
        values = self.close[start] / self.open[start]
        for t in range(start + 1, end + 1):
            values *= np.where(self.halt[t], 1., self.close[t] / self.preclose[t])
        values = np.where(cash, 1., values - (engine._FEE + 2 * engine._SLIP) / 100)
        locked = (self.close[end] <= self.ld[end]) | self.halt[end]
        eligible = self.market[i]
        valid = eligible & np.isfinite(values)
        base = values[self.picks[i]]
        return dict(base=float(base.mean()) if len(base) and np.isfinite(base).all() else None,
                    market=float(values[valid].mean()) if valid.any() else None,
                    marked_locked=int((valid & ~cash & locked).sum()), market_missing=int((eligible & ~valid).sum()))

    def trial(self, i, codes, hold, stop):
        if i + hold + 1 >= stop:
            return None
        legs = []
        for code in codes:
            j = self.index[code]
            if self.st[i + 1, j] or self.halt[i + 1, j]:
                legs.append([])
                continue
            path = engine._path(self.quotes(code, i + 1, stop), code, hold)
            if path is None:
                return None
            legs.append(path[0])
        length = max(hold + 1, max(map(len, legs)))
        filled = sum(bool(p) for p in legs)
        fraction = filled / len(legs)
        cost = (engine._FEE + 2 * engine._SLIP) / 100 * fraction
        nav = [fmean(p[min(t, len(p)-1)] if p else 1. for p in legs) - cost for t in range(length)]
        return dict(start=self.days[i], end=self.days[i + length], codes=codes, filled=filled,
                    cash_codes=[c for c, p in zip(codes, legs) if not p], delayed=length - hold - 1,
                    gross=nav[-1] + cost, net=nav[-1], nav=nav, stress=nav[-1] - 4 * engine._SLIP / 100 * fraction,
                    **self.benchmark(i, length))


def replay(prices, selected, hold, start, stop):
    trials, issues = [], []
    overlap = available = hits = partial = 0
    blocked = False
    for i in range(start, stop):
        if i not in selected:
            continue
        codes, gaps = selected[i]
        partial += bool(gaps)
        available += 1
        if not codes:
            continue
        hits += 1
        if blocked or (trials and prices.days[i] <= trials[-1]['end']):
            overlap += 1
            continue
        trial = prices.trial(i, codes, hold, stop)
        if trial is None:
            blocked = True
            issues.append(dict(day=prices.days[i], codes=codes, reason='跨段、未到期、无法卖出或行情缺档'))
            continue
        trial['gaps'] = gaps
        trials.append(trial)
    stats = engine._metrics(trials)
    stats.pop('nav')
    stats['gross'] = round(100 * (prod(t['gross'] for t in trials) - 1), 6) if trials else None
    paired = engine._metrics([t for t in trials if t['base'] is not None and t['market'] is not None])
    stats['paired'] = {key: paired[key] for key in ('n', 'net', 'base', 'market')}
    longest = streak = 0
    for trial in trials:
        streak = streak + 1 if trial['net'] < 1 else 0
        longest = max(longest, streak)
    stats.update(available=available, partial=partial, hits=hits, overlap=overlap,
                 unresolved=issues, loss_streak=longest, cash_legs=sum(len(t['cash_codes']) for t in trials),
                 delayed=sum(t['delayed'] > 0 for t in trials),
                 wins=sum(t['net'] > 1 for t in trials), active=sum(t['filled'] > 0 for t in trials),
                 mean=100 * fmean(t['net'] - 1 for t in trials) if trials else None)
    return stats, trials


def study(prices, versions, selections, coverage):
    days = prices.days
    end = len(days)
    first_flow = next((i for i, r in enumerate(coverage) if r['flow']), end)
    results, records = {}, []
    for version, v in versions.items():
        spec = engine.validate(v['spec'])
        rule = spec['rule']
        fields = rule['ranges'].keys() | {rule['rank']}
        start = first_flow if FLOW & fields else 0
        split = start + (end - start) * 2 // 3
        kind = ('缺原文核验' if 'event_verified' in fields else '开盘代理' if 'auction_pct' in fields
                else '资金＋行业' if fields & {'tier', 'sector_return'} else '资金＋开板' if 'breaks' in fields
                else '日终资金' if fields & FLOW else '日线')
        result = dict(name=spec['name'], rule=rule, kind=kind, split=days[split] if split < end else None,
                      level=v['level'], independent=len(v['independent']), forward=len(v['forward']))
        for part, a, b in [('history', start, split), ('holdout', split, end)]:
            stats, trials = replay(prices, selections.get(version, {}), rule['hold'], a, b)
            minimum = v['criteria']['history_n' if part == 'history' else 'holdout_n']
            stats['gate'] = ('对照缺失' if stats['n'] >= minimum and stats['drawdown'] <= v['criteria']['max_drawdown']
                             and stats['net'] > 0 and None in (stats['base'], stats['market'])
                             else evo_governance._failure(stats, minimum, v['criteria']) or '历史数值过线')
            result[part] = stats
            records.extend(dict(version=version, part=part, **t) for t in trials)
        results[version] = result
    return results, records


def report(meta, results, original):
    def pct(x):
        return '—' if x is None else f'{x:.2f}%'

    passed = sum(all(r[part]['gate'] == '历史数值过线' for part in ('history', 'holdout'))
                 for r in results.values())
    later = [r['holdout'] for r in results.values() if r['holdout']['n'] >= 20]
    lines = ['# 主板短线策略历史回测', '',
             f"**{len(results)} 个登记版本，{passed} 个同时达到两段数值要求。** 后段满 20 期的 {len(later)} 个版本中，"
             f"{sum(s['gross'] < 0 for s in later)} 个不计费用和滑点仍亏损，{sum(s['net'] < 0 for s in later)} 个扣费后亏损。"
             f"另有 {len(results) - len(later)} 个后段样本不足。", '',
             f"{meta['start']} 至 {meta['end']}，{meta['sessions']:,} 个交易日，"
             f"{meta['stocks']:,} 只主板股票，含已退市股票。{meta['bars']:,} 行有成交日线中，"
             f"{meta['st']:,} 行标为 ST，另有 {meta['suspended']:,} 行上市期内停牌。", '',
             '两段各自从 1 开始复利，收益为整段累计值。后段是事后探索，不计入登记后的独立验证或前向收益。', '',
             f"- 日线组后段自 {meta['split']} 开始。竞价两项用信号日开盘涨幅代替竞价，真实竞价只见下方原档。",
             f"- 资金组按 FTShare 完整日档区间另切前 2/3、后 1/3。取得 {meta['flow_days']} 日"
             f"（{meta['flow_start'] or '—'} 至 {meta['flow_end'] or '—'}），后段自 {meta['flow_split'] or '—'} 开始。"
             f"可核净额 {meta['flows']:,}/{meta['eligible_flow']:,} 股次，行业标签 {meta['industry']:,}/{meta['eligible_flow']:,} 股次，"
             f"开板次数 {meta['breaks']:,}/{meta['sealed']:,} 股次。覆盖表空白表示缺档或未使用。",
             '- 资金连续性与企业事件核验缺少当日原文核验收据。没有信号或没有结算时显示 —，不算收益为零。', '',
             '## 各策略表现', '', '一期是一次选股到退出，含全部留现金的情况；成交期至少买进一只。每期按全部本金等权分配，成交部分往返合计扣 0.50%。', '',
             '|策略|口径|前段期数|前段净收益|后段期数|后段成交期|后段净收益|后段最大回撤|后段首个未达条件|',
             '|---|---|---:|---:|---:|---:|---:|---:|---|']
    for r in results.values():
        a, b = r['history'], r['holdout']
        lines.append(f"|{r['name']}|{r['kind']}|{a['n']}|{pct(a['net'])}|{b['n']}|{b['active']}|"
                     f"{pct(b['net'])}|{pct(b['drawdown'])}|{b['gate']}|")
    for key, title in [('history', '前段'), ('holdout', '后段')]:
        lines += ['', f'## {title}对照和压力检验', '',
                  '|策略|盈利期/总期|单期净均值|零费用零滑点|净收益|重建四榜|主板|最大回撤|最长连亏|三倍滑点|剔除最高 5%|',
                  '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
        for r in results.values():
            s = r[key]
            lines.append(f"|{r['name']}|{s['wins']}/{s['n']}|{pct(s['mean'])}|{pct(s['gross'])}|{pct(s['net'])}|{pct(s['base'])}|"
                         f"{pct(s['market'])}|{pct(s['drawdown'])}|{s['loss_streak'] if s['n'] else '—'}|"
                         f"{pct(s['stress'])}|{pct(s['trimmed'])}|")
    lines += ['', '## 四榜缺价时的同日比较', '',
              '部分重建四榜包含后来摘牌、缺少后续价格的股票。下表仅保留四榜和主板均有估值的期数，策略也只用相同期数。', '',
              '|策略|分段|可比期/总期|策略|重建四榜|主板|', '|---|---|---:|---:|---:|---:|']
    for r in results.values():
        for key, title in [('history', '前段'), ('holdout', '后段')]:
            s = r[key]
            p = s['paired']
            if p['n'] < s['n']:
                lines.append(f"|{r['name']}|{title}|{p['n']}/{s['n']}|{pct(p['net'])}|{pct(p['base'])}|{pct(p['market'])}|")
    lines += ['', '## 覆盖及成交限制', '',
              '两段合计。有输入日指可以开始筛选的日期，部分字段待核日包括缺前两日行情、行业成员变化、非主线股票没有梯队标签等；排名只用已知值。', '',
              '|策略|有输入日|部分字段待核日|有信号日|重叠或占用跳过|未结期|成交股次|留现股次|延卖期|主板缺价股次|',
              '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for r in results.values():
        a, b = r['history'], r['holdout']
        counts = [a[k]+b[k] for k in ('available', 'partial', 'hits', 'overlap')]
        counts.append(len(a['unresolved']) + len(b['unresolved']))
        counts.extend(a[k]+b[k] for k in ('filled', 'cash_legs', 'delayed', 'market_missing'))
        lines.append('|' + r['name'] + '|' + '|'.join(map(str, counts)) + '|')
    lines += ['', '## 当日原档单独重放', '',
              f"收盘原档截止 {meta['original_end']}，共 {meta['original_days']} 日，其中 {meta['auction_days']} 日有核价通过的竞价。沿用登记引擎、原四榜和当日资金来源。"
              '样本与上面的回补研究有日期重合，不相加。独立和前向列为进化账已有证据期数。', '',
              '|策略|版本|前段期数|前段净收益|后段期数|后段净收益|独立|前向|',
              '|---|---|---:|---:|---:|---:|---:|---:|']
    for version, r in results.items():
        a, b = original[version]['history'], original[version]['holdout']
        lines.append(f"|{r['name']}|{version[:6]}|{a['n']}|{pct(a['net'])}|{b['n']}|{pct(b['net'])}|"
                     f"{r['independent']}|{r['forward']}|")
    lines += ['', '## 读数方法', '',
              '- [BaoStock 镜像](https://github.com/angle1597/ashare-data/releases/tag/data-latest)按当日上市区间与 ST 标记筛选，满 30 条成交日线。四榜按项目体检形态重建，未使用今天的股票名册倒推历史。历史 ST 零值可能含上游填零，未逐日核验退市整理期和特殊限价。',
              '- [日终净额](https://market.ft.tech/gateway/doc/pages/x9fhxzl5.md)核对收盘价、大单加超大单和净额占比；[开板次数](https://market.ft.tech/gateway/doc/pages/qt0y1loe.md)只取收盘仍封板且价格一致的记录。行业用当时已可见的 BaoStock 历史截面。缺失字段不补零。',
              '- 按登记规则每期最多 3 只，主线梯队与补涨按同业配对。次日开盘买，再下一交易日收盘卖，没有套用其他止损或趋势卖法。涨停开盘、停牌或新转 ST 不买，未成交份额留现。跌停、停牌延至可卖开盘，按昨收链处理除权。已持有后转 ST 仍追踪退出，2026-07-06 前按 5% 限价，其后 10%。持有中缺价或跨段未结时停止该段资金复用；退出当日不重选。',
              '- 往返费率 0.30%，单边滑点 0.10%，压力改为单边 0.30%。按盈利最高的整篮子剔除，数量取总期数的 5% 向上取整，最多剔除所有盈利期。最大回撤按每日估值。同期基准持有相同天数，期末按收盘估值，锁定未卖单列；主板缺价剔除，四榜缺价整期对照待核。',
              '- 以登记的 60/20 期、回撤不超过 10%、净收益为正且超过两项对照、压力和剔除后仍为正作数值对照。日线无法确认盘口排队、部分成交、撤单和延迟。多策略同时比较有偶然性，未计资金容量和整手约束。', '',
              '[逐日覆盖](coverage.csv) · [逐期记录](trials.csv) · [分段结果与未结清单](results.json) · [原档回放](original.json)']
    return '\n'.join(lines) + '\n'


def run(root=ROOT):
    versions = evo_store.Book().versions
    if not versions:
        raise ValueError('没有登记策略')
    f, suspended = load_bars(root)
    prices = Prices(f, suspended)
    days = prices.days
    selected, coverage = signals(root, f, versions, days)
    results, records = study(prices, versions, selected, coverage)
    cutoff = max(file.parent.name for file in paths.DAILY.glob('*/market.csv') if file.parent.name <= days[-1])
    engine.refresh()
    original = {k: engine.evaluate(v['spec'], cutoff) for k, v in versions.items()}
    snapshots = [d for d in engine._window(paths.DAILY, cutoff)[0] if d.quotes]
    flows = [r for r in coverage if r['flow']]
    meta = dict(start=days[0], end=days[-1], stocks=len(prices.index), sessions=len(days),
                bars=len(f), st=int(f.isST.sum()), suspended=len(suspended), original_end=cutoff,
                original_days=len(snapshots),
                auction_days=sum(any('auction_pct' in q for q in d.quotes.values()) for d in snapshots),
                split=days[len(days)*2//3], flow_days=len(flows),
                flow_start=flows[0]['day'] if flows else None, flow_end=flows[-1]['day'] if flows else None,
                flow_split=next((r['split'] for r in results.values() if r['kind'] == '日终资金'), None),
                flows=sum(r['flow'] for r in flows), eligible_flow=sum(r['market'] for r in flows),
                industry=sum(r['industry'] for r in flows if r['industry'] is not None),
                breaks=sum(r['breaks'] for r in flows if r['breaks'] is not None), sealed=sum(r['zt'] for r in flows))
    for name, data in [('results', dict(meta=meta, strategies=results)), ('original', original)]:
        (root / f'{name}.json').write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False),
                                           encoding='utf8')
    pd.DataFrame(coverage).to_csv(root / 'coverage.csv', encoding='utf-8-sig', index=False, float_format='%.0f')
    pd.DataFrame(records).to_csv(root / 'trials.csv', encoding='utf-8-sig', index=False)
    file = root / '策略回测.md'
    file.write_text(report(meta, results, original), encoding='utf8')
    return file


if __name__ == '__main__':
    print(run())
