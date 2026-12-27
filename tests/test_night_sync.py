"""最小流程的夜间手机发布：临时交易日、测试口令、本地裸仓。"""
import base64
from datetime import datetime, timedelta, timezone
import json
import subprocess
from types import SimpleNamespace

import pytest

from ashare import automation, backup, daily, day_status, online, paths
from deploy import hk_recovery, hk_runtime
from test_online import _ask, _git_at, _key, _open, needs_git, PW, site


DAY = '2026-12-11'
BJ = timezone(timedelta(hours=8))


def at(hm):
    return datetime.fromisoformat(DAY+'T'+hm).replace(tzinfo=BJ)


@pytest.fixture
def night(site, monkeypatch):
    for name, path in dict(HOME=site, DAILY=site/'daily', NOTES=site/'notes.json', LOG=site/'run.log').items():
        monkeypatch.setattr(paths, name, path)
    monkeypatch.setattr(paths, 'PUSH_ENABLED', True)
    for flag in ('core_only','publish','private_jobs','research_pages'):
        (site/f'{flag}_enabled').touch()
    folder = site/'automation'/DAY
    clock = SimpleNamespace(now=at('21:40'), folder=folder, runs=[])
    monkeypatch.setattr(automation, 'datetime', SimpleNamespace(now=lambda tz: clock.now))

    def recover(now):
        daily._write_text(json.dumps({'end':now.isoformat()}), folder/f'{now:%H%M}-recover.json')
    monkeypatch.setattr(hk_recovery, 'run', recover)

    def worker(cmd, *, cwd, timeout):
        # 在同一隔离目录执行生产发布代码，不让子进程回落到默认目录。
        clock.runs.append((cmd,timeout))
        return subprocess.CompletedProcess(cmd, 0 if daily.refresh_night(*cmd[-2:]) else 1)
    monkeypatch.setattr(automation, 'subprocess', SimpleNamespace(run=worker, TimeoutExpired=subprocess.TimeoutExpired))
    return clock


@pytest.fixture
def remote(night, monkeypatch):
    repo = paths.DATA/'public.git'
    _git_at(paths.DATA, 'init', '-q', '--bare', '-b', 'main', str(repo))
    monkeypatch.setenv('ASHARE_SITE_REPO', str(repo))
    online.set_password(_ask(PW, PW))
    daily._write_text(json.dumps(dict(day=DAY,zt=2)), paths.day_dir(DAY)/'summary.json')
    daily._write_text('code,name,list,close,boards\n', paths.day_dir(DAY)/'picks.csv')
    for name in (DAY,'最新'):
        daily._write_text('收盘盘面', paths.REPORTS/f'{name}.html')
    daily._write_text('次日预案样本', paths.REPORTS/'决策.html')
    daily._write_text('模拟成交样本', paths.REPORTS/'模拟.html')
    daily._write_text(json.dumps(dict(through=DAY, answers=[dict(question='配对',text='成绩样本')])),
                      paths.DATA/'scorecard/scorecard.json')
    night.pushes = []
    git = online._git
    def trace(*args, **kwargs):
        if 'push' in args:
            night.pushes.append(args)
        return git(*args, **kwargs)
    monkeypatch.setattr(online, '_git', trace)
    return repo


