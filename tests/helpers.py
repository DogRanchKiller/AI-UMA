"""造测试用的日线。"""
from __future__ import annotations

from datetime import date, timedelta

import pandas as pd

from ashare import board


def trading_days(n: int, start: date = date(2026, 1, 5)) -> list[str]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def make_bars(code: str, closes: list[float], *, volumes=None, opens=None, highs=None, lows=None,
              days=None, adj: float = 1.0) -> pd.DataFrame:
    """按收盘价序列造日线；昨收取前一天收盘，第一天昨收 = 收盘。"""
    n = len(closes)
    days = days or trading_days(n)
    pre = [closes[0]] + closes[:-1]
    opens = opens or pre
    highs = highs or [max(o, c) for o, c in zip(opens, closes)]
    lows = lows or [min(o, c) for o, c in zip(opens, closes)]
    volumes = volumes or [1000.0] * n
    return pd.DataFrame({'date': days, 'code': code, 'open': opens, 'high': highs, 'low': lows, 'close': closes,
                         'preclose': pre, 'volume': volumes, 'amount': [v * c * 100 for v, c in zip(volumes, closes)],
                         'adj': adj})


def flat_then(prefix_len: int, price: float, tail: list[float]) -> list[float]:
    return [price] * prefix_len + tail


def up_limit(p: float) -> float:
    return board.limit_up(p)
