"""短线研究：先按收盘形态截取候选，再计算当时可见的特征。"""
from collections import Counter

import numpy as np
import pandas as pd

from .. import patterns
from . import archives, flow_events


def _signals(panel):
    # 每组只留十只，截面量比定序。不同形态可以重叠，训练按股票日去重。
    groups = {
        '突破': (panel.close > panel.high20) & (panel.vx >= 1.5),
        '涨停': panel.is_limit,
        '回调': (panel.close > panel.ma20) & (panel.r5 < 0) & (panel.ma20 > panel.ma60),
        '修复': (panel.close < panel.ma20) & (panel.r1 > 0) & (panel.r5 < 0),
    }
    selected = {}
    for name, mask in groups.items():
        pool = panel.loc[mask & np.isfinite(panel.vx), ['date', 'vx', 'code']]
        pool = pool.sort_values(['date', 'vx', 'code'], ascending=[True, False, True])
        selected[name] = pool.groupby('date', sort=False).head(10).index
    rows = panel.loc[sorted(set().union(*selected.values()))].copy()
    for name, index in selected.items():
        rows[name] = rows.index.isin(index)
    return rows.reset_index(drop=True)


class Tape:
    """从日历序号取价，-1 表示当天无成交或无档案。"""
    def __init__(self, ctx):
        self.days = ctx['calendar']
        bars = ctx['bars']
        self.codes = pd.Index(bars.code.unique())
        self.index = np.full((len(self.days), len(self.codes)), -1, dtype=np.int32)
        self.index[pd.Index(self.days).get_indexer(bars.date), self.codes.get_indexer(bars.code)] = np.arange(len(bars))
        for col in ('open', 'close', 'high', 'low', 'preclose', 'volume', 'amount', 'adj'):
            setattr(self, col, bars[col].to_numpy())
        self.upper = patterns.upper_limit(self.preclose)
        self.lower = patterns._limit(self.preclose, .9)


def _peers(ctx, rows):
    panel = ctx['panel']
    groups = archives.industries(ctx['out'] / 'sources', ctx['calendar'])
    by_date = rows.groupby('date', sort=False).indices
    starts = panel.date.searchsorted(list(by_date))
    ends = panel.date.searchsorted(list(by_date), side='right')
    strength = np.full(len(rows), np.nan)
    for (day, pos), start, end in zip(by_date.items(), starts, ends):
        available = groups.get(day, {})
        # 同一截面只按一个来源分行业，优先用已发布的季表。
        industry = available.get('证监会季表', available.get('BaoStock历史行业'))
        if industry is None:
            continue
        batch = panel.iloc[start:end]
        sector = batch.code.map(industry)
        peers = batch.r5.groupby(sector, sort=False)
        n = peers.transform('count') - 1
        relative = (batch.r5 - (peers.transform('sum') - batch.r5) / n.where(n >= 5))
        strength[pos] = relative.set_axis(batch.code).reindex(rows.code.iloc[pos])
    return strength


