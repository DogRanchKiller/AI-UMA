import base64
import gzip
import hashlib
import hmac
import json
import shutil
import subprocess
import sys
import time
from datetime import datetime

import pytest

from ashare import __main__ as cli
from ashare import backup, daily, live, online, paper, paths, run_status

PW = 'long-enough-1'
needs_git = pytest.mark.skipif(not shutil.which('git'), reason='要用 git')


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'SITE', tmp_path / 'site')
    monkeypatch.setattr(paths, 'SITE_KEY', tmp_path / 'site_key.json')
    monkeypatch.setattr(paths, 'PAPER', tmp_path / 'paper')
    monkeypatch.setattr(paths, 'REPORTS', tmp_path / 'reports')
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
    plain = bytes(a ^ b for a, b in zip(ct, stream))
    return json.loads(gzip.decompress(plain) if box.get('z') == 'gzip' else plain)


def test_shell_version_follows_page_code(monkeypatch):
    """线上页的版本号：代码不变就不变，改一个字就变；data.json 里带的是同一个，本机版没有。"""
    page = live.page(online=True)
    version = live.shell(page)
    assert len(version) == 12 and live.page(online=True) == page
    assert '"shell"' not in live.page({'day': '2026-12-04', 'lists': []})
    key = bytes(32)
    files = online.site_files({'day': '2026-12-04'}, None, key, base64.b64encode(bytes(16)).decode(), 1)
    assert files['index.html'] == page and _open(json.loads(files['data.json']), key)['shell'] == version
    monkeypatch.setattr(live, 'SCRIPT', live.SCRIPT + '\n')
    assert live.shell(live.page(online=True)) != version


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
@pytest.mark.skipif(sys.platform != 'win32', reason='Windows 进程树超时')
def test_git_timeout_with_inherited_pipes(site):
    start = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        python = sys.executable.replace('\\', '/')
        online._git('-c', f'alias.wait-tree=!"{python}" -c "import time; time.sleep(8)"',
                    'wait-tree', cwd=site, timeout=1)
    assert time.monotonic() - start < 5


def test_push_retries_reset_with_remaining_budget(site, monkeypatch):
    clock = [0]
    monkeypatch.setattr(online, 'monotonic', lambda: clock[0], raising=False)
    def resolve(*args, **kwargs):
        clock[0] += 5
        return [(0, 0, 0, '', ('192.0.2.1', 443))]
    monkeypatch.setattr(online.socket, 'getaddrinfo', resolve)
    calls = []
    def git(*args, timeout, check):
        calls.append((args, timeout))
        clock[0] += timeout
        return subprocess.CompletedProcess(args, 1, '', 'Recv failure: Connection was reset')
    with pytest.raises(subprocess.SubprocessError, match='推送失败，下次再推'):
        online._push(git, site, True)
    assert [t for _, t in calls] == [60, 60, 55]
    assert calls[1][0][0] == '-c'


def test_backup_disabled_on_close(site):
    logs = []
    backup.sync(logs.append, '2026-12-07')
    assert logs == ['没开备份（缺 data/backup_enabled）']
    assert run_status.status()['backup']['result'] == 'skip'
    assert run_status.status()['backup']['msg'] == logs[0]
    assert not (site / 'backup').exists()


@needs_git
def test_backup_copies_daily_markers(site, remotes):
    _, private = remotes
    (site / 'backup_enabled').touch()
    folder = paths.DAILY / '2026-12-07'
    folder.mkdir(parents=True)
    names = ['dt.empty', 'published.txt', 'yzt.empty', 'zb.empty', 'zt.empty', 'zt_rebuilt']
    for name in names:
        (folder / name).touch()
    backup.sync(print, '2026-12-07')
    assert _git_at(private, 'ls-tree', '--name-only', 'main:daily/2026-12-07').splitlines() == names


@pytest.mark.parametrize('encoding', ['utf-16', 'gbk'])
def test_note_windows_encoding(site, remotes, monkeypatch, encoding):
    notes = []
    monkeypatch.setattr(daily, 'add_note', lambda slot, text: notes.append((slot, text)))
    review = site / 'review.txt'
    review.write_bytes('午间点评'.encode(encoding))
    result = cli.main(['note', 'noon', str(review)])
    if encoding == 'utf-16':
        assert result == 0 and notes == [('noon', '午间点评')]
    else:
        assert result == 1 and not notes
        assert run_status.status()['note']['msg'] == '点评文件要存成 UTF-8'


