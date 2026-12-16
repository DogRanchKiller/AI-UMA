import numpy as np
import pandas as pd
import pytest

from ashare import factor_panel as panel, factor_study as study
from ashare.list_factors import compare


def test_future_quotes_do_not_change_panel():
    index = pd.bdate_range('2020-01-01', periods=125).strftime('%Y-%m-%d')
    prices = pd.DataFrame({'a': np.arange(125) + 100.}, index=index)
    m = dict(open=prices, high=prices+1, low=prices-1, close=prices, preclose=prices-1,
             isST=prices*0, amount=prices*1e6, volume=prices*100, turn=prices*0+1)
    original = panel.observations(m, np.array([120]))
    assert original.iloc[0].fit20 == pytest.approx(1.)
    assert original.iloc[0].slope20 == pytest.approx(1/220)
    assert original.iloc[0].momentum == pytest.approx(1.)
    assert original.iloc[0]['size'] == pytest.approx(-220*22000*100)
    prices.iloc[121:] *= 3
    pd.testing.assert_frame_equal(original, panel.observations(m, np.array([120])))


def test_open_limits_no_trade_suspension_and_out_date():
    days = ['2020-01-02', '2020-01-03', '2020-01-06']
    close = pd.DataFrame([[10.]*4,[11., 5.,10.,10.],[11.,5.3,np.nan,np.nan]], index=days)
    pre = pd.DataFrame([[10.]*4,[10.,5.,10.,10.],[11.,5.,np.nan,np.nan]], index=days)
    listed = pd.DataFrame({'out':['9999']*3+[days[-1]]})
    target = panel.labels(dict(open=close, close=close, preclose=pre, isST=close*0), listed, np.array([0,1]), 1)
    assert target.gross.tolist() == pytest.approx([0., .06, 0., -1.])
    assert target.filled.tolist() == [False,True,True,True]
    assert target.marked.tolist() == [False,False,True,False]
    assert target.retired.tolist() == [False,False,False,True]


def test_missing_observations_excluded_and_no_arbitrary_tie_split():
    n = 51
    x = pd.DataFrame(dict(date='2020-01-31', exit='2020-02-12', code=range(n), sector=None,
                          size=-100, trend=np.arange(n,dtype=float), constant=2., gross=np.arange(n)/1000,
                          filled=True, marked=False, retired=False))
    x.loc[50,'trend'] = np.nan
    summary, _ = study.evaluate(x, ['trend','constant'],5)
    assert len(summary) == 1
    row = summary.iloc[0]
    assert row.ic == pytest.approx(1.)
    assert row.q5 == pytest.approx(.0415)
    assert row.excess == pytest.approx(.02)
    assert row.coverage == pytest.approx(50/51)
    assert np.isnan(row.neutral_ic)


def test_time_split_drops_cross_year_results():
    x = pd.DataFrame(dict(horizon=20, factor='value', date=['2022-11-30','2022-12-30','2023-01-31'],
                          exit=['2022-12-30','2023-02-01','2023-02-28'], ic=0., neutral_ic=0., excess=[1.,8.,2.]))
    data = study.summarize(x).set_index('stage')
    assert data.loc['早段','excess'] == 1.
    assert data.loc['中段','excess'] == 2.
    assert data.loc['全期','months'] == 3


def test_divergence_ranks_each_day_before_rolling_and_excludes_st():
    turn = np.array([[1., 2., 3., 0.] if i%2 else [3., 1., 2., 0.] for i in range(9)])
    m = dict(close=pd.DataFrame(1+turn/100), open=pd.DataFrame(np.ones_like(turn)),
             volume=pd.DataFrame(np.exp(turn.cumsum(axis=0))),isST=pd.DataFrame([[0,0,0,1]]*len(turn)))
    result = panel.rank_divergence(m, np.array([7]), 1)
    assert result[0,:3].tolist() == pytest.approx([-1., -1., -1.])
    assert np.isnan(result[0,3])


def test_list_ranks_before_fill_and_keeps_unmatured_missing():
    dates = ['2026-12-01','2026-12-02','2026-12-03']
    x = pd.DataFrame(dict(date=dates[0], list='first', flow_source='新浪', flow=range(6), pm=1., seal=1.,
                          turnover=1.,amount=1.,buy=[1,1,1,1,0,1],exit=['']*4+['开盘涨停',''],d2=[0.,0.,.02,.02,None,.08]))
    rows = compare(dates,x)
    flows = rows[rows.factor=='flow'].set_index('horizon')
    assert flows.at[2,'spread'] == pytest.approx(.04)
    assert flows.at[2,'traded_spread'] == pytest.approx(.08)
    assert pd.isna(flows.at[3,'spread'])
