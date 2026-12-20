from types import SimpleNamespace

import numpy as np

from ashare import evo_r7 as r


def prices():
    p = np.full((35,2),1000)
    return SimpleNamespace(days=[str(i) for i in range(35)],codes=['x','y'],open=p.copy(),close=p.copy(),
                           preclose=p.copy(),ma5=p.copy(),low=p.copy(),lu=p+100,ld=p-100,halt=p==0,st=p==0)


def test_fast_exit_waits_for_sellable_open():
    px = prices()
    px.open[2,0] = px.close[2,0] = 960
    px.preclose[3,0] = 960
    px.open[3,0] = px.ld[3,0] = 864
    px.open[4,0] = 940
    book = r.schedule([r.Signal(1,0,'C2',970)])
    _,_,rows,_ = r.replay(px,book,0,35,'快退')
    assert (rows[0]['end'],rows[0]['sale'],rows[0]['reason'])==('4',940,'首收未赚')


def test_dynamic_can_extend_then_exit_only_after_close():
    px = prices()
    px.close[2:14,0] = 1050
    px.preclose[3:15,0] = 1050
    px.open[15,0] = 990
    book = r.schedule([r.Signal(1,0,'E1',1010)])
    _,_,rows,_ = r.replay(px,book,0,35,'动态')
    assert rows[0]['end']=='15' and rows[0]['sale']==990 and rows[0]['reason']=='延续失败'


def test_two_positions_share_cash_and_planned_risk():
    px = prices()
    px.open[2,1] = 965
    book = r.schedule([r.Signal(1,1,'C2',970),r.Signal(1,0,'E1',1010)])
    s,nav,rows,_ = r.replay(px,book,0,35,'双仓')
    assert [x['qty'] for x in rows]==[100,100] and rows[1]['total_risk']<=20000
    assert s['dual_days']==1 and nav[2]==r.CAPITAL+3500-600-597
    assert nav[-1]==r.CAPITAL+sum(x['pnl'] for x in rows)


def test_switch_cannot_spend_sale_proceeds_at_same_open():
    px = prices()
    px.close[2,0] = px.preclose[3,0] = 985
    px.open[3,0] = 980
    px.open[4,1] = 1040
    book = r.schedule([r.Signal(1,0,'E1',1010),r.Signal(2,1,'E1',1010)])
    s,_,rows,_ = r.replay(px,book,0,35,'换股')
    assert rows[0]['end']=='3' and rows[0]['sale']==980
    assert rows[1]['day']=='4' and rows[1]['reason']=='超价或未穿价' and s['swap_filled']==0
    px.halt[3,0] = True
    s,_,rows,_ = r.replay(px,book,0,35,'换股')
    assert len(rows)==1 and s['counts']['换股卖出失败']==1
