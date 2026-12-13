"""名单个股的前复权日线卡；走势分类与规则实验共用。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import bars, board, patterns

ORDERS = ('多头', '空头', '缠绕')


def order(ma5, ma10, ma20):
    """使用未舍入的复权均线；相等、交错或未凑足均线都归入缠绕。"""
    return np.select([(ma5 > ma10) & (ma10 > ma20), (ma5 < ma10) & (ma10 < ma20)], ORDERS[:2], ORDERS[2])


def daily_changes(b, quotes, calendar):
    """按市场交易日对齐日线，返回各研究日的量价比较。quotes 是 日期 → 代码 → 当日收盘。"""
    if not quotes or b.empty:
        return {}
    codes = sorted(set().union(*(q.keys() for q in quotes.values())))
    if not codes:
        return {day: {} for day in quotes}
    days = sorted(set(calendar) | set(quotes))
    days = days[max(0, days.index(min(quotes)) - 59):days.index(max(quotes)) + 1]
    x = b.loc[b.date.isin(days) & b.code.isin(codes), ['date', 'code', 'close', 'high', 'low', 'volume', 'adj']]
    x = x[~x.duplicated(['date', 'code'], keep=False)].set_index(['date', 'code'])
    # 缺行保留为 NaN，停牌前的收盘不能代替昨天，也不能用未来日线补齐窗口。
    grid = x.reindex(pd.MultiIndex.from_product([days, codes])).to_numpy(dtype=float, copy=True).reshape(len(days), len(codes), 5)
    grid[~np.isfinite(grid) | (grid <= 0)] = np.nan
    close, high, low, volume, adj = grid.transpose(2, 0, 1)
    adj[~np.isfinite(volume) | ~np.isfinite(close)] = np.nan
    for d, q in quotes.items():
        j = days.index(d)
        expected = np.array([q.get(c, np.nan) for c in codes], dtype=float)
        adj[j, np.isfinite(expected) & ~np.isclose(close[j], expected, rtol=0, atol=.0001)] = np.nan
    price = close * adj
    high = np.where(high >= close, high * adj, np.nan)
    low = np.where(low <= close, low * adj, np.nan)
    blank = np.full(len(codes), np.nan)

    def means(i):
        return [price[i + 1 - n:i + 1].mean(axis=0) if i >= n - 1 else blank for n in (5, 10, 20, 60)]

    result = {}
    for day, q in quotes.items():
        i = days.index(day)
        scale = adj[i]
        ma = means(i)
        prev = means(i - 1)
        # 比较用完整精度；前低与均线一律折为研究日价格。只在序列化时舍入。
        values = [v / scale for v in ma]
        values.extend([low[i] / scale, low[i-1] / scale if i else blank])
        vx = blank
        if i >= 5:
            a = adj[i-5:i+1]
            split = patterns.volume_break(pd.DataFrame(a[1:] / a[:-1] - 1)).any(axis=0).to_numpy()
            vx = np.where(split | ~np.isfinite(a).all(axis=0), np.nan, volume[i] / volume[i-5:i].mean(axis=0))
        r20 = np.where(np.isfinite(ma[2]), (price[i] / price[i-20] - 1) * 100, np.nan) if i >= 20 else blank
        values.extend([vx, r20,
                       high[i-20:i].max(axis=0) / scale if i >= 20 else blank,
                       low[i-20:i].min(axis=0) / scale if i >= 20 else blank])
        # 按位置打包以控制离线页体积；字段顺序与 assets/daily-change.js 的解构对应。
        rows = pd.DataFrame(np.stack(values, axis=1), index=codes).round(2)
        for j, m in ((i, ma), (i - 1, prev)):
            tied = np.isclose(m[0], m[1], rtol=1e-12, atol=0) | np.isclose(m[1], m[2], rtol=1e-12, atol=0)
            rows[len(rows.columns)] = np.where(np.isfinite(m[2]), np.where(tied, '缠绕', order(*m[:3])), '')
            diff = price[j] - m[0] if j >= 0 else blank
            rows[len(rows.columns)] = np.where(np.abs(diff) <= np.abs(m[0]) * 1e-10, 0, np.sign(diff))
        if i:
            rows['new_low'] = np.where(np.isfinite(low[i-1]) & np.isfinite(low[i]),
                                       low[i] < low[i-1] * (1 - 1e-6), np.nan)
        else:
            rows['new_low'] = np.nan
        rows = rows.loc[np.isfinite(scale) & rows.index.isin(q)]
        result[day] = rows.astype(object).where(rows.notna(), None).T.to_dict('list')
    return result


def cards(b: pd.DataFrame, codes, day, n: int = 60) -> dict[str, dict]:
    """图取最近 n 根，描述仍按 20/60 日窗口；短历史的 60 日高点取现有记录。"""
    wanted = {code for code in codes if board.is_main(code)}
    if not wanted or b.empty or n <= 0:
        return {}
    hist = b[b['code'].isin(wanted)]
    hist = hist[hist['date'] <= str(day)].sort_values(['code', 'date'])
    limited = patterns.has_price_limit(hist, b.date.min())
    prices = ['open', 'high', 'low', 'close', 'preclose', 'adj']
    numbers = hist[prices + ['volume']].apply(pd.to_numeric, errors='coerce')
    valid = np.isfinite(numbers).all(axis=1) & numbers[prices].gt(0).all(axis=1) & numbers['volume'].ge(0)
    hist = hist.assign(**numbers)
    hist = hist.assign(zt=patterns.closed_at_limit(hist, patterns.upper_limit(hist.preclose)) & limited)[valid]
    # 第一根图上均线也要能用到图外的 19 根收盘。
    hist = bars.adjusted(hist.groupby('code', sort=False).tail(max(60, n + 19)))
    hist['pct'] = ((hist['close'] / hist['preclose'] - 1) * 100).round(1)
    result = {}
    for code, g in hist.groupby('code', sort=False):
        adj = g['adj'].iloc[-1]
        c = g['c']
        means = [c.rolling(window).mean() for window in (5, 10, 20)]
        visible = g.tail(n)
        recent = g.tail(60)
        zt = np.flatnonzero(recent['zt'])
        comparable = len(g) >= 25 and not patterns.volume_break(g.adj.tail(25).pct_change()).any()
        older_volume = g['volume'].iloc[-25:-5].mean() if comparable else np.nan
        card = {'stale': visible['date'].iloc[-1] != str(day),
                'd': visible['date'].str[5:].tolist(), 'v': visible['volume'].astype(int).tolist(),
                'pct': visible['pct'].tolist(), 'zt': visible['zt'].tolist()}
        for key in 'ohlc':
            card[key] = (visible[key] / adj).round(2).tolist()
        for key, ma in zip(('ma5', 'ma10', 'ma20'), means):
            line = (ma.tail(n) / adj).round(2)
            card[key] = line.astype(object).where(line.notna(), None).tolist()
        card['desc'] = {
            'order': order(*(ma.iloc[-1] for ma in means)).item(),
            'r20': round(float((c.iloc[-1] / c.iloc[-21] - 1) * 100), 1) if len(c) >= 21 else None,
            'hi60': round(float((c.iloc[-1] / recent['h'].max() - 1) * 100), 1),
            'vol': round(float(g['volume'].tail(5).mean() / older_volume), 2) if older_volume > 0 else None,
            'last_zt': int(len(recent) - 1 - zt[-1]) if len(zt) else None,
            'zt60': len(zt),
        }
        result[code] = card
    return result
