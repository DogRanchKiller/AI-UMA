"""香港私有冷备。校验后轮换，恢复沿用 ashare.cloud.restore 的清单校验。"""
from datetime import date, datetime
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

from hk_runtime import ROOT, ACTIVE, FORMAL, PRE, handover

sys.path.insert(0,str(ROOT/'app'))
from ashare import cloud, paths


def business():
    from ashare import local_backup
    data = paths.DATA
    files = set(cloud._state_files(False)) | set(cloud._history_files()) | set(local_backup._sources())
    for pattern in ('trend_research/**/*.json','acceptance/wealth/R04/????-??-??/baskets.json',
                    'acceptance/wealth/W02/hongkong/*/*.json*',
                    'acceptance/wealth/W02/hongkong/*/*.done','minute/????-??-??/guard.jsonl',
                    'ai-trial/????-??-??/*.json','ai-trial/????-??-??/attempts/*/*.json',
                    'ai-runs/????-??-??/*.json','ai-runs/????-??-??/attempts/*/*.json',
                    'evolution/runs/????????.json','evolution/registrations/*.json',
                    'evolution/lab/????-??-??/*/manifest.json','evolution/lab/????-??-??/*/result.json',
                    'research/evo-r21/registration.json','research/evo-r21/lock.json',
                     'research/evo-r21/forward/????-??-??.json','research/evo-r21/forward/????-??-??.md',
                     'research/evo-r21/daily/increments/*/*.csv','research/evo-r21/daily/increments/*/*.parquet',
                     'research/evo-r21/daily/increments/*/*.json','research/evo-r21/daily/status.json',
                    'automation/????-??-??/*.json','automation/latest.json','runs.jsonl','status.json',
                    'online_receipt.json','online_repack.pending','pages_readback.json'):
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
        reference.write_text(json.dumps(dict(source=str(OLD), last=str(last))),encoding='utf8')
        yield reference,reference.name
        homes.append(OLD)
    # 停用任务或切换正式目录后，接续期间的独立账本仍需保存。
    if (ACTIVE/'data').is_dir():
        homes.append(ACTIVE)
    elif (ACTIVE/'prepared').exists():
        raise ValueError('接续标记存在但缺少业务目录')
    for home in homes:
        names = json.loads(subprocess.check_output([sys.executable,'-B',__file__,'inventory'],
                          env=dict(os.environ,ASHARE_HOME=str(home)),timeout=300))
        prefix = {OLD:'previous', PRE/'state':'preopen/state'}.get(home,home.name)
        for name in names:
            yield home/name, prefix+'/'+name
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
    for pattern in ('analysis-*.json','self-test-once.json','wechat_hk.py'):
        for p in (Path.home()/'.ashare-wechat').glob(pattern):
            yield p,'wechat/'+p.name


def verify_books(check, archive, digest, folder):
    # 仅在 cloud.restore 已核对整包和所有文件后调用。落后的账本不能使新采集的证据随临时目录消失。
    for home in ('state','previous','continuation'):
        if not (check/home).is_dir():
            continue
        try:
            books = subprocess.check_output([sys.executable,'-I','-B',check/'app/deploy/recover_hk.py','books'],
                           env=dict(os.environ,ASHARE_HOME=str(check/home)),cwd=check/'app',timeout=300)
        except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
            pending = folder/'pending.tar.gz'
            proof = archive.parent/'pending.tar.sha256'
            proof.write_text(f'{digest}  {pending.name}\n')
            archive.replace(pending)
            proof.replace(pending.with_suffix('.sha256'))
            print('账本核验未通过',home,'仅保留待核包',pending.name,flush=True)
            raise
        print('恢复业务核验',home,json.loads(books.splitlines()[-1])['day'])


def save():
    folder = ROOT/'private-backup'
    folder.mkdir(mode=0o700,exist_ok=True)
    day = date.today()
    target = folder/f'hongkong-{day.toordinal()%3}.tar.gz'
    with tempfile.TemporaryDirectory(dir=folder) as t:
        archive = Path(t)/target.name
        entries = {}
        with tarfile.open(archive,'x:gz',compresslevel=1) as tar:
            for src,name in sources(Path(t)):
                if name in entries:
                    continue
                if src.resolve()!=src or not src.is_file():
                    raise ValueError('非普通备份源 '+name)
                before = src.stat()
                with src.open('rb') as f:
                    entries[name] = hashlib.file_digest(f,'sha256').hexdigest()
                tar.add(src,arcname=name,recursive=False)
                if src.stat().st_mtime_ns!=before.st_mtime_ns:
                    raise ValueError('备份期间发生变化 '+name)
            cron = ROOT/'cron.installed'
            lines = cron.read_text().splitlines() if cron.is_file() else []
            schedule = ''.join(s+'\n' for s in lines if s.endswith('# uma-full-hk')).encode()
            item = tarfile.TarInfo('hongkong.cron')
            item.size = len(schedule)
            tar.addfile(item,io.BytesIO(schedule))
            entries[item.name] = hashlib.sha256(schedule).hexdigest()
            cloud._manifest(tar,str(day),entries)
        with archive.open('rb') as f:
            digest = hashlib.file_digest(f,'sha256').hexdigest()
        check = Path(t)/'restored'
        cloud.restore(archive,check,digest)
        for name in ('hk_runtime.py','hk_backup.py','app/ashare/duty.py','state/data/paper/account.json',
                     'state/data/paper-a2/account.json','state/data/wt/finance-1217/ashare/wealth_service.py',
                     'office/office.json','office/market.json','office/quotes.js','preopen/hk_preopen.py',
                     'preopen/state/data/bars.csv.gz','preopen/state/复盘/趋势研究.html','bin/git',
                     'state/data/review/p0-1217/pc-probe.json.gz','state/data/wt/finance-1217/ashare/assets/wealth-push.webmanifest'):
            if not (check/name).is_file():
                raise ValueError('恢复缺文件 '+name)
        if not os.access(check/'bin/git',os.X_OK):
            raise ValueError('恢复的 Git 入口无法执行')
        verify_books(check, archive, digest, folder)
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
        proof = Path(t)/'digest'
        proof.write_text(f'{digest}  {target.name}\n')
        archive.replace(target)
        proof.replace(target.with_suffix('.sha256'))
        record = dict(day=str(day), name=target.name, sha256=digest, files=len(entries),
                      bytes=target.stat().st_size, mtime=target.stat().st_mtime_ns,
                      verified=datetime.now().astimezone().isoformat())
        receipt = Path(t)/'verified.json'
        receipt.write_text(json.dumps(record), encoding='utf8')
        receipt.replace(folder/receipt.name)
        print(day,target.name,len(entries),target.stat().st_size,digest)


if __name__=='__main__':
    os.umask(0o077)
    if sys.argv[1:]==['inventory']:
        business()
    elif sys.argv[1:]==['save']:
        save()
    else:
        raise SystemExit('用法：hk_backup.py save')
