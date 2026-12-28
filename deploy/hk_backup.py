"""香港私有冷备。内容去重存放，每晚完整恢复核验后轮换清单。"""
from datetime import date, datetime
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import tempfile

from hk_runtime import ROOT, ACTIVE, FORMAL, PRE, handover

sys.path.insert(0,str(ROOT/'app'))
from ashare import backup_store as store, cloud, paths


def business():
    from ashare import local_backup
    data = paths.DATA
    files = set(cloud._state_files(False)) | set(cloud._history_files()) | set(local_backup._sources())
    for pattern in ('trend_research/**/*.json','raw/tdx-day/????-??-??.zip','acceptance/wealth/R04/????-??-??/baskets.json',
                    'finance-packets/????-??-??/*.json','raw/tdx-day/*.receipt.json','daily/????-??-??/*.receipt.json',
                    'acceptance/wealth/W02/hongkong/*/*.json*',
                     'acceptance/wealth/W02/hongkong/*/*.done','minute/????-??-??/guard.jsonl',
                     'minute/????-??-??/scout-monitor.json',
                       'ai_million/**/*.json','session-review/????-??-??/**/*.json',
                      'quote-groups/????-??-??.json', 'personal/'+'[0-9]'*8+'.json',
                     'minute/????-??-??/scout-eligibility.json','scout/????-??-??/*/review-*.json',
                     'scout/????-??-??/*/plan-*.json','decision/supplements/????-??-??/*.json',
                    'ai-trial/????-??-??/*.json','ai-trial/????-??-??/attempts/*/*.json',
                    'ai-runs/????-??-??/*.json','ai-runs/????-??-??/attempts/*/*.json',
                    'evolution/runs/????????.json','evolution/registrations/*.json',
                    'evolution/screen/*/*.json',
                    'evolution/lab/????-??-??/*/manifest.json','evolution/lab/????-??-??/*/result.json',
                    'research/evo-r21/registration.json','research/evo-r21/lock.json',
                     'research/evo-r21/forward/????-??-??.json','research/evo-r21/forward/????-??-??.md',
                     'research/evo-r21/daily/increments/*/*.csv','research/evo-r21/daily/increments/*/*.parquet',
                     'research/evo-r21/daily/increments/*/*.json','research/evo-r21/daily/status.json',
                    'automation/????-??-??/*.json','automation/latest.json','automation/alert-state.json','runs.jsonl','status.json',
                     'market-links/links.sqlite','online_receipt.json','online_repack.pending','pages_readback.json'):
        files.update(data.glob(pattern))
    files.update(paths.REPORTS.glob('*.html'))
    files.update(paths.REPORTS.glob('*.md'))
    print(json.dumps(sorted(p.relative_to(paths.HOME).as_posix() for p in files)))


