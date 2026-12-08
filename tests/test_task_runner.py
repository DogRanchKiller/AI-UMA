import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from ashare import paths, run_status


@pytest.mark.skipif(os.name != 'nt', reason='Windows 计划任务')
def test_missing_interpreter_ignores_previous_reason(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[1]
    scripts = tmp_path/'scripts'
    scripts.mkdir()
    shutil.copyfile(root/'scripts/run.cmd', scripts/'run.cmd')
    # 执行真实原因提取，截在 Windows 弹窗前。
    notify = (root/'scripts/notify.ps1').read_text('utf-8-sig').split('if ($body.Length')[0]
    (scripts/'notify.ps1').write_text(notify+'Write-Output $body', encoding='utf-8-sig')
    monkeypatch.setattr(paths, 'DATA', tmp_path/'data')
    monkeypatch.setenv('ASHARE_TASK_RUN', 'previous')
    run_status.record('close', 'error', 'STALE_REASON')
    assert json.loads((paths.DATA/'status.json').read_text('utf-8'))['close']['run'] == 'previous'
    env = dict(os.environ, LOCALAPPDATA=str(tmp_path/'missing interpreter'))
    result = subprocess.run(['cmd', '/d', '/c', 'scripts\\run.cmd close'], cwd=tmp_path, env=env, capture_output=True)
    log = (paths.DATA/'task.log').read_bytes()
    assert result.returncode != 0 and b'Python 3.12 missing' in log
    assert b'STALE_REASON' not in log and log.count(b'task.log') >= 1
