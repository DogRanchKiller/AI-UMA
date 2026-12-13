import json

import pandas as pd
import pytest

from ashare.lab import contributions, position


def _ctx(*prices):
    """首日收盘突破，后续每项为开、收；None 为该股当日无档。"""
    days = [f'2026-12-{i:02d}' for i in range(1, len(prices) + 2)]
    code = 'sh600000'
    panel = pd.DataFrame([dict(date=days[0], code=code, close=10., high20=9.95, ma20=9.,
                               vx=1.5, r1=2., y3=float('nan'), listed=False)])
    bars = []
    pre = 10.
    for day, row in zip(days[1:], prices):
        if row:
            op, close = row
            bars.append(dict(date=day, code=code, open=op, close=close, preclose=pre, volume=1000, adj=1.))
            pre = close
    return dict(day=days[-1], calendar=days, panel=panel, bars=pd.DataFrame(bars))


def test_flat_round_trip_and_no_lookahead():
    ctx = _ctx(*[(10, 10)] * 4)
    original = ctx['panel'].copy()
    result = position.run(ctx)
    pd.testing.assert_frame_equal(ctx['panel'], original)
    json.dumps(result, allow_nan=False)
    m = result['metrics']
    fixed = m['fixed']
    # 5000 元按涨停价 11 元备款，买卖各 400 股；卖出单独扣印花税 2 元。
    assert fixed['turnover'] == 8000 and fixed['fills'] == 2
    assert fixed['fees'] == 12.08 and fixed['equity'] == fixed['cash'] == 19987.92
    assert fixed['net_pct'] == -.0604 and fixed['max_drawdown_pct'] == .0604
    assert m['dynamic']['turnover'] == 10000
    ctx['panel']['y3'] = -99.
    ctx['panel']['listed'] = True
    assert position.run(ctx) == result
    ctx['day'] = ctx['calendar'][1]
    early = position.run(ctx)
    assert early['metrics']['fixed']['cash'] == 15994.96
    ctx['bars'].loc[1:, ['open', 'close']] = 99
    assert position.run(ctx) == early


def test_daily_attribution_industry_sizing_execution_and_unknown_peers(tmp_path):
    ctx = _ctx((10.2, 10.5), (10.5, 10.4))
    ctx['out'] = tmp_path
    first, second, third = ctx['calendar']
    codes = [f'sh60000{i}' for i in range(6)]
    folder = tmp_path / 'sources' / 'csrc'
    folder.mkdir(parents=True)
    pd.DataFrame({'code': codes, 'industry': '01'}).to_csv(folder / f'{first}.csv', index=False)
    batch = pd.concat([ctx['panel'].assign(date=second, code=c, vx=1., r1=1. if i else 5.)
                       for i, c in enumerate(codes)], ignore_index=True)
    ctx['panel'] = pd.concat([ctx['panel'], batch, batch.iloc[:-1].assign(date=third)], ignore_index=True)
    result = position.run(ctx)['attribution']['dynamic']
    idle, entry, next_day = result['daily']
    assert idle['equity'] == 2_000_000 and idle['fees'] == 0
    # 参照 400 股、实际 500 股。五名同行均涨 1%，自身涨 5%，开盘高开 2%。
    assert (entry['industry'], entry['selection'], entry['sizing'], entry['execution']) == (4000, 16000, 5000, -10000)
    assert (entry['commission'], entry['transfer'], entry['stamp']) == (500, 5, 0)
    assert entry['net'] == 14495 and entry['equity'] == 2014495
    assert next_day['industry'] is next_day['selection'] is None
    assert next_day['unassigned'] == -4000 and next_day['sizing'] == -1000
    assert result['totals']['covered'] == 1 and result['totals']['net'] == 9495


def test_daily_attribution_catches_intermediate_error_even_when_final_matches():
    closes = [(2_000_000, 1_999_999, 0, {}), (2_000_000, 2_000_000, 0, {})]
    with pytest.raises(ValueError, match='d1 逐日归因'):
        contributions.reconcile(['d1', 'd2'], closes, [], {}.get, {}.get, 2_000_000)