@pytest.mark.parametrize('succeed_at,attempts,error', [(2, 2, 'Failed to connect to github.com:443'),
                                                  (2, 2, 'Operation too slow. Less than 1000 bytes/sec transferred'),
                                                  (99, 5, 'Failed to connect to github.com:443')])
def test_pending_retries_dns_then_pinned_once(site, monkeypatch, succeed_at, attempts, error):
    monkeypatch.delenv('ASHARE_SITE_REPO', raising=False)
    calls = []
    def fake(*args, **kw):
        if args[0] == 'remote':
            return subprocess.CompletedProcess(args, 0, online.REPO, '')
        if 'push' not in args:
            return subprocess.CompletedProcess(args, 0, 'abc', '')
        calls.append(args)
        assert kw['timeout'] == 60
        return subprocess.CompletedProcess(args, int(len(calls) < succeed_at), '', error)
    monkeypatch.setattr(online, '_git', fake)
    monkeypatch.setattr(online.socket, 'getaddrinfo', lambda *a, **k: [(0,0,0,'',(ip,443)) for ip in ('1.1.1.1','1.1.1.1','1.1.1.2')])
    (paths.SITE / '.git').mkdir(parents=True)
    paths.SITE_KEY.touch()
    online.retry_pending(lambda *_: None)
    assert len(calls) == attempts and len(set(calls)) == attempts
    assert calls[1][1].endswith('1.1.1.1')
    assert 'http.version=HTTP/1.1' not in calls[0]
    assert all('http.version=HTTP/1.1' in args for args in calls[1:])
    assert run_status.status()['online']['result'] == ('ok' if succeed_at == 2 else 'error')


def test_pending_no_local_commit_does_not_push(site, monkeypatch):
    (paths.SITE / '.git').mkdir(parents=True)
    paths.SITE_KEY.touch()
    def fake(*args, **kw):
        assert args[0] in ('rev-parse','rev-list')
        return subprocess.CompletedProcess(args, 0, '', '')
    monkeypatch.setattr(online, '_git', fake)
    online.retry_pending(lambda *_: pytest.fail('没有待推提交'))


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
def remotes(site, monkeypatch):
    public, private = site / 'public.git', site / 'private.git'
    for remote in (public, private):
        _git_at(site, 'init', '-q', '--bare', '-b', 'main', str(remote))
    monkeypatch.setenv('ASHARE_SITE_REPO', str(public))
    monkeypatch.setattr(backup, 'REMOTE', str(private))
    monkeypatch.setattr(paper.net, 'get_json', lambda *_: {'data': {'sh000300': {'day': [['2026-12-04', '', '4000']]}}})
    for attr, name in [('DAILY', 'daily'), ('NOTES', 'notes.json'), ('LOG', 'run.log')]:
        monkeypatch.setattr(paths, attr, site / name)
    monkeypatch.delenv('ASHARE_REPORT_COPY_DIR', raising=False)
    return public, private


@needs_git
def test_pages_seal_round_trip_and_stable_ciphertext(site, remotes):
    public, _ = remotes
    online.set_password(_ask(PW, PW))
    pages = {'复盘': '<p>收盘</p>' * 120, '历史': '<p>上一天</p>'}
    data = daily.live_data(pages)
    assert online.publish(data, print, pages)
    head = _git_at(public, 'rev-parse', 'main')
    key = base64.b64decode(_key()['key'])
    assert 'pages.json' not in _git_at(public, 'ls-tree', '-z', '--name-only', 'main').split('\0')
    index = _open(json.loads(_git_at(public, 'show', 'main:pages-index.json')), key)
    assert index['v'] == data['pages_v'] and set(index['tags']) == set(pages)
    for name, page in pages.items():
        part = json.loads(_git_at(public, 'show', f'main:page-{name}.json'))
        assert part['z'] == 'gzip' and part['tag'] == index['tags'][name] and _open(part, key) == {'pages': {name: page}}
    data_box = json.loads(_git_at(public, 'show', 'main:data.json'))
    shell = live.shell(_git_at(public, 'show', 'main:index.html'))
    assert 'z' not in data_box and _open(data_box, key) == {**data, 'shell': shell}
    assert online.publish(data, print, pages)
    assert _git_at(public, 'rev-parse', 'main') == head


