import pandas as pd
import pytest

from ashare.lot_study import Quote
from ashare.quality_study import ITEMS, visible, yield_ttm, combine, targets, rolling


def grid():
    idx = pd.MultiIndex.from_product([['2021-06-30','2021-07-01','2021-07-31'],['a','b']], names=['date','code'])
    return pd.DataFrame(dict(price=10., vol60=[1.,2.]*3), index=idx)


def test_publication_day_and_late_correction():
    reports = pd.DataFrame(dict(code='a',period=['2020-12-31','2021-03-31','2020-12-31'],
                                published=['2021-03-10','2021-06-30','2021-07-02'],roe=[.1,.05,.3]))
    data = visible(grid(),reports)
    assert data.xs('a',level='code').roe.tolist() == [.1,.05,.05]
    assert data.xs('b',level='code').roe.isna().all()


def test_dividend_window_ex_date_and_unknowns():
    events = pd.DataFrame(dict(code='b', ex_date=['2020-07-01','2021-07-01','2021-08-01'],cash=[.2,.3,.4]))
    x = grid()
    x['yield'] = yield_ttm(x,events)
    assert x.xs('b',level='code')['yield'].tolist() == pytest.approx([.02,.03,.03])
    assert x.xs('a',level='code')['yield'].isna().all()
    common = combine(x,['vol60','yield'])
    assert common.combined.tolist() == [1.,1.,1.]


def test_sector_limit_and_shift_are_fixed_at_signal():
    idx = pd.MultiIndex.from_product([['2020-03-31','2020-04-30','2020-05-29'],list('abcdefg')],names=['date','code'])
    data = pd.DataFrame({key:[9,8,7,6,5,4,3]*3 for key in ITEMS},index=idx)
    data['sector'] = [None,'01','01','02','03','04','05']*3
    data['price'] = 10.
    plans = targets(data)
    assert plans.groupby('date')['shift'].first().tolist() == [0,1,2]
    for _, group in plans.groupby(['shift','method']):
        assert group.code.tolist() == list('bdefg')


def test_rolling_starts_fresh_and_excludes_unfinished_month():
    dates = pd.bdate_range('2020-03-31','2023-09-12').strftime('%Y-%m-%d').tolist()
    quotes = {d: {'a': Quote(10.,10.,10.)} for d in dates}
    plan = {d:['a'] for d in ['2020-03-31','2020-06-30','2020-09-30']}
    frame = rolling(dates,quotes,{}, {'持有':plan})
    normal = frame[frame.stress==1]
    assert normal['first'].tolist() == ['2020-04-01','2020-07-01']
    assert normal['last'].tolist() == ['2023-03-31','2023-06-30']
    assert normal.net.tolist() == pytest.approx([-14.88/20000]*2)