def sources(work):
    # 各目录的账本核验要在独立进程内解析 ASHARE_HOME。
    homes = [FORMAL,PRE/'state']
    OLD = None
    if (ROOT/'handover.json').is_file():
        OLD,last,_ = handover()
        if (OLD.parent/'trial-ended').read_text('utf8').strip() != hashlib.sha256((OLD.parent/'manifest.json').read_bytes()).hexdigest():
            raise ValueError('退场回执与旧实例清单不符')
        for name in ('trial-ended', 'manifest.json'):
            yield OLD.parent/name, 'previous-source/'+name
        reference = work/'handover.reference.json'
        ref = dict(source=str(OLD), last=str(last))
        paused = json.loads((ROOT/'handover.json').read_bytes()).get('paused_sessions')
        if paused:
            ref['paused_sessions'] = paused
        reference.write_text(json.dumps(ref),encoding='utf8')
        yield reference,reference.name
        homes.append(OLD)
    # 停用任务或切换正式目录后，接续期间的独立账本仍需保存。
    if (ACTIVE/'data').is_dir():
        homes.append(ACTIVE)
    elif (ACTIVE/'prepared').exists():
        raise ValueError('接续标记存在但缺少业务目录')
    for home in homes:
        prefix = {OLD:'previous', PRE/'state':'preopen/state'}.get(home,home.name)
        if home != PRE/'state':
            from deploy.hk_book_proof import capture
            proof = work/f'{prefix}-books.json'
            proof.write_text(json.dumps(capture(home/'data')), encoding='utf8')
            yield proof, prefix+'/book-proof.json'
        names = json.loads(subprocess.check_output([sys.executable,'-B',__file__,'inventory'],
                          env=dict(os.environ,ASHARE_HOME=str(home)),timeout=300))
        for name in names:
            yield home/name, prefix+'/'+name
    if (FORMAL/'data/research/evo-r21/lock.json').exists():
        names = json.loads(subprocess.check_output([sys.executable,'-B','-c',
            'from ashare import forward_daily as d; import json; print(json.dumps(d.manifest()))'],
            cwd=ROOT/'app', env=dict(os.environ,ASHARE_HOME=str(FORMAL)),timeout=300))
        for name in names:
            base = FORMAL if name.startswith('data/') else ROOT/'app'
            yield base/name, base.name+'/'+name
    finance = FORMAL/'data/wt/finance-1217'
    apps = [(ROOT/'app','app'),(finance,'state/data/wt/finance-1217'),(PRE/'app','preopen/app')]
    if OLD in homes:
        apps.append((OLD.parent/'app','previous-app'))
    for root, prefix in apps:
        for pattern in cloud.APP+cloud.EXTRA_APP+('scripts/run_background.pyw', 'docs/趋势研究.md'):
            for p in root.glob(pattern):
                yield p,prefix+'/'+p.relative_to(root).as_posix()
    for p in (finance/'data').glob('*-test/**/*'):
        if p.is_file() and p.suffix in ('.gz','.parquet','.json','.txt'):
            yield p,p.relative_to(ROOT).as_posix()
    catalog = finance/'data/db-test/catalog'
    current = json.loads((catalog/'current.json').read_bytes())
    for ext in ('sqlite','duckdb'):
        p = catalog/f"{current['slot']}.{ext}"
        yield p,p.relative_to(ROOT).as_posix()
    for batch in current['batches']:
        if len(batch)!=64 or any(c not in '0123456789abcdef' for c in batch):
            raise ValueError('金融批次编号无效')
        for name in ('manifest.json','manifest.sha256','bronze/market.csv','bronze/pc-probe.json.gz',
                     'gold/checks.parquet','silver/flows.parquet','silver/quotes.parquet'):
            p = finance/'data/finance-local/batches'/batch/name
            yield p,p.relative_to(ROOT).as_posix()
    for pattern in ('hk_*.py','bin/git','reader/preopen.html','office/office.json','office/market.json',
                    'app/docs/完整项目部署.md','app/deploy/hk_probe.py',
                    'app/deploy/observer.py','app/deploy/recover_hk.py','app/deploy/test_*.py',
                    'app/deploy/hk_*.py',
                     'app/deploy/install_hk.py','app/deploy/wealth/ashare/finance_db.py',
                     'app/deploy/wechat_hk.py','app/deploy/wealth/ashare/brief.py',
                    'state/data/wt/finance-1217/ashare/assets/wealth-push.webmanifest',
                    'state/data/wt/finance-1217/tests/wealth-push.test.cjs','state/data/review/p0-1217/pc-probe.json.gz',
                    'office/quotes.js','office/private-trial/desk.json','office/close-research/*.json',
                    'feed/data/acceptance/wealth/W02/hongkong/*/*.json*','feed/data/acceptance/wealth/W02/hongkong/*/*.done',
                    'feed/data/brief/*.json','feed/data/acceptance/wealth/R04/????-??-??/baskets.json',
                    'continuation/prepared',
                    'replay/*/*.json*'):
        for p in ROOT.glob(pattern):
            yield p,p.relative_to(ROOT).as_posix()
    for pattern in ('hk_preopen.py','reports/*.json','app/docs/模拟账户完善讨论-2026-12-07.md'):
        for p in PRE.glob(pattern):
            yield p,'preopen/'+p.relative_to(PRE).as_posix()
    for pattern in ('analysis-*.json','incident-*.json','self-test-once.json','wechat_hk.py'):
        for p in (Path.home()/'.ashare-wechat').glob(pattern):
            yield p,'wechat/'+p.name


