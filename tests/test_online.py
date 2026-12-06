import base64
import hashlib
import hmac
import json
import shutil
import subprocess

import pytest

from ashare import online, paths, run_status

PW = 'long-enough-1'
needs_git = pytest.mark.skipif(not shutil.which('git'), reason='要用 git')


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'SITE', tmp_path / 'site')
    monkeypatch.setattr(paths, 'SITE_KEY', tmp_path / 'site_key.json')
    monkeypatch.setattr(online, 'ITER', 1000)
    for who in ('AUTHOR', 'COMMITTER'):
        monkeypatch.setenv(f'GIT_{who}_NAME', 'test')
        monkeypatch.setenv(f'GIT_{who}_EMAIL', 'test@example.com')
    return tmp_path


def _ask(*answers):
    it = iter(answers)
    return lambda prompt: next(it)


def _key() -> dict:
    return json.loads(paths.SITE_KEY.read_text(encoding='utf-8'))


def _open(box: dict, key: bytes):
    """照页面里 unseal 的步骤解开（live.SCRIPT_BOOT），确认浏览器那边对得上。"""
    def h(k, m):
        return hmac.new(k, m, hashlib.sha256).digest()
    nonce, ct = base64.b64decode(box['nonce']), base64.b64decode(box['data'])
    assert hmac.compare_digest(base64.b64decode(box['tag']), h(h(key, b'mac'), nonce + ct))
    stream = b''.join(h(h(key, b'enc'), nonce + i.to_bytes(4, 'big')) for i in range(len(ct) // 32 + 1))
    return json.loads(bytes(a ^ b for a, b in zip(ct, stream)).decode('utf-8'))


def test_password_keeps_only_derived_key(site):
    with pytest.raises(ValueError):
        online.set_password(_ask('short'))
    with pytest.raises(ValueError):
        online.set_password(_ask(PW, PW + 'x'))
    assert not paths.SITE_KEY.exists()
    online.set_password(_ask(PW, PW))
    k = _key()
    assert PW not in paths.SITE_KEY.read_text(encoding='utf-8') and k['iter'] == 1000
    assert base64.b64decode(k['key']) == hashlib.pbkdf2_hmac('sha256', PW.encode(), base64.b64decode(k['salt']), 1000)


def test_url(monkeypatch):
    monkeypatch.delenv('ASHARE_SITE_REPO', raising=False)
    assert online.url() == 'https://dogranchkiller.github.io/ashare-live/'
    monkeypatch.setenv('ASHARE_SITE_REPO', r'D:\somewhere\site.git')
    assert online.url() == ''


@needs_git
def test_publish_encrypts_and_skips_unchanged(site, monkeypatch):
    logs = []
    assert online.publish({'a': 1}, logs.append) is False and '没设密码' in logs[-1]
    assert run_status.status()['online']['result'] == 'skip'
    assert not paths.SITE.exists()
    remote = site / 'remote.git'
    subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(remote)], check=True)
    monkeypatch.setenv('ASHARE_SITE_REPO', str(remote))
    online.set_password(_ask(PW, PW))
    data = {'day': '2026-12-04', 'lists': [{'code': 'sh600198', 'name': '大唐电信'}], 'notes': {'items': []}}
    assert online.publish(data, logs.append) and logs[-1] == '线上页已推送'
    assert run_status.status()['online']['result'] == 'ok'
    assert online.publish(data, logs.append)                     # 内容没变：data.json 一字不差，不多提交
    assert online.publish({**data, 'day': '2026-12-05'}, logs.append)

    def git(*args):
        return subprocess.run(['git', '--git-dir', str(remote), *args], capture_output=True, text=True,
                              encoding='utf-8', check=True).stdout
    assert git('rev-list', '--count', 'main').strip() == '2'
    assert git('ls-tree', '--name-only', 'main').split() == ['.nojekyll', 'data.json', 'index.html']
    raw = git('show', 'main:data.json')
    box, k = json.loads(raw), _key()
    assert box['v'] == 1 and box['salt'] == k['salt'] and box['iter'] == 1000 and '大唐电信' not in raw
    assert _open(box, base64.b64decode(k['key']))['day'] == '2026-12-05'
    assert 'id="gate"' in git('show', 'main:index.html')


