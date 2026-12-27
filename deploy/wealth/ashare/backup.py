"""按白名单备份复盘、简报、点评、模拟账户和主线凭据到指定私库。"""
import filecmp
import hashlib
import json
import re
import shutil
import subprocess
from datetime import date, datetime
from functools import partial
from pathlib import Path

from . import brief, online, paths, run_status

REMOTE = 'https://github.com/DogRanchKiller/ashare-data.git'
FILES = ('notes.json','picks.csv','track.csv','info.csv','frozen_rules.json','frozen_track.csv','frozen_impl.json')
DAILY = {'market.csv','picks.csv','summary.json','zt.csv','zb.csv','dt.csv','yzt.csv','midday.csv',
         'auction.csv','auction_picks.csv','source.txt','midday_source.txt','zt.empty','zb.empty','dt.empty','yzt.empty',
         'zt_rebuilt','zt.ths','zb.ths','dt.ths','published.txt'}


def _paper_files():
    files = []
    for root in (paths.DATA / 'paper', paths.DATA / 'paper-a2'):
        files.extend(root / name for name in ('account.json', 'ledger.json', 'settled.csv', 'corrections.csv'))
        files.extend(root.glob('inputs/????-??-??/manifest.json'))
        files.extend(p for p in root.glob('orders/*.json')
                     if re.fullmatch(r'\d{4}-\d\d-\d\d(?:\.receipt)?\.json', p.name))
    return files


def sync_paper(log, folder='paper'):
    if not paths.enabled('backup') or not (paths.DATA / 'backup_enabled').is_file():
        return {'pushed': False, 'commit': None, 'error': '没开备份'}
    repo = paths.DATA / 'backup'
    git = partial(online._git, cwd=repo)
    commit = None
    try:
        if not (repo / '.git').is_dir():
            repo.mkdir(exist_ok=True)
            git('init', '-q', '-b', 'main')
            git('remote', 'add', 'origin', REMOTE)
        online._check_remote(git, REMOTE)
        files = []
        # 只带本账户的文件：另一个账户的文件读不到或正在写，都不该耽误这张单的时间凭证；日终备份再带全
        for src in _paper_files():
            if src.is_relative_to(paths.DATA / folder) and src.is_file() and src.resolve() == src.absolute():
                rel = src.relative_to(paths.DATA)
                dst = repo / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                files.append(rel.as_posix())
        order = max(p for p in files if re.fullmatch(rf'{re.escape(folder)}/orders/[\d-]{{10}}\.json', p))
        day = Path(order).stem
        online._check_index(git, files)
        git('-c', 'core.autocrlf=false', 'add', '--', *files)  # 保留锁单原件的换行字节。
        online._check_index(git, files)
        if git('diff', '--cached', '--quiet', '--', *files, check=False).returncode:
            git('commit', '-q', '-m', f'模拟单 A2 {day}' if folder == 'paper-a2' else f'模拟单 {day}')
        # 推送失败时本地提交还在，之后 auction、midday、close 等命令末尾的 sync 会补推；记下提交号，好去 GitHub 上核对补推时间
        commit = git('rev-parse', 'HEAD').stdout.strip()
        blob = git('hash-object', '--no-filters', str(paths.DATA/order)).stdout.strip()
        if git('rev-parse', f'{commit}:{order}').stdout.strip() != blob:
            raise ValueError('本地提交中的订单与原件不符')
        pushed = online._push(git, repo, True, receipt=True)
        if git('rev-parse', f'{pushed}:{order}').stdout.strip() != blob:
            raise ValueError('推送提交中的订单与原件不符')
        return {'pushed': True, 'commit': pushed, 'error': None}
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        error = f'本地已提交、未推送：{exc}' if commit else str(exc)
        log(f'模拟单备份失败：{error}')
        return {'pushed': False, 'commit': commit, 'error': error}


def _daily_hashes(day):
    files = [p for p in paths.day_dir(day).glob('*') if p.name in DAILY]
    files.append(paths.DATA/'brief'/f'{day}.json')
    return {p.relative_to(paths.DATA).as_posix():hashlib.sha256(p.read_bytes()).hexdigest()
            for p in files if p.is_file() and p.resolve()==p.absolute()}


def _mainline_files():
    for folder in (paths.DATA/'mainline').glob('????-??-??'):
        if not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', folder.name):
            continue
        for path in folder.glob('*.json'):
            if re.fullmatch(r'(?:(?:[01][0-9]|2[0-3])[0-5][0-9]|status(?:-[0-9]{12})?)\.json', path.name):
                yield path
    for name in ('scorecard.json','成绩单.md'):
        yield paths.DATA/'scorecard'/name


def _copy_files(repo, files):
    added = []
    for src in files:
        if not src.is_file() or src.resolve() != src.absolute():
            continue
        rel = src.relative_to(paths.DATA); dst = repo / rel
        if not dst.exists() or not filecmp.cmp(src,dst,shallow=False):
            dst.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(src,dst)
        added.append(rel.as_posix())
    return added


def _commit(git, added, message, day=None):
    online._check_index(git, added)
    for i in range(0,len(added),100):
        git('-c','core.autocrlf=false','add','--',*added[i:i+100])
    if day is not None:
        # 旧索引可能把 CRLF 转成 LF。普通 add 会跳过工作树未变的文件。
        originals = [name for name in added if name.startswith(f'daily/{day}/') or name==f'brief/{day}.json']
        if originals:
            git('-c','core.autocrlf=false','add','--renormalize','--',*originals)
    online._check_index(git, added)
    if git('diff','--cached','--quiet',check=False).returncode:
        git('commit', '-q', '-m', message)


