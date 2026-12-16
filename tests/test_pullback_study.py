import numpy as np
import pandas as pd
import pytest

from ashare import pullback_study as study


def test_factors_use_signal_close_but_no_future_or_other_stock():
    bars = pd.DataFrame(dict(code='A', date=pd.date_range('2023-01-01', periods=22),
        close=[20.] * 10 + [10.] * 10 + [9.4, 500.], adj=[1.] * 10 + [2.] * 12,
        amount=[0.] + [200_000_000.] * 20 + [1.], volume=[100.] * 20 + [40., 500.]))
    other = bars.assign(code='B', amount=1., volume=[100.] * 20 + [41., 1.])
    keys = pd.concat([other, bars]).loc[lambda x: x.index == 20, ['code', 'date']]
    result = study.factors(pd.concat([bars, other]).iloc[::-1], keys)
    pd.testing.assert_frame_equal(result, study.factors(pd.concat([bars[:-1], other[:-1]]), keys))
    assert result.quiet.all() and result.shallow.all()
    assert result.sigma20.iloc[0] == pytest.approx(.06 / np.sqrt(20))
    assert result.liquid.tolist() == result.dry.tolist() == [False, True]
    with pytest.raises(ValueError, match='21 个成交日'):
        study.factors(pd.concat([bars, other.iloc[1:]]), keys)


def test_skip_blocked_and_pending_have_distinct_opportunity_costs():
    days = ['2022-12-30', '2023-01-03', '2023-01-04', '2023-01-05']
    t = pd.DataFrame(dict(date=[days[0]] * 3 + days[1:], rule=[.09, .03, np.nan, .06, np.nan, np.nan],
        blocked=[False, False, True, False, False, True], quiet=[True, False, True, False, True, True]))
    t = t.assign(cash=t.rule.mask(t.blocked, 0), gross=t.rule + .003, liquid=False, shallow=False, dry=False)
    base = pd.DataFrame({'net': [.01, -.04, .1, .1]}, index=pd.Index(days, name='date'))
    daily = study.daily_results(t, base)
    results = study.summarize(t, daily).set_index(['period', 'group'])
    r = results.loc['全期', 'quiet']
    assert (r.paired, r.complete, r.empty_days, r.pending, r.blocked) == (1, 3, 1, 1, 2)
    assert r.double == pytest.approx(.087)
    assert r.vs_original == pytest.approx(.03) and r.vs_market == pytest.approx(.08)
    assert r.missed == pytest.approx(.06)
    assert r.original_cash == pytest.approx(.1 / 3)
    assert r.reallocated == pytest.approx(.015) and r.fixed_slots == pytest.approx(.01)
    assert results.loc[('2019–22', 'quiet'), 'signals'] == 2
    assert results.loc[('2023–24', 'quiet'), 'paired'] == 0


def test_trim_keeps_comparisons_on_identical_dates():
    days = pd.date_range('2025-01-01', periods=21).strftime('%Y-%m-%d')
    t = pd.DataFrame(dict(date=days, rule=[-.1] + [.01] * 18 + [.4, .9], blocked=False,
                          quiet=True, liquid=False, shallow=False, dry=False))
    base = pd.DataFrame({'net': [.2] + [.02] * 18 + [-.2, np.nan]}, index=pd.Index(days, name='date'))
    t = t.assign(cash=t.rule, gross=t.rule + .003)
    results = study.summarize(t, study.daily_results(t, base))
    r = results.loc[results.period.eq('2025–26') & results.group.eq('quiet')].iloc[0]
    assert (r.paired, r.cut) == (20, 1)
    assert r.trim_net == pytest.approx(.08 / 19)
    assert r.trim_market == pytest.approx(-.48 / 19)
    assert r.both_net == pytest.approx(.01) and r.both_market == pytest.approx(-.01)
