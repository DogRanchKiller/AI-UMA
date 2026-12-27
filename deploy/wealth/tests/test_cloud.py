import os
import subprocess
import sys
import tarfile
from datetime import timedelta

import pytest

from ashare import __main__ as cli
from ashare import automation, backup, cloud, daily, minute, online, paper, paths, user_picks, web
from test_daily import TODAY, _at, _pool_has, _snap, _use, env


@pytest.fixture
def trial(env, monkeypatch):
    monkeypatch.setattr(paths, 'HOME', env)
    monkeypatch.setattr(paths, 'INBOX', env / 'inbox')
    monkeypatch.setattr(paths, 'PUSH_ENABLED', False)
    monkeypatch.setattr(paths, 'SEED', paths.DATA / 'raw/baostock_raw_v1')
    paths.SEED.mkdir(parents=True)
    (paths.SEED / 'sz000001.csv').write_text('date,open,close,high,low,volume,amount,adj_factor\n'
                                           '2019-01-02,10,10,10,10,1000,10000,1\n')
    _use(monkeypatch, _snap())
    _pool_has(monkeypatch, TODAY, _snap())
    assert daily.close(now=_at(TODAY, 15, 40)) == TODAY
    return env


def test_pack_then_verify_from_extracted_app(trial, monkeypatch):
    research = ('data/decision/D1/plans/2026-12-15.json', 'data/decision/2026-12-14.json',
                'data/automation/2026-12-14-noon.txt', 'data/automation/2026-12-14-close.txt',
                'data/dialogue/close.json', 'data/dialogue/events/2026-12-14.json',
                'data/research/factor-study/quality/visible.csv.gz', 'data/daily/2026-12-14/midday.sha256',
                '复盘/个股分析.html')
    for rel in research:
        (trial / rel).parent.mkdir(parents=True, exist_ok=True)
        (trial / rel).touch()
    for file in (paths.SITE_KEY, paths.DATA / 'backup_enabled', trial / 'publish_enabled',
                 trial / 'private_jobs_enabled', paths.SEED / 'sz300001.csv', paths.SITE / '.git/config',
                 paths.PAPER / 'drafts/private.json', paths.DATA / 'decision/private.json',
                 paths.DATA / 'automation/2026-12-14-noon.pending', paths.DATA / 'automation/private.json',
                 paths.DATA / 'dialogue/private.json', paths.DATA / 'minute/2026-12-11/radar.json',
                 paths.DATA / 'minute/2026-12-11/radar/0930.json'):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.touch()
    personal = ('data/minute/watch.txt', 'data/minute/2026-12-11/slots/0930.json',
                'data/user_picks/receipts.jsonl', '复盘/分钟核对.md', '复盘/因子研究.html')
    for rel in personal:
        (trial / rel).parent.mkdir(parents=True, exist_ok=True)
        (trial / rel).touch()
    assert cloud.main(['pack']) == 0
    target = trial / 'new host'
    with tarfile.open(next((paths.DATA / 'cloud').glob('*.tar.gz'))) as bundle:
        names = set(bundle.getnames())
        assert {'app/deploy/systemd/ashare@.service', 'app/requirements.txt', 'app/ashare/minute.py',
                'app/ashare/lab/__main__.py', 'app/ashare/assets/allocation.json', 'app/ashare/assets/company.json',
                'state/data/raw/baostock_raw_v1/sz000001.csv'} <= names
        assert {'state/' + rel for rel in research} <= names
        assert not any(name.endswith(('publish_enabled', 'site_key.json', 'backup_enabled', 'run.log', '-noon.pending',
                                      'private_jobs_enabled', 'sz300001.csv', 'private.json', '.git/config')) for name in names)
        assert all('state/' + rel not in names for rel in personal)
        assert not any(name.startswith('state/data/minute/') for name in names)
        bundle.extractall(target, filter='data')
    chosen = {p.relative_to(trial).as_posix() for p in cloud._state_files(True)}
    assert set(personal) <= chosen
    state = target / 'state'
    history, live = state / '复盘/历史.html', state / '复盘/盘中.html'
    assert not history.exists() and not live.exists()
    # Windows C 运行库用 POSIX 格式，传 IANA 名称反而会变成 UTC。
    tz = 'CST-8' if os.name == 'nt' else 'Asia/Shanghai'
    result = subprocess.run([sys.executable, '-B', '-X', 'utf8', '-m', 'ashare.cloud', 'verify'],
                            cwd=target / 'app', capture_output=True, encoding='utf-8', timeout=60,
                            env=dict(os.environ, ASHARE_HOME=str(state), TZ=tz, PYTHONPATH=''))
    assert result.returncode == 0, result.stdout + result.stderr
    assert (state / 'inbox').is_dir() and not (target / 'app/data').exists()
    assert str(TODAY) in history.read_text('utf-8') and str(TODAY) in live.read_text('utf-8')
    for name, title in (('今天', '今天'), ('持仓', '标记的股票'), ('机会', '机会'), ('成绩', '成绩')):
        page = (state / '复盘' / f'{name}.html').read_text('utf-8')
        assert f'<title>{title} ·' in page
        if name == '持仓':
            assert '<h1>标记的股票</h1>' in page and '不是真实账本' in page
    monkeypatch.setattr(paths, 'REPORTS', history.parent)
    assert automation._embedded(live.read_text('utf-8'), 'page-data')['pages_v'] == daily._live_payload()[0]['pages_v']