def test_large_brief_round_trip_and_worker_version():
    data = {'pages_v': 'sample', 'brief': {'groups': ['行业观察'] * 1200}}
    key = bytes(32)
    files = online.site_files(data, {'复盘': '<p>复盘</p>'}, key, 'AAAA', 1000)
    box = json.loads(files['data.json'])
    shell = live.shell(files['index.html'])
    assert box['z'] == 'gzip' and len(files['data.json']) < 4096
    assert _open(box, key) == {**data, 'shell': shell}
    assert shell and shell in files['brief-worker.js']


def test_home_index_matches_full_brief_and_changes_without_page_update():
    key = bytes(32)
    data = dict(pages_v='same', ranking={'rows': ['甲']}, lists=[{'pct': 1}],
                brief=dict(target='2026-12-24', up=511, down=2506, risks={'甲': [1, 2]}))

    def pack():
        files = online.site_files(data, {'复盘': '复盘'}, key, 'AAAA', 1)
        index = _open(json.loads(files['pages-index.json']), key)
        full = json.loads(files['data.json'])
        home = index['home']
        assert home['briefTag'] == full['tag']
        assert home['brief'] == {'target': '2026-12-24', 'up': 511, 'down': 2506}
        assert home['ranking'] == data['ranking'] and home['lists'] == data['lists']
        assert _open(full, key)['brief'] == data['brief']
        assert home['pages_v'] == index['v'] and home['shell'] == live.shell(files['index.html'])
        return index

    old = pack()
    data['brief']['risks'].clear()
    new = pack()
    assert old['tags'] == new['tags'] and old['home']['briefTag'] != new['home']['briefTag']


def test_lazy_pages_share_authenticated_details_and_keep_offline_copy():
    key = bytes(32)
    values = list(range(15))
    bars = {'sh600001': ['bars-A', []], 'sh600002': ['bars-B', []]}
    report = dict(stocks={c: dict(name=c, events=['notice'], close=8) for c in bars}, candles=bars)
    pages = {'发现': online.DETAIL_START + json.dumps({'day': {'sh600001': values}}) +
             '</script><script type="application/json" id="detail-candles">' + json.dumps(bars) + '</script>',
             '个股分析': '<form id="stock-search" data-split></form><script type="application/json" id="stock-data">' +
             json.dumps(report) + '</script>'}
    files = online.site_files({'pages_v': 'v1'}, pages, key, 'AAAA', 1)
    tags = _open(json.loads(files['pages-index.json']), key)['tags']

    def get(name):
        box = json.loads(files[f'page-{name}.json'])
        assert box['tag'] == tags[name]
        return _open(box, key)['pages'][name]

    discovery, stock = get('发现'), get('个股分析')
    assert not any(s in discovery + stock for s in ('bars-A', 'bars-B', 'notice'))
    index = json.loads(discovery.split('id="detail-index">')[1].split('</script>')[0])
    assert index['summaries']['day']['sh600001'] == values[10:]
    assert index['tags'] == json.loads(stock.split('id="stock-data">')[1].split('</script>')[0])['detailTags']
    assert index['tags'][1] == tags['detail-1']
    part = json.loads(get('detail-1'))
    assert part['candles'] == {'sh600001': bars['sh600001']}
    assert part['changes']['day']['sh600001'] == values
    assert part['stocks'] == {'sh600001': {'events': ['notice']}}
    assert 'pages.json' not in files


def test_market_archive_preserves_turns_and_stock_history():
    from ashare import web_discover

    key = bytes(32)
    code = 'sh600001'
    old = ['甲', '家电', -3, 10, 1.1, -25000, False, 21]
    current = ['甲', '家电', 2, 10.2, 1.4, 5000, True, 22]
    market = {'2026-12-16': {'rows': {code: old}}, '2026-12-17': {'rows': {code: current}}}
    html = web_discover.page(dict(market=market, dates=list(market), errors=[], changes={}, candles={}))
    files = online.site_files({'pages_v': 'v1'}, {'发现': html}, key, 'AAAA', 1)
    tags = _open(json.loads(files['pages-index.json']), key)['tags']

    def opened(name):
        box = json.loads(files['page-' + name + '.json'])
        assert box['tag'] == tags[name]
        return _open(box, key)['pages'][name]

    data = online._market_data(opened('发现'))['market']
    assert data['2026-12-17'] == market['2026-12-17']
    first = data['2026-12-16']
    assert 'rows' not in first and first['trail'][code] == [-25000, False]
    name, tag = first['archive']
    assert tag == tags[name]
    assert json.loads(opened(name)) == {'day': '2026-12-16', 'rows': {code: old}}
    assert json.loads(opened('detail-1'))['past']['2026-12-16'][code] == old
    assert json.loads(opened('directory')) == {'day':'2026-12-17','rows':{code:['甲', '家电', 2, 10.2]}}


