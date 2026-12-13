import json

import pandas as pd

from ashare import patterns, rules, trend
from helpers import make_bars, trading_days


def test_daily_changes_crosses_before_rounding_and_ignores_future():
    days = trading_days(62)
    code = 'sh600001'
    b = make_bars(code, [10.] * 58 + [10.01, 10., 11., 20.], days=days,
                  volumes=[100.] * 59 + [220., 90., 9999.])
    b.loc[59, 'low'] = 9.98
    quotes = {days[i]: {code: b.at[i, 'close']} for i in (58, 59, 60)}
    result = trend.daily_changes(b.sample(frac=1, random_state=5), quotes, days)
    # 5 日线和收盘价显示均为 10.00，但当天收盘已低于未舍入的均线。
    assert result[days[59]][code] == [10., 10., 10., 10., 9.98, 10., 2.2, 0., 10.01, 10.,
                                      '多头', -1, '多头', 1, 1]
    assert result[days[58]][code][3] is None
    assert result[days[58]][code][10:] == ['多头', 1, '缠绕', 0, 0]
    assert result[days[60]][code][11:] == [1, '多头', -1, 0]
    d = days[59]
    assert trend.daily_changes(b.iloc[:60], {d: quotes[d]}, days[:60])[d] == result[d]
    json.dumps(result, allow_nan=False)


def test_daily_changes_adjustment_missing_days_and_bad_closes():
    days = trading_days(22)
    d, code = days[-1], 'sh600001'
    b = make_bars(code, [10.] * 21 + [5.1], days=days)
    b.loc[21, ['open', 'preclose', 'high', 'low', 'adj']] = [5., 5., 5.2, 4.96, 2.]
    quotes = {d: {code: 5.1}}
    values = trend.daily_changes(b, quotes, days)[d][code]
    assert values[:10] == [5.02, 5.01, 5., None, 4.96, 5., None, 2., 5., 5.]
    assert values[11:] == [1, '缠绕', 0, 1]
    for missing in (b.drop(20), pd.concat([b, b.iloc[[20]]]), b.assign(volume=b.volume.mask(b.index == 20, 0))):
        gap = trend.daily_changes(missing, quotes, days)[d][code]
        assert gap[:10] == [None] * 4 + [4.96] + [None] * 5
        assert gap[10:] == ['', None, '', None, None]
    assert trend.daily_changes(b, {d: {code: 5.2}}, days) == {d: {}}
    assert trend.daily_changes(b, {d: {}}, days) == {d: {}}
    assert trend.daily_changes(b.iloc[-1:], quotes, [d])[d][code][5] is None


def test_cards_trends_windows_and_cutoff():
    days = trading_days(62)
    # 第 1 天的高价和涨停不在最后 60 根；第 62 天是未来数据。
    a = make_bars('sh600001', [11] + [10]*40 + [10.5]*14 + [11.55] + [12]*5 + [20],
                  highs=[25] + [11]*40 + [10.9]*14 + [11.55] + [12.5]*5 + [30],
                  volumes=[100]*56 + [250]*5 + [9999], days=days)
    a.loc[0, ['preclose', 'high']] = [10, 11]
    a.loc[1, 'high'] = 15
    b = make_bars('sz000002', [20]*40 + [18]*15 + [16]*6, days=days[:61])
    c = make_bars('sz000003', [10]*61, days=days[:61])
    future = make_bars('sh600002', [10], days=days[-1:])
    all_bars = pd.concat([a, b, c, future]).sample(frac=1, random_state=1)
    cards = trend.cards(all_bars, ['sh600001', 'sz000002', 'sz000003', 'sh600002', 'sz000004'], days[60])
    assert set(cards) == {'sh600001', 'sz000002', 'sz000003'}
    up = cards['sh600001']
    assert up['desc'] == {'order': '多头', 'r20': 20, 'hi60': -20, 'vol': 2.5, 'last_zt': 5, 'zt60': 1}
    assert len(up['c']) == 60 and up['d'][0] == days[1][5:] and up['d'][-1] == days[60][5:]
    assert up['zt'][-6] and up['pct'][-6] == 10 and up['ma5'][-1] == 12
    assert cards['sz000002']['desc']['order'] == '空头' and cards['sz000003']['desc']['order'] == '缠绕'
    assert cards['sz000003']['desc']['last_zt'] is None and cards['sz000003']['desc']['zt60'] == 0
    short = trend.cards(all_bars, ['sh600001'], days[60], n=1)['sh600001']
    assert short['desc'] == up['desc'] and short['ma10'] == [11.36] and short['ma20'] == [10.93]
    json.dumps(cards, allow_nan=False)


