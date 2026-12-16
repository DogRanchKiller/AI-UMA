import pytest

from ashare import path_audit as audit


def test_signal_dates_leave_nine_sessions_and_do_not_reset_at_year_end():
    assert audit.schedule(list(range(48))) == [29]
    assert audit.schedule(list(range(49))) == [29, 39]


def test_real_engine_includes_cash_and_obeys_delayed_exit():
    quotes = {i: (1000, 1000, 1000, 1000, 1000) for i in range(-13, 10)}
    regular = audit.evaluate(quotes, 29, 39)
    assert len(regular) == 9
    # 涨停价预留，1800 股。买入费用 5.18 元，卖出 14.18 元。
    assert regular[audit.BASE][0] == pytest.approx(-.0968)
    assert regular['空仓'] == (0., 0., 0)
    quotes[6] = (900, 900, 900, 900, 1000)
    quotes[7] = (910, 910, 910, 910, 900)
    later = audit.evaluate(quotes, 29, 39)
    assert later[audit.BASE][0] < -8
    assert later['时间退出'] == regular['时间退出']
    assert audit.evaluate(quotes, 29, 36) == audit.DELAY
    assert audit.evaluate(quotes, 29, 35) == audit.SHORT
    quotes[0] = (1000, 1000, 1000, 1000, 980)
    assert audit.evaluate(quotes, 29, 39) == audit.MISSING


def test_stock_day_and_compound_are_distinct_and_unfilled_is_retained():
    group = {'2020-12-01': {'a', 'b', 'c'}, '2021-01-04': {'a'}}
    outcomes = {}
    for day, code, ret in [('2020-12-01', 'a', 20), ('2020-12-01', 'b', 0), ('2021-01-04', 'a', -10)]:
        outcomes[day, code] = {m: (ret, min(0, ret), 2 if ret else 0) for m in audit.lens.PATH_RULES}
        outcomes[day, code]['空仓'] = (0, 0, 0)
    outcomes['2020-12-01', 'c'] = audit.DELAY
    all_years = audit.study(group, group, outcomes, set())['全部']
    assert (all_years['raw'], all_years['paired'], all_years['unknown']) == (4, 3, 3)
    s = all_years['stats'][audit.BASE]
    assert s['filled'] == 2
    assert s['stock'] == pytest.approx(10/3)
    assert s['day'] == 0
    assert s['net'] == pytest.approx(-1)
    assert s['dd'] == pytest.approx(-10)
    assert s['wins'] == {audit.BASE: 0, audit.MARKET: 0, '空仓': 1}
