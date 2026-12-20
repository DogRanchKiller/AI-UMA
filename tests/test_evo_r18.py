from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from ashare import evo_r18 as r


def panel():
    p = np.full((60,2),1000)
    return SimpleNamespace(days=pd.date_range('2024-01-01',periods=60).strftime('%Y-%m-%d').tolist(),
        codes=['a','b'],market=p>0,st=p==0,halt=p==0,close=p.copy(),open=p.copy(),ma5=p.copy(),
        high=p+5,low=p-5,preclose=p.copy(),lu=p+100,ld=p-100)


N = r.v.Signal(25,0,'N',1010,True,500,False,True,False,0)


def test_density_counts_distinct_past_dates_only():
    px = panel()
    trend = replace(N,key='E1')
    book = {19:[trend],21:[trend,replace(trend,key='C2')],26:[trend]}
    assert r.schedule(px,book,{25:N},'CNAH')[25]==(N,)
    book[20] = [trend]
    assert 25 not in r.schedule(px,book,{25:N},'CNAH')


def test_rising_average_uses_confirmation_only():
    px = panel()
    px.close[26:] = 800
    assert r.schedule(px,{}, {25:N},'CNAW')[25]==(N,)
    px.close[20,0] = 1001
    px.close[19,0] = 998
    assert not r.schedule(px,{}, {25:N},'CNAW')


def test_conditional_exit_can_release_slot_but_cannot_sell_while_halted():
    px = panel()
    px.close[27,0] = px.preclose[28,0] = 990
    px.low[27,0] = 988
    book = {25:[N],28:[replace(N,key='E1',i=28,j=1)]}
    orders = r.replay(px,book,0,60,'转弱早退')[2]
    assert orders[0]['early_signal']==px.days[27] and orders[0]['end']==px.days[28]
    assert orders[1]['day']==px.days[29] and orders[1]['horizon']==10
    px.halt[28,0] = True
    px.preclose[29,0] = 990
    x, = r.replay(px,book,0,60,'转弱早退')[2]
    assert x['end']==px.days[29] and x['reason']=='到期停牌'


def test_repair_filter_does_not_sell_weak_trend_on_day_four():
    px = panel()
    px.close[29,0] = px.preclose[30,0] = 989
    px.low[29,0] = 988
    x, = r.replay(px,{25:[replace(N,key='E1')]},0,60,'修复站稳')[2]
    assert x['end']==px.days[36] and x['reason']=='到期收盘'


def test_stop_precedes_conditional_exit():
    px = panel()
    px.low[27,0],px.close[27,0] = 940,945
    x, = r.replay(px,{25:[N]},0,60,'转弱早退')[2]
    assert x['end']==px.days[27] and x['reason']=='止损' and 'early_signal' not in x


def test_gap_reserve_fits_inside_single_budget():
    px = panel()
    x, = r.replay(px,{25:[replace(N,gap=200)]},0,60,'缺口减量')[2]
    y, = r.replay(px,{25:[replace(N,gap=199)]},0,60,'缺口减量')[2]
    assert x['qty']==200 and y['qty']==300 and y['cushion']==0
    assert x['risk']+x['cushion']<=20000 and x['cushion']==4200


@pytest.mark.parametrize('policy,low,expected',[('原执行',990,1005),('不追价',990,0),('等回落',990,1000),('等回落',1000,0)])
def test_delayed_entry_needs_future_trade(policy,low,expected):
    q = SimpleNamespace(op=1005,low=low,eligible=True)
    assert r.delayed(N,q,1000,1100,900,policy)==expected
    q.eligible = False
    assert r.delayed(N,q,1000,1100,900,policy)==0
