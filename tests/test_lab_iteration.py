import json
from datetime import datetime

import pandas as pd
import pytest

from ashare.lab import iteration


DAYS = pd.bdate_range('2026-03-02', periods=14).strftime('%Y-%m-%d').tolist()


@pytest.fixture
def run(tmp_path, monkeypatch):
    def invoke(i, version='a', paired=(), ranking=(), panel=None, today=None):
        class Clock(datetime):
            @classmethod
            def now(cls, tz):
                return cls.fromisoformat((today or DAYS[i]) + 'T16:00:00').replace(tzinfo=tz)

        monkeypatch.setattr(iteration, 'datetime', Clock)
        stage = {'paired': list(paired), 'ranking': [{'code': c} for c in ranking]}
        ctx = {'day': DAYS[i], 'calendar': DAYS[:i + 1], 'version': version, 'out': tmp_path,
               'panel': panel, 'results': {'6': stage}}
        report = iteration.run(ctx)
        json.dumps(report, allow_nan=False)
        return report['metrics']

    return invoke


def _book(tmp_path):
    return json.loads((tmp_path / 'versions' / 'registry.json').read_text(encoding='utf-8'))


def _pair(i, model, base=1., end=9):
    return {'date': DAYS[i], 'end': DAYS[end], 'model': model, 'base': base}


def test_versions_compare_only_common_mature_pairs_and_replay_cannot_register(run, tmp_path):
    old = [_pair(0, 1), _pair(1, 10), _pair(2, 20), _pair(3, 30)]
    assert run(9, paired=old)['history']['days'] == 4
    run(9)  # 空结果不抹除上次可核对的历史
    new = [_pair(0, 4), _pair(0, 4), _pair(1, 5, base=2), _pair(2, 2, end=10),
           _pair(3, 10, end=11), _pair(4, float('nan')), _pair(5, None)]
    b = run(10, 'b', new)
    assert b['previous'] == 'a' and b['registered'] == DAYS[10]
    assert b['history']['days'] == 3 and b['forward']['days'] == 0
    assert b['comparison']['days'] == 1 and b['comparison']['excluded'] == 2
    assert b['comparison']['excess_pp'] == 3
    state = _book(tmp_path)
    replay = run(8, 'backtest', [_pair(0, 100, end=7)])
    assert replay['replay'] and replay['previous'] is None and replay['registered'] is None
    assert run(9, 'a', [_pair(0, 50)])['replay']
    after = _book(tmp_path)
    assert after['versions'] == state['versions'] and after['latest'] == DAYS[10]
    assert len(after['runs']) == 5


def _batch(end=None):
    return pd.DataFrame({'date': DAYS[1], 'code': ['A', 'B', 'C', 'D'], 'r1': 1., 'r20': 1.,
                         'r5': [1., 5., 5., 100.], 'vx': [1., 1., 1., float('inf')],
                         'y5': [3., 1., 10., 30.] if end else float('nan'), 'end5': end})


def test_freeze_same_day_rerun_and_settle_original_groups_only_once(run, tmp_path):
    run(0)
    assert run(1, ranking=['A'], panel=_batch())['pending'] == 1
    assert run(1, ranking=['C'], panel=_batch())['pending'] == 1
    batch = _batch(DAYS[7])
    assert run(9, panel=batch)['forward']['days'] == 0  # 已有收益，仍须等完整顺延期
    incomplete = batch.copy()
    incomplete.loc[1, 'end5'] = None
    assert run(10, panel=incomplete)['pending'] == 1
    stats = run(10, paired=[_pair(1, 99)], panel=batch)
    assert stats['forward']['days'] == 1 and stats['forward']['excess_pp'] == 2
    assert stats['pending'] == 0 and stats['gate']['verdict'] == '观察不足'
    lock = _book(tmp_path)['versions']['a']['forward'][DAYS[1]]['lock']
    assert lock['model'] == ['A'] and lock['base'] == ['B']
    batch.loc[0, 'y5'] = -10
    assert run(11, panel=batch)['forward'] == stats['forward']
    assert run(11, 'b', paired=[_pair(1, 99)])['forward']['days'] == 0


def test_old_data_cannot_create_forward_observations(run):
    registered = run(0, today=DAYS[2])
    assert registered['registered'] == DAYS[2]
    assert run(1, ranking=['A'], panel=_batch(), today=DAYS[2])['pending'] == 0
    assert run(2, ranking=['A'], panel=_batch())['pending'] == 0
    assert run(3, ranking=['A'], panel=_batch(), today=DAYS[4])['pending'] == 0
    stats = run(12, paired=[_pair(3, 20, end=12)])
    assert stats['history']['days'] == 1 and stats['forward']['excess_pp'] is None


def test_upgrade_keeps_open_observations_in_their_original_version(run, tmp_path):
    run(0)
    run(1, ranking=['A'], panel=_batch())
    result = run(10, 'b', panel=_batch(DAYS[7]))
    assert result['forward']['days'] == 0
    versions = _book(tmp_path)['versions']
    assert versions['a']['forward'][DAYS[1]]['model'] == 3
    assert not versions['a']['pending']


@pytest.mark.parametrize('wins,loss,expected', [
    (11, -1, '保留观察'), (9, -1, '建议淘汰'), (11, -10, '证据不一致，继续观察'),
])
def test_gate_skips_overlapping_periods_and_needs_average_and_majority(wins, loss, expected):
    days = pd.bdate_range('2025-01-01', periods=140).strftime('%Y-%m-%d').tolist()
    rows = {days[i * 7]: {'model': 1 if i < wins else loss, 'base': 0, 'end': days[i * 7 + 6]}
            for i in range(20)}
    rows[days[6]] = {'model': 1000, 'base': 0, 'end': days[12]}
    assert iteration._gate(rows)['verdict'] == expected
    del rows[days[133]]
    assert iteration._gate(rows)['verdict'] == '观察不足'
