from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from ashare import evo_r18 as prev, evo_r20_minute as minute


def fixture_minutes():
    px = SimpleNamespace(days=['2024-01-02', '2024-01-03'], codes=['a', 'b', 'c'],
                         open=np.full((2, 3), 1000), lu=np.full((2, 3), 1100), ld=np.full((2, 3), 900))
    signals = [prev.v.Signal(0, j, key, 1010, True, 500, False, True, False, 0)
               for j, key in enumerate(('E1', 'C2', 'N'))]
    rows = []
    for time, op, low, dip, other in [('开盘', 1000, 990, 1000, 1000), ('0935', 1012, 1009, 1010, 0),
                                      ('0940', 1012, 1010, 0, 0), ('0945', 0, 0, 0, 0),
                                      ('1000', 1004, 1001, 1004, 1004)]:
        for s in signals:
            rows.append(dict(time=time, signal=px.days[0], day=px.days[1], key=s.key, code=px.codes[s.j],
                             op=op, low=low, eligible=True, limit=s.limit, price=dip if s.key == 'C2' else other))
    return px, signals, pd.DataFrame(rows)


def test_routes_use_current_time_and_original_limit():
    px, signals, frame = fixture_minutes()
    cases = {(time, policy): [quotes[s] for s in signals] for time, policy, quotes in minute.scenarios(px, signals, frame)}
    assert len(cases) == 17
    assert cases['开盘', minute.OPEN] == [1000] * 3
    assert cases['0935', minute.LATE] == [0, 1010, 0]
    assert cases['0935', minute.PREPLACED] == [1000, 1000, 0]
    assert cases['0935', minute.WAIT_TREND] == [1010, 1010, 0]
    assert cases['0935', minute.WAIT_BOTH] == [1010] * 3
    for time in ['0940', '0945']:
        assert cases[time, minute.WAIT_BOTH] == [0] * 3
    assert cases['1000', minute.WAIT_BOTH] == [1004] * 3
    assert cases['1000', minute.PREPLACED] == [1000, 1000, 1004]


@pytest.mark.parametrize('change', ['missing', 'duplicate', 'price'])
def test_ten_oclock_quotes_checked(change):
    px, signals, frame = fixture_minutes()
    if change == 'missing':
        frame = frame.iloc[:-1]
    elif change == 'duplicate':
        frame = pd.concat([frame, frame.tail(1)])
    else:
        frame.loc[frame.index[-1], 'price'] = 0
    with pytest.raises(AssertionError):
        list(minute.scenarios(px, signals, frame))


@pytest.mark.parametrize('change,count', [({}, 3), ({'cagr': 5}, 2), ({'drawdown': 5.25001}, 2),
                                         ({'issue': '未结'}, 2), ({'pause': '2024-01-03'}, 2)])
def test_delay_thresholds_and_extension(change, count):
    rows = [dict(time=time, policy=minute.LATE, cagr=5.0001, drawdown=5.25, pause='', issue='')
            for time in minute.DELAY_TIMES]
    rows[0].update(change)
    rows[-1]['cagr'] = -1
    rows.append(dict(rows[0], policy=minute.PREPLACED, cagr=20))
    result = minute.delay_summary('候选', rows)
    assert result['pass_count'] == count and result['all_pass'] == (count == 3)
    assert result['cagr_0935'] == rows[0]['cagr'] and result['cagr_0945'] == 5.0001


def test_r19_controls_compare_order_sequence_and_all_overlapping_policies(tmp_path):
    px, signals, frame = fixture_minutes()
    records = [dict(mode='密集择强', time=t, policy=p, qty=100, code=code)
               for t, p, _ in minute.scenarios(px, signals, frame) for code in ['a', 'b']]
    old = [row for row in records if row['time'] != '1000' and row['policy'] != minute.WAIT_BOTH]
    pd.DataFrame(old).to_csv(tmp_path / '固定委托.csv', index=False)
    minute.verify_controls(tmp_path, {'固定委托': records}, ['密集择强'])
    pair = [i for i, row in enumerate(records) if row['time'] == '0945' and row['policy'] == minute.WAIT_TREND]
    first, second = pair
    records[first], records[second] = records[second], records[first]
    with pytest.raises(AssertionError):
        minute.verify_controls(tmp_path, {'固定委托': records}, ['密集择强'])
