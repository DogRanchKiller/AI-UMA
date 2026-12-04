import numpy as np
import pandas as pd
import pytest

from ashare import board, patterns, rules
from helpers import make_bars

PRE = 35        # 前 35 天平盘 10 元，第 35 行是信号日（涨停 11.00）
COST = patterns.COST


def _trade(tail, entry='open', exit='weak', stop=-0.07):
    """tail：信号日之后每天的 (open, high, low, close)。返回 (买入价, 收益, 持有天数)。"""
    o = [10.0] * PRE + [10.0] + [t[0] for t in tail]
    h = [10.0] * PRE + [11.0] + [t[1] for t in tail]
    l = [10.0] * PRE + [10.0] + [t[2] for t in tail]
    c = [10.0] * PRE + [11.0] + [t[3] for t in tail]
    f = rules.prepare(patterns.signals(patterns.features(make_bars('sz000001', c, opens=o, highs=h, lows=l))))
    M = rules.forward(f, [PRE])
    b0, px = rules.buy(M, entry)
    ret, hold = rules.sell(M, b0, px, exit, stop)
    return px[0], ret[0], hold[0]


def test_open_entry_sells_first_weak_close():
    px, ret, hold = _trade([(11.2, 11.5, 11.2, 11.5), (11.4, 11.4, 11.2, 11.3)])
    assert px == 11.2 and hold == 1
    assert ret == pytest.approx(11.3 / 11.2 - 1 - COST)


def test_limit_up_close_keeps_holding():
    lu = board.limit_up(11.5)
    px, ret, hold = _trade([(11.2, 11.5, 11.2, 11.5), (11.6, lu, 11.6, lu), (12.6, 12.8, 12.4, 12.5)])
    assert hold == 2 and ret == pytest.approx(12.5 / 11.2 - 1 - COST)


def test_stop_and_locked_limit_down():
    # 第 2 天盘中跌破 -7%：按止损价卖
    _, ret, hold = _trade([(11.2, 11.5, 11.2, 11.5), (10.6, 10.6, 10.0, 10.2)])
    assert hold == 1 and ret == pytest.approx(-0.07 - COST)
    # 第 2 天一字跌停卖不出，第 3 天低开在止损价下面：按开盘价卖
    ld = board.limit_down(11.5)
    _, ret, hold = _trade([(11.2, 11.5, 11.2, 11.5), (ld, ld, ld, ld), (10.0, 10.1, 9.8, 9.9)])
    assert hold == 2 and ret == pytest.approx(10.0 / 11.2 - 1 - COST)


def test_prev_low_exit_and_ten_day_stop_variant():
    tail = [(11.2, 11.5, 11.0, 11.5), (11.3, 11.6, 10.9, 11.4)]
    _, ret, hold = _trade(tail, exit='prevlow')
    assert hold == 1 and ret == pytest.approx(11.0 / 11.2 - 1 - COST)
    tail = [(11.2, 11.5, 11.2, 11.5), (10.6, 10.6, 10.2, 10.3), (10.3, 10.4, 10.2, 10.3)]
    _, ret, hold = _trade(tail, exit='hold2', stop=-0.10)       # -7% 碰到了但 -10% 没碰到
    assert hold == 2 and ret == pytest.approx(10.3 / 11.2 - 1 - COST)


def test_board_and_dip_entries():
    tail = [(11.2, 12.1, 11.1, 11.6), (11.6, 11.8, 11.5, 11.7)]
    px, ret, _ = _trade(tail, entry='board')
    assert px == pytest.approx(12.1) and ret == pytest.approx(11.7 / 12.1 - 1 - COST)
    px, _, _ = _trade([(11.0, 11.1, 10.6, 10.8), (10.8, 10.9, 10.7, 10.8)], entry='dip')
    assert px == pytest.approx(11.0 * rules.DIP)
    px, _, _ = _trade([(11.0, 11.1, 10.9, 11.0), (11.0, 11.0, 11.0, 11.0)], entry='dip')
    assert np.isnan(px)                                          # 没跌到 -3%，不买
    px, _, _ = _trade([(11.0, 11.0, 11.0, 11.0)] * 2, entry='close')
    assert px == 11.0                                            # 尾盘按收盘价


def test_trend_exit_holds_until_below_ma10():
    up = [(11.0 + 0.2 * i, 11.3 + 0.2 * i, 10.9 + 0.2 * i, 11.2 + 0.2 * i) for i in range(15)]
    px, ret, hold = _trade(up + [(12.0, 12.0, 11.0, 11.0)], exit='ma10')
    assert hold == 15 and ret == pytest.approx(11.0 / px - 1 - COST)
    _, _, short = _trade(up + [(12.0, 12.0, 11.0, 11.0)], exit='hold3')
    assert short == 3
    # 默认 3 天、趋势在就放长：一路涨就拿到跌破 5 日线；买完横着走，第 3 天就卖
    _, _, ext = _trade(up + [(12.0, 12.0, 11.0, 11.0)], exit='ext5')
    assert ext == 15
    flat = [(11.2, 11.3, 11.1, 11.2)] * 6
    _, _, ext = _trade(flat, exit='ext5')
    assert ext == rules.DEFAULT_DAYS


def test_run_end_to_end_and_judge():
    frames = []
    rng = np.random.default_rng(1)
    for i in range(6):
        closes = [10.0] * 32
        for _ in range(40):
            closes.append(round(closes[-1] * (1 + rng.choice([0.1, -0.03, 0.02, 0.0])), 2))
        frames.append(make_bars(f'sz00000{i}', closes))
    f = patterns.signals(patterns.features(pd.concat(frames, ignore_index=True)))
    res = rules.run(f, log=lambda *_: None)
    assert set(res['entry']) == set(rules.ENTRIES) and set(res['exit']) == set(rules.EXITS)
    assert not res['stable'].any()                                  # 天数太少，都不算站得住
    assert set(res[res['kind'] == 'gap']['entry']) == {'open', 'board', 'dip'}
    hit = res[res['entry'] == 'hit']
    assert set(hit['setup']) <= set(rules.HIT_SETUPS) and not hit['sure'].any()
    assert set(res[res['kind'] == 'sealed']['cond']) <= {'封住', '炸板'}
    assert not res[res['setup'].isin(rules.HIT_SETUPS)]['entry'].ne('hit').any()
    text = rules.render(res, ('2026-01-01', '2026-03-01'), pd.Timestamp('2026-03-02'))
    assert '没有站得住的做法' in text and '主力净流出' in text and '封住和炸板分开看' in text


def test_hit_entry_buys_at_limit_even_if_board_breaks():
    tail = [(11.0, 11.4, 10.9, 11.1), (11.1, 11.2, 11.0, 11.1)]
    px, ret, hold = _trade(tail, entry='hit')
    assert px == pytest.approx(11.0) and hold == 1          # 信号日涨停价 11.00，次日不涨停收盘卖
    assert ret == pytest.approx(11.1 / 11.0 - 1 - COST)
    # 一字板排不到
    o = [10.0] * PRE + [11.0, 11.0]
    f = rules.prepare(patterns.signals(patterns.features(make_bars('sz000001', o, opens=o, highs=o, lows=o))))
    _, px = rules.buy(rules.forward(f, [PRE]), 'hit')
    assert np.isnan(px[0])
