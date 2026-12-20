from types import SimpleNamespace

import numpy as np
import pandas as pd

from ashare import evo_r11 as m


def panel():
    p = np.full((60,3),500)
    return SimpleNamespace(days=pd.date_range('2020-01-01',periods=60).strftime('%Y-%m-%d').tolist(),
                           codes=['a','b','c'],market=p>0,st=p==0,halt=p==0,close=p.copy(),open=p.copy(),
                           high=p+5,low=p-5,preclose=p.copy(),lu=p+50,ld=p-50)


def signal(i,j,bp=300):
    return m.Signal(i,j,'E1',505,True,bp,False)


def test_distance_from_support_and_volatility_only_uses_past():
    px = panel()
    assert m.distance(px,20,0,505)==300
    px.low[18,0] = 480
    px.low[21:,0] = 440
    assert m.distance(px,20,0,505)==515
    px.market[4,0] = False
    assert m.distance(px,20,0,505)==700


def test_three_slots_include_pending_orders_and_prevent_duplicate_stock():
    px = panel()
    book = m.schedule([signal(20,0),signal(21,0),signal(21,1),signal(22,2)])
    st,_,orders,_,days = m.replay(px,book,0,60,'自适应三仓','买入晚一天',True)
    assert st['n']==3 and st['triple']==8 and st['counts']['同股']==1
    assert days[21]['waiting']==2 and days[21]['held']==0
    assert orders[1]['prior']==orders[0]['risk'] and orders[2]['prior']==sum(x['risk'] for x in orders[:2])
    assert all(x['risk']+x['prior']<=x['equity']//100 for x in orders)


def test_t_plus_one_halt_then_limit_down_then_gap_beyond_plan():
    px = panel()
    px.close[21,0] = px.low[21,0] = 480
    px.halt[22,0] = True
    px.open[23,0] = px.ld[23,0] = px.close[23,0] = 432
    px.preclose[23,0] = 480
    px.preclose[24,0] = 432
    px.open[24,0],px.ld[24,0] = 406,389
    st,_,orders,_,_ = m.replay(px,m.schedule([signal(20,0)]),0,60,'自适应单仓')
    row, = orders
    assert row['end']==px.days[24] and row['sale']==406 and row['reason']=='收盘止损'
    assert st['beyond']==1 and row['excess']==-row['pnl']-row['reserved']


def test_half_fill_keeps_minimum_ticket_fees():
    px = panel()
    _,_,orders,_,_ = m.replay(px,m.schedule([signal(20,0)]),0,60,'固定双仓','半量成交')
    row, = orders
    assert row['planned_qty']==200 and row['qty']==100
    assert row['reserved']==3500+551+547 and row['fees']==1100


def test_same_quantity_control_and_cash_limit():
    px = panel()
    book = m.schedule([signal(20,0)])
    sizes = [m.replay(px,book,0,60,k)[2][0]['qty'] for k in (m.BASE,'仅改保护','自适应单仓')]
    assert sizes[0]==sizes[1]<sizes[2]
    assert m.size(50500,20000,505,300,10)==(0,0,0)
