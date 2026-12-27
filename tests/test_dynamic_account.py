import pytest

from ashare.dynamic_account import Account, Bar, Idea, limits
from scripts.replay_dynamic_account import stress


CODE = 'sz000001'
IDEA = Idea(CODE, 1000, 100000)
FLAT = Bar(1000, 1000, 1000, 1100, 900)


def test_reserve_fees_t1_and_no_reuse_of_unsettled_sale():
    account = Account(2000000)
    day = account.step('2026-12-11', {}, [IDEA], available=100501)
    assert day['reserved'] == 100501 and account.summary()['skip_rate'] is None
    bought = account.step('2026-12-14', {CODE: FLAT}, [IDEA], available=0)
    assert bought['cash'] == 1899499 and bought['held'] == 100000 and bought['t1'] == 1
    assert account.orders[1]['reason'] == '含费现金不足'
    sold = account.step('2026-12-15', {CODE: FLAT})
    assert sold['held'] == 0 and sold['cash'] == 1998948
    assert account.summary()['fee'] == 1052 and account.summary()['skip_rate'] == .5


def test_shared_cash_and_no_filling_up_after_better_price():
    acc = Account(2000000)
    acc.step('2026-12-10', {}, [IDEA, Idea('sh600000', 1000, 200000)], available=201001)
    assert acc.orders[1]['reason'] == '含费现金不足'
    acc.step('2026-12-11', {CODE: Bar(900, 900, 1000, 1100, 900)})
    assert acc.orders[0]['qty'] == 100 and acc.orders[0]['gross'] == 90000


@pytest.mark.parametrize('bar,reason', [(None, '停牌'), (Bar(1100, 1010, 1000, 1100, 900), '开盘涨停'),
                                       (Bar(1001, 999, 1000, 1100, 900), '超限价'),
                                       (Bar(1000, 1000, 1000, 1050, 950, True), '转ST')])
def test_unavailable_entries_remain_in_cash(bar, reason):
    acc = Account(2000000)
    acc.step('2026-12-10', {}, [IDEA])
    with pytest.raises(ValueError, match='缺档'):
        acc.step('2026-12-11', {})
    acc.step('2026-12-11', {CODE: bar})
    assert acc.cash == acc.capital and acc.summary()['unfilled_reasons'] == {reason: 1}
    assert acc.summary()['skip_rate'] == 0 and acc.summary()['unfilled_rate'] == 1
    assert acc.summary()['exposure'] == 0


def test_halt_then_locked_open_waits_for_next_open_and_links_preclose():
    acc = Account(2000000)
    acc.step('2026-12-09', {}, [IDEA])
    acc.step('2026-12-10', {CODE: FLAT})
    assert acc.step('2026-12-11', {CODE: None})['held'] == 100000
    day = acc.step('2026-12-14', {CODE: Bar(450, 500, 500, 550, 450)})
    assert day['locked'] == 1 and day['held'] == 100000
    acc.step('2026-12-15', {CODE: Bar(510, 525, 500, 550, 450)})
    assert acc.orders[0]['proceeds'] == 102000 and acc.orders[0]['blocked'] == 2


def test_budget_steps_and_portfolio_reservation():
    assert limits(9700, 10000) == dict(single=100, stock=200, portfolio=350)
    assert limits(9500, 10000) == dict(single=50, stock=150, portfolio=200)
    acc = Account(2000000)
    ideas = [Idea(f'sz00000{i}', 990, 2000000) for i in range(1, 5)]
    acc.step('2026-12-11', {}, ideas)
    assert [r['qty'] for r in acc.orders] == [400, 400, 400, 100]
    assert acc.orders[0]['binding'] == '单笔预算不足'
    assert acc.orders[-1]['binding'] == '组合预算不足'
    assert sum(r['planned'] for r in acc.orders) <= 100000


def test_ordinary_addition_is_stock_limited_and_has_own_t1():
    acc = Account(2000000)
    idea = Idea(CODE, 1000, 2000000)
    acc.step('2026-12-09', {}, [idea])
    acc.step('2026-12-10', {CODE: Bar(1000, 1030, 1000, 1100, 900)}, [idea])
    assert acc.orders[1]['binding'] == '单股累计预算不足' and acc.orders[1]['qty'] == 200
    day = acc.step('2026-12-11', {CODE: Bar(1000, 1000, 1030, 1133, 927)})
    assert day['held'] == 200000 and day['t1'] == 1 and acc.orders[0]['sold'] == '2026-12-11'


def test_paused_cannot_resume_early_or_on_rebound_alone():
    scenarios = stress(2000000)
    locked = scenarios['连续跌停']
    assert locked['orders'][0]['blocked'] == 3 and locked['orders'][0]['sold'] == '2026-12-18'
    assert locked['summary']['mdd'] > .30 and locked['summary']['reasons'] == {'暂停': 3}
    recovery = scenarios['恢复确认']['daily']
    assert [r['paused'] for r in recovery] == [False, True, True, True, False, False]
    assert recovery[4]['resumed'] and recovery[4]['reserved'] > 0


def test_no_signal_or_no_lot_is_not_a_zero_cost_trade():
    acc = Account(2000000)
    acc.step('2026-12-10', {})
    assert acc.summary()['skip_rate'] is None
    acc.step('2026-12-11', {}, [Idea(CODE, 1000, 99999)])
    assert acc.summary()['reasons'] == {'容量不足一手': 1} and acc.summary()['fee'] == 0


def test_exact_seven_percent_locks_and_confirmation_does_not_carry_over():
    acc = Account(1721600)
    acc.step('2026-12-09', {}, [Idea(CODE, 1000, 1200000, distance_bp=100, reviewed=True, confirmed=True)])
    day = acc.step('2026-12-10', {CODE: Bar(1000, 900, 1000, 1100, 900)}, manual_resume=True)
    assert day['drawdown'] == .07 and day['paused'] and not day['resumed']
    assert acc.held[0]['shock10'] > acc.held[0]['risk']
    day = acc.step('2026-12-11', {CODE: Bar(900, 980, 900, 990, 810)})
    assert day['drawdown'] < .07 and day['paused']
    assert acc.summary()['flat_paused'] == 1 and acc.peak == 1721600


@pytest.mark.parametrize('reviewed,confirmed,distance,qty', [(False, True, 100, 900), (True, False, 100, 900),
                                                           (True, True, 100, 1900), (True, True, 700, 400)])
def test_concentration_needs_both_and_still_respects_risk(reviewed, confirmed, distance, qty):
    acc = Account(2000000)
    acc.step('2026-12-09', {}, [Idea(CODE, 1000, 2000000, distance, reviewed, confirmed)])
    assert acc.orders[0]['qty'] == qty


@pytest.mark.parametrize('start,bought,sold,fees', [('2022-04-26', '2022-04-27', '2022-04-28', 1104),
                                                   ('2022-04-27', '2022-04-28', '2022-04-29', 1103),
                                                   ('2023-08-24', '2023-08-25', '2023-08-28', 1052)])
def test_tax_at_fill_and_intraday_pressure(start, bought, sold, fees):
    acc = Account(2000000)
    acc.step(start, {}, [IDEA])
    acc.step(bought, {CODE: Bar(1000, 1000, 1000, 1100, 900, low=900)})
    acc.step(sold, {CODE: Bar(1000, 1000, 1000, 1100, 900, low=960)})
    assert acc.summary()['fee'] == fees and acc.summary()['low_dd'] > acc.summary()['mdd']
