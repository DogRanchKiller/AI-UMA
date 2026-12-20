from types import SimpleNamespace

import numpy as np

from ashare import evo_r5 as r


def test_budget_and_timing_boundaries():
    f = dict(wide=.45,stretch=1.05,limit=1000)
    assert r.Candidate.screen(f,2000000)==''
    assert r.Candidate.screen(f,1400000)=='不足两手'
    assert r.Candidate.screen(dict(f,wide=.44),2000000)=='弱市'
    assert r.Candidate.screen(dict(f,stretch=1.051),2000000)=='偏离五日线'


def test_first_close_and_trailing_exit_cannot_sell_same_day():
    price = np.full((10,1),1000)
    px = SimpleNamespace(days=list(range(10)),open=price.copy(),close=price.copy(),preclose=price.copy(),
                         low=price.copy(),ld=price-100,ma5=price.copy(),halt=price==0,st=price==0)
    for first,second,expected,reason in [(980,970,2,'首日走弱'),(1060,1017,3,'盈利保护')]:
        px.close[1,0]=px.preclose[2,0]=first
        px.close[2,0]=px.preclose[3,0]=second
        px.open[2,0]=second
        row=dict(before=2000000,qty=200,entry=1000,horizon=5)
        _,issue=r.r4.hold(px,1,10,0,row,r.MODE,10,False,None,r.Candidate.close_exit)
        assert not issue and row['end']==expected and row['reason']==reason


def test_two_windows_and_no_forward_prices():
    price = np.full((25,1),1000)
    px = SimpleNamespace(days=list(range(25)),codes=['x'],close=price.copy(),preclose=price.copy(),
                         ma5=price.copy(),breadth=np.full(25,.51))
    px.close[20,0]=1030
    px.ma5[20,0]=1010
    seq=[(20,(19,0))]
    f=r.decisions(px,seq)[20]
    assert f['horizon']==20 and f['r4']==5
    px.close[21:]=700
    assert r.decisions(px,seq)[20]==f
    px.breadth[11:16]=.49
    assert r.decisions(px,seq)[20]['horizon']==5
