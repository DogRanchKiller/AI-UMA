from types import SimpleNamespace

import numpy as np
import pytest

from ashare import evo_r2 as r


def panel():
    zeros = np.zeros((100,1),bool)
    price = np.full((100,1),1000)
    return SimpleNamespace(days=[str(i) for i in range(100)], codes=['sh600000'], signals={'A':{60:0}},
                           close=price.copy(), open=price.copy(), high=price.copy(), low=price.copy(),
                           preclose=price.copy(), ma5=price.copy(), market=~zeros, st=zeros.copy(),
                           halt=zeros.copy(), lu=price+100, ld=price-100, amount=price*300000,
                           breadth=np.full(100,.6))


def test_confirm_then_enter_and_no_crossing():
    p = panel()
    p.close[62,0] = p.preclose[63,0] = 1010
    orders = r.schedules(p)
    assert orders['A1']==[(61,(60,0))] and orders['A2']==[(62,(60,0))]
    assert r.replay(p,orders['A2'],'A21F',61,100)[0]['n']==0
    assert r.replay(p,orders['A2'],'A21F',0,100)[1][0]['day']=='63'
    p.market[61,0] = False
    assert not r.schedules(p)['A2']


def test_min_fee_and_whole_lots():
    assert r.size(2000000,1000,100,10)==(200,15386)
    assert r.size(2000000,3000,100,10)==(0,0)
    p = panel()
    s,rows,nav = r.replay(p,[(5,(5,0))],'A01F',0,100)
    assert s['fees']==1400 and s['net']==pytest.approx(-.07)
    assert rows[0]['end']=='7' and nav[6]==1999300 and nav[7]==1998600


def test_stop_t1_limit_halt_and_dividend():
    p = panel()
    p.low[6,0] = 910
    p.open[7,0] = p.close[7,0] = p.low[7,0] = 900
    p.halt[8,0] = True
    p.preclose[9,0],p.open[9,0],p.ld[9,0] = 850,830,765
    assert r.exit_path(p,6,100,0,1000,'3',False)==([1000,900,900,880],830,'延迟止损',50)
    p.halt[8,0] = False
    p.open[8,0] = 0
    assert r.exit_path(p,6,100,0,1000,'3',False)[2]=='持仓缺价'


def test_pause_persists_after_recovery():
    p = panel()
    for i in range(7,13):
        pre = p.close[i-1,0]
        p.preclose[i,0] = pre
        p.ld[i,0] = p.open[i,0] = p.close[i,0] = p.low[i,0] = round(pre*.9)
    # 400 股，入场费 10 元。第 11 日跌至 5.90，次日跌停开盘后反弹。
    p.close[12,0] = 645
    p.preclose[13,0],p.open[13,0],p.ld[13,0] = 645,690,581
    s,rows,nav = r.replay(p,[(5,(5,0)),(20,(20,0))],'A01V',0,100)
    assert nav[10]==1861400 and nav[11]==1835000
    assert s['pause']=='11' and len(rows)==1 and s['net']>-7


def test_multiple_testing_penalty_and_no_cash_pass():
    flat = np.full(100, r.CAPITAL)
    gain = flat+np.arange(1,101)*200
    p = r.adjusted_p(np.column_stack([flat,gain]))
    assert p[0]==1 and p[1]<.05
    s = dict(n=60,net=2,issue='',pause='',trimmed=1,p=.051,annual={'2018':1,'2019':1,'2020':1,'2021':1},
             stress={'半量成交':dict(n=0,net=0,issue='',pause='')})
    assert r.failures(s,True)==['多重校正未过','半量成交']