def test_order_is_fixed_before_open_with_fee_and_market_breadth():
    ctx = _ctx((9.1, 9.1))
    ctx['panel']['r1'] = -1.
    m = position.run(ctx)['metrics']
    assert m['fixed']['turnover'] == 3640 and m['dynamic']['turnover'] == 1820
    assert m['fixed']['pending_exits'] == 0
    # 100 股按涨停价 49.99 元计为 4999 元，加佣金已超首仓预算。
    ctx['panel']['close'] = 45.45
    ctx['bars'].loc[0, ['preclose', 'open', 'close']] = [45.45, 45., 45.]
    fixed = position.run(ctx)['metrics']['fixed']
    assert fixed['budget_skips'] == 1 and fixed['fills'] == 0


def test_limit_on_first_pick_does_not_promote_runner_up():
    ctx = _ctx((11, 10.5), (10.5, 10.5))
    ctx['panel'] = pd.concat([ctx['panel'].assign(code='sz000001'), ctx['panel']], ignore_index=True)
    ctx['bars'] = pd.concat([ctx['bars'], ctx['bars'].assign(code='sz000001', open=10.)])
    fixed = position.run(ctx)['metrics']['fixed']
    assert fixed['blocked_buys'] == 1 and fixed['fills'] == 0
    ctx['panel'].loc[0, 'vx'] = 1.6
    assert position.run(ctx)['metrics']['fixed']['entries'] == 1


@pytest.mark.parametrize('first', [None, (10, 10)])
def test_missing_or_halted_buy_expires(first):
    ctx = _ctx(first, (10, 10))
    if first:
        ctx['bars'].loc[0, 'volume'] = 0
    m = position.run(ctx)['metrics']['fixed']
    assert m['missing_buys'] == 1 and m['cash'] == 20000 and m['fills'] == 0


def test_t_plus_one_and_sticky_exit_after_gap_and_limit_down():
    ctx = _ctx((10, 9.3), None, (8.37, 10), (9.99, 9.99))
    ctx['day'] = ctx['calendar'][1]
    m = position.run(ctx)['metrics']['fixed']
    assert m['fills'] == m['pending_exits'] == 1 and m['equity'] == 19714.96
    ctx['day'] = ctx['calendar'][-1]
    m = position.run(ctx)['metrics']['fixed']
    assert m['missing_sells'] == m['stale_marks'] == m['delayed_sells'] == 1
    assert m['exits'] == 1 and m['turnover'] == 7996 and m['open_positions'] == 0


def test_scale_in_then_trim_whole_lots_and_exit():
    ctx = _ctx((10, 10.3), (10.3, 9.99), (10, 10), (10, 10))
    m = position.run(ctx)['metrics']
    s = m['scale']
    # 400 股首仓 + 100 股加仓，次日减 200 股，最后清 300 股。
    assert s['adds'] == s['trims'] == s['exits'] == 1 and s['fills'] == 4
    assert s['turnover'] == 10030 and s['fees'] == 22.60 and s['cash'] == 19947.4
    assert m['combined']['adds'] == m['combined']['trims'] == 1
    assert m['fixed']['fills'] == 2 and m['fixed']['cash'] == 19987.92
    ctx['bars'].loc[1, 'open'] = 11.33
    s = position.run(ctx)['metrics']['scale']
    assert s['blocked_buys'] == 1 and s['adds'] == 0


def test_exit_extends_profit_but_trails_peak_and_has_time_cap():
    ctx = _ctx((10, 11), (11, 11), (11, 11), (11, 10.45), (10.5, 10.5))
    m = position.run(ctx)['metrics']
    assert m['fixed']['turnover'] == 8400 and m['exit']['turnover'] == 8200
    assert m['exit']['max_drawdown_pct'] == pytest.approx(220 / 20394.96 * 100, abs=.00005)
    ctx = _ctx((10, 10.2), *[(10.2, 10.2)] * 5, (10.3, 10.3))
    m = position.run(ctx)['metrics']['exit']
    assert m['turnover'] == 8120 and m['open_positions'] == 0


