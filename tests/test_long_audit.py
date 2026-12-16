import pandas as pd
import pytest

from ashare.long_audit import account, signals


def test_month_end_orders_ignore_next_open_and_future_strength():
    months = pd.date_range('2019-01-31', periods=14, freq='ME')
    tri = pd.DataFrame({'300': [10.] * 12 + [12., 8.], 'red': [10.] * 12 + [11., 18.]}, index=months)
    result = signals(tri)['双动量']
    assert result.iloc[-2].tolist() == [1., 0.]
    assert result.iloc[-1].tolist() == [0., 1.]
    days = pd.to_datetime(['2020-01-31', '2020-02-03', '2020-02-04'])
    px = pd.DataFrame([[10., 8.], [9.5, 8.], [9., 8.]], index=days)
    nav, trades = account(px, px, result, {}, '2020-02-01', etf=True)
    assert len(trades) == 1
    assert trades[0][:5] == (days[0], days[1], 0, 2000, 9.5)
    assert nav.iloc[-1] == pytest.approx(18984.80)


def test_ex_day_sale_keeps_receivable_without_spending_it_twice():
    days = pd.bdate_range('2020-01-01', periods=5)
    px = pd.DataFrame([[10., 10.], [10., 10.], [9., 10.], [9., 10.], [9., 10.]], index=days)
    orders = pd.DataFrame([[1., 0.], [0., 1.]], index=days[:2])
    nav, ledger = account(px, px, orders, {days[2]: [(0, days[4], 1.)]}, '2020-01-02', etf=True)
    assert [t[3] for t in ledger] == [1900, -1900, 1800]
    assert nav.iloc[2] == pytest.approx(20000 - 15.2 - 13.68 - 14.4)
    assert nav.iloc[-1] == nav.iloc[2]


def test_open_limit_does_not_fill_and_cash_is_preserved():
    days = pd.bdate_range('2020-01-01', periods=3)
    px = pd.DataFrame([1., 1.1, 1.2], index=days)
    orders = pd.DataFrame([1.], index=days[:1])
    nav, ledger = account(px, px, orders, {}, '2020-01-02', etf=True)
    assert not ledger
    assert nav.tolist() == [20000.] * 3
