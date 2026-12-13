import numpy as np
import pandas as pd
import pytest

from ashare import board, patterns, rules, checkup
from helpers import make_bars, trading_days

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


def test_stop_triggers_exactly_at_stop_price():
    # 10.00 买，10 × 0.93 浮点是 9.2999…；最低正好 9.30 也算止损（用户 12-10 同意）
    px, ret, hold = _trade([(10.0, 10.2, 10.0, 10.1), (10.0, 10.2, 9.30, 10.1)])
    assert px == 10.0 and hold == 1 and ret == pytest.approx(-0.07 - COST)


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
    reversal = [(13.0, 13.0, 12.8, 12.8)]
    px, ret, hold = _trade(up + reversal, exit='ma10')
    assert hold == 15 and ret == pytest.approx(12.8 / px - 1 - COST)
    _, _, short = _trade(up + reversal, exit='hold3')
    assert short == 3
    # 默认 3 天、趋势在就放长：一路涨就拿到跌破 5 日线；买完横着走，第 3 天就卖
    _, _, ext = _trade(up + reversal, exit='ext5')
    assert ext == 15
    flat = [(11.2, 11.3, 11.1, 11.2)] * 6
    _, _, ext = _trade(flat, exit='ext5')
    assert ext == rules.DEFAULT_DAYS


def test_registered_trend_exit_parameters_and_third_day_price():
    assert (rules.DEFAULT_DAYS, rules.SHADOW, rules.MAX_HOLD) == (3, .03, 60)
    tail = [(11.2, 11.3, 11.1, 11.2)] * 3 + [(11.2, 11.2, 11.0, 11.1), (11.1, 11.8, 11.1, 11.8)]
    px, ret, hold = _trade(tail, exit='ext5')
    assert hold == 3 and px == 11.2 and ret == pytest.approx(11.1/11.2 - 1 - COST)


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
    assert not res['stable'].any()                                  # 天数太少，都不算待验证
    assert set(res[res['kind'] == 'gap']['entry']) == {'open', 'board', 'dip'}
    hit = res[res['entry'] == 'hit']
    assert set(hit['setup']) == {*rules.HIT_SETUPS, 'all'} and not hit['sure'].any()
    assert set(res[res['kind'] == 'sealed']['cond']) <= {'封住', '炸板'}
    assert not res[res['setup'].isin(rules.HIT_SETUPS)]['entry'].ne('hit').any()
    text = rules.render(res, ('2026-01-01', '2026-03-01'), pd.Timestamp('2026-03-02'))
    assert '没有待验证的做法' in text and '主力净流出' in text and '封住和炸板分开看' in text
    tested = res[res['setup'] != 'all']
    first = text.split('\n')[4]                                       # 标题、空行、数据日期、空行之后第一行就是结论
    assert first.startswith(f'结论：一共算了 {len(tested)} 个组合') and '0 个达到「待验证」' in first
    assert '只作对照' in first and '不是买入理由' in first
    assert '假设触板能成交' in text and '没有对多次筛选做统计校正' in text
    assert '上影线长度至少为昨收的 3%' in text and '| 没有待验证的做法 |' not in text
    ledger = checkup.run(f)
    text2 = checkup.render(ledger, pd.Timestamp('2026-03-02'))
    assert '各按成交笔数平均' in text2 and '均值差不能归因于买点' in text2
    for report in (text, text2):
        assert all(term in report for term in ['次日停牌', '收盘集合竞价', '开盘高于跌停价', '尾盘排', '只作'])


def test_checkup_pairs_only_settled_signal_days_with_equal_daily_weights():
    t = pd.DataFrame([('01', 'first', .02), ('01', 'first', .04), ('01', 'all', .01),
                      ('02', 'first', -.01), ('02', 'all', .00), ('03', 'first', .90),
                      ('03', 'all', None), ('04', 'all', .50)], columns=['date', 'list', 'rule'])
    t = t.assign(year='2026', gap_label='平开', exit='收盘', buy=1, day1=0., d2=0., d3=0.)
    text = checkup.render(t, pd.Timestamp('2026-03-02'))
    assert '| 首板次日 | 2 | +1.00% | +0.50% | +0.50 |' in text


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