def test_ex_dividend_and_stale_price_do_not_fabricate_fills_or_returns():
    ctx = _ctx((10, 10), (9, 9))
    ctx['bars'].loc[1, 'preclose'] = 9.
    m = position.run(ctx)['metrics']['fixed']
    assert m['adjustments'] == 1 and m['equity'] == 19994.96 and not m['pending_exits']
    ctx = _ctx((10, 10), None, (9, 9))
    ctx['bars'].loc[1, 'preclose'] = 9.
    m = position.run(ctx)['metrics']['fixed']
    assert m['adjustments'] == 0 and m['equity'] == 19594.96 and m['stale_marks'] == 1
    t = position.run(ctx)['attribution']['fixed']['totals']
    assert t['adjustment'] == -40000 and t['net'] == -40504
    ctx = _ctx((10, float('nan')))
    m = position.run(ctx)['metrics']['fixed']
    assert m['entries'] == m['stale_marks'] == 1 and m['equity'] == 19994.96


def test_empty_panel_and_no_breakout():
    ctx = _ctx((10, 10))
    ctx['panel']['vx'] = float('nan')
    result = position.run(ctx)
    assert result['metrics']['signal_days'] == 0 and '无建仓' in result['summary']
    ctx['panel'] = pd.DataFrame()
    assert position.run(ctx)['metrics'] == {}


@pytest.mark.parametrize('capital,expected', [(2010080, 1), (2010081, 0)])
def test_drawdown_uses_closing_equity_and_keeps_blocked_sale(monkeypatch, capital, expected):
    # 400 股从 10 元跌到 7.50，含买费损失 1005.04 元。多一分本金即未到 5%。
    monkeypatch.setattr(position, 'CAPITAL', capital)
    days = ['d0','d1','d2','d3','d4']
    signals = {'d0':('a',1000,30), 'd3':('b',2500,30)}
    quote = {('d1','a'):(1000,1000,900,1.), ('d2','a'):(810,900,810,1.),
             ('d3','a'):(729,810,750,1.), ('d4','a'):(675,750,760,1.),
             ('d4','b'):(2500,2500,2500,1.)}.get
    m, _ = position._simulate(days, signals, quote, 'drawdown')
    assert m['reduced_days'] == m['reduced_skips'] == expected
    assert m['pending_exits'] == 1 and m['delayed_sells'] == 3
    assert m['cash_days'] == 1 and m['entries'] == 2 - expected
    fixed, _ = position._simulate(days, signals, quote, 'fixed')
    assert fixed['entries'] == 2 and fixed['reduced_days'] == 0


def test_loss_comparisons_same_dates_second_pick_delay_and_early_sale():
    ctx = _ctx((10, 9.8), (9.7, 9.7), (9.6, 9.6), (9.5, 9.5))
    ctx['panel'] = pd.concat([ctx['panel'], ctx['panel'].assign(code='sz000001')], ignore_index=True)
    other = ctx['bars'].assign(code='sz000001', open=10., preclose=10., close=10.)
    ctx['bars'] = pd.concat([other, ctx['bars']])
    result = position.run(ctx)
    assert set(result['losses']) == set(position.CASES)
    m = result['losses']['fixed']
    assert m['closed'] == m['losses'] == 1 and m['fee_only'] == 0
    assert (m['gross_yuan'], m['fees_yuan'], m['net_yuan']) == (-200, 11.98, -211.98)
    t = m['trades'][0]
    assert m['examples'] == [t] and t['reference']['runner'] == 'sz000001'
    # 第二名平价往返 -12.08；晚买少花120；提前卖多收80但多付0.04印花税。
    assert t['delta_yuan'] == dict(selection=-199.90, entry=-120., exit=-79.96, position=0., initial=0.)
    assert m['factors']['selection'] == dict(n=1, worse=1, missing={}, delta_yuan=-199.90)
    other.loc[3, 'open'] = 9.
    ctx['bars'] = pd.concat([other, ctx['bars'].loc[ctx['bars'].code == 'sh600000']])
    blocked = position.run(ctx)
    assert blocked['metrics'] == result['metrics']
    f = blocked['losses']['fixed']['factors']['selection']
    assert f['n'] == 0 and f['delta_yuan'] is None and f['missing'] == {'第二名同日卖不出': 1}


