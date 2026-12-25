from datetime import datetime, timedelta
import json
import sys

import pytest

from ashare import paths, resource_guard as guard


SAMPLE = dict(available=6210,total=7600,swap=2048,swap_free=2048,disk_free=12000,rss=150,load=1.1,cpus=4)


def test_physical_admission_and_recovery(monkeypatch,tmp_path):
    need = guard._requirement('model',{},SAMPLE)
    assert need == 4864
    assert guard._requirement('model',{'peak_mib':5500},SAMPLE) == 6118
    assert guard._requirement('model',{'peak_mib':8000},SAMPLE) < SAMPLE['total']
    assert not guard.pressure(dict(SAMPLE,available=200))[0]
    assert not guard.pressure(dict(SAMPLE,disk_free=1000))[0]
    monkeypatch.setattr(paths,'DATA',tmp_path)
    monkeypatch.setattr(guard.os,'getuid',lambda:99999999,raising=False)
    sample = dict(SAMPLE,available=100)
    monkeypatch.setattr(guard,'snapshot',lambda:sample.copy())
    now = datetime(2026,12,23,18,2)
    assert not guard.monitor(now)[0]
    sample.update(SAMPLE)
    assert guard.monitor(now+timedelta(minutes=5))[0]
    folder = tmp_path/'automation/resources'
    assert json.loads((folder/'latest.json').read_bytes())['ok']
    assert len((folder/'20261223.jsonl').read_bytes().splitlines()) == 2


@pytest.mark.skipif(sys.platform!='linux',reason='Linux flock 与进程峰值')
def test_linux_lock_defer_and_unlock(monkeypatch,tmp_path):
    import fcntl
    monkeypatch.setattr(paths,'HOME',tmp_path)
    monkeypatch.setattr(paths,'DATA',tmp_path/'data')
    (tmp_path/'formal_enabled').touch()
    monkeypatch.setattr(guard,'snapshot',lambda:SAMPLE.copy())
    clock = [0]
    monkeypatch.setattr(guard.time,'monotonic',lambda:clock[0])
    monkeypatch.setattr(guard.time,'sleep',lambda _:clock.__setitem__(0,clock[0]+181))
    with guard.heavy('model'):
        with (tmp_path/'heavy.lock').open('a') as lock, pytest.raises(BlockingIOError):
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        with pytest.raises(TimeoutError):
            with guard.heavy('forward'):
                pytest.fail('模型占用时不准并发')
    with pytest.raises(ValueError):
        with guard.heavy('regime'):
            raise ValueError('未完成')
    with guard.heavy('forward'):
        pass
    folder = paths.DATA/'automation/resources'
    assert not (folder/'regime.json').exists()
    assert json.loads((folder/'model.json').read_bytes())['peak_mib'] > 0
    assert {json.loads(p.read_bytes())['status'] for p in folder.glob('2*-*.json')} == {'done','failed','deferred'}
