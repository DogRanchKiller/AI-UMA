import json

import numpy as np
import pandas as pd

from ashare import daily, paths, patterns, regime as r, rules
from ashare.regime_groups import stock_bins
from helpers import make_bars, trading_days, up_limit


def _market(n=123):
    days = trading_days(n)
    frames = []
    for i in range(9):
        prices = [10.]
        for d in range(1, n):
            p = prices[-1]
            phase = (d+i) % 6
            # 六只轮流涨停，次日和第三日继续上涨，使样本里确实有可入选做法。
            move = 1.025 if i < 6 and phase in (1, 2) else .97
            prices.append(up_limit(p) if phase == 0 and i < 6 else round(p * move, 2))
        frame = make_bars(f'sh60000{i}', prices, days=days)
        frames.append(frame.assign(name='*ST测试' if i == 8 else '甲'))
    return pd.concat(frames, ignore_index=True)


def test_future_bars_cannot_change_selection(monkeypatch, tmp_path):
    """从原始行情重算，删掉 D 后所有日线，再把未来价格改掉。测到真实入选项及分组。"""
    data = _market()
    day = sorted(data.date.unique())[-13]
    mutated = data.copy()
    mutated.loc[mutated.date > day, ['open','high','low','close']] *= 1.75
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    pd.DataFrame({'code': data.code.unique(), 'industry': '甲'}).to_csv(tmp_path/'info.csv', index=False)
    monkeypatch.setattr(rules, 'SAMPLE_ALL', .55)
    monkeypatch.setattr(r, 'MIN_PAIRS', 3)
    results = []
    for frame in (data, data[data.date <= day], mutated):
        f = patterns.signals(patterns.features(frame))
        states, a = r.build(f, lambda *_: None)
        p = r.Picker(states, a)
        results.append(r.pick(day, p))
    assert any(results[0]['picks'].values()) and any(results[0]['by_condition'].values())
    assert results[0] == results[1] == results[2]
    json.dumps(results[0], allow_nan=False)


def test_pending_one_trade_blocks_day_and_uses_actual_market_day(monkeypatch, tmp_path):
    dates = trading_days(55)
    # 最后一笔次日成交后停牌三天，跌停顺延再停牌，之后才按开盘卖出。
    a = make_bars('sh600001', [10.]*55, days=dates)
    b = make_bars('sh600002', [10.]*55, days=dates)
    b = b.drop(index=[41,42,43,45]).copy()
    b.loc[44, ['open','high','low','close']] = 9.
    b.loc[46, ['open','preclose']] = [9.1,9.]
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    for until, expected in [(44, r.PENDING), (46, 46)]:
        frame = pd.concat([a, b]); frame = frame[frame.date <= dates[until]]
        f = patterns.signals(patterns.features(frame))
        f['breakout'] = f.date == dates[39]
        _, matrix = r.build(f, lambda *_: None)
        j = r.columns().index(('breakout','',*rules.CURRENT))
        assert matrix['end'][39,j] == expected
        assert matrix['count'][39,j] == (1 if until == 44 else 2)


def test_bins_and_states_exclude_st_require_five_and_no_future():
    frame = _market(66)
    f = patterns.signals(patterns.features(frame))
    ok = r.eligible(f)
    assert not ok[f.name.str.contains('ST')].any()
    mapping = {f'sh60000{i}': ('大' if i < 5 else '小') for i in range(9)}
    bins = stock_bins(f, ok, mapping)
    day = f.date.max()
    small = bins.loc[(f.date == day) & f.code.isin(['sh600005','sh600006'])]
    assert (small.sector_ma == -1).all() and (small.relative >= 0).all()
    assert bins.loc[(f.date == day) & (f.code == 'sh600001'), 'sector_ma'].item() >= 0
    assert (r.day_states(f).zt.tail(10) == 1).all()
    assert r.day_states(f).iloc[:29].zt.isna().all()


def test_hit_only_knows_yesterday_and_both_sides_must_have_settled():
    n = 70
    states = pd.DataFrame(np.ones((n,len(r.STATES))), columns=r.STATES, index=trading_days(n))
    cols = r.columns()
    a = {k: np.full((n,len(cols)), np.nan, np.float32) for k in ('own','hold')}
    a['end'] = np.full(a['own'].shape, r.PENDING, np.int32)
    chosen = cols.index(('hit_first', '', 'hit', 'weak', -.07))
    base = cols.index(('all', '', 'hit', 'weak', -.07))
    a['own'][:,[chosen,base]] = [.02,.01]; a['hold'][:,[chosen,base]] = 1
    a['end'][:32,[chosen,base]] = 40
    a['end'][1,base] = 60
    p = r.Picker(states,a)
    before = p.choose(60, True, (True,))[1]
    row = before['hit_first',''][0]
    assert row['days'] == 30 and row['sure'] is False
    assert states.index[0] not in row['similar'] and states.index[1] in row['similar']
    states.iloc[60:] = 999
    assert before == r.Picker(states,a).choose(60, True, (True,))[1]


def test_quarter_resume_matches_full_and_invalidates_revisions(monkeypatch,tmp_path):
    from datetime import date
    n = 73
    dates = trading_days(n,date(2020,12,31))
    states = pd.DataFrame(np.ones((n,len(r.STATES))), columns=r.STATES, index=dates)
    cols = r.columns()
    a = {k: np.full((n,len(cols)), np.nan, np.float32) for k in ('own','hold')}
    a['end'] = np.zeros(a['own'].shape,np.int32)
    a['count'] = np.ones(a['own'].shape,np.int32)
    j = cols.index(('hit_first', '', 'hit', 'weak', -.07))
    base = cols.index(('all', '', 'hit', 'weak', -.07))
    a['own'][:,[j,base]] = [.02,.01]
    p = r.Picker(states,a)
    expected = r.walk(p)
    assert len(expected) and dates[-1][5:7] == '04'
    early = r.Picker(states[:-3],{k:v[:-3] for k,v in a.items()})
    r.walk(early,cache=tmp_path)
    calls = []
    choose = p.choose
    monkeypatch.setattr(p,'choose',lambda d: calls.append(d) or choose(d))
    np.testing.assert_array_equal(r.walk(p,cache=tmp_path),expected)
    assert calls == [i for i,day in enumerate(dates) if day[5:7]=='04']
    calls.clear()
    np.testing.assert_array_equal(r.walk(p,cache=tmp_path),expected)
    assert calls == []
    # 当天打板用前一日盘面匹配，首个可用信号下标为 1。
    a['own'][1,j] = -.5
    actual = r.walk(p,cache=tmp_path)
    assert calls == list(range(1,n))
    np.testing.assert_array_equal(actual,r.walk(p))
    assert not np.array_equal(actual,expected)


def test_rebuild_gate_trade_days(monkeypatch,tmp_path):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    dates = trading_days(8)
    assert r.stale(dates[-1], dates)
    (tmp_path/r.CACHE).write_text(json.dumps({'through': dates[1]}))
    for name in ('regime.npz', 'regime-stage.npz', 'regime-groups-stage.npz'):
        (tmp_path/name).write_bytes(b'interrupted')
    assert not r.stale(dates[6],dates) and r.stale(dates[7],dates)
    assert not list(tmp_path.glob('*.npz'))


def test_sector_conditions_label_current_classification():
    from ashare.regime_groups import CONDITIONS
    for key in ('sector_boards','sector_ma','relative'):
        assert '事后描述' in CONDITIONS[key][0]
