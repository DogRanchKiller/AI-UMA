"""胜率口径：空仓日不应被当作亏损日。"""

from __future__ import annotations

import math

import pandas as pd

from ashare import metrics as mt


def test_flat_days_excluded_from_invested_win_rate():
    idx = pd.bdate_range("2024-01-01", periods=7)
    # 收益：+, 0, 0, 0, -, +  （第一天无收益）
    eq = pd.Series([1.0, 1.01, 1.01, 1.01, 1.01, 1.00, 1.02], index=idx)
    s = mt.summarize(eq)
    assert math.isclose(s["日胜率"], 2 / 6)
    assert math.isclose(s["持仓日胜率"], 2 / 3)
    assert math.isclose(s["空仓日占比"], 3 / 6)


def test_all_flat_gives_nan_invested_win_rate():
    idx = pd.bdate_range("2024-01-01", periods=4)
    s = mt.summarize(pd.Series(1.0, index=idx))
    assert math.isnan(s["持仓日胜率"]) and s["空仓日占比"] == 1.0
