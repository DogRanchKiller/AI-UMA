from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from ashare import evo_r19 as r


N = r.v.Signal(25,0,'N',1010,True,500,False,True,False,199)
TREND = replace(N,key='E1',j=1)
LOW = replace(N,key='C2',j=2)


@pytest.fixture
def px():
    volume = np.full((40,3),100.2)
    volume[25] = 150.30
    return SimpleNamespace(close=np.full((40,3),1000),volume=volume)


def test_only_confirmed_days_count_and_high_is_inclusive(px):
    book = {20:[TREND,LOW],22:[TREND],25:[TREND],26:[TREND]}
    px.close[26:] = 9000
    names = r.schedules(px,book,{25:N})
    assert all(N in names[n][25] for n in r.NEW)
    px.close[24,0] = 1001
    px.close[23,0] = 999
    names = r.schedules(px,book,{25:N})
    assert names['密集择强'][25]==(TREND,)
    assert names['近期留空'][25]==(TREND,N)
    del book[22]
    assert r.schedules(px,book,{25:N})['密集择强'][25]==(TREND,N)


def test_filter_preserves_preferred_dip_and_trend(px):
    books = r.schedules(px,{23:[TREND],25:[TREND,LOW]},{25:N})
    assert books['近期留空'][25]==(LOW,TREND)
    assert books[r.W][25]==(LOW,TREND,N)
    assert books[r.BASE][25]==[TREND,LOW]


@pytest.mark.parametrize('volume,gap,kept',[(150.30,199,True),(150.29,199,False),(150.30,200,False)])
def test_exact_share_and_gap_boundaries(px,volume,gap,kept):
    px.volume[25,0] = volume
    books = r.schedules(px,{}, {25:replace(N,gap=gap)})
    assert (25 in books['放量避缺'])==kept
    assert (25 in books['三重确认'])==kept
    assert 25 in books[r.W]


def test_no_candidate_restores_a_failed_standing_filter(px):
    px.close[25,0] = 990
    books = r.schedules(px,{}, {25:N})
    assert books[r.MAIN][25]==(N,)
    assert all(not books[n] for n in r.NEW)