def test_research_pack_excludes_personal_events_and_execution(trial):
    include = {'data/scout/2026-12-14/v1/scan.json', 'data/research-evidence/2026-12-14/notice/raw/123.PDF',
               'data/scout-reviews/2026-12-14/sh600000-20261215-010203-123456.json',
               'data/supplement-close/2026-12-18-sources/market.candidate.csv',
               '复盘/AI研究.html', '复盘/2026-12-18-事后复盘.html',
               'data/overseas/.N225.csv', 'data/overseas/us-intraday.json'}
    exclude = {'data/scout/2026-12-14/v1/event-user.json', 'data/scout-execution/confirmed.json',
               'data/scout-eligibility/plans/2026-12-14/v1/test.json', 'data/minute/watch.txt',
               'data/user_picks/receipts.jsonl', 'data/overseas/private.csv'}
    for rel in include | exclude:
        (trial/rel).parent.mkdir(parents=True, exist_ok=True)
        (trial/rel).touch()
    assert cloud.main(['pack', '--with-research']) == 0
    with tarfile.open(next((paths.DATA/'cloud').glob('*.tar.gz'))) as bundle:
        packed = {name.removeprefix('state/') for name in bundle.getnames()}
    assert include <= packed and not exclude & packed


def test_private_study_is_opt_in_and_personal_cohorts_block_migration(trial):
    assert not paths.private_jobs()
    (trial / 'private_jobs_enabled').touch()
    assert paths.private_jobs() and not paths.PUSH_ENABLED
    book = paths.DATA / 'decision/D1/book/2026-12-14.json'
    book.parent.mkdir(parents=True)
    book.write_text('{"cohorts":[{"groups":{"人工锁定":["sz000001"]}}],"results":[]}', encoding='utf8')
    with pytest.raises(ValueError, match='含个人对照'):
        list(cloud._state_files(False))


def test_trial_auction_and_watch_are_local_even_with_publish_config(trial, monkeypatch):
    monkeypatch.setenv('ASHARE_REPORT_COPY_DIR', str(trial / '网盘'))
    monkeypatch.setattr(online, '_git', lambda *a, **kw: pytest.fail('试跑不应调用 Git'))
    paths.SITE_KEY.touch()
    (paths.DATA / 'backup_enabled').touch()
    paths.INBOX.mkdir()
    assert user_picks._downloads() == paths.INBOX
    nxt = TODAY + timedelta(days=3 if TODAY.weekday() == 4 else 1)
    scheduled = _at(nxt, 9, 30).replace(tzinfo=minute.BJ)
    stamp = int(scheduled.timestamp() * 1000) - 60000
    (paths.INBOX / f'ashare-watch-{stamp}.json').write_text('["sz000001"]')
    assert minute._browser_watch(paths.DATA / 'minute', scheduled)['codes'] == ['sz000001']
    _use(monkeypatch, _snap(day=nxt, pct=(4., 0., 0.)))
    assert daily.auction(clock=lambda: _at(nxt, 9, 26)) == nxt
    assert 'id="auction"' in (paths.REPORTS / '最新.html').read_text('utf-8')
    assert web.AUCTION_SLOT in (paths.REPORTS / f'{TODAY}.html').read_text('utf-8')
    assert not (trial / '网盘').exists() and not (paths.DATA / 'online_repack.pending').exists()
    (paths.DATA / 'online_repack.pending').touch()
    assert online.retry_pending(print) is None
    backup.sync(print, TODAY)
    assert not backup.sync_paper(print)['pushed']
    assert not paths.SITE.exists() and not (paths.DATA / 'backup').exists()
    for account in ('A1', 'A2'):
        with pytest.raises(ValueError, match='禁止交单'):
            paper.order(trial / '不存在的草稿.json', account=account)
    for cmd in ('live', 'password'):
        with pytest.raises(SystemExit) as error:
            cli.main([cmd])
        assert error.value.code == 2


@pytest.mark.parametrize('target', ['html', '最新.md', 'ledger'])
def test_reject_inconsistent_tracking_before_migration(trial, target):
    if target == 'ledger':
        rows = paths.TRACK.read_bytes().splitlines(keepends=True)
        assert len(rows) > 1
        paths.TRACK.write_bytes(b''.join(rows + rows[1:2]))
        with pytest.raises(ValueError, match='跟踪账与历次名单不符'):
            cloud._check_state()
        return
    for name in ([f'{TODAY}.html', '最新.html'] if target == 'html' else [target]):
        page = paths.REPORTS / name
        text = page.read_text('utf-8')
        assert '当前 1 个名单日' in text
        page.write_text(text.replace('当前 1 个名单日', '当前 0 个名单日'), encoding='utf-8')
    with pytest.raises(ValueError, match='跟踪汇总不符'):
        cloud._check_state()


def test_mixed_or_missing_reports_rejected_before_pack(trial, capsys):
    (paths.REPORTS / '最新.html').write_text('另一批复盘', encoding='utf-8')
    assert cloud.main(['pack']) == 1
    assert '不属同一批' in capsys.readouterr().err
    (paths.REPORTS / f'{TODAY}.md').unlink()
    assert cloud.main(['pack']) == 1
    assert f'缺文件：{TODAY}.md' in capsys.readouterr().err
    assert not (paths.DATA / 'cloud').exists()
