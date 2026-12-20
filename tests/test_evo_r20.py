from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from ashare import evo_r20 as r


N = r.v.Signal(25, 0, 'N', 1010, True, 500, False, True, False, 199)
TREND = replace(N, key='E1', j=1)
LOW = replace(N, key='C2', j=2)


@pytest.fixture
def px():
    close = np.full((40, 3), 1000)
    volume = np.full((40, 3), 100.2)
    high = close + 100
    low = close - 100
    ma5 = np.full((40, 3), 1000)
    return SimpleNamespace(close=close, volume=volume, high=high, low=low, ma5=ma5)


def test_dense_filter_counts_only_confirmed_days_and_l_allows_one_cent(px):
    book = {20: [TREND, LOW], 22: [TREND], 25: [TREND], 26: [TREND]}
    original = {20: [TREND, LOW], 22: [TREND], 25: [TREND], 26: [TREND]}
    selected = {25: N}
    px.close[24, 0] = 1001
    px.close[20:24, 0] = 999
    px.close[25, 0] = 1000

    books = r.schedules(px, original, selected)

    assert N in books['宽一分'][25]
    assert N not in books['严一分'][25]
    assert N not in books['密集择强'][25]


def test_s_filter_accepts_strictly_above_previous_peak(px):
    original = {20: [TREND], 22: [TREND]}
    selected = {25: N}
    px.close[24, 0] = 1000
    px.close[25, 0] = 1001

    books = r.schedules(px, original, selected)

    assert N in books['严一分'][25]
    assert N in books['密集择强'][25]


def test_n_requires_top_quarter_inclusive(px):
    original = {}
    selected = {25: N}

    px.high[25, 0] = 1100
    px.low[25, 0] = 900
    px.close[25, 0] = 1050
    assert N in r.schedules(px, original, selected)['修复强收'][25]

    px.close[25, 0] = 1049
    assert 25 not in r.schedules(px, original, selected)['修复强收']


@pytest.mark.parametrize('key,field,filter_name', [
    ('E1', 'ma5', '趋势确认'),
    ('C2', 'weak', '低吸确认'),
])
def test_t_and_p_remove_only_unconfirmed_signal(key, field, filter_name, px):
    signal = replace(N, key=key, quality=False)
    if field == 'ma5':
        px.close[25, 0] = 990
        px.ma5[25, 0] = 1000
    else:
        signal = replace(signal, weak=True)

    books = r.schedules(px, {}, {25: signal})

    assert 25 not in books[filter_name]


def test_quality_overrides_t_and_p_filters(px):
    trend = replace(N, key='E1', quality=True)
    low = replace(N, key='C2', quality=True, weak=True)

    books = r.schedules(px, {}, {25: trend})
    assert trend in books['趋势确认'][25]
    books = r.schedules(px, {}, {25: low})
    assert low in books['低吸确认'][25]


def test_same_day_order_is_preserved_after_filtering(px):
    original = {25: [LOW, TREND]}
    books = r.schedules(px, original, {25: N})

    assert books[r.W][25] == (LOW, TREND, N)
