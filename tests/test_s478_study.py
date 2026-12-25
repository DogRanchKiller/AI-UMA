import pytest

from ashare.s478_study import allocation, path, replay


def bar(op=10, low=10, close=10, pre=10, down=9):
    return dict(open=op, low=low, close=close, pre=pre, down=down)


def test_stop_waits_for_t1_and_cannot_sell_locked_or_suspended():
    buy = bar(low=9.1, close=9.2)
    locked = bar(8.28, 8.28, 8.28, 9.2, 8.28)
    opened = bar(8, 7.9, 8.1, 8.28, 7.45)
    marks, hit = path([buy, locked, bar(low=None), opened], .07)
    assert hit and marks == pytest.approx([.92, .828, .828, .8])


def test_stop_at_threshold_or_worse_open_and_delayed_execution():
    bars = [bar(low=9), bar(low=9.30, close=9.8), bar(9.1, 9, 9.3, 9.8, 8.82)]
    assert path(bars, .07)[0] == pytest.approx([1, .93])
    assert path(bars, .07, slow=True)[0] == pytest.approx([1, .98, .91])
    assert path([bar(), bar(9.1, 9, 10)], .07)[0] == pytest.approx([1, .91])


def test_adjustment_and_expiry_do_not_create_false_stop():
    after = bar(5, 4.95, 5, 5, 4.5)
    marks, hit = path([bar(), after, after, after], .10)
    assert not hit and marks == pytest.approx([1, 1, 1, 1])


def test_risk_scales_with_drawdown_and_only_past_completed_signals():
    cap = allocation(5, '动态', .07, 0, [])
    assert cap * 5 * .079 == pytest.approx(.02)
    assert allocation(5, '动态', .07, .035, []) == pytest.approx(cap/2)
    assert allocation(1, '动态', .07, .07, []) == 0
    assert allocation(5, '动态择时', .07, 0, [1.1]*19) == 0
    assert allocation(5, '动态择时', .07, 0, [1.1]*20) == cap


def test_transient_breach_halts_following_basket_even_after_rebound():
    bars = [bar(10, 8.1, 8.1, 10, 8), bar(7, 7, 7, 8.1, 7),
            bar(8, 8, 8, 7, 6.3), bar(9, 9, 9, 8, 7.2)]
    t = dict(start='0', end='4', dates=['1','2','3','4'], codes=list('ABCD'), net=1.,
             bars=dict.fromkeys('ABCD', bars))
    result = replay([t, t], '动态', .07)
    assert result['pause'] == '2' and result['active'] == 1
    assert result['ledger'][1]['exposure'] == 0
    assert result['net'] > -7


def test_round_lot_cannot_exceed_remaining_budget():
    t = dict(start='0', end='4', dates=['1','2','3','4'], codes=['A'], net=1.,
             bars={'A': [bar(13, 13, 13, 13, 11.7)]*4})
    result = replay([t], '动态', .07, lots=True)
    assert result['active'] == 0 and result['skipped'] == 1 and result['net'] == 0