def _has_unpushed(git):
    ref = 'refs/remotes/origin/main'
    return (git('rev-parse','--verify','--quiet',ref,check=False).returncode != 0
            or bool(git('rev-list','-1',ref+'..main').stdout.strip()))


def sync_mainline(log):
    """只补主线凭据，不消费日档 pending，也不改成绩单引用的推送回执。"""
    if not paths.core_only() or not paths.enabled('backup') or not (paths.DATA/'backup_enabled').is_file():
        return
    repo = paths.DATA/'backup'
    git = partial(online._git, cwd=repo)
    try:
        if not (repo/'.git').is_dir():
            repo.mkdir(exist_ok=True)
            git('init','-q','-b','main')
            git('remote','add','origin',REMOTE)
        online._check_remote(git, REMOTE)
        added = _copy_files(repo, _mainline_files())
        if added:
            _commit(git, added, '备份主线清单、状态和成绩单')
        if not git('rev-parse','--verify','--quiet','refs/heads/main',check=False).returncode and _has_unpushed(git):
            online._push(git, repo, True, receipt=True)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log(f'主线凭据备份失败，下次补推：{exc}')


def check_receipt(day):
    repo = paths.DATA/'backup'
    try:
        proof = json.loads((paths.DATA/'backup-receipts'/f'{day}.json').read_bytes())
        files = _daily_hashes(day)
        if (proof['day'] != str(day) or proof['files'] != files or proof['pushed'] is not True
                or (not paths.core_only() and f'brief/{day}.json' not in files)
                or not all(f'daily/{day}/{name}' in files for name in ('market.csv','picks.csv','summary.json'))):
            return False, '备份日期或原件摘要不符'
        commit = proof['commit']
        if not re.fullmatch('[0-9a-f]{40}',commit):
            return False, '备份提交号无效'
        git = partial(online._git,cwd=repo)
        online._check_remote(git,REMOTE)
        tip = git('rev-parse','refs/remotes/origin/main').stdout.strip()
        git('merge-base','--is-ancestor',commit,tip)
        online._verify_files(commit,files,repo=repo)
        if tip != commit:
            online._verify_files(tip,files,repo=repo)
        return True, f'{day} 推送回执 {commit[:12]}，核对 {len(files)} 份日档'
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return False, '未核实推送回执和对应提交'


def sync(log, day=None, *, note=False):
    if not paths.enabled('backup'):
        return
    repo = paths.DATA / 'backup'
    if not (paths.DATA / 'backup_enabled').is_file():
        if day is not None:
            msg = '没开备份（缺 data/backup_enabled）'
            log(msg)
            try:
                run_status.record('backup', 'skip', msg)
            except OSError as exc:
                log(f'备份状态记录失败：{exc}')
        return
    if day is None and not note and not (repo/'.git').is_dir():
        return
    git = partial(online._git, cwd=repo)
    try:
        if not (repo/'.git').is_dir():
            repo.mkdir(exist_ok=True)
            git('init','-q','-b','main')
            git('remote','add','origin',REMOTE)
        online._check_remote(git, REMOTE)
        # git add 前失败时还没有待推的提交，需要记住下次重扫白名单。
        pending = repo / '.git' / 'ashare-daily-pending'
        if not note and day is None and pending.is_file():
            day = date.fromisoformat(pending.read_text(encoding='ascii'))
        if note:
            if paths.NOTES.resolve() != paths.NOTES.absolute():
                raise ValueError('点评文件不是本地普通文件')
            content = paths.NOTES.read_bytes()
            note_day = date.fromisoformat(json.loads(content)['day'])
            rel = Path('notes') / f'{note_day}.json'
            (repo / rel.parent).mkdir(exist_ok=True)
            (repo / rel).write_bytes(content)
            added = [rel.as_posix()]
            message = f'备份点评 {note_day}'
        elif day is not None:
            tmp = pending.with_suffix('.tmp')
            tmp.write_text(str(day), encoding='ascii')
            tmp.replace(pending)
            files = [paths.DATA / name for name in FILES]
            files.extend(brief.archives())
            files += _paper_files()
            files += [p for p in paths.DAILY.glob('????-??-??/*') if p.name in DAILY]
            files += [p for p in (paths.DATA/'themes').glob('*.csv') if re.fullmatch(r'\d{4}-\d\d-\d\d(?:_blocks)?\.csv',p.name)]
            if paths.core_only():
                files.extend(_mainline_files())
            added = _copy_files(repo, files)
            message = f'备份 {day}'
        if note or day is not None:
            _commit(git, added, message, None if note else day)
        if git('rev-parse','--verify','--quiet','refs/heads/main',check=False).returncode:
            return
        if day is None and not _has_unpushed(git):
            return
        commit = online._push(git, repo, True, receipt=True)
        if day is not None and not note:
            from .daily import _write_text
            hashes = _daily_hashes(day)
            if hashes:
                online._verify_files(commit, hashes, repo=repo)
            proof = dict(day=str(day),commit=commit,files=hashes,pushed=True,at=datetime.now().isoformat(timespec='seconds'))
            _write_text(json.dumps(proof),paths.DATA/'backup-receipts'/f'{day}.json')
            pending.unlink(missing_ok=True)
        result, msg = 'ok','每日数据已备份'
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        result, msg = 'error',f'每日备份失败：{exc}'
    log(msg)
    try:
        run_status.record('backup',result,msg)
    except OSError as exc:
        log(f'备份状态记录失败：{exc}')
