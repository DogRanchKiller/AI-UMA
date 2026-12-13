"""复盘页「分析所选」用的数：每只票当天的卖出信号和明天的几个价位。

带今天四张名单和前 3 个交易日名单里的票，另补当日主板快照里的持仓分析数据。「可以考虑建仓 / 先等等 /
考虑减仓 / 到止损了」这些话写在 assets/advice.js，只在「分析所选」面板里出现，按用户 12-04 说的买卖规则逐条核对；
这里只算数。信号用 rules.prepare，和规则实验同一套定义：
- 长上影：最高价比开盘、收盘里高的那个高出昨收的 3% 以上（rules.SHADOW）
- 放量滞涨：量 ≥ 前 5 日均量的 2 倍，涨幅不到 2%，没涨停
- 破前低：盘中最低低于前一个交易日的最低（复权后比，同 rules.sell）
- 破 5 日线 / 10 日线：收盘低于 5 日 / 10 日均线

键名：n 名称、i 行业、t 今天在哪几张名单、b 今天几板、p 前几天的名单 [[MM-DD, 名单, 几板]]、
d 行情日期（不是当天才写）、c 收盘、l 最低、pct 涨跌（%）、zt 收盘涨停、s 信号、sh 上影（占昨收 %）、
vx 量是前 5 日均量的几倍、pl 前一天最低、m5 / m10 均线、m5n 明天收盘低于它就破 5 日线、lu 明天涨停价、
dp 回落 3% 的挂单价、nm / am / pm 主力净额全天 / 上午 / 下午（亿元）、tr 走势 [均线排列, 近 20 日 %, 离 60 日最高 %]。
没取到的不写。价格是元，均线和前低按当天的复权因子折成当天的价。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import board, rules, trend

LISTS = ('ladder', 'first', 'pullback', 'breakout')   # 同 web.TAGS 的顺序
PREV = 3
FLAGS = ('shadow', 'stall', 'prevlow', 'below5', 'below10')


def _num(v, n=2):
    return None if v is None or pd.isna(v) or not np.isfinite(v) else round(float(v), n)


def _yi(v):
    # 面板和预案用正负号判断方向。亿元保留到分，显示时再按单位取舍。
    return _num(None if v is None or pd.isna(v) else float(v) / 1e8, 10)


def build(day, f: pd.DataFrame, lists: dict, picks: pd.DataFrame, calendar, b=None, cards=None,
          net=None, flow: str = '') -> dict:
    """f：patterns.signals 之后的表（day 之后的行不用）；lists：当天的名单；picks：track.load_picks()；
    calendar：交易日；b：日线，给没有个股卡的票算走势；cards：trend.cards 已算好的；
    net：代码 → 当天主力净额（元），资金没取到给 None；flow：资金口径（东财、新浪或空）。"""
    day = str(day)
    stocks: dict[str, dict] = {}

    def entry(r) -> dict:
        name, ind = r.get('name'), r.get('industry')
        return stocks.setdefault(r['code'], {'n': name if isinstance(name, str) and name else r['code'][2:],
                                             'i': ind if isinstance(ind, str) else ''})
    for key in LISTS:
        df = lists.get(key)
        for r in ([] if df is None else df.to_dict('records')):
            x = entry(r)
            x.setdefault('t', []).append(key)
            if key == 'ladder' and pd.notna(r.get('boards')):
                x['b'] = int(r['boards'])
            if net is not None and r['code'] in net:
                for k in ('am', 'pm'):
                    if (v := _yi(r.get('net_' + k))) is not None:
                        x[k] = v
    days = [d for d in calendar if d < day][-PREV:]
    old = picks[picks['date'].isin(days) & picks['list'].isin(LISTS)]
    old = old.assign(order=old['list'].map(LISTS.index)).sort_values(['date', 'order'], ascending=[False, True])
    for r in old.to_dict('records'):
        tag = [r['date'][5:], r['list']]
        if r['list'] == 'ladder' and pd.notna(r.get('boards')):
            tag.append(int(r['boards']))
        entry(r).setdefault('p', []).append(tag)

    hist = f[f['code'].isin(list(stocks)) & (f['date'] <= day)].copy()
    _fill(stocks, hist, day, net, cards, b)
    return {'day': day, 'flow': flow, 'stocks': stocks}


def supplement(data, f, snap, industries, net, cards):
    """只补名单外的代码。快照与当日日线无法互证时只留名称和行业，面板不作持仓判断。"""
    day, stocks = data['day'], data['stocks']
    fields = ['close', 'volume', 'pct', *[k for k in ('open', 'high', 'low', 'preclose') if k in snap]]
    x = snap.reindex(columns=['code', 'trade_date', 'name', 'industry', *fields])
    x = x[x.trade_date.eq(day) & ~x.code.duplicated(keep=False) & ~x.code.isin(stocks)
          & x.code.fillna('').map(board.is_main) & x.name.fillna('').map(board.tradable_name)].set_index('code')
    x[fields] = x[fields].apply(pd.to_numeric, errors='coerce').replace([np.inf, -np.inf], np.nan)
    x = x[x.close.gt(0) & x.volume.gt(0) & x.pct.notna()].copy()
    if x.empty:
        return
    x['industry'] = x.industry.fillna(industries).fillna('')
    extra = {r.Index: {'n': r.name, 'i': r.industry} for r in x.itertuples()}

    # ma10、v5 由特征表提供。仅取最近十根，核对重复、无效价格和复权因子。
    hist = f[f.code.isin(x.index) & f.date.le(day)].groupby('code', sort=False).tail(10).copy()
    prices = hist[['open', 'high', 'low', 'close', 'preclose', 'volume', 'adj']]
    ok = (np.isfinite(prices).all(axis=1) & prices.gt(0).all(axis=1)
          & hist.open.between(hist.low, hist.high) & hist.close.between(hist.low, hist.high)
          & ~hist.duplicated(['code', 'date'], keep=False))
    today = hist[hist.date.eq(day) & ok.groupby(hist.code).transform('all')].set_index('code')
    same = (today.pct.mul(100) - x.pct).abs().le(.010001)
    for k in fields:
        if k != 'pct':
            same &= (today[k] - x[k]).abs().lt(1e-6)
    if same.any():
        _fill(extra, hist[hist.code.isin(same.index[same])].copy(), day, net, cards, holdings=True)
    stocks.update(extra)


def _fill(stocks, hist, day, net, cards, b=None, *, holdings=False):
    rules.prepare(hist)
    g = hist.groupby('code', sort=False)
    hist['pl'] = g['l'].shift()
    hist['prevlow'] = (hist['l'] < hist['pl'] * (1 - 1e-6)).to_numpy(bool)
    hist['m5n'] = g['c'].transform(lambda s: s.rolling(4).mean())   # 明天收盘低于近 4 天均价，5 日均线就压在它上面
    last = hist.groupby('code', sort=False).tail(1)
    dip = [None] * len(last) if holdings else rules.dip_levels(last['close'].to_numpy())[0]
    desc = {code: k['desc'] for code, k in (cards or {}).items()}
    if b is not None and (missing := [code for code in last['code'] if code not in desc]):
        desc.update((code, k['desc']) for code, k in trend.cards(b, missing, day, n=1).items())
    for row, dp in zip(last.to_dict('records'), dip):
        x = stocks[row['code']]
        if row['date'] != day:
            x['d'] = row['date']
        adj = row['adj']
        values = dict(c=_num(row['close']), l=_num(row['low']), pct=_num(row['pct'] * 100, 1),
                      vx=_num(row['volume'] / row['v5'], 1) if row['v5'] > 0 else None,
                      pl=_num(row['pl'] / adj), m5=_num(row['ma5'] / adj), m10=_num(row['ma10'] / adj),
                      m5n=_num(row['m5n'] / adj))
        if not holdings:
            values.update(dp=_num(dp), lu=board.limit_up(row['close']) if np.isfinite(row['close']) else None)
        if row['zt']:
            values['zt'] = 1
        if flags := [k for k in FLAGS if row[k]]:
            values['s'] = flags
        if row['shadow']:
            values['sh'] = _num((row['high'] - max(row['open'], row['close'])) / row['preclose'] * 100, 1)
        if net is not None:
            values['nm'] = _yi(net.get(row['code']))
        if d := desc.get(row['code']):
            values['tr'] = [d['order'], d['r20'], d['hi60']]
        x.update((k, v) for k, v in values.items() if v is not None)