def test_page_index_tracks_only_changed_ciphertext(site, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', site / 'daily')
    monkeypatch.setattr(paths, 'NOTES', site / 'notes.json')
    key = bytes(32)

    def pack(pages):
        data = daily.live_data(pages)
        files = online.site_files(data, pages, key, base64.b64encode(bytes(16)).decode(), 1)
        index = _open(json.loads(files['pages-index.json']), key)
        assert index['v'] == data['pages_v']
        assert set(index['tags']) == set(pages)
        for name, tag in index['tags'].items():
            part = json.loads(files[f'page-{name}.json'])
            assert part['tag'] == tag and part['z'] == 'gzip'
            assert _open(part, key) == {'pages': {name: pages[name]}}
        return files

    first = pack({'复盘': '第一版', '历史': '存档', '个股分析': '个股报告'})
    new = pack({'复盘': '第二版', '历史': '存档', '个股分析': '个股报告'})
    assert first['page-个股分析.json'] == new['page-个股分析.json']
    assert first['page-历史.json'] == new['page-历史.json']
    assert first['page-复盘.json'] != new['page-复盘.json']
    assert first['pages-index.json'] != new['pages-index.json']


@needs_git
def test_close_publishes_fresh_research_in_encrypted_pages(site, remotes, monkeypatch):
    from ashare import duel, factors, user_picks

    online.set_password(_ask(PW, PW))
    daily._write_text('上一版研究', paths.REPORTS / '因子研究.html')
    daily._write_text('本机候选', paths.REPORTS / '明日.html')
    for name in ('bars.csv.gz', 'track.csv'):
        (site / name).touch()

    def close(force):
        daily._request_refresh()
        return '2026-12-11'

    monkeypatch.setattr(daily, 'close', close)
    monkeypatch.setattr(user_picks, 'collect', lambda log: None)
    monkeypatch.setattr(duel, 'reveal', lambda log: None)
    monkeypatch.setattr(paper, 'settle', lambda log, **kw: None)
    monkeypatch.setattr(factors, 'build', lambda: dict(version='本晚研究标记', errors=[], at='2026-12-11',
                                                      through='2026-12-11', minDays=10))
    assert cli.main(['close']) == 0
    index = _git_at(remotes[0], 'show', 'main:index.html')
    assert 'href="#v=因子"' in index and '本晚研究标记' not in index and 'id="factor-data"' not in index
    key = base64.b64decode(_key()['key'])
    packed = _open(json.loads(_git_at(remotes[0], 'show', 'main:pages-index.json')), key)
    show = lambda name: _open(json.loads(_git_at(remotes[0], 'show', f'main:page-{name}.json')), key)['pages'][name]
    data = _open(json.loads(_git_at(remotes[0], 'show', 'main:data.json')), key)
    assert packed['v'] == data['pages_v'] and '明日' not in packed['tags']
    page = show('因子')
    assert '本晚研究标记' in page and 'data-v="因子" aria-current=page' in page
    assert 'data-v="历史">返回历史' in page and 'id="duel"' not in show('历史')


@needs_git
def test_repeated_noon_retries_pending_site_without_rewriting_note(site,remotes,monkeypatch):
    from ashare import automation
    online.set_password(_ask(PW, PW))
    now = datetime.fromisoformat('2026-12-16 12:30')
    notes = dict(day='2026-12-16',items=[dict(slot='午休',at='11:50',text='人工午评')])
    daily._write_text(json.dumps(notes),paths.NOTES)
    with monkeypatch.context() as m:
        def disconnected(**kw):
            raise OSError('断线')
        m.setattr(online,'_push',disconnected)
        assert not daily.refresh_live()
        with pytest.raises(ValueError,match='线上页仍待补推'):
            automation.run('noon',now)
    automation.run('noon',now)
    assert not (site/'online_repack.pending').exists()
    packed = json.loads(_git_at(remotes[0],'show','main:data.json'))
    assert _open(packed,base64.b64decode(_key()['key']))['notes'] == notes == daily._notes()


@needs_git
def test_failed_push_and_receipt_write_repack_latest(site, remotes, monkeypatch):
    online.set_password(_ask(PW, PW))
    page = paths.REPORTS/'规则.html'
    receipt = site/'online_receipt.json'
    pending = site/'online_repack.pending'
    daily._write_text('A',page)
    assert daily.refresh_live()
    original = receipt.read_bytes()
    daily._write_text('B',page)
    with monkeypatch.context() as m:
        def disconnected(**kw):
            raise OSError('断线')
        m.setattr(online,'_push',disconnected)
        assert not daily.refresh_live()
    assert pending.is_file() and receipt.read_bytes() == original
    daily._write_text('C',page)
    assert online.retry_pending(print)
    packed = json.loads(_git_at(remotes[0],'show','main:page-规则.json'))
    assert _open(packed,base64.b64decode(_key()['key']))['pages']['规则'] == 'C'
    assert not pending.exists()
    previous = receipt.read_bytes()
    write = daily._write_text
    def fail_receipt(body,path):
        if path == receipt:
            raise OSError('写回执中断')
        write(body,path)
    daily._write_text('D',page)
    with monkeypatch.context() as m:
        m.setattr(daily,'_write_text',fail_receipt)
        assert not daily.refresh_live()
    assert pending.is_file() and receipt.read_bytes() == previous
    assert online.retry_pending(print) and not pending.exists()
    assert json.loads(receipt.read_bytes())['commit'] == _git_at(remotes[0],'rev-parse','main')


@needs_git
def test_receipt_tracks_current_batch_and_history_without_status_loop(site,remotes,monkeypatch):
    from ashare import web_stock
    day = '2026-12-15'
    feed = dict(day=day,updated=day+'T21:45',reports={},news={})
    folder = paths.day_dir(day)
    daily._write_text(json.dumps({'day':day}),folder/'summary.json')
    daily._write_text('code,name,list,close,boards\n',folder/'picks.csv')
    daily._write_text('复盘',paths.REPORTS/f'{day}.html')
    monkeypatch.setattr(daily,'history_rows',lambda:[])
    for name in ('最新','每日精选','规则','体检','模拟','因子研究','发现'):
        daily._write_text('复盘',paths.REPORTS/f'{name}.html')
    def generate():
        data = dict(day=day,updated='21:45',disclosureVersion=web_stock.disclosure_version(feed),stocks={'sh600000':{}})
        daily._write_text(f'<script id="stock-data">{json.dumps(data)}</script>',paths.REPORTS/'个股分析.html')
    generate()
    online.set_password(_ask(PW,PW))
    run_status.record('online','ok','旧版成功记录')
    assert not online.check_receipt(day,feed)[0]
    assert daily.refresh_live()
    def check():
        return online.check_receipt(day,feed)
    assert check()[0], check()
    run_status.record('backup','error','打包后回写')
    daily.write_history_page(local_only=True)
    assert check()[0], check()
    history = paths.REPORTS/'历史.html'
    daily._write_text(history.read_text(encoding='utf8').replace('历史复盘','内容变更'),history)
    assert not check()[0]
    daily.write_history_page(local_only=True)
    feed['reports']['sh600000'] = {'period':'2026-09-30'}
    assert not check()[0]
    generate()
    assert not check()[0]
    assert daily.refresh_live() and check()[0]
    daily._write_text('另一版',paths.REPORTS/'发现.html')
    assert not check()[0]
    daily._write_text('复盘',paths.REPORTS/'发现.html')
    daily._write_text(json.dumps({'day':day,'items':[{'text':'新点评'}]}),paths.NOTES)
    assert not check()[0]


def test_close_skip_repacks_after_add_failure(site, remotes, monkeypatch):
    online.set_password(_ask(PW, PW))
    git = online._git
    def fail_add(*args, **kw):
        if args[0] == 'add':
            raise OSError('暂存中断')
        return git(*args, **kw)
    with monkeypatch.context() as m:
        m.setattr(online, '_git', fail_add)
        assert not daily.refresh_live()
    pending = paths.DATA/'online_repack.pending'
    assert pending.is_file()
    daily._write_text('新规则', paths.REPORTS/'规则.html')
    def skip(force):
        raise daily.Skip('已经整理过')
    monkeypatch.setattr(daily, 'close', skip)
    assert cli.main(['close']) == 0 and not pending.exists()
    box = json.loads(_git_at(remotes[0], 'show', 'main:page-规则.json'))
    assert _open(box, base64.b64decode(_key()['key']))['pages']['规则'] == '新规则'


@needs_git
@pytest.mark.parametrize('cmd', ['live', 'password'])
@pytest.mark.parametrize('success', [False, True])
def test_cli_explicit_publish_result(site, remotes, monkeypatch, cmd, success):
    set_password = online.set_password
    monkeypatch.setattr(online, 'set_password', lambda: set_password(_ask(PW, PW)))
    if cmd == 'live':
        online.set_password()
    if not success:
        monkeypatch.setenv('ASHARE_SITE_REPO', str(site / 'missing.git'))
    assert cli.main([cmd]) == (0 if success else 1)
    state = run_status.status()[cmd]
    assert state['result'] == ('ok' if success else 'error')
    if not success:
        assert '线上页没更新，手机上还是旧的' in state['msg']


@needs_git
def test_cli_archives_close_and_next_noon_notes(site, remotes, monkeypatch):
    _, private = remotes
    (site / 'backup_enabled').touch()
    first = datetime(2026, 12, 7, 15, 50)
    second = datetime(2026, 12, 8, 11, 35)
    times = iter((first, second))
    add_note = daily.add_note
    monkeypatch.setattr(daily, 'add_note', lambda slot, text: add_note(slot, text, now=next(times)))
    monkeypatch.setattr(daily.sources, 'trade_days', lambda beg, end: [end])
    monkeypatch.setattr(daily, 'close', lambda force: first.date())
    (site / 'picks.csv').write_text('code\n', encoding='utf-8')
    review = site / 'review.txt'
    assert cli.main(['close']) == 0
    review.write_text('当天收评', encoding='utf-8')
    assert cli.main(['note', 'close', str(review)]) == 0
    def skip(force):
        raise daily.Skip('已经整理过')
    monkeypatch.setattr(daily, 'close', skip)
    assert cli.main(['close']) == 0
    review.write_text('次日午评', encoding='utf-8')
    assert cli.main(['note', 'noon', str(review)]) == 0
    for day, text in ((first.date(), '当天收评'), (second.date(), '次日午评')):
        archived = json.loads(_git_at(private, 'show', f'main:notes/{day}.json'))
        assert archived['day'] == str(day) and archived['items'][0]['text'] == text
    assert json.loads(paths.NOTES.read_text(encoding='utf-8'))['day'] == str(second.date())
    assert _git_at(private, 'rev-list', '--count', 'main') == '3'


@needs_git
def test_cli_close_limits_timeouts_and_prioritizes_public_site(site, remotes, monkeypatch):
    (site / 'backup_enabled').touch()
    (site / 'picks.csv').touch()
    online.set_password(_ask(PW, PW))
    def close(force):
        daily._request_refresh()
        return '2026-12-07'
    monkeypatch.setattr(daily, 'close', close)
    monkeypatch.setattr(online, 'url', lambda: 'test')
    monkeypatch.setattr(online.socket, 'getaddrinfo', lambda *a, **kw: [
        (0, 0, 0, '', (ip, 443)) for ip in ('192.0.2.1', '192.0.2.2')])
    git, pushes = online._git, []
    def timeout_on_push(*args, **kwargs):
        if 'push' in args:
            pushes.append(kwargs.get('cwd', paths.SITE))
            raise subprocess.TimeoutExpired(args, kwargs['timeout'])
        return git(*args, **kwargs)
    monkeypatch.setattr(online, '_git', timeout_on_push)
    assert cli.main(['close']) == 0
    assert pushes == [paths.SITE] * 5 + [site / 'backup'] * 5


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
    assert json.loads((paths.DATA/'online_receipt.json').read_bytes())['commit'] == _git_at(remote,'rev-parse','main')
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
