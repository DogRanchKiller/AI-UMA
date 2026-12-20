from types import SimpleNamespace

import numpy as np
import pytest

from ashare import evo_r3 as r


def test_rolling_cutoff_scope_and_clipping():
    rows = [dict(origin='2019-03-04',end='2019-03-06',state='弱',gross_rate=.02) for _ in range(19)]
    rows.extend([dict(origin='2020-12-01',end='2020-12-02',state='强',gross_rate=-.4),
                 dict(origin='2020-12-10',end='2020-12-25',state='弱',gross_rate=.5),
                 dict(origin='2017-12-29',end='2018-01-03',state='弱',gross_rate=.5)])
    m = r.training(rows,'2018-01-02','2020-12-25','弱')
    assert m['train_n']==20 and m['last']=='2020-12-02' and m['scope']=='全部'
    assert m['edge']==pytest.approx(.014)
    rows.append(rows[0])
    m = r.training(rows,'2018-01-02','2020-12-25','弱')
    assert m['train_n']==20 and m['scope']=='弱' and m['edge']==pytest.approx(.02)


def test_decision_uses_only_confirmed_data():
    px = SimpleNamespace(days=list(range(15)), codes=['x'], breadth=np.r_[np.full(5,.6),np.full(10,.4)],
                         close=np.full((15,1),1000), preclose=np.full((15,1),1000),
                         low=np.full((15,1),990), high=np.full((15,1),1020), volume=np.ones((15,1)))
    px.volume[9,0] = 1.5
    models = {'弱':dict(edge=.01, train_n=20)}
    s = r.decision(px,'D01F',9,0,models)
    assert s['退潮'] and s['冲高回落'] and s['双重警报'] and not s['滚动不足']
    assert s['ref_qty']==200 and s['cost']==pytest.approx(.007)
    px.breadth[10:] = .95
    px.close[10:] = 1500
    px.volume[10:] = 10
    assert r.decision(px,'D01F',9,0,models)==s


def test_bridge_separates_replacement_displacement_and_size():
    s = r.bridge({1:-500, 2:300, 3:-100, 4:200}, {3:-60, 5:80}, {1,2,7})
    assert s['skipped']==2 and s['avoided']==500 and s['missed']==300
    assert s['new']==80 and s['displaced']==200 and s['resized']==40 and s['change']==120


def test_path_with_suspension_and_dividend():
    px = SimpleNamespace(close=np.array([[1010]]), halt=np.array([[0],[1],[0]]),
                         open=np.array([[1000],[0],[980]]), preclose=np.array([[990],[0],[960]]))
    row = dict(entry=1000, sale=955, qty=100, credit=5000, before=2000000, after=1999304,
               buy_fee=600, sell_fee=596)
    a = r.attribute(px,row,0,0)
    assert (a['first'],a['gap'],a['rest'])==(1000,2000,-2500)
    assert a['flipped'] and a['extra']==707 and a['band']=='小亏'


def test_empty_account_is_not_success():
    v = dict(issue='',pause='',net=0,n=0,skipped=10,direct=1500,p90=-1,random=[],annual={},
             trimmed=None,p_net=1,p_delta=.01,stress={})
    failed = r.failures(v, dict(issue='',net=-5),False)
    assert '样本不足' in failed and '净收益非正' in failed and '多重校正未过' in failed