def verify_books(check, archive, digest, folder):
    # 仅在 store.restore 已核对清单和所有文件后调用。落后的账本不能使新采集的证据随临时目录消失。
    from deploy.recover_hk import check_disabled
    check_disabled(check)
    results = {}
    for home in ('state','previous','continuation'):
        if not (check/home).is_dir():
            continue
        try:
            books = subprocess.check_output([sys.executable,'-I','-B',check/'app/deploy/recover_hk.py','books'],
                           env=dict(os.environ,ASHARE_HOME=str(check/home)),cwd=check/'app',timeout=300)
        except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
            pending = folder/'pending.json'
            proof = folder/'pending.sha256.tmp'
            proof.write_text(f'{digest}  {pending.name}\n')
            archive.replace(pending)
            proof.replace(pending.with_suffix('.sha256'))
            print('账本核验未通过',home,'仅保留待核清单',pending.name,flush=True)
            raise
        result = json.loads(books.splitlines()[-1])
        results[home] = {name: result[name]['through'] for name in ('A1', 'A2', 'D1')}
        for name in ('ai_million', 'tracking_days', 'personal', 'accounts_sha256', 'stopped_verified'):
            if name in result:
                results[home][name] = result[name]
        for name in ('A1','A2'):
            if 'proof' in result[name]:
                results[home][name+'_proof'] = result[name]['proof']
        if 'paused_since' in result['D1'] or result['D1'].get('pending'):
            results[home]['d1_pending'] = result['D1']['pending']
        if 'r21_files' in result:
            results[home]['r21_files'] = result['r21_files']
            results[home]['r21_through'] = result['r21_through']
        print('恢复业务核验',home,result['day'],list(results[home]))
    return results


def active_schedule():
    # 只保存本项目实际安装的行。升级后的 cron.installed 可能还指向上一版。
    rows = subprocess.check_output(['crontab', '-l']).splitlines()
    jobs = [line for line in rows if line.rstrip().endswith(b'# uma-full-hk')]
    if not jobs and (FORMAL/'formal_enabled').is_file():
        raise ValueError('正式实例缺少在用调度')
    return b''.join(line + b'\n' for line in jobs)


def check_space(rows, folder):
    # 新增内容和隔离恢复会同时占盘。先算够再写，避免写满磁盘连累其他任务。
    raw = sum(row[1] for row in rows.values())
    fresh = sum({row[0]: row[1] for row in rows.values() if not store.find(folder, row[0])}.values())
    need = raw + fresh + (1 << 30)
    free = shutil.disk_usage(folder).free
    if free < need:
        raise ValueError(f'磁盘空间不足，备份需 {need >> 20} MiB，剩 {free >> 20} MiB。未写新备份，保留上次完整备份')


def collect(work):
    """返回 `{名称: [摘要, 大小, 权限, 修改时间]}`、`{摘要: 原件}` 和依赖版本。"""
    schedule = work/'hongkong.cron'
    schedule.write_bytes(active_schedule())
    deps = cloud._dependencies()
    versions = work/'runtime-versions.txt'
    versions.write_text(''.join(f'{k}=={v}\n' for k, v in sorted(deps.items())), encoding='utf8', newline='\n')
    rows, origin = {}, {}
    # 版本表以实际依赖为准，先登记，同名源文件不再覆盖。
    for src, name in [(versions, 'app/runtime-versions.txt'), *sources(work), (schedule, schedule.name)]:
        if name in rows:
            continue
        if src.resolve() != src or not src.is_file():
            raise ValueError('非普通备份源 '+name)
        before = src.stat()
        key = store.digest(src)
        after = src.stat()
        if (after.st_mtime_ns, after.st_size) != (before.st_mtime_ns, before.st_size):
            raise ValueError('备份期间发生变化 '+name)
        rows[name] = [key, before.st_size, before.st_mode & 0o777, before.st_mtime_ns]
        origin.setdefault(key, src)
    return rows, origin, deps


def publish(archive, target, receipt, record):
    # 同一轮换位重跑时，直到新回执落盘都保留上次核过的清单。对象仍在同一目录。
    folder = target.parent
    verified = folder/'verified.json'
    previous = json.loads(verified.read_bytes()) if verified.exists() else {}
    saved = folder/'last-good.json'
    proof = receipt.with_name('digest')
    proof.write_text(f"{record['sha256']}  {target.name}\n")
    receipt.write_text(json.dumps(record), encoding='utf8')
    overlap = previous.get('name') == target.name
    if overlap:
        if target.exists() and store.digest(target) == previous['sha256']:
            shutil.copy2(target, saved)
        if store.digest(saved) != previous['sha256']:
            raise ValueError('上次核验清单不符，停止轮换')
    try:
        archive.replace(target)
        proof.replace(target.with_suffix('.sha256'))
        receipt.replace(verified)
    except OSError:
        if overlap:
            saved.replace(target)
            target.with_suffix('.sha256').write_text(f"{previous['sha256']}  {target.name}\n")
        raise
    saved.unlink(missing_ok=True)


