from types import SimpleNamespace

import numpy as np
import pandas as pd

from ashare import evo_r10 as m
from ashare.evo_r10_signals import Signal


def panel():
    p = np.full((60,2),1000)
    return SimpleNamespace(days=pd.date_range('2020-01-01',periods=60).strftime('%Y-%m-%d').tolist(),
                           codes=['a','b'],market=p>0,st=p==0,halt=p==0,close=p.copy(),open=p.copy(),
                           high=p+10,low=p-10,preclose=p.copy(),ma5=p.copy(),lu=p+100,ld=p-100,
                           relative=np.full(p.shape,np.nan))


def test_single_slot_and_settlement():
    px = panel()
    book = [Signal(20,0,'E1',1010,True),Signal(20,1,'备选',1010,True,2),Signal(31,1,'E1',1010,True)]
    s,_,value,rows,_ = m.replay(px,book,0,60,'低波备选')
    assert s['n']==1 and rows[0]['code']=='a' and value[31]==0 and s['active']==10
    a,b = m.replay(px,book,0,60,'卖后衔接')[3]
    assert b['plan']==a['end'] and b['day']==px.days[32] and b['equity']==m.CAP+a['pnl']


def test_elastic_requires_trade_through_and_reserves_risk():
    px = panel()
    book = [Signal(20,0,'C2',970,True,elastic=985)]
    px.low[21,0] = 985
    assert m.replay(px,book,0,60,'弹性低吸')[0]['n']==0
    px.low[21,0] = 984
    order, = m.replay(px,book,0,60,'弹性低吸')[3]
    assert order['entry']==985 and order['risk']<=20000
    assert m.replay(px,book,0,60,m.BASE)[0]['n']==0


def test_switch_must_sell_before_new_order_and_can_miss():
    px = panel()
    px.close[22,0],px.close[22,1] = 980,1020
    px.preclose[23] = px.close[22]
    px.open[24,1] = 1040
    book = [Signal(20,0,'E1',1010,True),Signal(22,1,'E1',1030,True)]
    s,_,_,rows,_ = m.replay(px,book,0,60,'动态换股')
    assert s['swaps']==1 and s['swap_fills']==0 and rows[0]['end']==px.days[23]
    assert rows[1]['plan']==px.days[23] and rows[1]['day']==px.days[24] and rows[1]['reason']=='超价或未穿价'
    px.open[23,0] = px.ld[23,0]
    s,_,_,rows,_ = m.replay(px,book,0,60,'动态换股')
    assert s['swaps']==0 and len(rows)==1 and rows[0]['swap_cancel']==px.days[23]


def test_industry_and_trailing_amplitude_both_required():
    px = panel()
    px.close[22,0] = px.preclose[23,0] = 955
    px.open[23,0] = 965
    book = [Signal(20,0,'E1',1010,True)]
    assert m.replay(px,book,0,60,'回调退出')[3][0]['end']==px.days[31]
    px.relative[22,0] = -2
    row, = m.replay(px,book,0,60,'回调退出')[3]
    assert (row['end'],row['sale'])==(px.days[23],965)
    px.high[2:22,0] += 20
    assert m.replay(px,book,0,60,'回调退出')[3][0]['end']==px.days[31]
