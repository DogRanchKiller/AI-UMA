from types import SimpleNamespace

import numpy as np
import pytest

from ashare import evo_r4 as r


def panel():
    a = np.full((50,1),1000)
    return SimpleNamespace(days=[str(i) for i in range(50)], codes=['x'],open=a.copy(),close=a.copy(),
                           preclose=a.copy(),high=a.copy(),low=a.copy(),ma5=a.copy(),volume=a.copy(),
                           st=a==0,halt=a==0,market=a>0,lu=a+100,ld=a-100)


def trade(n=200):
    return dict(key='A01F',signal='5',code='x',entry=1000,qty=n,before=2000000,horizon=5)


@pytest.mark.parametrize('close',[900,1000])
def test_stop_does_not_depend_on_later_close(close):
    px = panel()
    px.low[6,0] = px.low[7,0] = 900
    px.close[7,0] = close
    row = trade()
    values,issue = r.hold(px,6,40,0,row,r.BASE,10,False,None)
    assert not issue and row['sale']==930 and row['end']=='7'
    assert values==[1999300,1984614]


def test_reduction_then_stop_charges_each_fill():
    px = panel()
    px.close[6,0] = px.preclose[7,0] = 1050
    px.close[7,0] = px.preclose[8,0] = 1020
    px.low[8,0] = 920
    row = trade()
    log = []
    values,issue = r.hold(px,6,40,0,row,'分批保护',10,False,log)
    assert not issue and log[1]['pending']=='减仓' and row['reduce_day']=='8'
    assert row['reduce_qty']==row['sell_qty']==100 and row['sale']==930
    assert row['fees']==1893 and values[-1]==1991107


def test_halt_and_dividend_with_queued_exit():
    px = panel()
    px.close[6,0] = 910
    px.halt[7,0] = True
    px.preclose[8,0],px.ld[8,0],px.open[8,0] = 860,774,850
    row = trade()
    values,issue = r.hold(px,6,40,0,row,'动态退出',10,False,None)
    assert not issue and row['credit']==10000 and row['sale']==850
    assert values[0]==values[1] and values[-1]==1978630


def test_waiting_uses_market_days_and_cash_stays_idle():
    px = panel()
    seq = [(i,(i,0)) for i in (5,7,8,9)]
    data = {i:dict(专属过滤=i==5,confirmed=i==9,limit=1000,state='强') for i,_ in seq}
    for mode,day in [('专属过滤','8'),('等待两日','9'),('等待确认','10')]:
        s,nav,trades,_,_ = r.replay(px,'A01F',seq,data,mode,0,50,detail=True)
        assert s['n']==1 and trades[-1]['day']==day and (nav[:int(day)]==r.CAPITAL).all()


def test_forward_breakout_cannot_cross_period_or_dividend():
    px = panel()
    f = dict(新高=True,old_high=990)
    px.close[9,0] = 1040
    assert r.breakout_result(px,6,0,9,f)=='不可核'
    assert r.breakout_result(px,6,0,10,f)=='延续'
    px.close[7,0] = 980
    assert r.breakout_result(px,6,0,10,f)=='不可核'
    px.preclose[8,0] = 980
    assert r.breakout_result(px,6,0,10,f)=='失守'
