import json

import pandas as pd
import pytest

from ashare.lab import strategies


DAY = '2026-12-11'


def _row(date, code, **values):
    row = dict(date=date, code=code, close=10., high20=10., ma20=10., ma60=10.,
               r1=0., r5=0., r60=0., is_limit=False)
    for h in (1, 3, 5, 20, 60):
        row[f'y{h}'] = float('nan')
        row[f'end{h}'] = None
    return {**row, **values}


def _run(rows):
    panel = pd.DataFrame(rows)
    before = panel.copy()
    result = strategies.run({'day': DAY, 'panel': panel})
    pd.testing.assert_frame_equal(panel, before)
    json.dumps(result, allow_nan=False)
    return result


def test_same_day_matched_means_and_no_replacement_after_unavailable_exit():
    a, b, c = '2026-11-18', '2026-11-19', '2026-11-20'
    rows = [
        _row(a, '000001', close=12, y3=10, end3='2026-11-24'),
        _row(a, '000002', close=11, y3=2, end3='2026-11-24'),
        _row(a, '000003', y3=1, end3='2026-11-24'),
        _row(b, '000001', close=13),
        _row(b, '000002', close=11, y3=-4, end3='2026-11-25'),
        _row(b, '000003', y3=0, end3='2026-11-25'),
        _row(b, '000004', y3=4, end3='2026-11-25'),
        _row(c, '000001', close=11, y3=40, end3='2026-11-26'),  # 当天无对照
    ]
    result = _run(rows)
    m = result['metrics']['突破']['periods']['3']
    assert (m['days'], m['signals'], m['controls'], m['unknown']) == (2, 3, 3, 1)
    assert (m['net_pct'], m['control_pct'], m['spread_pp']) == (1, 1.5, -0.5)
    assert m['daily_p10_pct'] == pytest.approx(-3)
    assert (m['pick_days'], m['pick_net_pct'], m['pick_spread_pp']) == (1, 10, 9)
    assert result['candidates'] == []
    assert result['metrics']['突破']['today'] is None


def test_fixed_candidates_use_only_close_features_and_strict_thresholds():
    rows = [
        _row('2026-12-10', '000001', close=18),
        _row(DAY, '000002', close=11, is_limit=True, r5=10),
        _row(DAY, '000003', close=12),
        _row(DAY, '000004', close=12),  # 突破同分
        _row(DAY, '000005', close=9, r1=1),
        _row(DAY, '000006', close=11, high20=12, r5=-2),
        _row(DAY, '000007', close=11, high20=12, ma60=9, r60=7),
        _row(DAY, '000008', r5=-7, r1=5, r60=9),  # 收盘恰等于均线和前高
        _row('2026-12-14', '000009', close=17),
    ]
    result = _run(rows)
    assert [(c['code'], c['strategy'], c['horizon']) for c in result['candidates']] == [
        ('000002', '涨停延续', 1), ('000003', '突破', 3), ('000005', '修复', 5),
        ('000006', '回调', 20), ('000007', '较长趋势', 60),
    ]
    assert result['metrics']['突破']['today'] == 3
    assert all(set(c) == {'code', 'strategy', 'horizon', 'reason'} for c in result['candidates'])
    for row in rows:
        row.update(y3=99, end3='2026-12-17', y5=-75, end5='2026-12-21')
    assert _run(rows) == result


def test_period_specific_availability_and_no_false_zero():
    a = '2026-09-11'
    rows = [
        _row(a, '000001', close=11, ma60=9, r60=2, y20=1, end20='2026-10-20', y60=9, end60=DAY),
        _row(a, '000002', y20=8, end20=None, y60=3, end60=DAY),
        _row(a, '000003', y60=-10, end60='2026-12-14'),
    ]
    periods = _run(rows)['metrics']['较长趋势']['periods']
    assert periods['60']['spread_pp'] == 6
    assert periods['20']['days'] == 0
    assert periods['20']['spread_pp'] is None
    assert _run([])['candidates'] == []
