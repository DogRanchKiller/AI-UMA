from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd

from ashare import evo_r12 as r


def panel():
    p = np.full((100,2),500)
    return SimpleNamespace(days=pd.date_range('2020-01-01',periods=100).strftime('%Y-%m-%d').tolist(),
                           codes=['a','b'],market=p>0,st=p==0,halt=p==0,close=p.copy(),open=p.copy(),
                           high=p+5,low=p-5,preclose=p.copy(),lu=p+50,ld=p-50,amount=p*400000)


def signal(i,j=0):
    return r.Signal(i,j,'E1',505,True,300,False,False,False,False)


def test_plan_cannot_use_tighter_stop_for_quantity():
    s = signal(20)
    row,_ = r.plan(s,'分离保护',r.CAP,r.CAP,0,0,10)
    assert (row['bp'],row['size_bp'],row['planned_qty'])==(500,600,600)
    row,_ = r.plan(replace(s,distance=700),'分离保护',r.CAP,r.CAP,0,0,10)
    assert row['bp']==row['size_bp']==700
    assert r.plan(s,'仓位上限',r.CAP,r.CAP,0,0,10)[0]['planned_qty']==800
    assert r.plan(replace(s,weak=True),'仓位上限',r.CAP,r.CAP,0,0,10)[0]['planned_qty']==600
    assert r.plan(replace(s,weak=True,volatile=True,soft=True),'动态预算',r.CAP,r.CAP,0,0,10)[0]['share']==10000


def test_loss_steps_only_after_sale_and_recover_one_step_at_a_time():
    px = panel()
    times = [20,24,28,32,36,40,52,64]
    for i in times[:5]:
        px.low[i+2,0] = 480
    for i in times[5:]:
        px.close[i+11,0] = 530
    st,_,o,_,d = r.replay(px,r.m.schedule(map(signal,times)),0,100,'连亏降仓',detail=True)
    assert st['streak']==5 and [x['level'] for x in o]==[0,0,0,1,1,2,1,0]
    assert d[29]['level']==0 and d[30]['level']==1 and d[38]['level']==2


def test_secondary_shares_pending_and_held_budget():
    px = panel()
    px.close[:20,0] += np.arange(20)%2
    px.close[:20,1] -= np.arange(20)%2
    s = replace(signal(20),limit=1515,distance=700)
    px.close[20:,0] = px.open[20:,0] = px.preclose[20:,0] = 1500
    px.low[20:,0],px.lu[20:,0] = 1490,1650
    for i in (20,21,22):
        _,_,o,_,d = r.replay(px,r.m.schedule([s,signal(i,1)]),0,100,'主仓优先','买入晚一天',True)
        assert o[1]['role']=='机会' and o[1]['prior']==o[0]['risk']
        assert d[i]['reserved']==o[0]['risk']+o[1]['risk']<=20000
        assert d[i]['waiting']==(2 if i<22 else 1)


def test_cost_filter_uses_confirmation_history_and_cancels_stale_order():
    px = panel()
    px.open[21:,0] = 530
    px.close[21,0] = 520
    s = r.features(px,r.m.Signal(20,0,'E1',505,True,300,False))
    assert not s.difficult
    assert r.plan(s,'成本筛选',r.CAP,r.CAP,17000,0,10)[1]=='往返费高'
    _,_,o,_,d = r.replay(px,r.m.schedule([s]),0,100,'成本筛选','买入晚一天',True)
    assert o[0]['reason']=='延迟撤单' and d[21]['reserved']==d[21]['frozen']==0
    px.open[:10,0] = 520
    assert r.features(px,r.m.Signal(20,0,'E1',505,True,300,False)).difficult


def test_partial_fill_then_halt_limit_down_gap_and_t_plus_one():
    px = panel()
    px.close[21,0] = px.low[21,0] = 480
    px.halt[22,0] = True
    px.open[23,0] = px.ld[23,0] = px.close[23,0] = 432
    px.preclose[23,0],px.preclose[24,0] = 480,432
    px.open[24,0],px.ld[24,0] = 406,389
    st,_,o,_,d = r.replay(px,r.m.schedule([signal(20)]),0,100,'仓位上限','半量成交',True)
    assert o[0]['qty']==400 and d[21]['reserved']==6000+702+696
    assert o[0]['end']==px.days[24] and o[0]['sale']==406 and st['beyond']==1
