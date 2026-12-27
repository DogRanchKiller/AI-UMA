import subprocess

import pytest

from ashare import backup, online, paths, run_status
from test_online import PW, _ask, _git_at, site, remotes


def test_daily_receipt_rechecks_unchanged_commit(site, remotes):
    (site/'backup_enabled').touch()
    day = '2026-12-17'
    root = paths.day_dir(day)
    root.mkdir(parents=True, exist_ok=True)
    repo = site/'backup'
    repo.mkdir()
    _git_at(repo,'init','-q','-b','main')
    _git_at(repo,'remote','add','origin',str(remotes[1]))
    _git_at(repo,'config','core.autocrlf','true')
    (repo/'daily'/day).mkdir(parents=True)
    for file in ('market.csv','summary.json','picks.csv'):
        (root/file).write_bytes(b'line\r\n')
        (repo/'daily'/day/file).write_bytes(b'line\r\n')
    _git_at(repo,'add','daily')
    _git_at(repo,'commit','-qm','legacy')
    assert subprocess.check_output(['git','show',f'HEAD:daily/{day}/market.csv'],cwd=repo)==b'line\n'
    backup.sync(print,day)
    assert not backup.check_receipt(day)[0]
    (site/'brief').mkdir()
    (site/'brief'/f'{day}.json').write_bytes(b'{"day":"2026-12-17","groups":{"short":[],"pull":[],"trend":[],"value":[]},"ratios":{"sh600001":1},"moves":{}}')
    backup.sync(print,day)
    assert backup.check_receipt(day)[0]
    proof = paths.DATA/'backup-receipts'/f'{day}.json'
    proof.unlink()
    backup.sync(print,day)
    assert backup.check_receipt(day)[0]
    _git_at(repo,'rm','-q',f'daily/{day}/picks.csv')
    _git_at(repo,'commit','-qm','missing file in newer backup')
    _git_at(repo,'push','-q','origin','main')
    assert not backup.check_receipt(day)[0]
    backup.sync(print,day)
    assert backup.check_receipt(day)[0]
    (root/'picks.csv').write_bytes(b'other')
    assert not backup.check_receipt(day)[0]


def test_retired_channels_leave_independent_briefs(site, remotes):
    online.set_password(_ask(PW,PW))
    data = dict(day='2026-12-17',pages_v='1')
    assert online.publish(data,print,{'复盘':'first','AI研究':'study'})
    for name in ('page-market-15.json','b20261218.html'):
        (paths.SITE/name).write_text('archived')
        _git_at(paths.SITE,'add',name)
    _git_at(paths.SITE,'commit','-qm','fixture')
    assert online.publish(dict(data,pages_v='2'),print,{'复盘':'second'})
    names = _git_at(remotes[0],'ls-tree','--name-only','main')
    assert 'b20261218.html' in names and 'page-market-15.json' not in names
    assert not (paths.SITE/'page-AI研究.json').exists()


def test_newer_backup_must_retain_daily_brief(site, remotes):
    day = '2026-12-04'
    (site/'backup_enabled').touch()
    root = paths.day_dir(day)
    root.mkdir(parents=True, exist_ok=True)
    for name in ('market.csv','summary.json','picks.csv'):
        (root/name).write_bytes(b'original\r\n')
    (site/'brief').mkdir()
    (site/'brief'/f'{day}.json').write_bytes(b'{"day":"2026-12-04","groups":{"short":[],"pull":[],"trend":[],"value":[]},"ratios":{"sh600001":1},"moves":{}}')
    backup.sync(print,day)
    assert backup.check_receipt(day)[0]
    repo = site/'backup'
    _git_at(repo,'rm','-q',f'brief/{day}.json')
    _git_at(repo,'commit','-qm','missing brief in newer backup')
    _git_at(repo,'push','-q','origin','main')
    assert not backup.check_receipt(day)[0]
    backup.sync(print,day)
    assert backup.check_receipt(day)[0]