def save():
    folder = ROOT/'private-backup'
    folder.mkdir(mode=0o700,exist_ok=True)
    day = date.today()
    target = folder/f'hongkong-{day.toordinal()%3}.json'
    with tempfile.TemporaryDirectory(dir=folder) as t:
        rows, origin, deps = collect(Path(t))
        check_space(rows, folder)
        for key, src in origin.items():
            store.put(folder, src, key)
        app = {name: row[0] for name, row in rows.items() if name.startswith('app/')}
        version = hashlib.sha256(json.dumps(app, sort_keys=True).encode()).hexdigest()
        # 清单要和 objects 同目录才能恢复，先用临时名，核完再换正式名。
        archive = folder/'checking.tmp'
        archive.write_text(json.dumps(dict(format=store.FORMAT, day=str(day), version=version, python=platform.python_version(),
                                           dependencies=deps, files=rows), ensure_ascii=False, sort_keys=True), encoding='utf8')
        digest = store.digest(archive)
        check = Path(t)/'restored'
        try:
            store.restore(archive, check, digest)
        except store.Damaged as exc:
            # 以前存的内容坏了，用今晚的原件补一次；再坏就报错。
            print(exc, '，从原件重存', flush=True)
            store.drop(folder, exc.digest)
            store.put(folder, origin[exc.digest], exc.digest)
            store.restore(archive, check, digest)
        for name in ('hk_runtime.py','hk_backup.py','app/ashare/duty.py','state/data/paper/account.json',
                     'state/data/paper-a2/account.json','state/data/wt/finance-1217/ashare/wealth_service.py',
                     'office/office.json','office/market.json','office/quotes.js','preopen/hk_preopen.py',
                     'preopen/state/data/bars.csv.gz','preopen/state/复盘/趋势研究.html','bin/git',
                     'state/data/review/p0-1217/pc-probe.json.gz','state/data/wt/finance-1217/ashare/assets/wealth-push.webmanifest'):
            if not (check/name).is_file():
                raise ValueError('恢复缺文件 '+name)
        if not os.access(check/'bin/git',os.X_OK):
            raise ValueError('恢复的 Git 入口无法执行')
        books = verify_books(check, archive, digest, folder)
        # DuckDB 视图绑定原机绝对路径。用恢复件在内存重建视图，避免误读在线文件。
        finance = check/'state/data/wt/finance-1217'
        subprocess.run([sys.executable,'-B','-c','''
import json
from ashare import finance_db as db, finance_lookup as query
batches = json.loads((db._CATALOG/'current.json').read_bytes())['batches']
with db.duckdb.connect(':memory:',config=db._CONFIG) as conn:
    for i,(key,digest) in enumerate(batches.items(),1):
        db._verify(conn,i,key,digest,create=True)
        db._verify(conn,i,key,digest)
    if query._V2 not in batches:
        raise ValueError('缺 V2 资金对照批次')
    print('恢复金融批次',len(batches))
'''],cwd=finance,env=dict(os.environ,PYTHONPATH=str(ROOT.parent/'deps-1218')),check=True,timeout=120)
        record = dict(day=str(day), name=target.name, sha256=digest, files=len(rows), books=books,
                      schedule_lines=len((check/'hongkong.cron').read_bytes().splitlines()),
                      bytes=archive.stat().st_size, mtime=archive.stat().st_mtime_ns,
                      verified=datetime.now().astimezone().isoformat())
        publish(archive, target, Path(t)/'verified.json', record)
        # 新备份核验通过后，才退掉同一轮换位的旧整包和没人引用的内容。
        for suffix in ('.tar.gz', '.tar.sha256'):
            (folder/(target.stem+suffix)).unlink(missing_ok=True)
        gone = store.prune(folder)
        print(day,target.name,len(rows),f'内容库 {store.size(folder) >> 20} MiB，清掉 {gone >> 20} MiB',digest)


if __name__=='__main__':
    os.umask(0o077)
    if sys.argv[1:]==['inventory']:
        business()
    elif sys.argv[1:]==['save']:
        save()
    else:
        raise SystemExit('用法：hk_backup.py save')
