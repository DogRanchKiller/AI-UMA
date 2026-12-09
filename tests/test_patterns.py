import math

import pandas as pd
import pytest

from ashare import board, checkup, patterns, track
from helpers import make_bars, trading_days


def _f(*frames):
    return patterns.signals(patterns.features(pd.concat(frames, ignore_index=True)))


def _row(f, code, i):
    return f[f['code'] == code].index[i]


def test_main_board_ranges_and_names():
    assert board.is_main('sh600519') and board.is_main('sz002432') and board.is_main('sh605001')
    assert not board.is_main('sz300750') and not board.is_main('sh688981') and not board.is_main('sh000001')
    assert not board.is_main('sh602000')
    assert board.tradable_name('万  科Ａ') and board.tradable_name('TCL科技')
    assert not board.tradable_name('*ST金泰') and not board.tradable_name('绿景退')
    assert not board.tradable_name('N新股') and not board.tradable_name('C新股')
    assert len(board.all_secids()) == 8000


def test_limit_price_rounds_half_up():
    assert board.limit_up(10.05) == 11.06
    assert board.limit_up(3.26) == 3.59
    assert board.limit_down(10.05) == 9.05
    pre = pd.Series([10.05, 3.26, 17.82 / 1.1])
    assert patterns._limit(pre, 1.1).tolist()[:2] == [11.06, 3.59]


def test_boards_count_consecutive_limit_ups():
    closes = [10.0] * 35
    for _ in range(3):
        closes.append(board.limit_up(closes[-1]))
    closes.append(closes[-1] * 0.98)
    f = _f(make_bars('sz000001', closes))
    tail = f[f['code'] == 'sz000001'].tail(4)
    assert tail['boards'].tolist() == [1, 2, 3, 0]
    assert tail['first'].tolist() == [True, False, False, False]
    assert tail['ladder'].tolist() == [False, True, True, False]
    assert tail['top'].tolist() == [False, True, True, False]


def test_first_board_needs_enough_history():
    closes = [10.0] * 5 + [11.0]
    f = _f(make_bars('sh600001', closes))
    assert f['zt'].iloc[-1] and not f['first'].iloc[-1]


def test_ipo_without_limits_first_five_sessions_and_old_regime():
    from ashare import rules, trend
    days = trading_days(6, pd.Timestamp('2026-05-15').date())
    bars = make_bars('sz001393',[120.67,95.26,104.79,104.79,104.79,115.27], days=days)
    bars.loc[2,['open','low','high']] = 104.79
    market = make_bars('sh600001',[10.]*7,days=['2026-05-14',*days])
    f = rules.prepare(_f(market,bars)); g = f[f.code == 'sz001393']
    assert not g.dt.iloc[1] and g.close_fill.iloc[1] == 95.26
    assert not g.iloc[:5][['zt','dt','locked','one_word','touch','open_lu']].any().any()
    assert g.zt.iloc[5] and patterns.outcomes(f,[g.index[1]]).buy.item() == 1
    assert trend.cards(pd.concat([market,bars]), ['sz001393'],days[-1])['sz001393']['zt'] == [False]*5+[True]
    days = ['2023-04-06','2023-04-07','2023-04-10']
    old = make_bars('sz001393',[11.,12.1],days=days[1:]); old.loc[0,'preclose']=10.
    f = _f(make_bars('sh600001',[10.]*3,days=days),old)
    assert f[f.code=='sz001393'].zt.tolist() == [False,True]


def test_ladder_and_top_need_enough_history():
    """上市不满 30 个交易日的连板（新股开板前的一字板）不算连板，也不占当天最高板。"""
    days = trading_days(37)
    old, new = [10.0] * 35, [10.0] * 5
    for closes, k in ((old, 2), (new, 3)):
        for _ in range(k):
            closes.append(board.limit_up(closes[-1]))
    f = _f(make_bars('sz000001', old, days=days), make_bars('sh600001', new, days=days[-len(new):]))
    last = f[f['date'] == days[-1]].set_index('code')
    assert last.loc['sh600001', 'boards'] == 3 and not last.loc['sh600001', 'ladder'] and not last.loc['sh600001', 'top']
    assert last.loc['sz000001', 'ladder'] and last.loc['sz000001', 'top']


