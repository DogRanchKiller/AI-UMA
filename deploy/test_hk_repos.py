import os
from pathlib import Path
import shutil
import subprocess

import pytest

from deploy import hk_repos as repos


@pytest.fixture
def offline(tmp_path, monkeypatch):
    git = shutil.which('git')
    monkeypatch.setattr(repos.hk_git, 'GIT', git)
    monkeypatch.setenv('ASHARE_HOME', str(tmp_path))
    monkeypatch.setenv('GIT_CONFIG_GLOBAL', os.devnull)
    monkeypatch.setenv('GIT_CONFIG_NOSYSTEM', '1')
    (tmp_path / 'data').mkdir()
    run = subprocess.run

    def local(folder, *args):
        return run([git, *args], cwd=folder, check=True, capture_output=True, text=True).stdout.strip()

    visits = []
    for name in repos.hk_git.REPOS.values():
        remote = tmp_path / name
        remote.mkdir()
        local(remote, 'init', '--template=', '-b', 'main')
        (remote / 'sample').write_text(name)
        local(remote, 'add', 'sample')
        local(remote, '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid',
              'commit', '-qm', 'fixture')

    def offline_run(cmd, *args, **kwargs):
        assert cmd[0] == git
        if cmd[1] == '-c':
            op = cmd[5]
            assert op in ('ls-remote', 'fetch')
            repo = repos.hk_git.REPOS[Path(kwargs['cwd']).name]
            url = f'https://github.com/DogRanchKiller/{repo}.git'
            assert cmd[3:5] == ['-c', f'url.git@github.com:DogRanchKiller/{repo}.git.insteadOf={url}']
            assert cmd[2].startswith('core.sshCommand=ssh ')
            assert '-oIdentitiesOnly=yes' in cmd[2] and '-oStrictHostKeyChecking=yes' in cmd[2]
            assert cmd[2].endswith(f'-i ~/.ssh/ai-uma-hk-{repo}')
            assert kwargs['env']['GIT_ALLOW_PROTOCOL'] == 'ssh'
            visits.append((repo, op))
            cmd = [git, '-c', f'url.{(tmp_path / repo).as_uri()}.insteadOf={url}', *cmd[5:]]
            kwargs['env']['GIT_ALLOW_PROTOCOL'] = 'file'
        else:
            assert cmd[1] in ('remote', 'rev-parse', 'symbolic-ref', 'checkout', 'init')
        return run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, 'run', offline_run)
    return tmp_path, local, visits


def test_read_only_checks_both_without_initializing(offline, capsys):
    root, local, visits = offline
    assert repos.main(['check']) == 0
    output = capsys.readouterr().out
    for name in repos.hk_git.REPOS.values():
        assert local(root / name, 'rev-parse', 'main') in output
    assert visits == [('ashare-live', 'ls-remote'), ('ashare-data', 'ls-remote')]
    assert list((root / 'data').iterdir()) == []


@pytest.mark.parametrize('name', ['site', 'backup'])
def test_init_main_and_preserve_existing_copy(offline, name):
    root, local, visits = offline
    repo = repos.hk_git.REPOS[name]
    target = root / 'data' / name
    with pytest.raises(SystemExit):
        repos.main(['init', name])
    assert not visits and not target.exists()
    assert repos.main(['init', name, '--authorized']) == 0
    assert visits == [(repo, 'ls-remote'), (repo, 'fetch')]
    assert (target / 'sample').read_text() == repo
    assert local(target, 'rev-parse', 'HEAD') == local(root / repo, 'rev-parse', 'main')
    assert local(target, 'rev-parse', '--abbrev-ref', '@{upstream}') == 'origin/main'
    assert local(target, 'remote', 'get-url', 'origin') == f'https://github.com/DogRanchKiller/{repo}.git'
    (target / 'sample').write_text('dirty')
    before = (target / '.git' / 'FETCH_HEAD').read_bytes()
    assert repos.main(['check', name]) == 0
    assert repos.main(['init', name, '--authorized']) == 1
    assert visits == [(repo, 'ls-remote'), (repo, 'fetch'), (repo, 'ls-remote')]
    assert (target / 'sample').read_text() == 'dirty'
    assert (target / '.git' / 'FETCH_HEAD').read_bytes() == before


@pytest.mark.parametrize('problem', ['url', 'pushurl', 'branch'])
def test_existing_mismatch_refused_before_transport(offline, problem):
    root, local, visits = offline
    assert repos.main(['init', 'site', '--authorized']) == 0
    repo = root / 'data/site'
    if problem == 'branch':
        local(repo, 'checkout', '-qb', 'other')
    else:
        local(repo, 'config', 'remote.origin.' + problem, 'https://github.com/DogRanchKiller/ashare-data.git')
    visits.clear()
    assert repos.main(['check', 'site']) == 1
    assert visits == []


def test_missing_main_fails_and_other_identity_is_still_checked(offline):
    root, local, visits = offline
    local(root / 'ashare-live', 'branch', '-m', 'other')
    assert repos.main(['check']) == 1
    assert visits == [('ashare-live', 'ls-remote'), ('ashare-data', 'ls-remote')]
    assert repos.main(['init', 'site', '--authorized']) == 1
    assert list((root / 'data').iterdir()) == []


def test_destination_created_during_init_is_preserved(offline, monkeypatch):
    root, _, _ = offline
    install = repos._install_new

    def concurrent(source, target):
        target.mkdir()
        install(source, target)

    monkeypatch.setattr(repos, '_install_new', concurrent)
    assert repos.main(['init', 'backup', '--authorized']) == 1
    assert list((root / 'data/backup').iterdir()) == []
