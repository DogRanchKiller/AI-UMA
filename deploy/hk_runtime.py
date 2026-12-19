"""香港独立目录的 cron 入口。行情沿用 duty，试跑数据与迁入的正式存档分开。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import csv
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time


os.umask(0o077)
ROOT = Path(__file__).resolve().parent
ACTIVE = ROOT/'continuation'
FORMAL = ROOT/'state'
PRE = Path.home()/'ashare-preopen'
NOW = datetime.now(timezone(timedelta(hours=8)))
os.environ.update(TZ='Asia/Shanghai', OMP_NUM_THREADS='1', OPENBLAS_NUM_THREADS='1')


def handover():
    from ashare import exchange_calendar
    config = json.loads((ROOT/'handover.json').read_bytes())
    old = Path(config['source'])
    if not old.is_absolute() or old.resolve() in (FORMAL.resolve(),ACTIVE.resolve()) or not old.is_dir():
        raise ValueError('请核对接续来源实例')
    last = date.fromisoformat(config['last'])
    start = exchange_calendar.next_session(last)
    if exchange_calendar.is_session(last) is not True or start is None:
        raise ValueError('接续交易日历待核')
    return old.resolve(),last,start


def ready():
    if not (ACTIVE/'prepared').is_file():
        return False
    old,last,start = handover()
    return (ACTIVE/'prepared').read_text() == f'{old}\n{last}\n{start}' and all((ACTIVE/key).is_file() for key in (
        'prepared', 'private_jobs_enabled', 'data/bars.csv.gz', 'data/picks.csv', 'data/track.csv',
        f'data/decision/D1/plans/{start}.json', '复盘/趋势研究.html'))


def prepare():
    if (FORMAL/'formal_enabled').is_file() or ready():
        return
    if ACTIVE.exists() and (not ACTIVE.is_dir() or any(ACTIVE.iterdir())):
        raise RuntimeError('接续目录不完整，保留原件待核')
    OLD,LAST,START = handover()
    if NOW.date() < LAST or (NOW.date()==LAST and NOW.hour<15):
        raise RuntimeError('来源交易日尚未收盘')
    if (OLD.parent/'trial-active').exists() or not (OLD.parent/'trial-ended').is_file():
        raise RuntimeError('缺旧试跑退场回执')
    if (OLD/'publish_enabled').exists() or not (OLD/'private_jobs_enabled').is_file():
        raise RuntimeError('旧目录运行模式变化')
    source = OLD/'data'
    if any(p.parent.name>str(LAST) and p.read_text()=='已发布' for p in (source/'daily').glob('????-??-??/published.txt')):
        raise ValueError('来源已有更新的收盘日，请重新核定接续日期')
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
        (root/'prepared').write_text(f'{OLD}\n{LAST}\n{START}')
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


def current_home():
    old,last,start = handover()
    if NOW.date()<start:
        raise RuntimeError('未到接续交易日')
    if (FORMAL/'formal_enabled').is_file():
        days = {str(last)}
        for home in (old,ACTIVE):
            days.update(p.parent.name for p in (home/'data/daily').glob('????-??-??/published.txt')
                        if p.parent.name>=str(last) and p.read_text()=='已发布')
        for day in sorted(days):
            target = FORMAL/'data/daily'/day
            if (not all((target/name).is_file() and (target/name).stat().st_size for name in ('published.txt','market.csv','summary.json','picks.csv'))
                    or (target/'published.txt').read_text(encoding='utf8')!='已发布'
                    or (target/'rebuild_snapshot.pending').exists()):
                raise RuntimeError('正式档未补齐香港收盘日 '+day)
            summary = json.loads((target/'summary.json').read_bytes())
            with (target/'market.csv').open(encoding='utf-8-sig', newline='') as stream:
                dates = {row.get('trade_date') for row in csv.DictReader(stream)}
            if dates != {day} or summary.get('day') != day or summary.get('partial_snapshot'):
                raise RuntimeError('正式档未补齐香港收盘日 '+day)
        return FORMAL
    if not ready():
        raise RuntimeError('接续目录未就绪，请核对来源和退场记录')
    if (ACTIVE/'publish_enabled').exists():
        raise RuntimeError('禁止从试跑目录正式发布')
    return ACTIVE


def run(mode):
    sys.path.insert(0,str(ROOT/'app'))
    if mode=='prepare':
        return prepare()
    source = current_home()
    if not (source/'private_jobs_enabled').is_file():
        raise RuntimeError('未启用独立任务')
    os.environ['ASHARE_HOME']=str(source)
    if mode in ('midday','close','feed'):
        # 接续后统一由 duty 采集。
        return
    if mode=='preopen':
        sys.path.insert(0,str(PRE))
        import hk_preopen as pre
        pre.STATE,pre.DATA = source,source/'data'
        send = pre.send
        def send_brief(day,text,url):
            if url and (source/'publish_enabled').is_file():
                try:
                    url = publish_brief(day,url)
                except Exception as exc:
                    print(day,'短地址未发布，保留加密全文链接',type(exc).__name__)
            return send(day,text,url)
        with (PRE/'job.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            pre.main('morning',deliver=send_brief)
        return
    if mode=='wealth':
        subprocess.run([sys.executable,'-B',str(ROOT/'hk_wealth.py'),'live'],check=True,timeout=600)
        return
    os.environ['PATH'] = str(ROOT/'bin')+os.pathsep+os.environ['PATH']
    os.environ.update(GIT_AUTHOR_NAME='AI-UMA Hong Kong', GIT_COMMITTER_NAME='AI-UMA Hong Kong',
                      GIT_AUTHOR_EMAIL='hk@users.noreply.github.com', GIT_COMMITTER_EMAIL='hk@users.noreply.github.com')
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