def test_pullback_after_limit_up_on_shrinking_volume():
    closes = [10 + i * 0.05 for i in range(35)]
    vols = [1000.0] * 35
    closes.append(board.limit_up(closes[-1]))      # 涨停，放量
    vols.append(5000.0)
    closes += [closes[-1] * 0.99, closes[-1] * 0.95]  # 两天回落
    vols += [3000.0, 1500.0]
    f = _f(make_bars('sz000002', closes, volumes=vols))
    last = f.iloc[-1]
    assert last['since_zt'] == 2
    assert last['c'] <= last['cmax6'] * 0.96 and last['c'] >= last['ma10']
    assert bool(last['pullback'])


def test_breakout_requires_volume_and_close_near_high():
    closes = [10.0] * 35 + [10.5]
    vols = [1000.0] * 35 + [2500.0]
    f = _f(make_bars('sz000003', closes, volumes=vols))
    assert bool(f.iloc[-1]['breakout'])
    # 长上影：最高冲到 10.9，收 10.5
    highs = list(closes)
    highs[-1] = 10.9
    f = _f(make_bars('sz000003', closes, volumes=vols, highs=highs))
    assert not bool(f.iloc[-1]['breakout'])


def _trade(closes, opens=None, highs=None, lows=None):
    f = _f(make_bars('sz000004', closes, opens=opens, highs=highs, lows=lows))
    return f, patterns.outcomes(f, [0]).iloc[0]


def test_outcome_sells_at_close_of_day_two():
    closes = [10.0, 10.2, 10.4, 10.6]
    opens = [10.0, 10.0, 10.3, 10.5]
    _, r = _trade(closes, opens=opens)
    assert r['buy'] == 1
    assert r['gap'] == pytest.approx(0.0)
    assert r['day1'] == pytest.approx(10.2 / 10.0 - 1)
    assert r['rule'] == pytest.approx(10.4 / 10.0 - 1 - patterns.COST)
    assert r['exit'] == '收盘卖' and r['hold'] == 1
    assert r['d3'] == pytest.approx(10.6 / 10.0 - 1 - patterns.COST)


def test_outcome_holds_while_limit_up_then_sells():
    c1 = 10.0
    c2 = board.limit_up(c1)
    c3 = board.limit_up(c2)
    closes = [c1, c1, c2, c3, c3 * 0.97]
    opens = [c1, c1, c1, c2, c3]
    _, r = _trade(closes, opens=opens)
    assert r['hold'] == 3 and r['exit'] == '收盘卖'
    assert r['rule'] == pytest.approx(c3 * 0.97 / c1 - 1 - patterns.COST)


def test_outcome_stop_loss_and_gap_down_below_stop():
    closes = [10.0, 10.0, 9.5]
    lows = [10.0, 10.0, 9.2]
    _, r = _trade(closes, opens=[10.0, 10.0, 9.9], lows=lows)
    assert r['exit'] == '止损' and r['rule'] == pytest.approx(-0.07 - patterns.COST)
    _, r = _trade([10.0, 10.0, 9.0], opens=[10.0, 10.0, 9.1], lows=[10.0, 10.0, 9.0])
    assert r['rule'] == pytest.approx(9.1 / 10 - 1 - patterns.COST)


def test_outcome_stop_loss_exactly_at_minus_seven():
    # 10 × 0.93 在浮点里是 9.2999…，最低价正好 9.30 以前不算止损（sh600601 12-02 的实例），用户 12-10 同意改成算
    _, r = _trade([10.0, 10.0, 10.2], opens=[10.0, 10.0, 10.0], lows=[10.0, 10.0, 9.30])
    assert r['exit'] == '止损' and r['rule'] == pytest.approx(-0.07 - patterns.COST)
    _, r = _trade([10.0, 10.0, 10.2], opens=[10.0, 10.0, 10.0], lows=[10.0, 10.0, 9.31])
    assert r['exit'] == '收盘卖'


def test_outcome_blocked_when_open_at_limit():
    lu = board.limit_up(10.0)
    f, r = _trade([10.0, lu, lu], opens=[10.0, lu, lu], highs=[10.0, lu, lu], lows=[10.0, lu, lu])
    assert r['buy'] == 0 and '买不进' in r['exit'] and math.isnan(r['rule'])


def test_outcome_pending_without_future_bars():
    _, r = _trade([10.0])
    assert r['exit'] == '待定' and math.isnan(r['buy'])
    _, r = _trade([10.0, 10.1], opens=[10.0, 10.0])
    assert r['buy'] == 1 and math.isnan(r['rule']) and r['exit'] == '待定'


