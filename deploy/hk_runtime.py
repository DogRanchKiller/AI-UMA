"""香港独立目录的 cron 入口。行情沿用 duty，试跑数据与迁入的正式存档分开。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
import fcntl
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time


os.umask(0o077)
ROOT = Path(__file__).resolve().parent
OLD = ROOT.parent/'ashare-20261216-224020-810423/state'
ACTIVE = ROOT/'continuation'
FORMAL = ROOT/'state'
PRE = Path.home()/'ashare-preopen'
NOW = datetime.now(timezone(timedelta(hours=8)))
START = date(2026,12,21)
LAST = date(2026,12,18)
os.environ.update(TZ='Asia/Shanghai', OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1')


def ready():
    return all((ACTIVE/key).is_file() for key in (
        'prepared', 'private_jobs_enabled', 'data/bars.csv.gz', 'data/picks.csv', 'data/track.csv',
        f'data/decision/D1/plans/{START}.json', '复盘/趋势研究.html'))


def prepare():
    if ready() or (FORMAL/'publish_enabled').is_file():
        return
    if ACTIVE.exists() and (not ACTIVE.is_dir() or any(ACTIVE.iterdir())):
        raise RuntimeError('接续目录不完整，保留原件待核')
    if NOW.date() < date(2026,12,19) or (NOW.date()==date(2026,12,19) and NOW.hour<14):
        raise RuntimeError('旧批次尚未到退场时间')
    if (OLD.parent/'trial-active').exists() or not (OLD.parent/'trial-ended').is_file():
        raise RuntimeError('缺旧试跑退场回执')
    if (OLD/'publish_enabled').exists() or not (OLD/'private_jobs_enabled').is_file():
        raise RuntimeError('旧目录运行模式变化')
    source = OLD/'data'
    if (source/'daily'/str(LAST)/'published.txt').read_text()!='已发布':
        raise ValueError(f'缺香港 {LAST} 收盘原件')
    for name in ('bars.csv.gz','picks.csv','track.csv','info.csv','paper/account.json',
                 'paper-a2/account.json', f'decision/D1/plans/{START}.json'):
        if not (source/name).is_file() or not (source/name).stat().st_size:
            raise ValueError(f'接续缺少 {name}')
    with tempfile.TemporaryDirectory(dir=ROOT) as tmp, ExitStack() as locks:
        for path in OLD.glob('*.lock'):
            lock = locks.enter_context(path.open('rb'))
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        root = Path(tmp)/'state'
        for name in ('data','复盘'):
            shutil.copytree(OLD/name, root/name, ignore=shutil.ignore_patterns('cloud','local-backup','site','backup','site_key.json','backup_enabled','*.lock'))
        (root/'private_jobs_enabled').touch()
        (root/'inbox').mkdir()
        trend = PRE/'state/data/trend_research'
        if trend.is_dir() and not (root/'data/trend_research').exists():
            shutil.copytree(trend,root/'data/trend_research')
        # 老试跑没有行业和估值版本。只补正式迁入档中已封存的原件，不覆盖试跑期间的新记录。
        for pattern in ('brief/????-??-??.json', 'brief/industry/????-??-??.json',
                        'brief/value/????-??-??/*.json', 'brief/value/????-??-??/latest.txt',
                        'acceptance/wealth/R04/????-??-??/baskets.json', 'research/model-lab/audit-protocol.json'):
            for src in (FORMAL/'data').glob(pattern):
                dest = root/src.relative_to(FORMAL)
                if not dest.exists():
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src,dest)
        env = dict(os.environ,ASHARE_HOME=str(root))
        subprocess.run([sys.executable,'-B','-m','ashare.decision_feed','offline'],env=env,cwd=ROOT/'app',check=True,timeout=1500)
        # 离线重建可在趋势刷新失败时正常退出，直接用盘前程序复核封存日期、时间和报价。
        subprocess.run(['/usr/bin/python3','-I','-B','-c',
                        'import sys; sys.path.insert(0,sys.argv[1]); import hk_preopen as p; '
                        'p.STATE=p.Path(sys.argv[2]); p.DATA=p.STATE/"data"; '
                        'sys.exit(0 if p.inputs(p.date.fromisoformat(sys.argv[3]))["source"]==sys.argv[4] else 1)',
                        str(PRE),str(root),str(START),str(LAST)],check=True,timeout=90)
        (root/'prepared').write_text(str(START))
        root.rename(ACTIVE)
    print('香港独立副本已建立', NOW.isoformat())


def publish_brief(day, url):
    import requests
    blob = url.partition('#')[2]
    if not re.fullmatch('[A-Za-z0-9_-]{70,2000}',blob):
        raise ValueError('简报密文链接无效')
    template = (ROOT/'reader/preopen.html').read_bytes()
    if hashlib.sha256(template).hexdigest() != 'a52f0093a414b89fd14af24770b2b694bd6749c1ebb407a43835c50f723c0113':
        raise ValueError('简报模板待核')
    page = template.replace(b'location.hash.slice(1)',b"'"+blob.encode()+b"'").replace(b'else if(location.hash)openBrief()',b'else openBrief()')
    name = f'b{day:%Y%m%d}.html'
    ssh = 'ssh -oBatchMode=yes -oIdentitiesOnly=yes -oConnectTimeout=8 -oStrictHostKeyChecking=yes -oUserKnownHostsFile=~/.ssh/ai-uma-github-hosts -i ~/.ssh/ai-uma-hk-ashare-live'
    remote = 'git@github.com:DogRanchKiller/ashare-live.git'
    with tempfile.TemporaryDirectory(dir=ROOT) as folder:
        def git(*args):
            return subprocess.run(['git',*args],cwd=folder,env=dict(os.environ,GIT_SSH_COMMAND=ssh,GIT_TERMINAL_PROMPT='0'),
                                  timeout=45,capture_output=True,check=True).stdout.strip()
        git('clone','--quiet','--depth=1','--filter=blob:none','--no-checkout','--branch','main',remote,'.')
        git('read-tree','HEAD')
        if git('ls-files','--',name):
            raise ValueError('已有当日简报，保留原版')
        (Path(folder)/name).write_bytes(page)
        git('add','--',name)
        if git('diff','--cached','--name-only')!=name.encode():
            raise ValueError('简报发布文件不符')
        git('-c','user.name=AI-UMA Hong Kong','-c','user.email=hk@users.noreply.github.com','commit','-qm',f'发布 {day} 加密盘前简报')
        git('push','origin','HEAD:refs/heads/main')
    digest = hashlib.sha256(page).hexdigest()
    short = f'https://dogranchkiller.github.io/ashare-live/{name}?v={digest[:10]}'
    for delay in (15,20,30,45):
        time.sleep(delay)
        response = requests.get(short+f'&check={delay}',timeout=10,allow_redirects=False)
        if response.status_code==200 and hashlib.sha256(response.content).hexdigest()==digest:
            return short
    raise RuntimeError('短地址未上线')


def run(mode):
    if mode=='prepare':
        return prepare()
    source = OLD
    if NOW.date()>=START:
        if (FORMAL/'publish_enabled').is_file():
            # 迁入的正式档停在 17 日。接管前须补齐旧试跑和接续期已经完成的收盘日。
            for home in (OLD,ACTIVE):
                for marker in (home/'data/daily').glob('????-??-??/published.txt'):
                    day = marker.parent.name
                    if day<str(LAST) or marker.read_text()!='已发布':
                        continue
                    target = FORMAL/'data/daily'/day
                    if (not (target/'published.txt').is_file() or (target/'published.txt').read_text()!='已发布'
                            or not (target/'market.csv').is_file()):
                        raise RuntimeError('正式档未补齐香港收盘日 '+day)
            source = FORMAL
        elif ready():
            source = ACTIVE
        else:
            source = None
    if source is not None and source!=FORMAL and (source/'publish_enabled').exists():
        raise RuntimeError('禁止从试跑目录正式发布')
    if mode in ('midday','close','feed'):
        if source is None:
            subprocess.run(['/usr/bin/python3','-I','-B','hk_preopen.py',mode],cwd=PRE,check=True)
        return
    if mode=='preopen':
        sys.path.insert(0,str(PRE))
        import hk_preopen as pre
        if source in (ACTIVE,FORMAL):
            pre.STATE,pre.DATA = source,source/'data'
        send = pre.send
        def send_brief(day,text,url):
            if url:
                try:
                    url = publish_brief(day,url)
                except Exception as exc:
                    print(day,'短地址未发布，保留加密全文链接',type(exc).__name__)
            return send(day,text,url)
        with (PRE/'job.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            pre.main('morning',deliver=send_brief)
        return
    if source is None or not (source/'private_jobs_enabled').is_file():
        raise RuntimeError('行情目录未就绪，请核对 prepare.log 和退场记录')
    os.environ['ASHARE_HOME']=str(source)
    if mode=='wealth':
        subprocess.run([sys.executable,'-B',str(ROOT/'hk_wealth.py'),'live'],check=True,timeout=600)
        return
    if source==OLD:
        return
    os.environ['PATH'] = str(ROOT/'bin')+os.pathsep+os.environ['PATH']
    os.environ.update(GIT_AUTHOR_NAME='AI-UMA Hong Kong', GIT_COMMITTER_NAME='AI-UMA Hong Kong',
                      GIT_AUTHOR_EMAIL='hk@users.noreply.github.com', GIT_COMMITTER_EMAIL='hk@users.noreply.github.com')
    sys.path.insert(0,str(ROOT/'app'))
    from ashare import duty
    if mode not in ('tick','guard'):
        raise ValueError(mode)
    jobs = duty.due(NOW,mode=='guard')
    if jobs:
        with ThreadPoolExecutor(len(jobs)) as pool:
            codes = list(pool.map(lambda job:duty.launch(job,NOW), jobs))
        if any(codes):
            print(NOW.isoformat(),dict(zip(jobs,codes)),flush=True)
            raise SystemExit(1)


if __name__=='__main__':
    run(sys.argv[1])
