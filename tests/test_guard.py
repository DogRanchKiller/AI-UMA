import json
from datetime import datetime

import pytest

from ashare import guard, minute, paths


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    root = tmp_path/'minute/2026-12-17'
    (root/'slots').mkdir(parents=True)
    (root/'radar').mkdir()
    (root/'plan.json').write_text(json.dumps(dict(day=root.name, codes=['a'])))
    (root/'radar-base.json').write_text(json.dumps(dict(day=root.name, start=0, groups=[['b','c']])))
    return root


def slot(root, sub, hm, rows):
    target = root/sub/(hm.replace(':','')+'.json')
    target.write_text(json.dumps(dict(day=root.name, source='腾讯', minute=hm, rows=rows)))


def quote(hm):
    return dict(issues=[], collected_at=f'2026-12-17T{hm}:12+08:00',
                quote_at='20261217'+hm.replace(':','')+'10', name='测试', price=10, amount=1000, volume=1)


def test_core_loss_escalates_during_rotation_stale_alert(folder):
    slot(folder, 'slots', '09:30', {'a': quote('09:30')})
    for hm in ('09:30', '09:31'):
        slot(folder, 'radar', hm, {'b': quote(hm), 'c': dict(quote(hm), quote_at='20261217092958')})
    with pytest.raises(ValueError, match='轮巡部分报价无效.*过期报价'):
        guard.check(datetime.fromisoformat('2026-12-17T09:31:05+08:00'))
    with pytest.raises(ValueError, match='核心整档缺失'):
        guard.check(datetime.fromisoformat('2026-12-17T09:32:05+08:00'))
    records = [json.loads(line) for line in (folder/'guard.jsonl').read_bytes().splitlines()]
    assert [r['consecutive'] for r in records] == [1, 2]
    assert records[1]['固定']['valid'] == 0
    assert records[1]['轮巡']['causes'] == {'过期报价': 1}


def test_scattered_rotation_gap_waits_but_core_and_wider_gap_do_not(folder):
    group = [f'r{i}' for i in range(20)]
    (folder/'radar-base.json').write_text(json.dumps(dict(day=folder.name, start=0, groups=[group])))

    def run(i, broken, core=()):
        hm, now = minute.SLOTS[i], datetime.fromisoformat(f'2026-12-17T{minute.SLOTS[i+1]}:05+08:00')
        slot(folder, 'slots', hm, {'a': dict(quote(hm), issues=list(core))})
        slot(folder, 'radar', hm, {c: dict(quote(hm), issues=['停牌'] if c in group[:broken] else []) for c in group})
        guard.check(now)
    for i in range(14):
        run(i, 1)
    with pytest.raises(ValueError, match='轮巡缺1/20'):
        run(14, 1)
    with pytest.raises(ValueError, match='轮巡缺2/20'):
        run(15, 2)
    run(16, 0)
    run(17, 1)
    with pytest.raises(ValueError, match='核心'):
        run(18, 1, ['过期报价'])
    records = [json.loads(line) for line in (folder/'guard.jsonl').read_bytes().splitlines()]
    assert len(records) == 19 and records[0]['轮巡']['missing'] == ['r0']


def test_replay_validity_and_guard_record_are_independent_and_read_only(folder, monkeypatch):
    monkeypatch.setattr(minute, '_now', lambda: datetime.fromisoformat('2026-12-17T09:33:12+08:00'))
    (folder/'guard.jsonl').write_bytes(b'{broken}\n')
    (folder/'slots/0931.json').write_bytes(b'{}')
    slot(folder, 'slots', '09:32', {'a': quote('09:32')})
    slot(folder, 'radar', '09:30', {'b': dict(quote('09:30'), quote_at='20261217093014'),
                                    'c': dict(issues=['过期报价','停牌'])})
    slot(folder, 'radar', '09:31', {'b': quote('09:31'), 'c': dict(issues=[])})
    before = {p: p.read_bytes() for p in folder.rglob('*') if p.is_file()}
    result = guard.replay(folder)
    assert before == {p: p.read_bytes() for p in folder.rglob('*') if p.is_file()}
    assert result['slots'] == 3 and result['guard_missing'] == ['09:30','09:31','09:32']
    assert result['guard_invalid_records'] == 1
    fixed, rotation = result['groups'].values()
    assert (fixed['missing_slots'], fixed['invalid_slots'], fixed['valid'], fixed['expected']) == (['09:30'], ['09:31'], 1, 3)
    assert rotation['coverage'] == 1/6 and rotation['invalid'] == 5
    assert rotation['stale_slots'] == 1 and rotation['causes'] == {'过期报价':1,'停牌':1,'未来报价':1,'报价字段无效':1}
    with pytest.raises(ValueError, match='已结束'):
        guard.replay(folder, '09:33')


def test_wrong_plan_keeps_other_group_and_rotation_start(folder):
    (folder/'plan.json').write_bytes(b'{')
    (folder/'radar-base.json').write_text(json.dumps(dict(day=folder.name, start=1, groups=[['c']])))
    result = guard.replay(folder, '09:31')['groups']
    assert result['固定']['coverage'] is None and result['固定']['expected'] is None
    assert result['轮巡']['states'] == {'未排轮巡':1, '整档缺失':1}
    assert result['轮巡']['expected'] == 1
