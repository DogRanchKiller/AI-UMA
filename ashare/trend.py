"""名单个股的前复权日线卡；走势分类与规则实验共用。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import bars, board, patterns

ORDERS = ('多头', '空头', '缠绕')


def order(ma5, ma10, ma20):
    """使用未舍入的复权均线；相等、交错或未凑足均线都归入缠绕。"""
    return np.select([(ma5 > ma10) & (ma10 > ma20), (ma5 < ma10) & (ma10 < ma20)], ORDERS[:2], ORDERS[2])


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
