"""因子研究的输入。只读复盘存档；日线重建只用于独立的历史参照。"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from . import bars, board, paths, patterns, recap, recommend, regime, sources, themes, user_picks

ORDER = user_picks.ORDER
LIMIT = ('ladder', 'first')
START = '2025-11-21'  # 本机同花顺双表起点
OUTCOMES = ['buy', 'exit', 'day1', 'd2', 'd3']


def _themes(day):
    """只在涨停表、概念榜都可用时计算共振；未进榜和整天缺表不同。"""
    if not themes.have(day):
        return pd.DataFrame(columns=['first_seal', 'seal_fund', 'breaks', 'breadth'])
    stocks, blocks, members = themes.members(day)
    stocks = stocks.loc[~stocks.index.duplicated(keep=False)].copy()
    stocks['breadth'] = np.nan
    if len(blocks):
        stocks['breadth'] = members.groupby('code').up_main.max().reindex(stocks.index, fill_value=0)
    return stocks.rename(columns={'seal_amount': 'seal_fund', 'open_num': 'breaks'})


def _prices(f):
    g = f.groupby('code', sort=False).c
    f['ma5'] = g.transform(lambda s: s.rolling(5).mean())
    f['ma20'] = g.transform(lambda s: s.rolling(20).mean())
    f['high20'] = g.transform(lambda s: s.rolling(20).max())
    return f


def rebuild(end):
    """固定截至登记日的旧样本；先裁日期再算特征和退出，不能借登记以后的行情。"""
    source = paths.DATA / 'raw' / 'baostock_raw_v1'
    seed = bars.seed('2025-08-01', source) if source.is_dir() else pd.DataFrame()
    history = pd.concat([seed, bars.load()], ignore_index=True).drop_duplicates(['code', 'date'])
    history = history[history.date.between('2025-08-01', end)]
    if history.empty:
        return [], pd.DataFrame()
    f = _prices(patterns.signals(patterns.features(history)))
    days = sorted(d for d in f.date.unique() if d >= START)
    valid = regime.eligible(f)
    states = regime.day_states(f, valid)
    moods = {d: recap.mood(dict(y_zt_avg=round(s.y_return * 100, 2) if pd.notna(s.y_return) else None,
                                zb_rate=round(s.broken, 3) if pd.notna(s.broken) else None))
             for d, s in states.iterrows()}
    mask = valid & f.date.ge(START) & f[list(ORDER)].any(axis=1)
    x = f.loc[mask].copy()
    if x.empty:
        return days, x
    x['list'] = x[list(ORDER)].idxmax(axis=1)
    x['mood'] = x.date.map(moods)
    x['vol_x'] = x.volume / x.v5.where(x.v5 > 0)
    x['drawdown'] = (x.c / x.cmax6 - 1) * 100
    x[OUTCOMES] = patterns.outcomes(f, x.index).set_index('row')[OUTCOMES]
    cols = ['first_seal', 'seal_fund', 'breaks', 'breadth']
    data = pd.concat({d: _themes(d).reindex(columns=cols) for d in days}, names=['date', 'code'])
    return days, x.join(data, on=['date', 'code']).reset_index(drop=True)


def _flows(x, day, summary, previous):
    """批次、日期和资金口径都要对得上。连续流入要求逐日为正，不拿三日合计替代。"""
    folder = paths.day_dir(day)
    label, values = recommend._flow_snapshot(day, summary)
    kind = sources.source_kind(label)
    net = x.code.map(values).astype(float)
    x['net_main'] = net.where(np.isclose(net, x.net_main, rtol=1e-9, atol=.01))
    x['flow_source'] = sources.FLOW_NAMES.get(kind, '')
    am = pd.Series(np.nan, index=x.index)
    mid = sources.saved_table(folder / 'midday.csv')
    if values and mid is not None and sources.source_kind(sources.saved_source(folder, mid, midday=True)) == kind:
        close = sources.saved_table(folder / 'market.csv', require_date=True)
        if close is not None:
            mid = mid.set_index('code')
            invalid = sources.invalid_amounts(close.set_index('code'), mid)
            am = x.code.map(sources.flow_values(mid, kind)).mask(x.code.isin(invalid))
    pm = x.net_main - am
    ok = np.isclose(am, x.net_am, rtol=1e-9, atol=.01) & np.isclose(pm, x.net_pm, rtol=1e-9, atol=.01)
    x['net_am'], x['net_pm'] = am.where(ok), pm.where(ok)
    x['min3'] = np.nan
    if kind != '东财' or len(previous) != 2:
        return
    chain = [x.net_main]
    for prior in reversed(previous):
        file = paths.day_dir(prior) / 'summary.json'
        if summary.get('previous_day') != prior or not file.is_file():
            return
        summary = json.loads(file.read_text(encoding='utf-8'))
        label, values = recommend._flow_snapshot(prior, summary)
        if sources.source_kind(label) != '东财':
            return
        chain.append(x.code.map(values))
    x['min3'] = pd.concat(chain, axis=1).min(axis=1, skipna=False)


def _listed(day, summary, previous, following):
    x = pd.read_csv(paths.day_dir(day) / 'picks.csv').reindex(columns=['list', *recap.LIST_COLS])
    x = x[x['list'].isin(ORDER) & x.code.fillna('').map(board.is_main) & x.name.fillna('').map(board.tradable_name)]
    x = x.sort_values('list', key=lambda s: s.map(ORDER.index)).drop_duplicates('code').copy()
    x['date'], x['mood'] = day, summary.get('mood', '不明')
    _flows(x, day, summary, previous)
    x['breadth'] = x.code.map(_themes(day).breadth)
    x['auction_pct'], x['auction_ratio'] = np.nan, np.nan
    # 竞价只取下一市场交易日存下的那张表，不向后找最近一次有报价的日子。
    if following and (paths.day_dir(following) / 'auction_picks.csv').is_file():
        a = pd.read_csv(paths.day_dir(following) / 'auction_picks.csv')
        a = a[~a.duplicated(['list', 'code'], keep=False)].set_index(['list', 'code'])
        x = x.join(a[['pct', 'ratio']].rename(columns={'pct': 'gap_pct'}), on=['list', 'code'])
        x['auction_pct'], x['auction_ratio'] = x.gap_pct, x.ratio
    return x


def archive():
    b = bars.load()
    days = sorted(b.date.unique())
    rows, errors, recorded = [], [], []
    for i, day in enumerate(days):
        folder = paths.day_dir(day)
        if not (folder / 'summary.json').is_file():
            continue
        recorded.append(day)
        try:
            s = json.loads((folder / 'summary.json').read_text(encoding='utf-8'))
            if s['day'] != day:
                raise ValueError('日期不符')
            rows.append(_listed(day, s, days[max(i - 2, 0):i], days[i + 1] if i + 1 < len(days) else None))
        except (OSError, KeyError, ValueError) as exc:
            errors.append(f'{day} 名单或快照未能核对（{type(exc).__name__}）')
    if not rows:
        raise ValueError('没有可核对的复盘存档')
    f = _prices(patterns.features(b))
    x = pd.concat(rows, ignore_index=True)
    price = f.set_index(['date', 'code'])[['c', 'ma5', 'ma10', 'ma20', 'high20']]
    x = x.join(price, on=['date', 'code'])
    return days[days.index(recorded[0]):days.index(recorded[-1]) + 1], x, errors


def settled(x, track):
    keys = ['date', 'code', 'list']
    t = track.loc[~track.duplicated(keys, keep=False), keys + OUTCOMES]
    return x.merge(t, how='left', on=keys, validate='many_to_one')
