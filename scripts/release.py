"""独立工作树和离线版本库。从项目根目录用 Python 3.12 运行。"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path


def git(root, *args):
    return subprocess.check_output(['git', '--no-optional-locks', '-C', root, *args],
                                   encoding='utf-8', stderr=subprocess.PIPE).rstrip('\n')


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def key(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def write(path, value):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def read(path):
    return json.loads(path.read_bytes())


def files(root):
    result = {}
    for path in root.rglob('*'):
        if path.is_symlink() or path.is_junction():
            raise ValueError(f'不接受链接：{path.name}')
        if path.is_file():
            result[path.relative_to(root).as_posix()] = digest(path)
    return result


def source_files(root):
    # 仅读取项目已有的发布白名单，不执行开发树中的 Python。
    tree = ast.parse((root/'ashare/cloud.py').read_bytes())
    rules = {node.targets[0].id: ast.literal_eval(node.value) for node in tree.body
             if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
             and node.targets[0].id in ('APP', 'EXTRA_APP')}
    for pattern in rules['APP'] + rules['EXTRA_APP']:
        if '..' in Path(pattern).parts or Path(pattern).anchor or pattern.split('/')[0] in ('data','复盘','.git'):
            raise ValueError(f'发布范围无效：{pattern}')
        for path in root.glob(pattern):
            if path.resolve() != path or not path.is_file():
                raise ValueError(f'发布源不是普通文件：{path.name}')
            yield path.relative_to(root).as_posix()


def changes(root, base):
    paths = ('ashare','scripts','deploy','tests','requirements.txt','pytest.ini','conftest.py','docs/模块.md')
    tracked = git(root, 'diff', '--no-renames', '--ignore-cr-at-eol', '--numstat', '-z', base, '--', *paths)
    added = git(root, 'ls-files', '-z', '-o', '--exclude-standard', '--', *paths)
    return {line.split('\t',2)[-1] for line in tracked.split('\0') if line} | (set(added.split('\0')) - {''})


def snapshot(root, dest):
    """按工作区实际字节封存可重建三棵程序树的源码，包括未跟踪的新文件。"""
    names = set(source_files(root))
    names.update('deploy/wealth/'+rel for rel in source_files(root/'deploy/wealth'))
    for pattern in ('deploy/*.py', 'deploy/runtime-versions.txt', 'deploy/reader/preopen.html', 'docs/*.md'):
        names.update(p.relative_to(root).as_posix() for p in root.glob(pattern))
    listed = git(root, 'ls-files', '-co', '-z', '--exclude-standard', '--', 'ashare', 'scripts', 'tests', 'deploy')
    missing = set(listed.split('\0')) - names - {''}
    if missing:
        raise ValueError(f'源码清单漏项或源文件缺失：{sorted(missing)}')
    if os.path.lexists(dest):
        raise ValueError('封存请使用全新目录')
    dest.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest.parent) as tmp:
        tree = Path(tmp)/'source'
        expected = {}
        for rel in sorted(names):
            src = root/rel
            if src.resolve() != src or not src.is_file():
                raise ValueError(f'封存源不是普通文件：{rel}')
            target = tree/rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, target)
            expected[rel] = digest(src)
        if files(tree) != expected or any(digest(root/n) != h for n,h in expected.items()):
            raise ValueError('封存期间源码有变化')
        write(Path(tmp)/'manifest.json', dict(base=git(root,'rev-parse','HEAD'), files=expected, version=key(expected)))
        Path(tmp).rename(dest)
    print('已封存',len(expected),'份源码和资源',key(expected))


def new_tree(root, name):
    if not re.fullmatch('[a-z][a-z0-9-]{0,47}', name):
        raise ValueError('工作树名称用小写英文、数字和短横线')
    dest = root/'data/wt'/name
    if os.path.lexists(dest) or dest.resolve() != dest:
        raise ValueError('请换用全新的工作树路径')
    base = git(root, 'rev-parse', 'HEAD')
    git(root, 'worktree', 'add', '--detach', str(dest), base)
    for rel in source_files(dest):
        src, target = root/rel, dest/rel
        if src.is_file() and src.resolve() == src:
            a, b = src.read_bytes(), target.read_bytes()
            if a != b and a.replace(b'\r\n', b'\n') == b.replace(b'\r\n', b'\n'):
                target.write_bytes(a)
    print('独立工作树', dest, base)


def status(root, store, remote=False):
    head = git(root, 'rev-parse', 'HEAD')
    refs = git(root, 'for-each-ref', '--format=%(objectname)', 'refs/remotes/origin/main')
    print('正式目录 HEAD', head, '本地缓存 origin/main', refs or '未知')
    if remote:
        result = subprocess.check_output(['git','ls-remote','--exit-code','origin','refs/heads/main'],
                                         timeout=20, text=True, stderr=subprocess.PIPE,
                                         env=dict(os.environ, GIT_TERMINAL_PROMPT='0'))
        print('远端 main',result.split()[0])
    owners = {}
    for line in git(root, 'worktree', 'list', '--porcelain', '-z').split('\0'):
        if not line.startswith('worktree '):
            continue
        tree = Path(line[9:]).resolve()
        if not tree.exists() or (tree != root and tree.parent != root/'data/wt'):
            continue
        rev = git(tree, 'rev-parse', 'HEAD')
        changed = changes(tree, rev)
        print('本机' if tree == root else tree.name, rev[:12], '未提交程序文件', len(changed))
        for rel in changed:
            owners.setdefault(rel, []).append(tree)
    for rel, trees in sorted(owners.items()):
        if len(trees) > 1:
            content = {(t/rel).read_bytes().replace(b'\r\n', b'\n') if (t/rel).is_file() else None for t in trees}
            print('冲突待看' if len(content)>1 else '同内容', rel, ','.join(t.name for t in trees))
    if (store/'channel.json').exists():
        channel = read(store/'channel.json')
        print('本地封存基准', channel['seed'], channel['day'], channel['base'])
        manifest = Path(channel['seed'])/'manifest.json'
        if manifest.is_file() and digest(manifest) == channel['digest']:
            reference = read(manifest)['files']
            actual = {'app/'+n:digest(root/n) for n in source_files(root)}
            actual['app/runtime-versions.txt'] = reference['app/runtime-versions.txt']
            print('本机程序（沿用基准依赖清单）', key(actual), '与封存版文件差异',
                  sum(actual.get(n) != reference.get(n) for n in actual.keys() | {k for k in reference if k.startswith('app/')}))
        print('独立运行版', channel['current'], '可回退', channel['previous'] or '无')
        for item in channel['history'][-5:]:
            print(item['at'], item['action'], item['old'][:12], '→', item['new'][:12])
        for entry in sorted((store/'versions').iterdir()):
            report = read(entry/'receipt.json')
            print(entry.name, report['source'], report['tests'], report['time'])


def child_env(home):
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith(('ASHARE_', 'PYTHON', 'PYTEST', 'GIT_'))}
    env.update(PYTHONDONTWRITEBYTECODE='1', PYTHONUTF8='1', OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1',
               GIT_TERMINAL_PROMPT='0', GIT_CEILING_DIRECTORIES=str(Path.cwd()))
    if home:
        env['ASHARE_HOME'] = str(home)
    return env


OFFLINE = '''
import socket, sys
def deny(*a, **kw):
    raise RuntimeError('隔离验收禁止联网')
socket.getaddrinfo = socket.create_connection = socket.socket.connect = socket.socket.connect_ex = deny
'''
REBUILD = OFFLINE + '''
from ashare import cloud, paths, web
if paths.PUSH_ENABLED or not paths.private_jobs() or paths.copy_dir():
    raise RuntimeError('运行目录隔离失效')
if hasattr(cloud, '_rebuild'):
    cloud._rebuild(archive=True)
else:
    cloud.rebuild()  # 兼容已有的封存基准
for _, page in web.PAGES:
    if not (paths.REPORTS/page).stat().st_size:
        raise ValueError(page)
'''


def child(app, home, program, log, timeout=900):
    with log.open('w', encoding='utf-8') as stream:
        result = subprocess.run([sys.executable,'-B','-X','utf8','-c',program], cwd=app,
                                env=child_env(home), stdout=stream, stderr=subprocess.STDOUT, timeout=timeout)
    if result.returncode:
        raise ValueError(f'验收失败，退出码 {result.returncode}，详见 {log}')


def isolated(state):
    for name in ('publish_enabled','data/backup_enabled','data/site_key.json','data/site','data/backup',
                 'data/user_picks','data/minute/watch.txt','data/minute/browser-watch.json','inference.json'):
        if os.path.lexists(state/name):
            raise ValueError(f'隔离副本不允许包含 {name}')
    if state.resolve() != state or not state.is_dir():
        raise ValueError('独立数据目录无效')


def version(app):
    if not app.is_dir() or app.resolve() != app:
        raise ValueError('版本目录无效')
    return key({'app/'+n:h for n,h in files(app).items()})


MINUTE_OUTPUTS = ('check.json', 'detail.csv', 'radar.json')


def _minute_evidence(baseline, state, day, checks, log):
    # 旧回执只有摘要。用已验过清单的原程序在另一份原档上重建逐股、逐档和轮巡结果。
    with tempfile.TemporaryDirectory(dir=log.parent) as tmp:
        original = Path(tmp)/'state'
        shutil.copytree(baseline/'state',original)
        isolated(original)
        (original/'private_jobs_enabled').touch()
        child(baseline/'app',original,OFFLINE + '''
from datetime import date
from ashare import minute, paths
for plan in sorted(paths.DATA.glob('minute/????-??-??/plan.json')):
    if plan.parent.name <= ''' + repr(day) + ''':
        if not minute.check(date.fromisoformat(plan.parent.name)):
            raise ValueError('基准分钟原档无法核对')
''',log.with_suffix('.minutes.log'))
        folder = Path('data/minute')/day
        expected = {n:digest(original/folder/n) for n in MINUTE_OUTPUTS}
    actual = {n:digest(state/folder/n) for n in MINUTE_OUTPUTS}
    fields = {'分钟采样与核对':'，不可比较 ', '名单外轮巡':'，缺点轮次不作连续比较。'}
    write(log.with_suffix('.minutes.json'),dict(day=day,baseline=expected,candidate=actual,
                                               raw={n:checks.get(n) for n in fields}))
    if expected != actual:
        raise ValueError('分钟或轮巡明细与封存基准不符：'+'、'.join(n for n in expected if expected[n]!=actual[n]))
    # 仅在三件重建结果逐字节相同后，按旧回执字段比较。保留状态、全部计数和原始说明。
    for name, marker in fields.items():
        if name in checks:
            checks[name] = dict(checks[name],detail=checks[name]['detail'].partition(marker)[0])


def audit(app, state, day, log, *, baseline=None):
    isolated(state)
    (state/'private_jobs_enabled').touch()
    child(app, state, REBUILD, log)
    doc = read(state/'data/automation/latest.json')
    checks = doc['checks']
    critical = ('四榜','收盘发布','决策补数','D1预案','D1结算','决策页','A1模拟单','A2模拟单',
                'A1结算','A2结算','消息中心页','盘中跟踪页','个股分析页','行情问答页')
    bad = [k for k in critical if not checks.get(k,{}).get('ok')]
    if bad or doc['day'] != day:
        raise ValueError(f'重建日期或关键项不通过：{doc["day"]} {bad}')
    if baseline is not None and (baseline/'state/data/minute'/day/'plan.json').is_file():
        _minute_evidence(baseline,state,day,checks,log)
    print('离线重建', day, sum(v['ok'] for v in checks.values()), '/', len(checks),
          '未过', [k for k,v in checks.items() if not v['ok']], flush=True)
    return checks


def seed(channel):
    path = Path(channel['seed'])
    if digest(path/'manifest.json') != channel['digest']:
        raise ValueError('封存清单摘要不符')
    doc = read(path/'manifest.json')
    isolated(path/'state')
    for folder in ('app','state'):
        actual = {folder+'/'+n:h for n,h in files(path/folder).items()}
        if actual != {n:h for n,h in doc['files'].items() if n.startswith(folder+'/')}:
            raise ValueError(f'{folder} 文件与封存清单不符')
    if version(path/'app') != doc['version']:
        raise ValueError('版本与封存程序不符')
    return path, doc


def initialize(store, snapshot, sha):
    if store.exists():
        raise ValueError('版本库已存在，禁止重新初始化')
    channel = dict(seed=str(snapshot.resolve()), digest=sha, previous=None, history=[])
    path, doc = seed(channel)
    v = doc['version']
    channel.update(current=v, base=v, day=doc['day'])
    with tempfile.TemporaryDirectory(dir=store.parent) as tmp:
        dest = Path(tmp)/'library'
        folder = dest/'versions'/v
        shutil.copytree(path/'app', folder/'app')
        shutil.copytree(path/'state', dest/'state')
        if version(folder/'app') != v:
            raise ValueError('基准复制期间发生变化')
        checks = audit(folder/'app', dest/'state', doc['day'], store.parent/'release-init.log',baseline=path)
        write(folder/'receipt.json', dict(source='封存基准', tests='原包核验和离线重建', checks=checks,
                                          time=datetime.now().isoformat(timespec='seconds')))
        write(dest/'channel.json', channel)
        dest.rename(store)
    print('已初始化独立版本库', store, v)


def build(store, source):
    channel = read(store/'channel.json')
    path, _ = seed(channel)
    base = read(store/'versions'/channel['base']/'receipt.json')
    with tempfile.TemporaryDirectory(dir=store) as tmp:
        work = Path(tmp)
        ready = work/'ready'
        app = ready/'app'
        for rel in source_files(source):
            dest = app/rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            data = (source/rel).read_bytes()
            ref = path/'app'/rel
            if ref.is_file():
                old = ref.read_bytes()
                if data.replace(b'\r\n',b'\n') == old.replace(b'\r\n',b'\n'):
                    data = old
            dest.write_bytes(data)
        if digest(path/'app/requirements.txt') != digest(app/'requirements.txt'):
            raise ValueError('依赖有变化，需用新环境和对应日终包验收')
        shutil.copyfile(path/'app/runtime-versions.txt', app/'runtime-versions.txt')
        v = version(app)
        target = store/'versions'/v
        if target.exists():
            raise ValueError(f'已有同版本，请核对 status：{v}')
        logdir = store/'logs'/v
        logdir.mkdir(parents=True, exist_ok=True)
        print('测试封存候选', v, flush=True)
        test = work/'test'
        shutil.copytree(app, test)
        # Windows 下扫描凭证的目录与文件名各带一段摘要，测试临时目录须短且独占。
        with tempfile.TemporaryDirectory(dir=store.parent, prefix='') as scratch:
            args = ['-q', '-rs', '--basetemp', str(Path(scratch)/'t'), 'tests']
            child(test, None, OFFLINE + f"\nimport pytest\nsys.exit(pytest.main({args!r}))", logdir/'pytest.log', 1800)
        summary = (logdir/'pytest.log').read_text(encoding='utf-8').strip().splitlines()[-1]
        print(summary, flush=True)
        state = work/'state'
        shutil.copytree(path/'state', state)
        checks = audit(app, state, channel['day'], logdir/'audit.log',baseline=path)
        regressions = compare(base['checks'], checks)
        changes = [k for k,val in checks.items() if base['checks'].get(k) != val]
        write(logdir/'comparison.json', dict(changed=changes, failed=regressions, checks=checks))
        if regressions or version(app) != v:
            raise ValueError(f'验收出现退化或程序变动，禁止切换：{regressions}')
        write(ready/'receipt.json',dict(source=source.name, tests=summary, checks=checks, base=channel['base'],
                                        seed=channel['digest'], version=v, time=datetime.now().isoformat(timespec='seconds')))
        ready.rename(target)
        print('已验版本', v, '明细变化', changes)


def compare(reference, candidate):
    problems = [k for k,old in reference.items() if k not in candidate or (old['ok'] and not candidate[k]['ok'])]
    problems.extend(k for k,v in candidate.items() if k not in reference and not v['ok'])
    # 两次核对同一份固定原档，已有缺口的检查即使同为未过，也要发现少算或多算的报价点。
    for name in ('分钟采样与核对','名单外轮巡'):
        if reference.get(name) != candidate.get(name) and name not in problems:
            problems.append(name)
    return problems


@contextmanager
def exclusive(store):
    # 与运行入口共用文件锁，进程退出即释放。锁只属于本版本库。
    with (store/'runtime.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError('独立环境有任务在运行，未切换') from exc
        yield


def verified(store, channel, v):
    if not v or not re.fullmatch('[a-f0-9]{64}', v):
        raise ValueError('缺少有效的完整版本号')
    folder = store/'versions'/v
    if folder.resolve() != folder or not (folder/'receipt.json').is_file():
        raise ValueError('没有该版本的验收回执')
    report = read(folder/'receipt.json')
    if v != channel['base'] and (report['base'] != channel['base'] or report['seed'] != channel['digest'] or report['version'] != v):
        raise ValueError('验收回执与基准或候选版本不符')
    if v != channel['base']:
        base = read(store/'versions'/channel['base']/'receipt.json')
        if compare(base['checks'],report['checks']):
            raise ValueError('已验报告出现退化')
    app = folder/'app'
    if version(app) != v:
        raise ValueError('版本校验失败，程序文件有变动')
    return app


def change(store, target=None):
    with exclusive(store):
        channel = read(store/'channel.json')
        current = channel['current']
        v = target if target is not None else channel['previous']
        if not v or current == v:
            raise ValueError('没有可切换的不同版本')
        app = verified(store, channel, v)
        if target:
            verified(store, channel, current)
            previous = read(store/'versions'/current/'receipt.json')
            candidate = read(store/'versions'/v/'receipt.json')
            if compare(previous['checks'],candidate['checks']):
                raise ValueError('相对当前运行版有退化')
        state = store/'state'
        isolated(state)
        # 只在业务副本上做兼容检查。回退也必须能读取当前账本和新产生的数据。
        with tempfile.TemporaryDirectory(dir=store) as tmp:
            backup = Path(tmp)/'state'
            before = files(state)
            shutil.copytree(state, backup)
            if files(backup) != before:
                raise ValueError('业务快照与原档不符')
            child(app, backup, OFFLINE + '\nfrom ashare import cloud\ncloud._verify_state()', store/'preflight.log')
            if files(state) != before or version(app) != v:
                raise ValueError('预检期间数据或目标版本已变动')
            backup_id = key(before)
            saved = store/'backups'/backup_id
            if not saved.exists():
                saved.parent.mkdir(exist_ok=True)
                backup.rename(saved)
            if files(saved) != before:
                raise ValueError('切换前备份校验失败')
        channel['history'].append(dict(at=datetime.now().isoformat(timespec='seconds'), old=current,
                                       new=v, backup=backup_id, action='switch' if target else 'rollback'))
        channel.update(current=v, previous=current)
        write(store/'channel.json',channel)
        print('独立运行版', current, '→', v, '业务备份', backup_id)


def run(store, module, args):
    commands = {'ashare':('discover','factors'), 'ashare.automation':('report',),
                'ashare.minute':('check',), 'ashare.cloud':('verify','rebuild')}
    if args != ['--help'] and (not args or args[0] not in commands.get(module,())):
        raise ValueError('独立环境只运行离线命令，采集、交单和发布入口未开放')
    with exclusive(store):
        channel = read(store/'channel.json')
        app = verified(store, channel, channel['current'])
        isolated(store/'state')
        print('运行', channel['current'], module, flush=True)
        # 指定 cwd 和 ASHARE_HOME，子命令沿用同一套代码和数据。
        program = OFFLINE + '\nimport runpy\nsys.argv.pop(0)\nrunpy.run_module(sys.argv[0],run_name="__main__",alter_sys=True)'
        return subprocess.call([sys.executable,'-B','-X','utf8','-c',program,module,*args], cwd=app,
                               env=child_env(store/'state'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='cmd',required=True)
    sub.add_parser('status', help='本机版本、工作树冲突和已验版本').add_argument('--remote',action='store_true')
    sub.add_parser('new',help='新建独立开发树').add_argument('name')
    sub.add_parser('snapshot',help='封存当前工作区的三端构建源码及摘要').add_argument('target',type=Path)
    init = sub.add_parser('init',help='从已核验的非个人日终恢复目录初始化')
    init.add_argument('snapshot',type=Path)
    init.add_argument('sha256')
    sub.add_parser('build',help='在独立副本全测和离线重建').add_argument('source',type=Path)
    sub.add_parser('switch',help='切换到已验版本').add_argument('version')
    sub.add_parser('rollback',help='切回上一版，保留现有数据')
    launch = sub.add_parser('run',help='从当前独立运行版启动模块')
    launch.add_argument('module',choices=['ashare','ashare.automation','ashare.minute','ashare.cloud'])
    launch.add_argument('args',nargs=argparse.REMAINDER)
    args = parser.parse_args()
    root = Path.cwd().resolve()
    store = root/'data/releases'
    if not (root/'ashare/paths.py').is_file() or store.resolve() != store:
        parser.error('请在项目根目录运行，版本库不得指向其他位置')
    if args.cmd == 'status':
        status(root, store, args.remote)
    elif args.cmd == 'new':
        new_tree(root, args.name)
    elif args.cmd == 'snapshot':
        snapshot(root, args.target.absolute())
    elif args.cmd == 'init':
        store.parent.mkdir(exist_ok=True)
        initialize(store, args.snapshot, args.sha256)
    elif args.cmd == 'build':
        build(store, args.source.resolve())
    elif args.cmd == 'run':
        return run(store, args.module, args.args)
    else:
        change(store, args.version if args.cmd=='switch' else None)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        sys.exit(str(exc))
