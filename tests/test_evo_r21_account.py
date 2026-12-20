from dataclasses import replace
import json
from types import SimpleNamespace

import numpy as np
import pytest

from ashare import evo_r16, evo_r18, evo_r20
from ashare.evo_r21_account import replay


SIGNAL = evo_r16.Signal(0, 0, 'E1', 1010, True, 500, False, True, False, 199)
NAME = '低吸确认'


@pytest.fixture
def px():
    days = [f'2026-12-{d}' for d in (18, 21, 22, 23, 24, 25, 28)]
    price = np.full((len(days), 2), 1000)
    return SimpleNamespace(days=days, codes=['a', 'b'], halt=price == 0, st=price == 0,
                           close=price.copy(), preclose=price.copy(), open=price.copy(),
                           lu=price + 100, ld=price - 100, low=price - 5)


def test_last_close_reserves_one_slot_without_execution_or_future_data(px):
    px.days = px.days[:1]
    px.open = px.open[:1]
    x = replay(px, {0: [SIGNAL, replace(SIGNAL, j=1)]}, 0, 1, NAME)
    order, = x['orders']
    day, = x['daily']
    assert x['issue'] == order['reason'] == '在途'
    assert 'day' not in order and 'entry' not in order
    assert x['end'] == x['cash'] == 2_000_000 and x['value'] == x['n'] == 0
    assert day['waiting'] == 1 and day['held'] == 0
    assert day['frozen'] == order['budget'] and day['reserved'] == order['risk'] <= 20_000
    assert [d['action'] for d in x['decisions']] == ['意向', '放弃']
    assert x['decisions'][1]['reason'] == '在途占用'
    json.dumps(x, allow_nan=False)


def test_t_plus_one_keeps_stop_until_next_open_and_books_excess(px):
    book = {0: [SIGNAL], 1: [replace(SIGNAL, i=1, j=1)]}
    px.low[1, 0] = px.close[1, 0] = px.preclose[2, 0] = 940
    px.ld[2, 0] = 846
    px.open[2, 0] = px.low[2, 0] = 880
    bought = replay(px, book, 0, 2, NAME)
    row, = bought['orders']
    assert row['day'] == px.days[1] and row['pending'] == '收盘止损'
    assert bought['issue'] == row['reason'] == '未结' and bought['n'] == 0
    assert bought['value'] == 940 * row['qty'] and bought['end'] == 2_000_000 + row['floating']
    assert bought['decisions'][1]['reason'] == '持仓占用'
    sold = replay(px, book, 0, 3, NAME)
    row, = sold['orders']
    assert sold['decisions'] == bought['decisions'] and sold['daily'][:2] == bought['daily']
    assert row['end'] == px.days[2] and row['sale'] == 880 and sold['n'] == 1
    assert sold['loss'] == -row['pnl'] == 2_000_000 - sold['cash']
    assert sold['excess'] == row['excess'] == sold['loss'] - row['risk'] > 0
    assert sold['value'] == 0 and not sold['issue']


def test_too_expensive_falls_through_and_unfilled_order_releases_slot(px):
    px.close[0, 1] = 30_000
    px.open[1, 0] = 1020
    book = {0: [replace(SIGNAL, j=1, limit=30_300), SIGNAL], 1: [replace(SIGNAL, i=1)]}
    x = replay(px, book, 0, 2, NAME)
    assert x['decisions'][0]['reason'] == '不足一手'
    assert [row['reason'] for row in x['orders']] == ['超价或未穿价', '在途']
    assert x['n'] == 0 and x['end'] == 2_000_000


def test_missing_session_does_not_roll_buy_into_later_day(px):
    px.days.pop(1)
    with pytest.raises(ValueError, match='2026-12-21'):
        replay(px, {0: [SIGNAL]}, 0, 2, NAME)


@pytest.mark.parametrize('t', [1, 2])
def test_missing_price_blocks_entry_or_valuation(px, t):
    px.open[t, 0] = 0
    with pytest.raises(ValueError, match='缺价'):
        replay(px, {0: [SIGNAL]}, 0, t + 1, NAME)


def test_drawdown_pause_survives_delayed_sale(px):
    px.low[1:5, 0] = px.close[1:5, 0] = px.ld[1:5, 0] = [900, 810, 729, 656]
    px.preclose[2:6, 0] = [900, 810, 729, 656]
    px.open[2:6, 0] = [810, 729, 656, 720]
    px.ld[5, 0] = 590
    x = replay(px, {0: [replace(SIGNAL, distance=300)], 5: [replace(SIGNAL, i=5, j=1)]}, 0, 6, NAME)
    assert x['pause'] == px.days[4] and x['drawdown'] >= 7
    assert x['orders'][0]['end'] == px.days[5] and x['n'] == 1
    assert x['decisions'][-1]['reason'] == '回撤暂停' and not x['issue']


@pytest.mark.parametrize('name', [*evo_r20.CONTROLS, NAME])
def test_complete_interval_matches_r20_regular_account(px, name):
    book = {1: [replace(SIGNAL, i=1, key='C2', limit=970)]}
    px.low[2, 0] = 969
    st, _, orders, _, daily = evo_r18.replay(px, book, 1, 6, evo_r20.trade_mode(name))
    x = replay(px, book, 1, 6, name)
    assert x['orders'] == orders and x['daily'] == daily and x['n'] == 1
    assert all(x[k] == st[k] for k in ('end', 'drawdown', 'n', 'pause', 'issue'))
