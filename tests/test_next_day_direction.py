"""次日方向按真实相邻交易日计数，且只能用试验日收盘时已知的标签。"""
import json

import numpy as np
import pandas as pd
import pytest

from ashare.config import Config
from ashare.next_day_direction import estimate_direction


def frame(prices, dates):
    close = np.asarray(prices, dtype=float)
    return pd.DataFrame({'open': close, 'close': close, 'low': close, 'high': close,
                         'volume': 100., 'adj_factor': 1.}, index=dates)


def market(n):
    dates = pd.bdate_range('2020-01-02', periods=n)
    index_price = 100 + np.arange(n) % 2
    # MA10=100.5。奇数日开，偶数日关，股票价格恒升，趋势条件始终相同。
    return (frame(10 + np.arange(n), dates), frame(index_price, dates),
            Config(regime_ma=10, regime_enter=0., regime_exit=0.))


def test_fixed_window_and_oos_tie():
    bars, bench, cfg = market(1001)
    result = estimate_direction(bars, bench, bars.index[-1], cfg)
    assert result['status'] == 'ok' and result['up_count'] == result['sample_count'] == 378
    assert result['baseline_count'] == result['baseline_up_count'] == 756
    assert result['up_rate'] == result['baseline_rate'] == 1.
    assert result['oos_count'] == 126 and result['brier'] == result['baseline_brier'] == 0.
    assert result['evidence_status'] == 'no_oos_improvement' and result['improves_baseline'] is False
    assert result['market_gate'] is False and result['trend_strong'] is True
    json.dumps(result, allow_nan=False)


def test_time_ordered_brier_on_same_dates_by_hand():
    # 令第 i 日之后的标签为 0/1 的固定序列。累计价格非减，每5日有上涨。
    n = 1001
    bars, bench, cfg = market(n)
    labels = np.ones(n - 1, dtype=int)
    labels[:850:4] = 0
    labels[850::2] = 0
    bars = frame(10 + np.r_[0, labels.cumsum()], bars.index)
    r = estimate_direction(bars, bench, bars.index[-1], cfg)
    # 756个事件日244..999；末252日748..999。当前日1000关，故仅评偶数日。
    tests = range(748, 1000, 2)
    manual = np.mean([(labels[244:t:2].mean() - labels[t])**2 for t in tests])
    control = np.mean([(labels[244:t].mean() - labels[t])**2 for t in tests])
    assert r['sample_count'] == 378 and r['up_count'] == int(labels[244::2].sum())
    assert r['baseline_up_count'] == int(labels[244:].sum()) and r['oos_count'] == 126
    assert r['brier'] == pytest.approx(manual) and r['baseline_brier'] == pytest.approx(control)
    assert manual < control and r['evidence_status'] == 'oos_improved' and r['improves_baseline'] is True


def test_future_values_dates_and_unclosed_labels_do_not_affect_result():
    stock, bench, cfg = market(170)
    t = bench.index[109]
    expected = estimate_direction(stock.loc[:t], bench.loc[:t], t, cfg)
    stock.loc[stock.index > t, 'close'] = -9999.
    bench.loc[bench.index > t, :] = np.nan
    # 即使未来数据时间逆序、日期重复，也不应影响截至日的数据验证。
    future = stock.iloc[-2::-1].loc[lambda x: x.index > t]
    assert estimate_direction(pd.concat([stock, future]), bench, t, cfg) == expected
    assert expected['baseline_count'] == 109


@pytest.mark.parametrize('kind,removed', [('missing', 2), ('halt', 2), ('bad_price', 2), ('factor_na', 2), ('split', 1)])
def test_label_never_bridges_missing_halt_invalid_price_or_factor(kind, removed):
    stock, bench, cfg = market(201)
    bad_day = stock.index[100]
    if kind == 'missing':
        stock = stock.drop(bad_day)
    elif kind == 'halt':
        stock.loc[bad_day, 'volume'] = 0
    elif kind == 'bad_price':
        stock.loc[bad_day, 'high'] = 1.
    elif kind == 'factor_na':
        stock.loc[bad_day, 'adj_factor'] = np.nan
    else:
        stock.loc[bad_day:, ['open', 'low', 'high', 'close']] /= 2
        stock.loc[bad_day:, 'adj_factor'] = 2.
    r = estimate_direction(stock, bench, bench.index[-1], cfg)
    assert r['baseline_count'] == r['baseline_up_count'] == 200 - removed
    assert r['trend_strong'] is True


def test_trend_uses_adjusted_history_but_split_endpoint_is_excluded():
    stock, bench, cfg = market(201)
    stop = stock.index[-3]
    stock.loc[stop:, ['open', 'close', 'low', 'high']] /= 2
    stock.loc[stop:, 'adj_factor'] = 2.
    r = estimate_direction(stock, bench, stock.index[-1], cfg)
    assert r['trend_strong'] is True
    assert r['baseline_count'] == r['baseline_up_count'] == 199


@pytest.mark.parametrize('n,status,evidence,count,oos', [
    (59, 'insufficient_samples', 'insufficient_samples', 19, 0),
    (79, 'insufficient_samples', 'insufficient_samples', 29, 0),
    (81, 'ok', 'insufficient_oos', 30, 0),
    (99, 'ok', 'insufficient_oos', 39, 9),
    (101, 'ok', 'no_oos_improvement', 40, 10),
])
def test_evidence_thresholds(n, status, evidence, count, oos):
    stock, bench, cfg = market(n)
    r = estimate_direction(stock, bench, bench.index[-1], cfg)
    assert (r['status'], r['evidence_status'], r['sample_count'], r['oos_count']) == (status, evidence, count, oos)
    assert (r['up_rate'] is None) == (count < 30)
    assert (r['brier'] is None) == (r['baseline_brier'] is None) == (r['improves_baseline'] is None) == (oos < 10)


@pytest.mark.parametrize('problem', ['missing_target', 'stock_gap', 'bench_gap', 'target_factor', 'halt', 'broken_index',
                                      'duplicate', 'timezone', 'bad_date', 'bad_config', 'bad_columns', 'no_calendar'])
def test_unavailable_today_cannot_publish_frequency(problem):
    stock, bench, cfg = market(101)
    target = bench.index[-1]
    if problem == 'missing_target':
        target += pd.Timedelta(days=1)
    elif problem == 'stock_gap':
        stock = stock.drop(stock.index[-10])
    elif problem == 'bench_gap':
        bench = bench.drop(bench.index[-12])
    elif problem == 'target_factor':
        stock.loc[target, 'adj_factor'] = 0
    elif problem == 'halt':
        stock.loc[target, 'volume'] = 0
    elif problem == 'broken_index':
        bench.loc[bench.index[10], 'low'] = np.inf
    elif problem == 'duplicate':
        stock = pd.concat([stock.iloc[:1], stock])
    elif problem == 'timezone':
        target = target.tz_localize('UTC')
    elif problem == 'bad_date':
        target = 'not-a-date'
    elif problem == 'bad_config':
        cfg.regime_mode = 'plain'
    elif problem == 'bad_columns':
        stock = stock.drop(columns='close')
    else:
        bench = bench.iloc[0:0]
    r = estimate_direction(stock, bench, target, cfg)
    assert r['status'] == 'missing_data' and r['evidence_status'] == 'unavailable'
    assert r['up_rate'] is None and r['improves_baseline'] is None
    json.dumps(r, allow_nan=False)