def test_skipped_close_retries_failed_precommit_backup(site, remotes, monkeypatch):
    monkeypatch.setenv('GIT_ALLOW_PROTOCOL', 'file')
    day = '2026-12-04'
    (site/'backup_enabled').touch()
    picks = site/'picks.csv'
    folder = site/'brief'
    folder.mkdir()
    archive = folder/f'{day}.json'
    archive.write_bytes(b'{"day":"2026-12-04","groups":{"short":[],"pull":[],"trend":[],"value":[]},"ratios":{"sh600001":1},"moves":{}}')
    (folder/'personal.json').touch()
    picks.write_bytes(b'v\n1\n')
    backup.sync(print, day)
    picks.write_bytes(b'v\n2\n')
    lock = site/'backup/.git/index.lock'
    lock.touch()
    backup.sync(print, day)
    assert run_status.status()['backup']['result'] == 'error'
    lock.unlink()
    backup.sync(print)  # CLI 的 close=skip 路径没有 backup_day
    assert _git_at(remotes[1], 'show','main:picks.csv') == 'v\n2'
    assert _git_at(remotes[1], 'show',f'main:brief/{archive.name}') == archive.read_text()
    assert not (site/'backup/brief/personal.json').exists()
    assert run_status.status()['backup']['result'] == 'ok'


@pytest.mark.parametrize('public', [True, False])
def test_unexpected_index_and_push_url(site, remotes, public):
    remote = remotes[0 if public else 1]
    repo = paths.SITE if public else site/'backup'
    online.set_password(_ask(PW, PW))
    (site/'backup_enabled').touch()
    (site/'info.csv').write_bytes(b'first\n')
    logs = []
    def publish():
        if public:
            online.publish({'n': len(logs)}, logs.append)
        else:
            backup.sync(logs.append, '2026-12-08')
    publish()
    head = _git_at(remote, 'rev-parse', 'main')
    (repo/'other.txt').touch()
    _git_at(repo, 'add', 'other.txt')
    publish()
    assert '白名单以外' in logs[-1] and 'other.txt' in _git_at(repo, 'diff', '--cached', '--name-only')
    _git_at(repo, 'config', '--add', 'remote.origin.pushurl', str(remote))
    _git_at(repo, 'config', '--add', 'remote.origin.pushurl', str(site/'wrong.git'))
    publish()
    assert '地址不符' in logs[-1] and _git_at(remote, 'rev-parse', 'main') == head


def test_order_receipt_after_rebase_and_failed_push(site, remotes, monkeypatch):
    remote = remotes[1]
    (site/'backup_enabled').touch()
    orders = paths.DATA/'paper/orders'
    orders.mkdir(parents=True)
    (orders/'2026-12-07.json').write_bytes(b'{}')
    assert backup.sync_paper(print)['pushed']
    other = site/'other'
    _git_at(site, 'clone', '-q', str(remote), str(other))
    (other/'readme.txt').touch()
    _git_at(other, 'add', 'readme.txt')
    _git_at(other, 'commit', '-qm', 'diverge')
    _git_at(other, 'push', '-q', 'origin', 'main')
    order = orders/'2026-12-08.json'
    order.write_bytes(b'{\r\n  "x":1\r\n}')
    result = backup.sync_paper(print)
    assert result['pushed'] and result['commit'] == _git_at(remote, 'rev-parse', 'main')
    assert _git_at(remote, 'rev-parse', 'main^') == _git_at(other, 'rev-parse', 'HEAD')
    assert subprocess.check_output(['git','-C',str(remote),'show',f'main:paper/orders/{order.name}']) == order.read_bytes()
    (orders/'2026-12-09.json').write_bytes(b'{}')
    monkeypatch.setattr(online, '_push', lambda *a, **kw: (_ for _ in ()).throw(OSError('断线')))
    failed = backup.sync_paper(print)
    assert not failed['pushed'] and '本地已提交、未推送' in failed['error']
    assert failed['commit'] == _git_at(site/'backup', 'rev-parse', 'HEAD') != result['commit']
