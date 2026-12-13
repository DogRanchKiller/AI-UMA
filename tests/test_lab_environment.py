import json

import pandas as pd
import pytest

from ashare.lab.environment import run


CAL = pd.bdate_range('2025-01-02', periods=45).strftime('%Y-%m-%d').tolist()


def _row(i, code, close, r1, y5=None, r5=1, end=6):
    return dict(date=CAL[i], code=code, close=close, r1=r1, r5=r5, ma20=10, high20=12,
                y5=float('nan') if y5 is None else y5, end5=CAL[i + end] if end else None)


def _ctx(rows, day=44):
    return {'panel': pd.DataFrame(rows), 'calendar': CAL[:day + 1], 'day': CAL[day]}


def test_states_use_all_quotes_including_unsettled_and_flat():
    rows = []
    for i, (above, direction) in enumerate([(3, 1), (3, -1), (2, 1), (2, -1), (3, 0)]):
        for code in range(5):
            rows.append(_row(i, code, 11 if code < above else 10, direction, end=None))
    ctx = _ctx(rows, day=4)
    result = run(ctx)
    assert result['states'] == dict(zip(CAL, ['高位走强', '高位回落', '低位回升', '低位走弱', '分化']))
    assert result['metrics']['mature_days'] == 0
    assert not result['metrics']['groups']
    ctx['panel']['y5'] = 100
    ctx['panel']['end5'] = CAL[4]
    assert run(ctx)['states'] == result['states']


def test_equal_weight_dates_exclude_unavailable_and_partly_mature_days():
    rows = [
        _row(0, 1, 13, 1, 6, end=9), _row(0, 2, 12, 1, 0, r5=-1),
        _row(1, 1, 13, 1, -2), _row(1, 2, 13, 1, -4), _row(1, 3, 11, 1, 0, r5=0),
        _row(2, 1, 13, 1), _row(2, 2, 13, 1, 100, end=None), _row(2, 3, 11, 1, 20),
        _row(3, 1, 13, 1, 100, end=10), _row(3, 2, 11, 1, -20),
        _row(4, 1, 13, 1, 100), _row(4, 2, 11, 1, -100),
    ]
    ctx = _ctx(rows, day=12)
    original = ctx['panel'].copy()
    result = run(ctx)
    pd.testing.assert_frame_equal(ctx['panel'], original)
    assert result['metrics']['mature_days'] == 4
    assert CAL[4] in result['states']
    group = result['metrics']['groups']['高位走强']
    assert group['突破'] == dict(days=2, signals=6, trades=3, net_pct=1.5, market_pct=.5,
                               excess_pp=1., median_pp=1., verdict='样本少')
    assert group['回调']['signals'] == 1
    assert group['回调']['excess_pp'] == -3
    assert group['修复']['excess_pp'] is None
    assert group['修复']['verdict'] == '无配对'
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize('gains,market,verdict', [
    ([2] * 30, 0, '样本内占优'),
    ([2] * 30, 3, '未跑赢'),
    ([-1] * 30, -2, '跑赢但未盈利'),
    ([1] * 20 + [7] * 10, 2, '均值占优，中位数未占优'),
])
def test_repair_needs_absolute_and_relative_performance(gains, market, verdict):
    rows = []
    for i, gain in enumerate(gains):
        rows.extend([_row(i, 1, 9, 1, gain), _row(i, 2, 9, 1, gain),
                     _row(i, 3, 10, 1, market), _row(i, 4, 9, 0, market)])
    group = run(_ctx(rows))['metrics']['groups']['低位回升']
    assert group['修复']['days'] == 30
    assert group['修复']['trades'] == 60
    assert group['修复']['verdict'] == verdict


def test_empty_panel():
    report = run(_ctx([]))
    assert report['states'] == {}
    assert '缺少' in report['summary']
    json.dumps(report, allow_nan=False)