def test_outcome_does_not_cross_into_next_code():
    a = make_bars('sz000005', [10.0])
    b = make_bars('sz000006', [20.0, 21.0, 22.0])
    f = _f(a, b)
    r = patterns.outcomes(f, [_row(f, 'sz000005', 0)]).iloc[0]
    assert r['exit'] == '次日停牌，买不进' and r['buy'] == 0


def test_limit_down_locked_day_is_skipped():
    ld = board.limit_down(10.0)
    ld2 = board.limit_down(ld)
    closes = [10.0, 10.0, ld, ld2 * 1.05]
    opens = [10.0, 10.0, ld, ld2]
    highs = [10.0, 10.0, ld, ld2 * 1.06]
    lows = [10.0, 10.0, ld, ld2]
    _, r = _trade(closes, opens=opens, highs=highs, lows=lows)
    # 第 3 天开盘仍在跌停价，即使盘中打开，前一天的收盘卖单仍等下一个可卖开盘。
    assert r['exit'] == '待定' and math.isnan(r['rule']) and math.isnan(r['d2'])


def test_close_orders_wait_for_tradable_open_even_after_limit():
    f, r = _trade([10, 11, 9.9, 8.91, 9.4], opens=[10, 10, 10.5, 9, 9.2])
    assert r['hold'] == 2 and r['exit'] == '收盘卖（跌停顺延开盘卖）'
    assert r['rule'] == pytest.approx(-0.103) and r['d2'] == pytest.approx(-0.103)
    assert r['d3'] == pytest.approx(-0.083)
    _, truncated = _trade([10, 11, 9.9, 8.91], opens=[10, 10, 10.5, 9])
    assert math.isnan(truncated.d3)
    # 原始开盘价只要求严格高于跌停价；0.001 容差只属于收盘封板判定。
    _, above = _trade([10, 11, 9.9, 9.4], opens=[10, 10, 10.5, 8.9105])
    assert above['rule'] == pytest.approx(-0.11195)


def test_holding_cap_order_survives_locked_day():
    closes = [10, 10, 11, 12.1, 13.31, 14.64, 16.10, 17.71, 19.48, 21.43, 23.57, 21.21, 21.6]
    _, r = _trade(closes, opens=[10] + closes[:10] + [21.21, 21.5])
    assert r['exit'] == '满10天（跌停顺延开盘卖）' and r['hold'] == 11
    assert r['rule'] == pytest.approx(1.147)


def test_suspension_blocks_entry_but_not_exit():
    days = trading_days(4)
    f = _f(make_bars('a', [10, 10, 10.4], days=[days[0], days[1], days[3]]),
           make_bars('b', [10] * 4))
    r = patterns.outcomes(f, [0, 1])
    assert r.loc[0, 'rule'] == pytest.approx(0.037)
    assert r.loc[1, 'buy'] == 0 and r.loc[1, 'exit'] == '次日停牌，买不进'
    assert math.isnan(r.loc[1, 'gap'])


def test_gap_boundaries_in_ledger_and_groups():
    for opening, expected, label in [(9.8, -0.02, '低开'), (10.2, 0.02, '高开'), (10.5, 0.05, '大幅高开')]:
        _, r = _trade([10, opening], opens=[10, opening])
        assert r['gap'] == expected and track.gap_label(opening / 10 - 1) == label
    assert track.gap_labels([-0.019999, 0.019999, 0.049999]).tolist() == ['平开', '平开', '高开']


def test_track_all_quotes_missing():
    picks = pd.DataFrame({'code': ['a', 'b'], 'date': ['2020-01-01'] * 2, 'net_am': [1, 0], 'net_pm': [2, 0]})
    out = track.evaluate(picks, _f(make_bars('a', [10])))
    assert out['exit'].tolist() == ['没有该日行情'] * 2 and out['rule'].isna().all()


def test_history_fills_older_holes_and_keeps_seed_on_overlap(monkeypatch):
    old = make_bars('a', [10, 12], days=['2021-01-04', '2021-01-06'])
    local = make_bars('a', [90, 11, 13], days=['2021-01-04', '2021-01-05', '2021-01-07'])
    monkeypatch.setattr(checkup.bars, 'seed', lambda start: old)
    monkeypatch.setattr(checkup.bars, 'load', lambda: local)
    assert checkup.history().sort_values('date')['close'].tolist() == [10, 11, 12, 13]
