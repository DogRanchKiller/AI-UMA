import json
import sys
from types import SimpleNamespace
from datetime import datetime, timezone

import pytest

from ashare import duty, guard, minute, paths


def test_conflict_keeps_original_result(tmp_path,monkeypatch):
    def busy(*args):
        raise BlockingIOError
    monkeypatch.setitem(sys.modules,'fcntl',SimpleNamespace(LOCK_EX=2,LOCK_NB=4,flock=busy))
    monkeypatch.setattr(paths,'HOME',tmp_path)
    monkeypatch.setattr(paths,'DATA',tmp_path/'data')
    folder = paths.DATA/'automation/2026-12-16'
    folder.mkdir(parents=True)
    result = folder/'1540-close.json'
    result.write_bytes(b'{"code":0}')
    assert duty.launch('close',at('15:40')) == 1
    assert result.read_bytes() == b'{"code":0}'
    assert json.loads(next(folder.glob('1540-close.conflict-*.json')).read_bytes())['reason']=='lock_busy'


def at(hm,day='2026-12-16'):
    return datetime.fromisoformat(day+'T'+hm+':36+08:00')


def quote(hm, issues=()):
    return dict(issues=list(issues), collected_at=at(hm).isoformat(), quote_at=at(hm).strftime('%Y%m%d%H%M%S'),
                name='测试', price=10, volume=100, amount=100000)


def test_schedule_clock_lunch_and_simultaneous_jobs():
    assert duty.due(at('09:26','2027-01-04')) == ['auction']
    with pytest.warns(RuntimeWarning,match='2028'):
        assert duty.due(at('09:26','2028-01-03')) == []
    with pytest.raises(ValueError,match='北京时间'):
        duty.due(at('09:30').astimezone(timezone.utc))
    times = [f'{i//60:02d}:{i%60:02d}' for i in range(1440)]
    assert [hm for hm in times if 'capture' in duty.due(at(hm))] == list(minute.SLOTS)
    assert duty.due(at('11:31'),True) == ['guard'] and duty.due(at('12:01'),True) == []
    assert duty.due(at('15:01'),True) == ['guard'] and duty.due(at('15:02'),True) == []
    assert set(duty.due(at('18:30'))) == {'check','A2'}
    assert duty.due(at('18:15','2026-12-18')) == ['cold']
    assert duty.due(at('10:30','2026-12-19')) == ['methods']
    assert duty.due(at('09:30','2026-10-01')) == []


def test_guard_never_fills_old_or_repeats_present_slot(tmp_path,monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path)
    root = tmp_path/'minute/2026-12-16'
    (root/'slots').mkdir(parents=True)
    (root/'plan.json').write_text(json.dumps(dict(day=root.name,codes=['a','b'])))
    calls = []
    monkeypatch.setattr(guard,'_restart',calls.append)
    (root/'slots/0931.json').write_text(json.dumps(dict(day=root.name,minute='09:31',source='腾讯',rows={'a':quote('09:31')})))
    with pytest.raises(ValueError,match='09:30'):
        guard.check(at('09:31'))
    guard.check(at('09:31'))
    guard.check(at('09:32'))
    guard.check(at('09:32'))
    guard.check(at('12:01'))
    guard.check(at('13:00'))
    guard.check(at('13:00'))
    with pytest.raises(ValueError,match='15:00'):
        guard.check(at('15:01'))
    assert calls == ['09:32','13:00']
    rows = [json.loads(line) for line in (root/'guard.jsonl').read_bytes().splitlines()]
    assert len(rows) == 3 and rows[1]['固定']['missing'] == ['b']
    assert not (root/'slots/0930.json').exists()


def test_guard_reports_future_quotes_without_accepting_them(tmp_path,monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path)
    root = tmp_path/'minute/2026-12-16'
    (root/'slots').mkdir(parents=True)
    (root/'plan.json').write_text(json.dumps(dict(day=root.name,codes=['a','b','c'])))
    rows = {'a':dict(issues=['未来报价']),'b':dict(issues=['过期报价']),'c':quote('11:30')}
    slot = root/'slots/1130.json'
    slot.write_text(json.dumps(dict(day=root.name,minute='11:30',source='腾讯',rows=rows)))
    with pytest.raises(ValueError,match='固定缺2/3.*1 条报价时间领先.*校时'):
        guard.check(at('11:31'))
    log = json.loads((root/'guard.jsonl').read_bytes())
    assert log['固定']['missing'] == ['a','b']
    assert '过期报价 1 条' in log['固定']['reason']
    assert json.loads(slot.read_bytes())['rows'] == rows


def test_guard_reports_stale_then_records_recovery(tmp_path,monkeypatch):
    monkeypatch.setattr(paths,'DATA',tmp_path)
    root = tmp_path/'minute/2026-12-16'
    (root/'slots').mkdir(parents=True)
    (root/'plan.json').write_text(json.dumps(dict(day=root.name,codes=['a','b'])))
    for hm,issues in [('13:44',['过期报价']),('13:45',[])]:
        rows = {'a':quote(hm, issues),'b':quote(hm)}
        (root/'slots'/(hm.replace(':','')+'.json')).write_text(json.dumps(dict(day=root.name,minute=hm,source='腾讯',rows=rows)))
    with pytest.raises(ValueError,match='固定缺1/2（过期报价 1 条）'):
        guard.check(at('13:45'))
    guard.check(at('13:46').replace(second=10))
    status = json.loads((tmp_path/'status.json').read_bytes())['分钟值守']
    assert status['result'] == 'ok' and '13:45 本档报价已恢复' in status['msg']
    assert [json.loads(line)['consecutive'] for line in (root/'guard.jsonl').read_bytes().splitlines()] == [1,0]