def test_cards_adjust_to_last_available_bar_and_use_raw_limit_price():
    days = trading_days(25)
    a = make_bars('sh600001', [20]*20 + [10, 11, 11, 12.1, 13.31], days=days,
                  opens=[20]*20 + [10, 10, 11, 11, 12.1], highs=[20]*20 + [10, 11, 11, 12.2, 13.31])
    a.loc[20:, 'adj'] = 2
    a.loc[20, 'preclose'] = 10
    r = trend.cards(a, ['sh600001'], days[23])['sh600001']
    assert r['c'][-5:] == [10, 10, 11, 11, 12.1] and r['o'][0] == r['l'][0] == r['h'][0] == 10
    assert r['pct'][-4:] == [0, 10, 0, 10] and r['zt'][-4:] == [False, True, False, False]
    assert r['ma20'][:20] == [None]*19 + [10] and r['ma5'][-1] == 10.82
    assert r['desc'] == {'order': '多头', 'r20': 21, 'hi60': -0.8, 'vol': None, 'last_zt': 2, 'zt60': 1}
    early = trend.cards(a, ['sh600001'], days[4])['sh600001']
    assert early['c'] == [20]*5 and early['desc']['r20'] is None and early['ma10'] == [None]*5
    last = trend.cards(a, ['sh600001'], days[24])['sh600001']
    assert last['desc']['last_zt'] == 0 and last['desc']['zt60'] == 2


def test_cards_drop_invalid_bars_without_affecting_other_codes():
    days = trading_days(5)
    bad = make_bars('sh600001', [10.] * 5, days=days)
    good = make_bars('sz000002', [20.] * 5, days=days)
    for idx, (col, value) in enumerate([('volume', float('nan')), ('preclose', 0.), ('high', float('inf')), ('low', None)]):
        bad.loc[idx, col] = value
    cards = trend.cards(pd.concat([bad, good]), ['sh600001', 'sz000002'], days[-1])
    assert cards['sh600001']['d'] == [days[-1][5:]] and cards['sh600001']['c'] == [10.]
    assert cards['sz000002']['c'] == [20.] * 5
    json.dumps(cards, allow_nan=False)


def test_split_blocks_volume_comparison_until_window_is_comparable():
    bars = make_bars('sz002594', [337.]*35+[117.]*26, volumes=[100.]*35+[232.]*26)
    bars.loc[35:, 'adj'] = 337/111.01
    bars.loc[35, ['preclose','open','low','high']] = [111.01,112.,112.,118.]
    f = patterns.signals(patterns.features(bars))
    assert pd.isna(f.at[35,'v5']) and not f.at[35,'breakout']
    assert f.at[40,'v5'] == 232.
    assert trend.cards(bars,['sz002594'],bars.date.iloc[58])['sz002594']['desc']['vol'] is None
    assert trend.cards(bars,['sz002594'],bars.date.iloc[59])['sz002594']['desc']['vol'] == 1.


def test_study_pairs_by_date_and_order_then_weights_days_equally():
    sample = pd.DataFrame([
        ('first', '多头', '2022-01-04', .1), ('first', '多头', '2022-01-04', -.1),
        ('all', '多头', '2022-01-04', .02), ('all', '空头', '2022-01-04', .5),
        ('first', '多头', '2022-01-05', .04), ('all', '多头', '2022-01-05', -.02),
        ('first', '多头', '2022-01-06', .6), ('all', '空头', '2022-01-06', .3),
        ('first', '多头', '2023-01-04', -.1), ('all', '多头', '2023-01-04', .04),
    ], columns=['list', 'order', 'date', 'ret'])
    frame = rules._trend_pairs(sample.assign(win=sample['ret'] > 0))
    rows = frame.query("`list` == 'first' and order == '多头'").set_index('half')
    assert rows.loc['early', ['own', 'base', 'days', 'n', 'win']].tolist() == [2, 0, 2, 3, 66.67]
    assert rows.loc['late', ['own', 'base', 'days', 'n', 'win']].tolist() == [-10, 4, 1, 1, 0]


def test_trend_study_keeps_weak_mood_for_dips(monkeypatch):
    days = trading_days(30)
    closes = [10]*25 + [10, 10, 10.2, 10.2, 10]
    b = make_bars('sh600001', closes, days=days, lows=[10]*25 + [9.6, 9.6, 10, 10, 10])
    f = rules.prepare(patterns.features(b))
    ledger = pd.DataFrame({'row': [24, 25]*2, 'list': ['first']*2 + ['all']*2, 'date': days[24:26]*2,
                           'rule': [.01, .05]*2})
    moods = pd.Series('偏强', index=days)
    moods.loc[days[24]] = '偏弱'
    monkeypatch.setattr(rules, 'day_moods', lambda f: moods)
    study = rules.trend_study(f, ledger)
    assert len(study) == 120
    sample = study.query("`list` == 'first' and order == '缠绕' and half == 'late'")
    assert sample.query("entry == 'open'").iloc[0][['own', 'n', 'days']].tolist() == [3, 2, 2]
    assert sample.query("entry == 'dip' and exit == 'weak' and stop == -.07").iloc[0][['own', 'n', 'days']].tolist() == [2.79, 1, 1]
    text = rules.render_trends(study)
    assert text.count('| 样本不够 |') == 60 and '不是买入信号' in text
