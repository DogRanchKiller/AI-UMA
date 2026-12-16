import numpy as np
import pandas as pd
import pytest

from ashare import patterns, recap, sources
from helpers import make_bars, trading_days


DAYS = trading_days(40)
CODES = [f'sz{i:06d}' for i in range(1, 51)]


@pytest.fixture(scope='module')
def market():
    bars = pd.concat([make_bars(code, [10.] * 39 + [11.], days=DAYS) for code in CODES], ignore_index=True)
    return patterns.signals(patterns.features(bars))


@pytest.fixture
def snap():
    return pd.DataFrame(dict(code=CODES, name=CODES, pct=10., amount=3e8, turnover=5., net_main=0.))


def test_invalid_amounts_only_checks_shared_codes_and_present_columns():
    close = pd.DataFrame({'amount': [0, 15, 8, np.inf, 5, -1, 1, None]}, index=CODES[:8])
    mid = pd.DataFrame({'amount': [0, 10, 9, 1, None, 0, -1, -np.inf]}, index=CODES[:7] + [CODES[8]])
    issues = sources.invalid_amounts(close, mid.iloc[::-1])
    assert set(issues) == set(CODES[2:7]) and all(issues.values())
    assert '成交额倒退' in issues[CODES[2]]
    assert not sources.invalid_amounts(close.drop(columns='amount'), mid)
    assert not sources.invalid_amounts(close, mid.drop(columns='amount'))


def test_decreasing_amount_blocks_stock_and_total_but_equal_keeps_negative_flow(market, snap):
    mid = snap.copy()
    mid.loc[:1, 'net_main'] = [8e7, 6e7]
    snap.loc[:1, 'net_main'] = [5e7, -2e7]
    mid.loc[0, 'amount'] += 1
    r = recap.build(DAYS[-1], market, {}, snap, mid.iloc[::-1])
    s = r['summary']
    assert (s['net_main'], s['net_am'], s['net_pm']) == (.3, None, None)
    stocks = r['lists']['first'].set_index('code')
    assert stocks.loc[CODES[0], 'net_main'] == 5e7
    assert stocks.loc[CODES[0], ['net_am', 'net_pm']].isna().all()
    assert stocks.loc[CODES[1], ['net_am', 'net_pm']].tolist() == [6e7, -8e7]
    legacy = recap.build(DAYS[-1], market, {}, snap.drop(columns='amount'), mid)['summary']
    assert (legacy['amount'], legacy['net_am'], legacy['net_pm']) == (None, 1.4, -1.1)


def test_impossible_split_does_not_discard_valid_close(market, snap):
    mid = snap.assign(amount=2.9e8)
    mid.loc[:1, 'net_main'] = [-6e6, -5e6]
    snap.loc[:1, 'net_main'] = [5e6, 5e6]
    result = recap.build(DAYS[-1], market, {}, snap, mid.iloc[::-1])
    rows = result['lists']['first'].set_index('code')
    assert rows.loc[CODES[0], ['net_am','net_pm']].isna().all()
    assert rows.loc[CODES[1], 'net_pm'] == 1e7
    assert result['summary']['net_pm'] is None and result['summary']['net_main'] == .1


def test_noon_quote_missing_flow_does_not_move_whole_day_into_afternoon(market, snap):
    mid = snap.copy()
    mid.loc[0, 'net_main'] = np.nan
    snap.loc[0, 'net_main'] = 1e8
    r = recap.build(DAYS[-1], market, {}, snap, mid.iloc[::-1])
    s = r['summary']
    assert (s['net_main'], s['net_am'], s['net_pm']) == (1., None, None)
    assert (s['flow_count'], s['flow_total']) == (50, 50)
    stock = r['lists']['first'].set_index('code').loc[CODES[0]]
    assert stock.net_main == 1e8 and pd.isna(stock.net_am) and pd.isna(stock.net_pm)


def test_split_uses_only_stocks_in_the_close_total(market, snap):
    mid = snap.copy()
    mid.loc[:1, 'net_main'] = [2e8, 4e7]
    snap.loc[:1, 'net_main'] = [np.nan, 1e8]
    r = recap.build(DAYS[-1], market, {}, snap, mid.iloc[::-1])
    s = r['summary']
    assert (s['net_main'], s['net_am'], s['net_pm']) == (1., .4, .6)
    assert (s['flow_count'], s['flow_total']) == (49, 50)
    stocks = r['lists']['first'].set_index('code')
    stock = stocks.loc[CODES[0]]
    assert pd.isna(stock.net_main) and stock.net_am == 2e8 and pd.isna(stock.net_pm)
    assert stocks.loc[CODES[1], ['net_am', 'net_pm']].tolist() == [4e7, 6e7]


def test_no_morning_trade_and_reported_zero_have_different_stock_rows(market, snap):
    mid = snap.iloc[1:].copy()
    snap.loc[:1, 'net_main'] = [1e8, -3e7]
    r = recap.build(DAYS[-1], market, {}, snap, mid)
    s = r['summary']
    assert (s['net_main'], s['net_am'], s['net_pm']) == (.7, 0., .7)
    stocks = r['lists']['first'].set_index('code')
    assert stocks.loc[CODES[0], ['net_am', 'net_pm']].isna().all()
    assert stocks.loc[CODES[1], ['net_am', 'net_pm']].tolist() == [0., -3e7]


def test_missing_flow_columns_do_not_imply_zero(market, snap):
    quotes = snap.drop(columns='net_main')
    snap.loc[0, 'net_main'] = 1e8
    s = recap.build(DAYS[-1], market, {}, quotes, snap, close_source=sources.QQ_SOURCE)['summary']
    assert (s['flow_count'], s['flow_total']) == (0, 50)
    assert (s['net_main'], s['net_am'], s['net_pm']) == (None, 1., None)
    r = recap.build(DAYS[-1], market, {}, snap, quotes)
    assert r['summary']['net_am'] is None and r['summary']['net_pm'] is None
    assert r['lists']['first'][['net_am', 'net_pm']].isna().all().all()


def test_sina_counts_only_valid_non_st_quotes_without_market_totals(market, snap):
    snap.loc[0, 'name'] = '*ST甲'
    snap.loc[1, 'net_main'] = np.inf
    s = recap.build(DAYS[-1], market, {}, snap, snap, close_source=sources.SINA_SOURCE,
                    midday_source=sources.SINA_SOURCE, typical=52)['summary']
    assert (s['flow_count'], s['flow_total']) == (48, 49)
    assert (s['net_main'], s['net_am'], s['net_pm']) == (None, None, None)
