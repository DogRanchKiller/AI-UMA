from ashare import backup, paths, run_status
from test_online import _git_at, site, remotes


def test_skipped_close_retries_failed_precommit_backup(site, remotes, monkeypatch):
    monkeypatch.setenv('GIT_ALLOW_PROTOCOL', 'file')
    day = '2026-12-04'
    (site/'backup_enabled').touch()
    picks = site/'picks.csv'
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
    assert run_status.status()['backup']['result'] == 'ok'
