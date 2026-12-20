from types import SimpleNamespace

import numpy as np
import pandas as pd

from ashare import evo_r14 as v, evo_r14_minute as minute


def panel():
    p = np.full((100,2),500)
    return SimpleNamespace(days=pd.date_range('2019-01-01',periods=100).strftime('%Y-%m-%d').tolist(),
                           codes=['a','b'],market=p>0,st=p==0,halt=p==0,close=p.copy(),open=p.copy(),ma5=p.copy(),
                           high=p+5,low=p-5,preclose=p.copy(),lu=p+50,ld=p-50,amount=p*400000,volume=p.copy())


def signal(i):
    return v.Signal(i,0,'E1',505,True,300,False,'',300)


def run(px,times,name,**kwargs):
    return v.replay(px,v.m.schedule(map(signal,times)),{},0,100,name,detail=True,**kwargs)


def test_protection_executes_next_open_halt_then_limit_down():
    px = panel()
    px.close[21,0] = px.preclose[22,0] = 540
    px.close[22,0] = 520
    px.halt[23,0] = True
    px.preclose[24,0] = 520
    px.open[24,0] = px.ld[24,0] = px.close[24,0] = px.preclose[25,0] = 468
    px.open[25,0] = 470
    st,_,o,e,_ = run(px,[20],'利润保护')
    assert e[1]['pending']=='利润保护' and o[0]['end']==px.days[25] and o[0]['sale']==470
    assert st['beyond']==1


def test_cooling_keeps_real_streak_and_releases_after_five_closes():
    px = panel()
    for t in (22,24,26,33):
        px.low[t,0] = 480
    st,_,o,_,g = run(px,[20,22,24,26,30,31],'连亏冷静')
    assert [x['signal'] for x in o]==[px.days[t] for t in (20,22,24,31)]
    assert st['streak']==4 and g[30]['streak']==3 and st['counts']['冷静']==2


def test_flat_limit_cash_and_late_order_use_decision_close():
    px = panel()
    px.open[21,0] = 501
    assert run(px,[20],'平价开盘')[2][0]['qty']==0
    _,_,o,_,g = run(px,[20,21],'平价开盘',case='买入晚一天')
    assert len(o)==1 and o[0]['limit']==500 and o[0]['entry']==500 and o[0]['risk']<=20000
    assert g[21]['frozen']==o[0]['budget'] and g[22]['frozen']==0


def test_minute_can_miss_early_touch_or_buy_after_expensive_open():
    px = panel()
    px.open[21,0] = 520
    assert run(px,[20],v.BASE)[0]['n']==0
    assert run(px,[20],v.BASE,minute={signal(20):503})[2][0]['entry']==503
    s = v.Signal(20,0,'C2',485,True,700,False)
    assert minute.execution(s,510,485,550,450)==0 and minute.execution(s,510,484,550,450)==485
    assert minute.execution(s,550,480,550,450)==0


def test_breakout_fills_at_open_even_if_later_crosses_dip_price():
    px = panel()
    px.open[21,0],px.low[21,0] = 498,480
    extra = {20:v.Signal(20,0,'B',505,True,300,False)}
    x, = v.replay(px,{},extra,0,100,'低位突破')[2]
    assert x['entry']==498 and x['qty']==x['planned_qty']
    px.open[21,0] = 506
    x, = v.replay(px,{},extra,0,100,'低位突破')[2]
    assert x['qty']==0 and x['reason']=='超价或未穿价'


def test_breakout_future_only_changes_diagnostics_and_annual_choice_uses_past():
    px = panel()
    px.close[20,0] = px.high[20,0] = px.preclose[21,0] = 520
    px.volume[20,0] = 800
    first,coverage = v.breakout(px,0,100,[],True)
    px.close[21:,0] = 560
    later,changed = v.breakout(px,0,100,[],True)
    assert first[20]==later[20] and coverage[0]!=changed[0]
    years = {k:{str(y):dict(score=0) for y in range(2018,2022)} for k in v.MODES}
    years['市场过滤']['2018']['score'] = 1
    years['平价开盘']['2020']['score'] = 5
    assert v.select(years)=={'2018':'','2019':'','2020':'M','2021':'E'}