def test_no_limit_days_cannot_seal_or_hit_and_suspended_next_day_cannot_buy():
    days = trading_days(4)
    a = make_bars('a', [10, 12, 13], days=[days[0], days[2], days[3]], opens=[10, 9.6, 12], highs=[10, 12, 13])
    f = rules.prepare(patterns.features(pd.concat([a, make_bars('b', [20] * 4)])))
    assert not f.at[1, 'zt'] and not f.at[1, 'touch']
    M = rules.forward(f, [0, 1])
    for entry in ('open', 'dip', 'board'):
        assert np.isnan(rules.buy(M, entry)[1][0])
    assert np.isnan(rules.buy(M, 'hit')[1][1]) and np.isnan(rules.gap(M)[0])
    # 复牌当天实际触及涨停价；不能当作前两天信号的「次日」打板。
    a.loc[1, ['high', 'close']] = [11, 10]
    M = rules.forward(rules.prepare(patterns.features(pd.concat([a, make_bars('b', [20] * 4)]))), [0])
    assert M['touch'][0, 1] and np.isnan(rules.buy(M, 'board')[1][0])


@pytest.mark.parametrize('exit', rules.EXITS)
def test_expired_close_orders_wait_beyond_forward_window(exit):
    # 每天收在涨停价才会使所有卖法持有；用 forward 的真实日期/成交/均线数据，单独构造这个条件。
    prices = make_bars('a', [11] * 60 + [9.9, 9.5, 10.1], opens=[11] * 60 + [9.9, 8.91, 10])
    f = rules.prepare(patterns.features(prices))
    f.loc[1:59, 'zt'] = True
    M = rules.forward(f, [0])
    ret, hold = rules.sell(M, 0, np.array([11.]), exit, -0.07)
    assert hold[0] == 62 and ret[0] == pytest.approx(10 / 11 - 1 - COST)
    M = rules.forward(rules.prepare(patterns.features(prices.iloc[:61])), [0])
    M['zt'][0, 1:60] = True
    ret, hold = rules.sell(M, 0, np.array([11.]), exit, -0.07)
    assert np.isnan(ret[0]) and np.isnan(hold[0])


def test_weak_close_at_limit_overridden_only_by_intraday_stop():
    tail = [(11, 12.1, 11, 12.1), (11.8, 12, 10.89, 10.89), (10.4, 11, 10.4, 10.9)]
    _, ret, hold = _trade(tail, stop=-0.10)
    assert ret == pytest.approx(10.4 / 11 - 1 - COST) and hold == 2
    tail[1] = (11.8, 12, 10.2, 10.89)
    _, ret, hold = _trade(tail)
    assert ret == pytest.approx(-0.07 - COST) and hold == 1


def test_market_yesterday_and_display_rounding_in_mood():
    days = trading_days(9)
    a = make_bars('a', [10]*6 + [11, 11.219648], days=days[1:])
    b = make_bars('b', [10]*6 + [11, 9.9], days=days[:7] + days[8:])
    c = make_bars('c', [10]*8 + [11])
    f = rules.prepare(patterns.features(pd.concat([a, b, c])))
    assert rules.day_moods(f).loc[days[-1]] == '偏强'


def test_aggregate_compares_only_same_dates():
    base = pd.DataFrame({'setup': ['all', 'all', 'all', 'first', 'first', 'first'],
                         'half': ['early', 'early', 'late'] * 2,
                         'date': ['a', 'b', 'd', 'a', 'c', 'd']})
    r = rules._aggregate(base, np.ones(6), np.array([.01, .30, -.01, .02, -.5, .04]), np.ones(6), ['all'])
    r = r.set_index('setup').loc['first']
    assert r['paired_early'] == .02 and r['paired_late'] == .04
    assert r['base_early'] == .01 and r['base_late'] == -.01 and r['base_mean'] == 0
    assert r['early'] == -.24 and r['paired_early_days'] == 1


def test_judge_uses_raw_values_and_excludes_close_confirmed_setups():
    r = dict(setup='pullback', entry='dip', exit='weak', stop=-0.07, kind='mood', cond='偏强', early=.010011,
             late=.011, paired_early=.010011, paired_late=.011, base_early=.010010, base_late=.01, base_mean=.01,
             paired_early_days=40, paired_late_days=40, mean=.01, t=2, trade_mean=.01, early_trim=.000001,
             late_trim=.01, win=.5, hold=1, trig=1, n=80, days=80, early_days=40, late_days=40, signals=80)
    res = rules._judge(pd.DataFrame([r, dict(r, t=1.996), *[dict(r, setup=s, entry='close') for s in rules.LIMIT_SETUPS],
                                     dict(r, paired_late_days=0, base_late=np.nan),
                                     dict(r, entry='close'),dict(r, entry='close',setup='breakout')]))
    assert res.stable.tolist() == [True] + [False]*7
    assert res['why'].iloc[2:5].tolist() == ['尾盘排板，成交没保证，只作对照'] * 3
    assert res.at[1, 't'] == 2 and res.at[0, 'early_trim'] == 0
    # 按最终开盘高低分组、又按开盘价买：各项都达标也只作事后对照（Agate 12-10）；按开盘分组的低吸照常参加
    gap = rules._judge(pd.DataFrame([dict(r, kind='gap', cond='高开', entry='open'), dict(r, kind='gap', cond='高开')]))
    assert gap.stable.tolist() == [False, True] and gap['why'].iloc[0] == '按最终开盘高低分组又按开盘价买，只作事后对照'


