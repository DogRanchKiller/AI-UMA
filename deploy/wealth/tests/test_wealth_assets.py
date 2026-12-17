from datetime import date, timedelta

import pytest

from ashare.wealth_assets import compare


@pytest.fixture
def series():
    days = [(date(2025,12,1)+timedelta(days=i)).isoformat() for i in range(122)]
    index = dict.fromkeys(days,100)
    rows = {d:dict(price=3.99,volume=1000,nav=4,comparable=True) for d in days}
    return days,index,rows


def test_attribution_keeps_costs_and_year_boundary(series):
    days,index,rows = series
    for d in days[31:]:
        rows[d]['price'] = 4.19
        index[d] = 90
    r = compare(index,'511380',rows)
    assert r['qty']==1000 and r['slippage']==2 and not r['double_fits']
    assert r['normal']['net']==pytest.approx(-1012/20000)
    assert r['double']['net']==pytest.approx(-1022/20000)
    assert not r['approved'] and not r['defensive']
    p = r['periods']
    assert p['entry_cost']==6 and p['market']['下跌']['increment']==pytest.approx(200)
    assert p['years']['2025']['held']['net']==pytest.approx(-6/20000)
    assert p['years']['2026']['held']['net']==pytest.approx(-1006/19994)
    assert p['trimmed_increment']==pytest.approx(-12)
    assert p['remaining']==1 and len(p['blocks'])==2
    assert p['blocks'][0]['end']==p['blocks'][1]['start']==days[60]


def test_unaffordable_and_unfilled_are_not_fractional_holdings(series):
    days,index,rows = series
    rows[days[0]]['price'] = 121.124
    r = compare(index,'511010',rows)
    assert r['one_lot']==12117.5 and r['qty']==r['debit']==0 and 'normal' not in r
    rows[days[0]]['price'] = 3.99
    rows[days[-1]]['volume'] = 999
    assert '成交量不足' in compare(index,'511380',rows)['reason']


def test_split_halt_and_missing_nav_do_not_become_prices(series):
    days,index,rows = series
    rows[days[45]].update(volume=0,comparable=False)
    rows[days[48]]['nav'] = None
    r = compare(index,'513500',rows)
    assert r['gaps']=={'市价或成交量':[days[45]],'净值':[days[48]],'分红拆分待核':[days[45]]}
    assert 'normal' not in r and r['defensive'] is None