@needs_git
def test_audit_then_report_publish_changed_encrypted_pages_only(night, remote, monkeypatch):
    state = dict(day=DAY, status='正常', missing=[], checks={'详情':'内部核对样本'})
    monkeypatch.setattr(day_status, 'repair', lambda *a: None)
    monkeypatch.setattr(day_status, 'inspect', lambda day: state)
    monkeypatch.setattr(day_status, '_send', lambda *a: None)
    monkeypatch.setattr(backup, 'sync_mainline', lambda *a: None)
    automation.run('audit', night.now)
    assert automation._read(night.folder/'2140-night-audit.json')['result']=='ok'
    key = base64.b64decode(_key()['key'])
    def page(name):
        raw = _git_at(remote,'show',f'main:page-{name}.json')
        assert all(text not in raw for text in ('次日预案样本','模拟成交样本','成绩样本','内部核对样本'))
        return _open(json.loads(raw),key)['pages'][name]
    assert '次日预案样本' in page('决策') and '成绩样本' in page('成绩') and '模拟成交样本' in page('模拟')
    assert '当日总状态 · 正常' not in page('今天')
    night.now = at('22:05')
    hk_runtime.recover(night.now)
    assert len(night.pushes)==1 and automation._read(night.folder/'2205-night-recover.json')['result']=='unchanged'
    night.now = at('22:15')
    automation.run('report',night.now)
    today = page('今天')
    assert '当日总状态 · 正常' in today
    assert all(text not in today for text in ('次日预案样本','模拟成交样本','成绩样本','内部核对样本'))
    assert len(night.pushes)==2 and _git_at(remote,'rev-list','--count','main')=='2'
    assert automation._read(night.folder/'2215-night-report.json')['commit']==_git_at(remote,'rev-parse','main')


@needs_git
def test_failure_keeps_report_and_backup_then_recovers_once(night, remote, monkeypatch):
    night.now = at('22:15')
    saved = []
    monkeypatch.setattr(day_status,'inspect',lambda day: dict(day=day,status='部分缺失',missing=['封存']))
    monkeypatch.setattr(day_status,'_send',lambda state: saved.append(state['status']))
    monkeypatch.setattr(backup,'sync_mainline',lambda log: saved.append('backup'))
    with monkeypatch.context() as m:
        def disconnected(**kw):
            raise OSError('离线模拟断线')
        m.setattr(online, '_push', disconnected)
        assert automation.run('report', night.now) is None
    status = paths.DATA/'mainline'/DAY/'status.json'
    original = status.read_bytes()
    assert saved==['部分缺失','backup'] and json.loads(original)['status']=='部分缺失'
    assert automation._read(night.folder/'2215-night-report.json')['result']=='error'
    pending = paths.DATA/'online_repack.pending'
    assert pending.exists()
    local = _git_at(paths.SITE,'rev-parse','main')
    for hm in ('22:20','22:31'):
        night.now = at(hm)
        hk_runtime.recover(night.now)
    assert not pending.exists() and len(night.pushes)==1 and _git_at(remote,'rev-parse','main')==local
    assert status.read_bytes()==original and saved==['部分缺失','backup']
    assert automation._read(night.folder/'2220-night-recover.json')['result']=='ok'
    assert automation._read(night.folder/'2231-night-recover.json')['result']=='unchanged'


@needs_git
def test_interrupted_after_remote_acceptance_recovers_receipt_without_push(night, remote, monkeypatch):
    write = daily._write_text
    proof = paths.DATA/'online_receipt.json'
    def interrupt(text, path):
        if path == proof:
            raise OSError('回执写入中断')
        write(text,path)
    with monkeypatch.context() as m:
        m.setattr(daily, '_write_text', interrupt)
        assert not daily.refresh_night(DAY)
    assert not proof.exists() and (paths.DATA/'online_repack.pending').exists()
    night.now = at('22:05')
    hk_runtime.recover(night.now)
    assert len(night.pushes)==1 and automation._read(proof)['commit']==_git_at(remote,'rev-parse','main')
    assert not (paths.DATA/'online_repack.pending').exists()


def test_expired_busy_and_disabled_windows_do_not_start(night, monkeypatch):
    night.now = at('22:45')
    hk_runtime.recover(at('22:31'))
    automation.night_sync('report',at('22:15'))
    night.now = at('22:20')
    automation.night_sync('recover',night.now)  # 没有本档完成回执
    hk_runtime.recover(at('19:15'))
    (paths.HOME/'publish_enabled').unlink()
    hk_runtime.recover(night.now)
    assert not night.runs and not list(night.folder.glob('*-night-*.json'))