@needs_git
def test_publish_excludes_untracked_file(site, monkeypatch):
    remote = site / 'remote.git'
    subprocess.run(['git', 'init', '-q', '--bare', '-b', 'main', str(remote)], check=True)
    monkeypatch.setenv('ASHARE_SITE_REPO', str(remote))
    online.set_password(_ask(PW, PW))
    paths.SITE.mkdir()
    (paths.SITE / 'debug-list.txt').write_text('sample', encoding='utf-8')

    logs = []
    assert online.publish({'a': 1}, logs.append), logs
    tree = subprocess.check_output(['git', '--git-dir', str(remote), 'ls-tree', '--name-only', 'main'],
                                   encoding='utf-8')
    assert tree.splitlines() == ['.nojekyll', 'data.json', 'index.html']


@needs_git
def test_publish_failure_only_logs(site, monkeypatch):
    monkeypatch.setenv('ASHARE_SITE_REPO', str(site / 'missing.git'))
    online.set_password(_ask(PW, PW))
    logs = []
    assert online.publish({'a': 1}, logs.append) is False and '推送失败' in logs[-1]
    assert run_status.status()['online']['result'] == 'error'
    assert (paths.SITE / 'data.json').exists()                   # 已经提交在本地，下次一起推


def _git_at(repo, *args):
    return subprocess.check_output(['git', '-C', str(repo), *args], encoding='utf-8').strip()


@pytest.fixture
def other_publisher(site, monkeypatch):
    remote, other = site / 'remote.git', site / 'other'
    _git_at(site, 'init', '-q', '--bare', '-b', 'main', str(remote))
    monkeypatch.setenv('ASHARE_SITE_REPO', str(remote))
    monkeypatch.setattr(online.live, 'page', lambda online: 'original page\n')
    online.set_password(_ask(PW, PW))
    logs = []
    assert online.publish({'a': 1}, logs.append), logs
    _git_at(site, 'clone', '-q', str(remote), str(other))
    return remote, other


@needs_git
def test_publish_rebases_onto_remote_readme(other_publisher):
    remote, other = other_publisher
    (other / 'README.md').write_text('remote readme\n', encoding='utf-8')
    _git_at(other, 'add', 'README.md')
    _git_at(other, 'commit', '-qm', 'add readme')
    _git_at(other, 'push', '-q', 'origin', 'main')

    logs = []
    assert online.publish({'a': 2}, logs.append), logs
    assert _git_at(remote, 'rev-parse', 'main^') == _git_at(other, 'rev-parse', 'HEAD')
    assert _git_at(remote, 'rev-parse', 'main') == _git_at(paths.SITE, 'rev-parse', 'HEAD')
    assert _git_at(remote, 'show', 'main:README.md') == 'remote readme'
    box = json.loads(_git_at(remote, 'show', 'main:data.json'))
    assert _open(box, base64.b64decode(_key()['key'])) == {'a': 2}


@needs_git
def test_publish_aborts_conflict_and_keeps_local_commit(other_publisher, monkeypatch):
    remote, other = other_publisher
    base = _git_at(paths.SITE, 'rev-parse', 'HEAD')
    (other / 'index.html').write_text('remote page\n', encoding='utf-8')
    _git_at(other, 'commit', '-qam', 'edit remote page')
    _git_at(other, 'push', '-q', 'origin', 'main')
    monkeypatch.setattr(online.live, 'page', lambda online: 'local page\n')

    logs = []
    assert online.publish({'a': 2}, logs.append) is False
    assert len(logs) == 1 and '已中止' in logs[0]
    assert _git_at(paths.SITE, 'symbolic-ref', '--short', 'HEAD') == 'main'
    assert _git_at(paths.SITE, 'rev-parse', 'main^') == base
    assert _git_at(paths.SITE, 'show', 'main:index.html') == 'local page'
    assert _git_at(paths.SITE, 'status', '--porcelain') == ''
    assert not any((paths.SITE / '.git' / d).exists() for d in ('rebase-merge', 'rebase-apply'))
    assert _git_at(remote, 'rev-parse', 'main') == _git_at(other, 'rev-parse', 'HEAD')
