"""Keep concurrent pytest runs isolated inside the workspace."""
import sys
import tempfile
from pathlib import Path

import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    if config.option.basetemp is not None:
        return
    root = config.rootpath / '.pytest-tmp'
    root.mkdir(exist_ok=True)
    if sys.platform == 'win32':
        # 两级封存摘要加上 pytest 的用户名和编号目录会超过 Windows 路径限制。
        run = tempfile.TemporaryDirectory(dir=root, prefix='')
        config.add_cleanup(run.cleanup)
        config.option.basetemp = str(Path(run.name) / 't')
        return
    env = pytest.MonkeyPatch()
    env.setenv('PYTEST_DEBUG_TEMPROOT', str(root))
    config.add_cleanup(env.undo)