def test_timeout_is_separate_and_does_not_mask_core_error(night,monkeypatch):
    def fail(job, now):
        raise ValueError('原核对错误')
    def timeout(cmd, *, cwd, timeout):
        raise subprocess.TimeoutExpired(cmd, timeout)
    monkeypatch.setattr(day_status, 'run', fail)
    monkeypatch.setattr(automation.subprocess, 'run', timeout)
    with pytest.raises(ValueError, match='原核对错误'):
        automation.run('audit',night.now)
    receipt = automation._read(night.folder/'2140-night-audit.json')
    assert receipt['result']=='timeout' and receipt['timeout']==180
    night.now = at('22:38:10')
    hk_runtime.recover(at('22:31'))
    assert automation._read(night.folder/'2231-night-recover.json')['timeout']==20


@pytest.fixture
def waiting(night, remote, monkeypatch):
    def offline(**kw):
        raise OSError('断线')
    with monkeypatch.context() as m:
        m.setattr(online, '_push', offline)
        assert not daily.refresh_night(DAY)
    pending = paths.DATA/'online_repack.pending'
    assert automation._read(pending)['commit'] == _git_at(paths.SITE, 'rev-parse', 'main')
    monkeypatch.setattr(hk_recovery, 'run', lambda now: None)
    monkeypatch.setattr(daily, '_live_payload', lambda: pytest.fail('不能重读业务数据'))
    monkeypatch.setattr(online, 'site_files', lambda *a: pytest.fail('不能重打包'))
    night.now = at('22:20')
    return pending


@needs_git
@pytest.mark.parametrize('crash', [False, True])
def test_unfinished_recovery_only_pushes_committed_objects(night, remote, waiting, monkeypatch, crash):
    local = _git_at(paths.SITE, 'rev-parse', 'main')
    page = paths.SITE/'data.json'
    page.write_bytes(b'staged')
    _git_at(paths.SITE, 'add', '--', 'data.json')
    page.write_bytes(b'writing')
    failure = RuntimeError('恢复原异常')
    def recover(now):
        if crash:
            # 即使有旧的 end，当前调用抛错也不得重出页面。
            daily._write_text(json.dumps(dict(end=now.isoformat())), night.folder/f'{now:%H%M}-recover.json')
            raise failure
        daily._write_text(json.dumps(dict(busy='report')), night.folder/f'{now:%H%M}-recover.json')
        return 7
    monkeypatch.setattr(hk_recovery, 'run', recover)
    for hm in ('22:20','22:31'):
        night.now = at(hm)
        if crash:
            with pytest.raises(RuntimeError) as caught:
                hk_runtime.recover(night.now)
            assert caught.value is failure
        else:
            assert hk_runtime.recover(night.now) == 7
        assert not waiting.exists() and len(night.pushes) == 1
    sent = automation._read(night.folder/'2220-night-recover.json')
    assert sent['mode'] == 'pending' and sent['result'] == 'ok' and sent['commit'] == local
    assert _git_at(remote, 'rev-parse', 'main') == local == automation._read(paths.DATA/'online_receipt.json')['commit']
    assert page.read_bytes() == b'writing' and _git_at(paths.SITE,'show',':data.json') == 'staged'
    assert not (night.folder/'2231-night-recover.json').exists()


@needs_git
def test_busy_then_completed_slot_does_not_repush(night, remote, monkeypatch):
    with monkeypatch.context() as m:
        def offline(**kw):
            raise OSError('断线')
        m.setattr(online, '_push', offline)
        assert not daily.refresh_night(DAY)
    # 退修前的待推清单只有文件摘要，没有提交号。
    pending = paths.DATA/'online_repack.pending'
    proof = automation._read(pending)
    commit = proof.pop('commit')
    daily._write_text(json.dumps(proof), pending)
    night.now = at('22:20')
    with monkeypatch.context() as m:
        m.setattr(hk_recovery, 'run', lambda now: daily._write_text('{"busy":"report"}', night.folder/'2220-recover.json'))
        m.setattr(daily, '_live_payload', lambda: pytest.fail('锁忙时不能重出页面'))
        hk_runtime.recover(night.now)
    assert automation._read(night.folder/'2220-night-recover.json')['result'] == 'ok'
    assert not pending.exists() and _git_at(remote,'rev-parse','main') == commit
    night.now = at('22:31')
    hk_runtime.recover(night.now)
    assert automation._read(night.folder/'2231-night-recover.json')['result'] == 'unchanged'
    assert len(night.pushes) == 1


