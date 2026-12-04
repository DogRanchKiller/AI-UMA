"""Keep pytest's numbered, lock-protected temp directories inside the workspace."""
import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    root = config.rootpath / '.pytest-tmp'
    root.mkdir(exist_ok=True)
    env = pytest.MonkeyPatch()
    env.setenv('PYTEST_DEBUG_TEMPROOT', str(root))
    config.add_cleanup(env.undo)
