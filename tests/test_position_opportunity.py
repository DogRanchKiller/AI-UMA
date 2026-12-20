"""合成行情，直接调用实际的限价、成本、停牌及止损实现。"""
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from ashare import position_opportunity as study


def market():
    p = np.full((15, 2), 1000)
    return SimpleNamespace(days=[f'2026-12-{n:02}' for n in (1, 2, 3, 4, 7, 8, 9, 10, 11, 14, 15, 16, 17, 18, 21)],
                           codes=['sh600000', 'sz000001'], halt=p == 0, st=p == 0, close=p.copy(),
                           preclose=p.copy(), open=p.copy(), lu=p+100, ld=p-100, low=p-5)


FIRST = study.evo_r16.Signal(0, 0, 'E1', 1010, True, 500, False, False, False, 199)
SECOND = replace(FIRST, j=1, quality=True)


def test_no_replacement_after_seeing_tomorrow_or_filling_above_limit():
    px = market()
    px.open[1, 0] = 1100
    book = {0: [FIRST, SECOND]}
    st, _, choices, orders = study.replay(px, book, 0, 15, study.r.BASE, '原序')
    assert [x['reason'] for x in choices] == ['意向', '在途占用']
    assert st['fills'] == 0 and orders[0]['reason'] == '涨停'
    blocked, waits = study.diagnostics(px, book, 0, 15, study.r.BASE, st, choices, orders)
    assert blocked[0]['outcome'] == '亏损' and blocked[0]['pnl'] == -blocked[0]['fees']
    assert waits[0]['delta'] == 0 and waits[0]['next_fill'] is None
    for policy in ('同日替换', '等确认'):
        st, _, _, orders = study.replay(px, book, 0, 15, study.r.BASE, policy)
        assert orders[0]['code'] == px.codes[1] and st['fills'] == 1
    with pytest.raises(ValueError, match='信号日期'):
        study.replay(px, {0: [replace(FIRST, i=1)]}, 0, 15, study.r.BASE, '原序')


def test_stage_rounding_fee_and_waiting_counterfactual():
    px = market()
    book = {0: [FIRST], 1: [replace(SECOND, i=1)]}
    st, _, decisions, orders = study.replay(px, book, 0, 15, study.r.BASE, '分阶段')
    assert orders[0]['planned_qty'] == 100 and orders[0]['risk'] <= 10000
    assert st['pnl'] == -1200 and decisions[1]['reason'] == '持仓占用'
    px.close[12, 1] = 1060
    st, _, decisions, orders = study.replay(px, book, 0, 15, study.r.BASE, '原序')
    assert orders[0]['qty'] == 300 and st['pnl'] == -1600
    blocked, waits = study.diagnostics(px, book, 0, 15, study.r.BASE, st, decisions, orders)
    assert blocked[0]['outcome'] == '盈利' and waits[0]['before_release']
    assert waits[0]['delta'] == blocked[0]['pnl'] + 1600
    px.open[1, 0] = 1020
    _, _, _, orders = study.replay(px, book, 0, 15, study.r.BASE, '分阶段')
    assert orders[1]['planned_qty'] == 300 and not orders[1]['first']


def test_t1_locked_limit_down_then_pause_survives_sale():
    px = market()
    for i, price in enumerate((900, 810, 729, 656, 590, 531, 478), 1):
        px.preclose[i, 0] = px.close[i-1, 0]
        px.close[i, 0] = px.low[i, 0] = px.ld[i, 0] = price
        if i > 1:
            px.open[i, 0] = price
    px.preclose[8, 0] = 478
    px.open[8, 0] = px.low[8, 0] = px.close[8, 0] = 500
    px.ld[8, 0] = 430
    st, ledger, choices, orders = study.replay(px, {0: [FIRST], 8: [replace(SECOND, i=8)]},
                                              0, 15, study.r.BASE, '原序')
    assert ledger.value.iloc[1] == 270000 and orders[0]['end'] == px.days[8]
    assert st['pause'] == px.days[6] and st['beyond'] == 1
    assert choices[-1]['reason'] == '回撤暂停' and len(orders) == 1


def test_delayed_entry_blocks_new_order_and_keeps_unsettled_visible():
    px = market()
    book = {0: [FIRST], 1: [replace(SECOND, i=1)]}
    st, ledger, decisions, _ = study.replay(px, book, 0, 2, study.r.BASE, '原序', '买入晚一天')
    assert st['issue'] == '在途' and ledger.frozen.gt(0).all() and decisions[1]['reason'] == '在途占用'
    st, _, _, _ = study.replay(px, book, 0, 3, study.r.BASE, '原序', '买入晚一天')
    assert st['issue'] == '未结' and st['n'] == 0 and st['pnl'] == -800
