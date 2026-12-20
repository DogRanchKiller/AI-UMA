from types import SimpleNamespace

import numpy as np
import pandas as pd

from ashare import evo_r15 as r


def panel():
    p = np.full((70,1),1000)
    return SimpleNamespace(days=pd.date_range('2019-01-01',periods=70).strftime('%Y-%m-%d').tolist(),
        codes=['a'],market=p>0,st=p==0,halt=p==0,close=p.copy(),open=p.copy(),ma5=p.copy(),
        high=p+5,low=p-5,preclose=p.copy(),lu=p+100,ld=p-100,breadth=np.full(70,.5))


def signal(i=20,key='E1'):
    return r.Signal(i,0,key,1010 if key=='E1' else 970,True,500,False,True,False,True,980,450,300,350)


def run(px,name,s=None,case=''):
    return r.replay(px,r.m.schedule([s or signal()]),0,70,name,case,True)


def test_extension_known_before_expiry_and_exits_next_open():
    px = panel()
    px.close[30,0] = px.preclose[31,0] = 1030
    px.close[31:33,0] = px.preclose[32:34,0] = 990
    st,_,o,e,_ = run(px,'趋势延长')
    assert o[0]['extended']==px.days[30] and o[0]['horizon']==15
    assert e[-2]['pending']=='延长破线' and o[0]['end']==px.days[33]
    px.close[30,0] = px.preclose[31,0] = 1029
    px.close[31,0] = 1090
    assert run(px,'趋势延长')[2][0]['end']==px.days[31]


def test_protection_after_gain_waits_for_tradable_open_and_respects_stop():
    px = panel()
    px.close[22,0] = px.preclose[23,0] = 1050
    px.close[23,0] = px.preclose[25,0] = 990
    px.halt[24,0] = True
    o = run(px,'回本保护')[2][0]
    assert o['end']==px.days[25] and o['reason']=='回本保护'
    px.low[23,0] = 945
    assert run(px,'回本保护')[2][0]['reason']=='止损'


def test_recovery_requires_actual_three_losses_and_never_resets_them():
    px = panel()
    for t in [22,24,26,29]:
        px.low[t,0] = 940
    book = r.m.schedule(r.replace(signal(t),recovered=t==27) for t in (20,22,24,26,27))
    st,_,o,_,_ = r.replay(px,book,0,70,'回暖恢复',detail=True)
    assert st['streak']==4 and o[-1]['signal']==px.days[27] and o[-1]['streak_before']==3
    assert r.decide(r.replace(signal(),fading=True,strong=False),'G',3) is None
    assert r.decide(r.replace(signal(),fading=True),'G',3) is not None


def test_dip_touch_fails_cross_fills_and_half_lots_reprice_risk():
    px,s = panel(),signal(key='C2')
    px.low[21,0] = 980
    assert run(px,'低吸定仓',s)[0]['n']==0
    px.low[21,0] = 979
    assert run(px,r.BASE,s)[0]['n']==0
    o = run(px,'低吸定仓',s,'半量成交')[2][0]
    assert o['entry']==980 and o['bp']==350 and o['qty']==200 and o['planned_qty']==500
    assert o['reserved']==8185 and o['risk']==19408 and o['cap']==20000
    px.open[21,0] = 975
    assert run(px,'强势低吸',s)[2][0]['entry']==975


def test_features_exclude_future_and_keep_fallback_on_price_change():
    px = panel()
    x = SimpleNamespace(i=25,j=0,key='E1',limit=1010,keep=True,distance=700,weak=False,relative=np.nan)
    s = r.features(px,x)
    assert s.strong and s.tight==300
    px.close[26:,0] = 900
    px.breadth[26:] = .2
    assert r.features(px,x)==s
    px.preclose[17,0] = 950
    assert r.features(px,x).tight==700