def test_current_uses_ledger_ten_day_exit(monkeypatch):
    closes = [10]*35 + [11, 11, 12.1, 13.31, 14.64, 16.1, 17.71, 19.48, 21.43, 23.57, 25.93, 28.52, 30]
    f = patterns.signals(patterns.features(make_bars('a', closes)))
    f['first'] = f.index == 35  # 只取这一笔，对照逐笔记账
    monkeypatch.setattr(rules, 'ENTRIES', {'open': '开盘'})
    monkeypatch.setattr(rules, 'EXITS', {'weak': '不涨停卖'})
    monkeypatch.setattr(rules, 'STOPS', (-.07,))
    monkeypatch.setattr(rules, 'SAMPLE_ALL', 1)
    costs = []
    r = rules.run(f, costs=costs).query("setup == 'first' and kind == 'all'").iloc[0]
    sensitivity = pd.concat(costs).query("setup == 'first' and kind == 'all'")
    assert sensitivity['mean'].tolist() == pytest.approx([158.97, 158.77, 158.27])
    assert sensitivity.excess.nunique() == 1
    assert r['hold'] == 10 and r['late'] == 158.97
    assert patterns.outcomes(f, [35]).iloc[0]['rule'] == pytest.approx(1.5897272727)


def test_archive_names_exclude_st_from_checkup_rules_and_random(tmp_path, monkeypatch):
    from ashare import paths
    monkeypatch.setattr(paths,'DAILY',tmp_path)
    frames = [make_bars(code, [10.]*35+[11.,11.,11.]) for code in ('sz000001','sz000002')]
    f = patterns.signals(patterns.features(pd.concat(frames)))
    day = frames[0].date.iloc[35]; d = tmp_path/day; d.mkdir()
    pd.DataFrame({'code':['sz000001','sz000002'],'name':['*ST甲','乙']}).to_csv(d/'market.csv',index=False)
    for mod in (rules,checkup):
        monkeypatch.setattr(mod,'SAMPLE_ALL',1.)
    monkeypatch.setattr(rules,'ENTRIES',{'open':'开盘'})
    monkeypatch.setattr(rules,'EXITS',{'weak':'收盘卖'})
    monkeypatch.setattr(rules,'STOPS',(-.07,))
    ledger = checkup.run(f)
    assert set(ledger[ledger.date == day].code) == {'sz000002'}
    assert set(ledger[ledger.date == frames[0].date.iloc[34]].code) == {'sz000001','sz000002'}
    results = rules.run(f).query("kind == 'all'").set_index('setup')
    assert results.loc['first','signals'] == 1 and results.loc['all','signals'] == 17


def test_random_hit_uses_previous_mood_and_actual_hit_price(monkeypatch):
    # 第 36 天从 10 元打 11 元的板，尾盘炸到 10.5；第 37 天收 10.8。
    closes = [10]*35 + [10.5, 10.8]
    f = patterns.signals(patterns.features(make_bars('a', closes, highs=[10]*35 + [11, 10.8])))
    moods = pd.Series('一般', index=f['date'])
    moods.iloc[34:36] = ['偏弱', '偏强']
    monkeypatch.setattr(rules, 'day_moods', lambda _: moods)
    monkeypatch.setattr(rules, 'ENTRIES', {'hit': '当天打板'})
    monkeypatch.setattr(rules, 'EXITS', {'weak': '不涨停卖'})
    monkeypatch.setattr(rules, 'STOPS', (-.10,))
    monkeypatch.setattr(rules, 'SAMPLE_ALL', 1)
    rows = rules.run(f).query("kind == 'mood' and cond == '偏弱'").set_index('setup')
    assert rows.at['all', 'n'] == 1 and rows.at['all', 'late'] == -2.12
    assert rows.at['hit_first', 'base_late'] == -2.12 and rows.at['hit_first', 'paired_late_days'] == 1
