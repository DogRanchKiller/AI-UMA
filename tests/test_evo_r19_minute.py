from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from ashare import evo_r18 as prev, evo_r19_minute as minute


def panel():
    p = np.full((20, 3), 1000)
    return SimpleNamespace(days=pd.date_range('2024-01-01', periods=20).strftime('%Y-%m-%d').tolist(),
        codes=['a', 'b', 'c'], market=p>0, st=p==0, halt=p==0, close=p.copy(), open=p.copy(),
        ma5=p.copy(), high=p+5, low=p-5, preclose=p.copy(), lu=p+100, ld=p-100)


N = prev.v.Signal(2, 0, 'N', 1010, True, 500, False, True, False, 0)


@pytest.mark.parametrize('op,low,eligible,expected', [
    (1015, 1005, True, 1010), (1015, 1010, True, 0), (1100, 1005, True, 0),
    (1015, 1005, False, 0), (0, 0, True, 0), (1003, 1002, True, 1003),
])
def test_routing_and_strict_original_limit(op, low, eligible, expected):
    px = panel()
    trend, dip = replace(N, key='E1', j=1), replace(N, key='C2', j=2)
    signals = (trend, dip, N)
    opening = dict.fromkeys(signals, 1000)
    late = {trend: 0, dip: 1008, N: 0}
    costs = {('开盘', '原执行'): opening}
    rows = []
    for time in prev.TIMES[1:]:
        costs[time, '原执行'] = late
        for s in signals:
            rows.append(dict(signal=px.days[s.i], code=px.codes[s.j], key=s.key, time=time,
                             op=op, low=low, eligible=eligible))
    cases = {(t, p): q for t, p, q in minute.scenarios(px, costs, pd.DataFrame(rows))}
    assert len(cases) == 22 and cases['开盘', '开盘预挂'] == opening
    for time in prev.TIMES[1:]:
        assert cases[time, '全部迟到'] == late
        for policy, values in [('仅趋势预挂', (1000, 1008, 0)), ('仅低吸预挂', (0, 1000, 0)),
                               ('仅修复预挂', (0, 1008, 1000)), ('趋势低吸预挂', (1000, 1000, 0)),
                               ('迟到后仅趋势等原限价穿价', (expected, 1008, 0)),
                               ('迟到后仅修复等原限价穿价', (0, 1008, expected))]:
            assert cases[time, policy] == dict(zip(signals, values))


@pytest.mark.parametrize('last,component', [(1030, 'missed_profit'), (980, 'avoided_loss')])
def test_fixed_order_preserves_plan_and_separates_missed_outcomes(last, component):
    px = panel()
    px.close[N.i+4, 0] = last
    trades = prev.replay(px, {N.i: [N]}, 0, len(px.days), '修复站稳')[2]
    order = SimpleNamespace(**trades[0])
    actual = minute.fixed_order(px, order, N, {N: order.entry}, len(px.days))
    assert actual['qty'] == order.planned_qty == order.qty
    assert actual['pnl'] == order.pnl and actual['delta'] == 0
    missed = minute.fixed_order(px, order, N, {N: 0}, len(px.days))
    assert missed['status'] == '错过' and missed['delta'] == -order.pnl
    assert missed[component] == abs(order.pnl) > 0
    order.qty, order.entry, order.pnl = 0, 0, None
    added = minute.fixed_order(px, order, N, {N: 1000}, len(px.days))
    assert added['status'] == '补入' and added['delta'] == actual['pnl']


def test_control_check_detects_changed_fill_at_0945(tmp_path):
    controls = ['灵活单仓', '优质修复', '修复站稳', '留空站稳']
    old = [dict(mode=name, time=t, policy='原执行', qty=200) for name in controls for t in prev.TIMES]
    pd.DataFrame(old).to_csv(tmp_path/'分时委托.csv', index=False)
    rows = [dict(x, policy='开盘预挂' if x['time']=='开盘' else '全部迟到') for x in old]
    minute.verify_controls(tmp_path, {'分时委托': rows}, controls)
    rows[-1]['qty'] = 100
    with pytest.raises(AssertionError):
        minute.verify_controls(tmp_path, {'分时委托': rows}, controls)