@needs_git
def test_pack_in_progress_defers_and_interrupted_receipt_does_not_repush(night, remote, waiting, monkeypatch):
    proof = paths.DATA/'online_receipt.json'
    with online._site_writer():
        hk_runtime.recover(night.now)
    assert not night.pushes and waiting.is_file() and not proof.exists()
    write = daily._write_text
    def interrupt(text, path):
        if path == proof:
            raise OSError('回执中断')
        write(text, path)
    with monkeypatch.context() as m:
        m.setattr(daily, '_write_text', interrupt)
        night.now = at('22:31')
        hk_runtime.recover(night.now)
    assert waiting.is_file() and not proof.exists() and len(night.pushes) == 1
    assert automation._read(night.folder/'2231-night-recover.json')['result'] == 'error'
    # 模拟 Git 已接收但本地跟踪引用也没有写完。
    _git_at(paths.SITE, 'update-ref', '-d', 'refs/remotes/origin/main')
    assert daily.refresh_night(DAY, 'pending')
    assert not waiting.exists() and len(night.pushes) == 1
    assert automation._read(proof)['commit'] == _git_at(remote,'rev-parse','main')


@needs_git
def test_pending_requires_valid_proof_same_day_and_channel_permission(night, waiting):
    proof = automation._read(waiting)
    for body in ('', json.dumps(dict(proof,day='2026-12-10')), json.dumps(dict(proof,commit='0'*40)),
                 json.dumps(dict(proof,files={**proof['files'],'data.json':'0'*64}))):
        daily._write_text(body, waiting)
        assert not daily.refresh_night(DAY, 'pending') and waiting.is_file()
    (paths.HOME/'research_pages_enabled').unlink()
    daily._write_text(json.dumps(proof), waiting)
    hk_runtime.recover(night.now)
    assert not night.pushes and waiting.is_file() and not (paths.DATA/'online_receipt.json').exists()


def test_unfinished_recovery_obeys_window_pause_and_switches(night, monkeypatch):
    (paths.DATA/'online_repack.pending').touch()
    monkeypatch.setattr(hk_recovery, 'run', lambda now: None)
    night.now = at('22:19')
    hk_runtime.recover(night.now)
    for hm in ('22:38:30','22:45'):
        night.now = at(hm)
        hk_runtime.recover(at('22:31'))
    night.now = at('22:20') + timedelta(days=1)
    hk_runtime.recover(at('22:20'))
    night.now = at('22:20')
    for flag in ('publish','private_jobs','core_only'):
        switch = paths.HOME/f'{flag}_enabled'
        switch.unlink()
        hk_runtime.recover(night.now)
        switch.touch()
    with monkeypatch.context() as m:
        m.setattr(paths, 'PUSH_ENABLED', False)
        hk_runtime.recover(night.now)
    with monkeypatch.context() as m:
        m.setattr(paths, 'paused', lambda day: True)
        hk_runtime.recover(night.now)
    assert not night.runs and not list(night.folder.glob('*-night-*.json'))


@needs_git
def test_crash_and_push_failure_leave_pending_for_next_slot(night, waiting, remote, monkeypatch):
    def crash(now):
        raise ValueError('业务核对失败')
    git = online._git
    def offline(*args, **kw):
        if 'push' in args:
            raise subprocess.SubprocessError('传输失败')
        return git(*args, **kw)
    monkeypatch.setattr(hk_recovery, 'run', crash)
    with monkeypatch.context() as m:
        m.setattr(online, '_git', offline)
        with pytest.raises(ValueError, match='业务核对失败'):
            hk_runtime.recover(night.now)
    assert waiting.exists() and automation._read(night.folder/'2220-night-recover.json')['result'] == 'error'
    night.now = at('22:31')
    with pytest.raises(ValueError, match='业务核对失败'):
        hk_runtime.recover(night.now)
    assert not waiting.exists() and len(night.pushes) == 1
    assert automation._read(night.folder/'2231-night-recover.json')['commit'] == _git_at(remote,'rev-parse','main')
