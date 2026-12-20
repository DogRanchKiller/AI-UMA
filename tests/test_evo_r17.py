from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from ashare import evo_r17 as r


def panel():
    p = np.full((60,2),1000)
    return SimpleNamespace(days=pd.date_range('2024-01-01',periods=60).strftime('%Y-%m-%d').tolist(),
        codes=['a','b'],market=p>0,st=p==0,halt=p==0,close=p.copy(),open=p.copy(),
        high=p+5,low=p-5,preclose=p.copy(),lu=p+100,ld=p-100)


def test_quality_reranks_after_filter_and_excludes_changed_prices():
    px = panel()
    first = r.v.Signal(25,0,'N',1010,True,500,False,True,False,0)
    second = replace(first,j=1,keep=False)
    pool = {25:[first,second]}
    assert not r.minute.filter_pool(px,pool)
    px.close[24,:],px.preclose[25,:] = 980,980
    px.close[25,0] = 970
    assert r.minute.filter_pool(px,pool)=={25:[second]}
    px.close[26:] = 3000
    assert r.minute.filter_pool(px,pool)=={25:[second]}
    px.preclose[17,1] = 888
    assert not r.minute.filter_pool(px,pool)
    assert r.minute.trend(px,18)[2]==0


@pytest.mark.parametrize('e,c,key',[(True,True,'E1'),(True,False,'E1'),(False,True,'C2'),(False,False,'E1')])
def test_two_sided_order_and_repair_last(e,c,key):
    t = r.v.Signal(25,0,'E1',1010,True,500,False,e,False,0)
    low = replace(t,key='C2',limit=970,j=1,quality=c)
    repair = replace(t,key='N')
    choices = r.schedule(r.m.schedule([low,t]),{25:repair},{},'DN')[25]
    assert choices[0].key==key and choices[-1]==repair


def test_shorter_repair_releases_slot_and_halt_prevents_release():
    px = panel()
    s = r.v.Signal(25,0,'N',1010,True,500,False,True,False,0)
    book = {25:[s],28:[replace(s,key='E1',j=1,i=28)]}
    a = r.replay(px,book,0,60,'快速修复')[2]
    b = r.replay(px,book,0,60,'择优修复')[2]
    assert a[0]['end']==px.days[28] and a[1]['day']==px.days[29] and a[1]['horizon']==10
    assert len(b)==1 and b[0]['end']==px.days[29]
    assert a[0]['risk']<=20000 and a[0]['pnl']==-1600
    px.halt[28,0] = True
    delayed = r.replay(px,book,0,60,'快速修复')[2]
    assert len(delayed)==1 and delayed[0]['reason']=='到期停牌' and delayed[0]['end']==px.days[29]
    assert r.replay(px,book,0,60,'快速修复',omit={s})[2][0]['code']=='b'


def test_random_repair_only_draws_qualified_nonduplicate_stocks():
    s = r.v.Signal(25,0,'N',1010,True,500,False,True,False,0)
    other = replace(s,j=1,keep=False)
    for book,normal,good in r.random_books([(replace(s,key='E1'),'2024')],{25:[s,other]},{25:[s]}):
        assert book[25][0].key=='E1' and normal[25]==other and not good


def test_minutes_reconcile_shares_to_daily_lots(tmp_path):
    px = panel()
    px.volume = np.full(px.close.shape,48.)
    px.amount = np.full(px.close.shape,48000.)
    px.codes[0] = 'sz000001'
    day = px.days[26]
    s = r.v.Signal(25,0,'N',1010,True,500,False,True,False,0)
    path = tmp_path/'bars.csv'
    pd.DataFrame(dict(date=day,code='sz.000001',open=10.,low=9.95,high=10.05,close=10.,volume=100,amount=1000,
        time=[day.replace('-','')+k+'00000' for k in r.minute.clock(5)])).to_csv(path,index=False)
    assert r.minute.load(px,s,path)[0]=='通过'
    px.volume[26,0] = 4800
    assert r.minute.load(px,s,path)[0]=='价量不符'