def _flow(ctx, rows, tape):
    daily = ctx['data'] / 'daily'
    values = {}
    for i, day in enumerate(ctx['calendar']):
        folder = daily / day
        if not (folder / 'market.csv').is_file():
            continue
        info = archives.read_json(folder / 'summary.json')
        if not isinstance(info, dict) or info.get('day') != day:
            continue
        name, snap = flow_events._snapshot(folder, info)
        if not name:
            continue
        amount = snap.amount.where(np.isfinite(snap.amount) & snap.amount.gt(0))
        net = snap.net.where(snap.net.abs() <= amount)
        j = tape.codes.get_indexer(snap.index)
        pos = tape.index[i, j]
        ok = (j >= 0) & (pos >= 0) & np.isclose(tape.close[pos], snap.close, rtol=0, atol=.0001)
        values[i] = name, (net / amount).where(ok)
    # 同源回补只接受此前已经纳入跟踪的股票，另列特征，不与全市场快照拼连续性。
    calendar = {d: i for i, d in enumerate(tape.days)}
    news, history = flow_events._historical(ctx['data'] / 'research' / 'd1-3m-20261211', calendar)
    tracked = {}
    for day, batch in history.items():
        i = calendar[day]
        for code, saved in batch.items():
            if saved is None or code in news.get(day, {}) or code not in tape.codes:
                continue
            j = tape.codes.get_loc(code)
            k = tape.index[i, j]
            if k < 0 or not np.isfinite(tape.amount[k]) or tape.amount[k] <= 0:
                continue
            price, net, ratio = saved
            frac = net / tape.amount[k]
            if abs(price-tape.close[k]) < .0001 and abs(frac) <= 1 and abs(frac-ratio) <= .0001:
                tracked[i, j] = frac
    rows['tracked_flow'] = [tracked.get((i, j), np.nan) for i,j in zip(rows.i, rows.j)]
    rows['tracked_three'] = [float(all(tracked[i-d, j] > 0 for d in range(3)))
                             if all((i-d, j) in tracked for d in range(3)) else np.nan for i,j in zip(rows.i, rows.j)]
    share = np.full(len(rows), np.nan)
    streak = np.full(len(rows), np.nan)
    for i, (source, ratio) in values.items():
        ix = np.flatnonzero(rows.i.to_numpy() == i)
        codes = rows.code.iloc[ix]
        share[ix] = ratio.reindex(codes).to_numpy()
        if all(j in values and values[j][0] == source for j in (i-1, i-2)):
            a = np.array([values[j][1].reindex(codes).to_numpy() for j in (i-2, i-1, i)])
            valid = np.isfinite(a).all(axis=0)
            streak[ix[valid]] = (a[:, valid] > 0).all(axis=0)
    return share, streak


def build(ctx, tape):
    panel = ctx['panel']
    rows = _signals(panel)
    rows['i'] = pd.Index(tape.days).get_indexer(rows.date)
    rows['j'] = tape.codes.get_indexer(rows.code)
    i, j = rows.i.to_numpy(), rows.j.to_numpy()
    now = tape.index[i, j]
    rows['slope'] = rows.ma20 / rows.ma60 - 1
    rows['location'] = rows.close / rows.ma20 - 1
    rows['range_pct'] = rows.atr / rows.close
    rows['wick'] = tape.high[now] / rows.close - 1
    rows['breadth'] = rows.date.map(panel.r1.gt(0).groupby(panel.date).mean())
    rows['limit_share'] = rows.date.map(panel.is_limit.groupby(panel.date).mean())
    rows['state'] = rows.date.map(ctx['results']['2']['states'])
    rows['relative'] = _peers(ctx, rows)
    rows['flow'], rows['inflow_days'] = _flow(ctx, rows, tape)
    # 以前 60 日复权收盘高于现价的成交量占比近似上方压力，不把当日量算入。
    past = tape.index[i[:, None] - np.arange(60, 0, -1), j[:, None]]
    price = tape.close[past] * tape.adj[past]
    above = price > (tape.close[now] * tape.adj[now])[:, None] * (1 + 1e-9)
    volume = tape.volume[past]
    change = tape.adj[np.column_stack((past[:, 1:], now))] / tape.adj[past] - 1
    mixed = patterns.volume_break(pd.DataFrame(change)).any(axis=1).to_numpy() | (past < 0).any(axis=1)
    rows['pressure'] = np.where(mixed, np.nan, (volume * above).sum(axis=1) / volume.sum(axis=1))
    counts = {k: int(rows[k].notna().sum()) for k in ('flow', 'inflow_days', 'tracked_flow', 'tracked_three', 'relative', 'pressure')}
    counts.update(rows=len(rows), identities=int(rows.identity_known.sum()), states=dict(Counter(rows.state)))
    return rows, counts
