from types import SimpleNamespace

import numpy as np

from ashare import evo_r6 as r


def panel():
    price = np.full((35,1),1000)
    return SimpleNamespace(days=list(range(35)),codes=['x'],close=price.copy(),open=price.copy(),
                           preclose=price.copy(),ma5=price.copy(),low=price.copy(),lu=price+100,ld=price-100,
                           st=price==0,halt=price==0,volume=np.full_like(price,200),breadth=np.full(35,.5))


def test_signal_flags_ignore_future_and_use_previous_five():
    px = panel()
    seq = [(6,(4,0))]
    px.volume[0] = 5000
    assert r.decisions(px,'C2',seq,'volume')[6]['keep']
    px.volume[1] = 205
    assert not r.decisions(px,'C2',seq,'volume')[6]['keep']
    before = r.decisions(px,'E1',seq,'state')
    assert before[6]['keep']
    px.breadth[7:] = 1
    px.close[7:] = 500
    assert r.decisions(px,'E1',seq,'state')==before
    px.breadth[2:7] = .55
    assert not r.decisions(px,'E1',seq,'state')[6]['keep']


def test_short_limit_touch_is_not_fill_and_horizons_use_same_buy():
    px = panel()
    px.low[7] = 970
    rejects = list(r.signals.opportunities(px,'C2',6,0,35))
    assert all(x['intent']==0 and 'net' not in x for x in rejects)
    px.low[7] = 969
    rows = list(r.signals.opportunities(px,'C2',6,0,35))
    assert {x['entry'] for x in rows}=={970}
    assert [x['end'] for x in rows]==[8,9,10,12,17,27]
    assert rows[2]['pnl']==4606


def test_unresolved_opportunity_is_not_a_zero_return():
    rows = list(r.signals.opportunities(panel(),'E1',6,0,12))
    assert rows[2]['net']<0 and rows[2]['end']==10
    assert rows[3]['issue']=='未结' and rows[3]['intent'] is None


def test_random_controls_keep_annual_counts_and_order():
    days = ['2019','2019','2020','2020','2020']
    data = {i:dict(keep=i in (0,2,3)) for i in range(5)}
    seq = list(enumerate(days))
    samples = list(r.random_sets(days,seq,data))
    assert len(samples)==100
    assert all(s==sorted(s) and [year for _,year in s]==['2019','2020','2020'] for s in samples)
