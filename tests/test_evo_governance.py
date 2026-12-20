"""合成封存记录，日期与指标均不取自真实账户。"""
from copy import deepcopy

import pytest

from ashare.evo_governance import assess, criteria, select


DAY = '2026-05-01'


def _metrics(start, end, n, net=3):
    return dict(start=start, end=end, n=n, net=net, base=1, market=2, drawdown=4, stress=1)


def _record(version='v1'):
    return dict(spec=dict(id='demo', name='合成策略', reason='对照', rule={'window': 5}),
                version=version, registered='2026-03-31', owner='Owner', criteria=criteria(),
                history=_metrics('2026-01-01', '2026-02-28', 60),
                holdout=_metrics('2026-03-01', '2026-03-31', 20),
                forward=[_metrics('2026-04-01', '2026-04-30', 20)],
                review=dict(reviewer='复核人', version=version, passed=True, at=DAY, reason='证据一致'),
                limited=True, active=True, paused=False, retired=False)


def test_stages_and_authorizations_are_recomputed_without_mutation():
    record = _record()
    original = deepcopy(record)
    assert assess(record, DAY)['level'] == 6
    assert record == original
    for changes, level in [({'spec': {}}, 0), ({'history': None}, 1), ({'holdout': None}, 2),
                           ({'forward': []}, 3), ({'review': None}, 4), ({'limited': False}, 4),
                           ({'limited': 'true'}, 4), ({'active': False}, 5), ({'active': 1}, 5),
                           ({'paused': True}, 7), ({'retired': True, 'paused': True}, 8)]:
        verdict = assess(dict(record, level=6, **changes), DAY)
        assert verdict['level'] == level and verdict['reason']
    record['criteria']['forward_n'] = 1
    assert assess(record, DAY)['level'] == 0
    assert criteria() == original['criteria']


@pytest.mark.parametrize('stage,change,level', [
    ('history', dict(n=59), 1), ('history', dict(net=0, market=-2, base=-1), 1),
    ('history', dict(drawdown=10.01), 1), ('history', dict(base=3), 1),
    ('holdout', dict(n=19), 2), ('holdout', dict(net=2), 2), ('holdout', dict(stress=0), 2),
    ('holdout', dict(start='2026-02-28'), 2), ('holdout', dict(end='2026-04-01'), 2),
    ('forward', dict(n=19), 3), ('forward', dict(n=True), 3), ('forward', dict(net=None), 3),
    ('forward', dict(market=float('nan')), 3), ('forward', dict(stress=float('inf')), 3),
    ('forward', dict(start='2026-03-31'), 3), ('forward', dict(end='2026-05-02'), 3),
    ('forward', dict(end='2026-04-31'), 3), ('forward', dict(drawdown=-1), 3),
])
def test_bad_or_insufficient_evidence_stops_at_affected_gate(stage, change, level):
    record = _record()
    row = record[stage][0] if stage == 'forward' else record[stage]
    row.update(change)
    assert assess(record, DAY)['level'] == level


def test_forward_weighting_overlap_and_recent_regression():
    record = _record()
    first = _metrics('2026-04-01', '2026-04-20', 15, 7)
    last = dict(_metrics('2026-04-21', '2026-04-30', 5), base=2, market=1, stress=2, drawdown=10)
    record['forward'] = [first, last]
    verdict = assess(record, DAY)
    assert verdict['level'] == 6
    assert verdict['forward'] == dict(n=20, net=6, base=1.25, market=1.75, drawdown=10,
                                      stress=1.25, start='2026-04-01', end='2026-04-30')
    last['net'] = -1
    verdict = assess(record, DAY)
    assert verdict['forward']['net'] == 5 and verdict['level'] == 3
    assert '最新' in verdict['reason']
    last.update(net=3, start='2026-04-20')
    assert assess(record, DAY)['forward']['n'] == 0
    assert assess(record, DAY)['level'] == 3


@pytest.mark.parametrize('changes', [dict(reviewer=' ＯＷＮＥＲ '), dict(reviewer=' '), dict(reason=''),
                                     dict(passed=1), dict(passed=False), dict(version='old'),
                                     dict(at='2026-04-29'), dict(at='2026-05-02')])
def test_review_must_be_independent_current_and_explicit(changes):
    record = _record()
    record['review'].update(changes)
    verdict = assess(record, DAY)
    assert verdict['level'] == 4 and not verdict['reviewed']


def test_selection_prioritizes_recent_edge_and_skips_shared_risk_and_disabled_versions():
    records = []
    for version, groups, net in [('a', ['电子', '芯片'], 5), ('b', ['电子'], 6), ('c', ['银行'], 4)]:
        record = _record(version)
        record['forward'] = [_metrics('2026-04-01', '2026-04-20', 20, 12 if version == 'a' else 3),
                             _metrics('2026-04-21', '2026-04-30', 5, net)]
        records.append(dict(record, level=assess(record, DAY)['level'], environments=['趋势'], groups=groups))
    assert select(records, ['趋势'], True) == []
    assert select(records, ['震荡'], False) == []
    assert select(records + records, ['趋势'], False) == ['b', 'c']
    records[1]['paused'] = True
    records[2]['level'] = 5
    assert select(records, ['趋势'], False) == ['a']
    records[0]['forward'][-1]['net'] = -1
    assert select(records, ['趋势'], False) == []
