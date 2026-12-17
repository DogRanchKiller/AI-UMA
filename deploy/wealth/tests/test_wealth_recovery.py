import errno
import gzip
from hashlib import sha256
import json
import shutil

import pytest

from ashare import wealth_book, wealth_tasks
from scripts import release, wealth_recovery as recovery


def test_portable_market(tmp_path):
    data = tmp_path/'data'
    archives = data/'acceptance/wealth/W02/v1'
    day = '2026-12-17'
    (archives/day).mkdir(parents=True)
    slot = data/'minute'/day/'slots/0930.json'
    slot.parent.mkdir(parents=True)
    slot.write_bytes(b'{}')
    basket = data/'acceptance/wealth/R04'/day/'baskets.json'
    basket.parent.mkdir(parents=True)
    basket.write_bytes(b'{}')
    (data/'site_key.json').write_bytes(b'{}')
    report = dict(day=day, stage='am', mode='live', receipt='sample', inputs={},
                  files={'slots/0930.json':release.digest(slot)})
    raw = json.dumps(report).encode()
    (archives/day/f'am-{sha256(raw).hexdigest()}.json.gz').write_bytes(gzip.compress(raw))
    copy = recovery.freeze(archives, tmp_path/'snapshot')
    assert (copy.parents[1]/'R04'/day/'baskets.json').read_bytes()==b'{}'
    assert not (copy.parents[3]/'site_key.json').exists()
    slot.write_bytes(b'changed')
    assert (copy.parents[3]/'minute'/day/'slots/0930.json').read_bytes()==b'{}'
    with pytest.raises(ValueError, match='摘要不符'):
        recovery.freeze(archives, tmp_path/'bad')
    assert not (tmp_path/'bad').exists()


def test_checkpoint_requires_asset_inputs(tmp_path):
    account = 'sample-assets'
    wealth_book.confirm(tmp_path,account,dict(kind='open',account=account,source='manual',confirmed=True,
                                             id='opening',at='2026-12-16T10:00:00',cash=2000000))
    release.write(tmp_path/'office.json',dict(gaps=1,unanswered=0,batch='day1'))
    recovery.step(tmp_path)
    pack = {'benchmark':'H00300'}
    report = {'source':release.key(pack)}
    reports = tmp_path/'reports/assets'
    reports.mkdir(parents=True)
    release.write(reports/(release.key(report)+'.json'), report)
    with pytest.raises(ValueError,match='复算资料缺失'):
        recovery.checkpoint(tmp_path,account)
    source = tmp_path/'sealed/assets'/(report['source']+'.json')
    source.parent.mkdir(parents=True)
    release.write(source,pack)
    assert source.relative_to(tmp_path).as_posix() in recovery.checkpoint(tmp_path,account)['files']
    release.write(source,{})
    with pytest.raises(ValueError,match='摘要不符'):
        recovery.checkpoint(tmp_path,account)


def test_local_history_and_deleted_task_stay_out_of_restore(tmp_path):
    base, source, restored = [tmp_path/name for name in ('base','source','restored')]
    account = 'sample-restore'
    wealth_book.confirm(base, account, dict(kind='open', account=account, source='manual', confirmed=True,
                                            id='opening', at='2026-12-16T10:00:00', cash=2000000))
    data = dict(gaps=0, unanswered=0, batch='day1', summary={'a':['甲','汽车',1,0]})
    path = 'trial-state.json'
    office = wealth_tasks.Office(base/path, data, history=True)
    office.dispatch(dict(op='ask', question='跟踪汽车'))
    office.dispatch(dict(op='remember', value='隔离样例', page='首页'))
    office.dispatch(dict(op='暂停记忆', key='m2'))
    assert office.state['memories']['m2']['status']=='待确认'
    first = release.key(recovery.checkpoint(base, account))
    shutil.copytree(base, source)
    office = wealth_tasks.Office(source/path, data, history=True)
    office.dispatch(dict(op='删除任务', key='watch-汽车'))
    assert '汽车' not in (source/path).read_text(encoding='utf8')
    last = release.key(recovery.checkpoint(source, account))
    recovery.recover(base, source, restored, account, first, last)
    assert not list(restored.glob('*.chat.json'))
    assert not release.read(restored/path)['memories'] and not release.read(restored/path)['tasks']
    office.state['log'][0]['removed'] = '0'*64
    office.save('测试','篡改原摘要')
    with pytest.raises(ValueError, match='任务日志分叉'):
        recovery.recover(base, source, tmp_path/'new', account, first, release.key(recovery.checkpoint(source, account)))


def test_recover_after_disk_full(tmp_path, monkeypatch):
    base, remote, restored = [tmp_path/name for name in ('base','remote','restored')]
    name = 'sample-restore'
    opening = dict(kind='open', account=name, source='manual', confirmed=True,
                   id='opening', at='2026-12-16T10:00:00', cash=2000000)
    wealth_book.confirm(base, name, opening)
    release.write(base/'office.json', dict(gaps=1, unanswered=0, batch='day1'))
    assert recovery.step(base)
    (base/'sealed').mkdir()
    release.write(base/'sealed/day1.json', dict(day=1))
    first = release.key(recovery.checkpoint(base, name))
    shutil.copytree(base, remote)
    wealth_book.confirm(remote, name, dict(opening, id='buy', at='2026-12-17T10:00:00',
                       kind='order', code='sh600001', side='buy', price=10000, qty=100, fee=500))
    release.write(remote/'office.json', dict(gaps=0, unanswered=0, batch='day2'))
    (remote/'quotes.js').write_bytes(b'[]')
    (remote/'close-research').mkdir()
    release.write(remote/'close-research/2026-12-16.json', dict(day='2026-12-16'))
    assert recovery.step(remote)
    last = release.key(recovery.checkpoint(remote, name))
    with release.exclusive(remote), pytest.raises(ValueError, match='任务在运行'):
        recovery.recover(base, remote, restored, name, first, last)
    copy = shutil.copyfile
    def full(src, dst, **kwargs):
        if src==remote/'office.json':
            raise OSError(errno.ENOSPC, '空间不足')
        return copy(src, dst, **kwargs)
    with monkeypatch.context() as m:
        m.setattr(shutil, 'copyfile', full)
        with pytest.raises(OSError) as err:
            recovery.recover(base, remote, restored, name, first, last)
        assert err.value.errno==errno.ENOSPC and not restored.exists()
    recovery.recover(base, remote, restored, name, first, last)
    assert release.key(recovery.checkpoint(restored, name))==last
    assert (restored/'quotes.js').read_bytes()==b'[]'
    assert release.read(restored/'close-research/2026-12-16.json')['day']=='2026-12-16'
    assert not recovery.step(restored)
    assert release.read(restored/'trial-state.json')['tasks']['gap']['state']=='已完成'
    release.write(remote/'sealed/day1.json', dict(day=2))
    with pytest.raises(ValueError, match='停写后'):
        recovery.recover(base, remote, tmp_path/'new', name, first, last)
    with pytest.raises(ValueError, match='原件缺失或改写'):
        recovery.recover(base, remote, tmp_path/'new', name, first, release.key(recovery.checkpoint(remote, name)))
