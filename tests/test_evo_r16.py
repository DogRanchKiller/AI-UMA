from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd

from ashare import evo_r16 as r


def panel():
    p = np.full((80,2),1000)
    return SimpleNamespace(days=pd.date_range('2019-01-01',periods=80).strftime('%Y-%m-%d').tolist(),
        codes=['a','b'],market=p>0,st=p==0,halt=p==0,close=p.copy(),open=p.copy(),ma5=p.copy(),
        high=p+5,low=p-5,preclose=p.copy(),lu=p+100,ld=p-100,breadth=np.full(80,.5),
        amount=p*300000,volume=p.copy())


def signal():
    return r.Signal(25,0,'E1',1010,True,500,False,True,True,200)


def test_gap_is_reserved_inside_risk_and_can_block_one_lot():
    s = signal()
    x = r.plan(s,'J',r.CAP,r.CAP,0,10)[0]
    assert x['planned_qty']==200 and x['cushion']==4200 and x['risk']+4200<=20000
    assert r.plan(s,'',r.CAP,r.CAP,0,10)[0]['planned_qty']==300
    assert r.plan(replace(s,limit=3000),'J',r.CAP,r.CAP,0,10)[0] is None
    assert r.plan(s,'F',3000000,3000000,0,10)[0]['share']==20000


def test_recovery_uses_current_equity_and_trading_environment():
    s = signal()
    assert r.plan(s,'R',1940000,r.CAP,0,10)[0]['share']==14550
    assert r.plan(s,'R',r.CAP,r.CAP,3,10)[0]['share']==15000
    assert r.plan(replace(s,falling=False),'R',r.CAP,r.CAP,3,10)[0]['share']==20000


def test_second_gap_and_quality_do_not_use_next_day():
    px = panel()
    px.open[10,0],px.open[11,0] = 930,979
    px.amount[:,0] = 150000000
    px.breadth[21:23] = .2
    s = r.feature(px,25,0,'E1',True,1010,500,np.nan,True)
    assert s.gap==260 and not s.quality and s.weak
    px.open[26:,0] = 900
    px.close[26:,0] = 1100
    assert r.feature(px,25,0,'E1',True,1010,500,np.nan,True)==s


def test_priority_and_new_order_use_open_only():
    px,s = panel(),signal()
    low = replace(s,key='C2',limit=970,j=1)
    px.low[26,1] = 969
    book = r.m.schedule([s,low])
    assert r.replay(px,book,{},0,80,'同日择优',{},detail=True)[2][0]['entry']==970
    assert r.replay(px,book,{},0,80,r.BASE,{},detail=True)[2][0]['entry']==1000
    px.open[26,0],px.low[26,0] = 1011,950
    assert r.replay(px,{}, {25:replace(s,key='N')},0,80,'普跌修复',{},detail=True)[0]['n']==0


def test_flow_exit_needs_known_flow_and_waits_for_open_after_halt():
    px,s = panel(),signal()
    px.close[27,0] = px.preclose[28,0] = 1030
    px.close[28,0] = px.preclose[30,0] = 995
    px.halt[29,0] = True
    book = r.m.schedule([s])
    assert r.replay(px,book,{},0,80,'趋势退出',{},detail=True)[2][0]['reason']=='到期收盘'
    nets = {(px.days[28],'a'):-1}
    o = r.replay(px,book,{},0,80,'趋势退出',nets,detail=True)[2][0]
    assert o['exit_signal']==px.days[28] and o['end']==px.days[30] and o['reason']=='趋势退出'


def test_suspended_to_end_keeps_market_value_and_no_sale():
    px = panel()
    px.halt[29:,0] = True
    st,nav,orders,_,ledger = r.replay(px,{}, {25:replace(signal(),key='N')},0,80,'普跌修复',{},detail=True)
    x, = orders
    assert x['pending']=='到期停牌' and 'sale' not in x and 'pnl' not in x
    assert st['n']==0 and st['issue']=='未结' and st['fees']==x['buy_fee']
    assert nav[-1]==ledger[-1]['cash']+x['open_value']==r.CAP-x['buy_fee']
