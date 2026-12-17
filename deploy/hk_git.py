#!/usr/bin/python3 -I
"""仅供香港任务使用，按已核验的 origin 和目录选择各自的 GitHub 部署密钥。"""
from pathlib import Path
import os
import subprocess
import sys


GIT = '/usr/bin/git'
REPOS = {'site':'ashare-live', 'backup':'ashare-data'}


def transport(args, cwd):
    rest = args
    while rest[:1] == ['-c']:
        rest = rest[2:]
    if rest[:1] not in (['push'], ['fetch']):
        return []
    root = Path(os.environ['ASHARE_HOME']).resolve()/'data'
    if cwd.parent != root or cwd.name not in REPOS or rest.count('origin') != 1:
        raise SystemExit('仅允许指定目录的 origin')
    repo = REPOS[cwd.name]
    expected = f'https://github.com/DogRanchKiller/{repo}.git'
    for option in ([], ['--push']):
        urls = subprocess.check_output([GIT,'remote','get-url',*option,'--all','origin'],text=True).splitlines()
        if urls != [expected]:
            raise SystemExit('仓库地址不匹配')
    ssh = ('ssh -oBatchMode=yes -oIdentitiesOnly=yes -oConnectTimeout=10 -oStrictHostKeyChecking=yes '
           f'-oUserKnownHostsFile=~/.ssh/ai-uma-github-hosts -i ~/.ssh/ai-uma-hk-{repo}')
    remote = f'git@github.com:DogRanchKiller/{repo}.git'
    return ['-c',f'core.sshCommand={ssh}','-c',f'url.{remote}.insteadOf={expected}']


if __name__=='__main__':
    args = sys.argv[1:]
    os.execv(GIT,[GIT,*transport(args,Path.cwd()),*args])
