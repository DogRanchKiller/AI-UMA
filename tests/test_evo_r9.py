from types import SimpleNamespace

import numpy as np

from ashare import evo_r9 as m


def panel():
    a = np.full((20,1),1000)
    return SimpleNamespace(days=list(map(str,range(20))),codes=['a'],market=a>0,halt=a==0,st=a==0,
                           open=a.copy(),low=a.copy(),high=a.copy(),close=a.copy(),preclose=a.copy(),
                           lu=a+100,ld=a-100,ma5=a.copy())


def test_retry_only_knows_attempt_day():
    px = panel()
    px.open[2,0] = 1015
    s = m.r.Signal(1,0,'E1',1010)
    facts = {s:dict(tail1=None,tail2=2)}
    assert m.replay(px,facts,[s],0,20,m.MODES[5])[0]['n']==0
    facts[s].update(tail1=1,tail2=None)
    row, = m.replay(px,facts,[s],0,20,m.MODES[5])[2]
    assert row['retried'] and row['day']=='3' and row['entry']==1000


def test_recovery_waits_two_closes_then_sells_on_open():
    px = panel()
    px.ma5[2:5,0] = 1010
    px.close[4,0] = px.preclose[5,0] = 990
    px.open[5,0] = 985
    s = m.r.Signal(1,0,'E1',1010)
    row, = m.replay(px,{},[s],0,20,m.MODES[3])[2]
    assert (row['broken'],row['end'],row['sale'])==('2','5',985)
    px.halt[3,0] = True
    px.market[3,0] = False
    row, = m.replay(px,{},[s],0,20,m.MODES[3])[2]
    assert row['end']=='12' and row['recovery']=='不可核'


def test_giveback_trims_only_once_and_keeps_minimum_fee():
    px = panel()
    px.close[2,0] = px.preclose[3,0] = 1050
    px.close[3:,0] = px.preclose[4:,0] = 1010
    s = m.r.Signal(1,0,'E1',1010)
    row, = m.replay(px,{},[s],0,20,m.MODES[4])[2]
    assert (row['reduce_day'],row['reduce_qty'],row['sell_qty'],row['reduce_fee'])==('4',100,100,600)
    assert row['pnl']==1000-row['fees']
    px.ma5[3,0] = 1020
    row, = m.replay(px,{},[s],0,20,m.MODES[4])[2]
    assert row['end']=='4' and row['sell_qty']==200 and 'reduce_qty' not in row