def test_loss_reconciles_scale_and_combined_with_merged_exit_commission():
    ctx = _ctx((10, 10.3), (10.3, 9.99), (10, 10), (10, 10))
    result = position.run(ctx)
    for key, m in result['losses'].items():
        assert m['closed'] == result['metrics'][key]['exits'] == 1
        assert m['fees_diff_yuan'] == m['equity_diff_yuan'] == 0
        assert m['net_yuan'] == m['closed_net_yuan'] == m['trades'][0]['net_yuan']
        assert m['fee_only'] == (0 if key in ('scale', 'combined') else 1)
    t = result['losses']['scale']['trades'][0]
    assert [f['qty'] for f in t['fills']] == [400, 100, 200, 300]
    assert t['net_yuan'] == -52.60 and t['delta_yuan']['position'] == -40.52
    assert t['delta_yuan']['add'] == -35.52 and t['delta_yuan']['trim'] == -5
    d = result['losses']['combined']['trades'][0]['delta_yuan']
    assert d['initial'] == -.52 and d['position'] == -41.04
    ctx['day'] = ctx['calendar'][-2]
    partial = position.run(ctx)['losses']['scale']
    assert partial['losses'] == partial['closed'] == partial['equity_diff_yuan'] == 0
    assert partial['open_net_yuan'] == -46.07 and partial['trades'][0]['open_qty'] == 300


def test_loss_skips_gaps_and_dividend_in_pairs_but_keeps_cash_and_trigger():
    ctx = _ctx((10, 9.3), None, (8.37, 9.3), (9, 9))
    m = position.run(ctx)['losses']['fixed']
    t = m['trades'][0]
    assert t['trigger_day'] == '2026-12-02' and t['exit'] == '2026-12-05'
    assert t['stale_days'] == 1 and t['delta_yuan'] == {} and m['equity_diff_yuan'] == 0
    ctx = _ctx((10, 10), (9, 9), (9, 9), (9, 9))
    ctx['bars'].loc[1, 'preclose'] = 9.
    m = position.run(ctx)['losses']['fixed']
    assert m['fee_only'] == 1 and m['gross_yuan'] == m['equity_diff_yuan'] == 0
    assert m['trades'][0]['credits'] == [dict(day='2026-12-03', yuan=400)]
    assert m['factors']['entry']['missing'] == {'含除权折现': 1}


def test_loss_t_plus_one_limit_down_and_reentry_stay_separate():
    ctx = _ctx((10, 9.3), (8.37, 9.3), (9, 9), (9, 8.3), (8, 8))
    ctx['panel'] = pd.concat([ctx['panel'], ctx['panel'].assign(date=ctx['calendar'][3],
                                                              close=9., high20=8.9, ma20=8.)])
    m = position.run(ctx)['losses']['fixed']
    first, second = m['trades']
    assert m['closed'] == m['losses'] == 2 and m['equity_diff_yuan'] == 0
    assert first['reference']['early_day'] == first['exit'] == second['signal']
    assert first['delta_yuan']['exit'] == 0 and second['missing']['entry'] == '晚买后不足T+1'
    for v in m['factors'].values():
        assert v['n'] + sum(v['missing'].values()) == 2
    # 同一代码重新进场，第二笔改盈利，确认不会把赢笔带入亏损对照。
    ctx['bars'].loc[4, 'open'] = 9.1
    m = position.run(ctx)['losses']['fixed']
    assert m['closed'] == 2 and m['losses'] == 1 and m['profit_yuan'] > 0
    assert m['profit_yuan'] == m['trades'][1]['net_yuan']
    assert m['factors']['exit']['n'] == 1
