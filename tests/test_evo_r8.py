from types import SimpleNamespace

import numpy as np

from ashare import evo_r8 as r


def panel():
    p = np.full((55,2),1000)
    return SimpleNamespace(days=[str(i) for i in range(55)],codes=['a','b'],market=p>0,open=p.copy(),
                           close=p.copy(),low=p.copy(),ma5=p.copy(),volume=p.copy(),breadth=np.full(55,.5),
                           preclose=p.copy(),lu=p+100,ld=p-100,halt=p==0,st=p==0)


def test_observation_does_not_enter_decisions():
    px = panel()
    px.close[23,0] = px.preclose[24,0] = 990
    px.close[24,0] = px.preclose[25,0] = 985
    assert r.recheck(px,24,0)=='走弱'
    old = r.ev.snapshot(px,22,0)
    px.close[25:,0] = 1200
    assert r.ev.snapshot(px,22,0)==old and r.recheck(px,24,0)=='走弱'
    px.market[25,0] = False
    assert r.ev.outcome(px,22,0,55)==('不可核',None)


def test_retest_exits_on_next_open_not_previous_close():
    px = panel()
    px.ma5[21:25,0] = 1010
    px.close[23,0] = px.preclose[24,0] = 990
    px.close[24,0] = px.preclose[25,0] = 985
    px.open[25,0] = 970
    book = r.r.schedule([r.r.Signal(20,0,'E1',1010)])
    _,_,rows,_ = r.replay(px,book,0,55,'破坏退出')
    assert (rows[0]['reason'],rows[0]['end'],rows[0]['sale'])==('二日继续走弱','25',970)


def test_extension_decided_before_original_due_date():
    px = panel()
    px.close[30:,0] = px.preclose[31:,0] = 1040
    px.ma5[30:,0] = 1020
    book = r.r.schedule([r.r.Signal(20,0,'E1',1010)])
    _,_,rows,_ = r.replay(px,book,0,55,'盈利延长')
    assert rows[0]['end']=='36'
    px.close[31,0] = px.preclose[32,0] = 990
    _,_,rows,_ = r.replay(px,book,0,55,'盈利延长')
    assert rows[0]['end']=='32' and rows[0]['reason']=='延长后转弱'


def test_retry_reserves_slot_and_preserves_original_ceiling():
    px = panel()
    px.open[21,0] = 1020
    px.close[21,0] = px.preclose[22,0] = 1020
    px.open[22,0] = 1011
    book = r.r.schedule([r.r.Signal(20,0,'E1',1010),r.r.Signal(21,1,'E1',1010)])
    _,_,rows,_ = r.replay(px,book,0,55,'限价再试')
    assert len(rows)==1 and rows[0]['retried'] and rows[0]['qty']==0 and rows[0]['day']=='22'


def test_remaining_risk_can_fund_only_one_more_lot():
    px = panel()
    for name in ('open','close','preclose','ma5','low','lu','ld'):
        getattr(px,name)[:,1] = getattr(px,name)[:,1]*2//5
    book = r.r.schedule([r.r.Signal(20,0,'E1',1010),r.r.Signal(21,1,'E1',404)])
    _,_,rows,_ = r.replay(px,book,0,55,'余量双仓')
    assert [x['qty'] for x in rows]==[200,100]
    assert rows[1]['reserved']==rows[0]['risk'] and sum(x['risk'] for x in rows)<=20000
