from types import SimpleNamespace

import numpy as np
import pandas as pd

from ashare import evo_r13 as v


def panel():
    p = np.full((120,2),500)
    return SimpleNamespace(days=pd.date_range('2020-01-01',periods=120).strftime('%Y-%m-%d').tolist(),
                           codes=['a','b'],market=p>0,st=p==0,halt=p==0,close=p.copy(),open=p.copy(),ma5=p.copy(),
                           high=p+5,low=p-5,preclose=p.copy(),lu=p+50,ld=p-50,amount=p*400000,breadth=np.full(120,.5))


def signal(i):
    return v.r.Signal(i,0,'E1',505,True,300,False,False,False,False)


def run(px,items,name,case=''):
    return v.replay(px,v.m.schedule(items),0,120,name,v.learn(px,items,0,120),case,True)


def test_quality_uses_only_closed_examples_and_forgets_oldest():
    px = panel()
    items = list(map(signal,range(20,65)))
    g = v.bucket(items[0])
    scores = v.learn(px,items,0,120)[1]
    assert scores[30,g]==(0,0,'') and scores[31,g][0]==1 and scores[75,g][0]==40
    px.close[50:,0] = 525
    changed = v.learn(px,items,0,120)[1]
    assert changed[49,g]==scores[49,g] and changed[50,g][1]>scores[50,g][1]


def test_retry_new_close_new_limit_only_once_and_delayed_twice():
    px = panel()
    px.open[21:25,0] = 520
    px.close[21,0] = 502
    px.preclose[22,0] = 502
    rows = run(px,[signal(20)],'再次确认')[2]
    assert len(rows)==2 and rows[1]['limit']==507 and rows[1]['origin']==px.days[20]
    assert rows[1]['signal']==px.days[21] and rows[1]['qty']==0
    rows = run(px,[signal(20)],'再次确认','买入晚一天')[2]
    assert [x['day'] for x in rows]==[px.days[22],px.days[24]]
    px.close[21,0] = 515
    assert v.retry(px,21,signal(20)) is None


def test_trend_decided_before_expiry_and_protection_still_active():
    px = panel()
    px.close[30,0] = px.preclose[31,0] = 515
    px.ma5[30,0] = 505
    x, = run(px,[signal(20)],'趋势延持')[2]
    assert x['horizon']==15 and x['end']==px.days[36]
    px.low[32,0] = 480
    x, = run(px,[signal(20)],'趋势延持')[2]
    assert x['end']==px.days[32] and x['reason']=='止损'


def test_shadow_profit_never_credits_account_and_requires_two_settlements():
    px = panel()
    for i in (22,26,30):
        px.low[i,0] = 480
    for i in (42,54):
        px.close[i,0] = 525
        px.preclose[i+1,0] = 525
    items = list(map(signal,[20,24,28,31,33,43,48,54]))
    st,nav,o,_,days,health = run(px,items,'健康观察')
    assert [x['signal'] for x in o]==[px.days[i] for i in (20,24,28,54)]
    assert [x['resume'] for x in health]==[False,True] and days[53]['watch'] and not days[54]['watch']
    assert np.ptp(nav[30:55])==0 and st['streak']==4 and st['end']==v.CAP+sum(x['pnl'] for x in o)


def test_fee_and_occupancy_limits_never_expand_quantity():
    s = signal(20)
    row = dict(planned_qty=300)
    assert v.filter_order(s,'C',[],0,0,row,11,.5)=='成本过高'
    assert not v.filter_order(s,'C',[],0,0,row,12,.5)
    held = [dict(s=signal(12),start=13)]
    assert v.filter_order(s,'P',held,5999,20000,row,12,.5)=='占用限制'
    assert not v.filter_order(s,'P',held,6000,20000,row,12,.5)
    assert v.filter_order(s,'O',held,6000,20000,row,11,.5)=='机会质量'
