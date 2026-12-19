"""香港部署仓库的只读检查及获本人一次授权后的首次初始化。"""
import argparse
from contextlib import chdir
import ctypes
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

if __package__:
    from . import hk_git
else:
    import hk_git


MAIN = 'refs/heads/main'


def _git(directory, *args):
    # 远程访问只走 hk_git 选定的 SSH 身份，不继承临时 Git 重写或 SSH 命令覆盖。
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT='0',
               GIT_ALLOW_PROTOCOL='ssh', GIT_OPTIONAL_LOCKS='0')
    proc = subprocess.run([hk_git.GIT, *args], cwd=directory, env=env, capture_output=True,
                          text=True, encoding='utf-8', errors='replace', timeout=120)
    if proc.returncode:
        raise ValueError(f'Git {next(a for a in args if a != "-c" and "=" not in a)} 失败，退出码 {proc.returncode}')
    return proc.stdout.strip()


def _transport(directory, target):
    # hk_git 从当前工作目录核对 origin，从最终部署路径选择身份。
    with chdir(directory):
        return hk_git.transport(['fetch', 'origin'], target)


def _install_new(source, target):
    if os.name == 'nt':
        source.rename(target)  # Windows 的 rename 在目标已存在时失败。
        return
    # Linux 的普通 rename 会替换已存在的空目录，必须原子地要求目标不存在。
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    if rename(-100, os.fsencode(source), -100, os.fsencode(target), 1) != 0:
        err = ctypes.get_errno()
        raise OSError(err, os.strerror(err), str(target))


def repository(name, *, initialize=False):
    if name not in hk_git.REPOS:
        raise ValueError('仓库不在白名单')
    home = Path(os.environ.get('ASHARE_HOME', ''))
    if not home.is_absolute():
        raise ValueError('须指定香港实例的绝对 ASHARE_HOME')
    data = home.resolve() / 'data'
    if data.is_symlink() or not data.is_dir():
        raise ValueError('实例 data 目录缺失或为符号链接')
    target = data / name
    url = f'https://github.com/DogRanchKiller/{hk_git.REPOS[name]}.git'
    local = None
    if os.path.lexists(target):
        if initialize:
            raise FileExistsError(f'{target} 已存在')
        if target.is_symlink() or not (target / '.git').is_dir() or (target / '.git').is_symlink():
            raise ValueError('已有路径不是独立仓库目录')
        _transport(target, target)
        if _git(target, 'symbolic-ref', 'HEAD') != MAIN:
            raise ValueError('已有副本未在 main 分支')
        local = _git(target, 'rev-parse', '--verify', 'HEAD^{commit}')

    with tempfile.TemporaryDirectory(dir=data if initialize else None) as tmp:
        repo = Path(tmp) / name
        repo.mkdir(mode=0o700)
        _git(repo, 'init', '--quiet', '--template=', '-b', 'main')
        _git(repo, 'remote', 'add', '-t', 'main', 'origin', url)
        options = _transport(repo, target)
        line = _git(repo, *options, 'ls-remote', '--exit-code', '--refs', 'origin', MAIN)
        match = re.fullmatch(r'([0-9a-f]{40})\trefs/heads/main', line)
        if not match:
            raise ValueError('远端没有可核的 main')
        head = match[1]
        if initialize:
            _git(repo, *options, 'fetch', '--no-tags', 'origin', f'{MAIN}:refs/remotes/origin/main')
            if _git(repo, 'rev-parse', '--verify', 'refs/remotes/origin/main^{commit}') != head:
                raise ValueError('读取期间远端 main 已改变，请重新核对')
            _git(repo, 'checkout', '--quiet', '-B', 'main', '--track', 'origin/main')
            _install_new(repo, target)
            local = head
    return f'{target}  origin={url}  remote/main={head}  local/main={local or "无副本"}'


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    check = commands.add_parser('check', help='只读核对，省略仓库时检查两处')
    check.add_argument('repo', nargs='?', choices=hk_git.REPOS)
    init = commands.add_parser('init', help='只初始化指定的全新目录')
    init.add_argument('repo', choices=hk_git.REPOS)
    init.add_argument('--authorized', action='store_true', required=True, help='本人已授权本次初始化')
    args = parser.parse_args(argv)
    failed = False
    for name in ([args.repo] if args.repo else hk_git.REPOS):
        try:
            print(repository(name, initialize=args.action == 'init'))
        except (OSError, ValueError, subprocess.SubprocessError, SystemExit) as exc:
            print(f'{name} 核验失败：{exc}', file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
