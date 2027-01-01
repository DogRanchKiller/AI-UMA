"""香港独立目录的 cron 入口。行情沿用 duty，试跑数据与迁入的正式存档分开。"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import argparse
import csv
from datetime import datetime, timezone, timedelta, date
from pathlib import Path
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
    path = ROOT/'handover.json'
    if not path.is_file():
        raise ValueError(f'缺少 {path}，请核对 source（旧实例 state 绝对路径）和 last（最后完整正式收盘日）；可用 check-handover --source 路径 --last YYYY-MM-DD 只读核对')
    try:
        config = json.loads(path.read_bytes())
    except ValueError as exc:
        raise ValueError('handover.json 无法解析') from exc
    if not isinstance(config, dict):
        raise ValueError('handover.json 需要 source 和 last')
    return handover_dates(config.get('source'), config.get('last'))


def handover_dates(source, stamp):
    from ashare import exchange_calendar
    if not isinstance(source, str) or not Path(source).is_absolute():
        raise ValueError('请核对接续来源 source，须为旧实例 state 的绝对路径')
    old = Path(source).resolve()
    if (old.name != 'state' or not old.is_dir() or FORMAL.is_symlink() or ACTIVE.is_symlink()
            or any(old.is_relative_to(home.resolve()) or home.resolve().is_relative_to(old) for home in (FORMAL, ACTIVE))):
        raise ValueError('请核对接续来源实例和独立目录')
    if not isinstance(stamp, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', stamp):
        raise ValueError('请核对接续日期 last，格式为 YYYY-MM-DD')
    last = date.fromisoformat(stamp)
    start = exchange_calendar.next_session(last)
    if exchange_calendar.is_session(last) is not True or start is None:
        raise ValueError('接续交易日历待核')
    return old,last,start


def verify_close(home, day):
    # 选定 ASHARE_HOME 前不能导入 daily 等业务模块，它们在导入时绑定账本路径。
    from ashare import board
    day = str(day)
    folder = home/'data/daily'/day
    page = home/'复盘'/f'{day}.html'
    required = [folder/name for name in ('market.csv','source.txt','picks.csv','summary.json','published.txt')]
    required.extend((page,page.with_suffix('.md')))
    missing = [p.name for p in required if (p.resolve() != p or not p.is_file() or not p.stat().st_size)]
    reason = f'{home.name} 未补齐香港收盘日 {day}'
    if missing:
        raise ValueError(reason+'：'+ '、'.join(missing))
    try:
        summary = json.loads((folder/'summary.json').read_bytes())
        with (folder/'market.csv').open(encoding='utf-8-sig', newline='') as stream:
            market = csv.DictReader(stream)
            if not {'trade_date','code','name','pct','amount','close'} <= set(market.fieldnames or ()):
                raise ValueError('行情列不齐')
            codes = set()
            for row in market:
                code = row['code'] or ''
                if row['trade_date'] != day or not board.is_main(code) or code in codes:
                    raise ValueError('行情日期或代码不符')
                codes.add(code)
        groups = {}
        with (folder/'picks.csv').open(encoding='utf-8-sig', newline='') as stream:
            picks = csv.DictReader(stream)
            if not {'code','list','name','close','boards'} <= set(picks.fieldnames or ()):
                raise ValueError('名单列不齐')
            for row in picks:
                group = groups.setdefault(row['list'], [])
                if row['code'] not in codes or row['code'] in group or not row['name']:
                    raise ValueError('名单代码不符')
                group.append(row['code'])
        title, _, body = page.with_suffix('.md').read_text('utf8').partition('\n')
        stamp = date.fromisoformat(day)
        heading = f"# {stamp.month}月{stamp.day}日（周{'一二三四五六日'[stamp.weekday()]}） 主板复盘"
        block = page.read_text('utf8').partition('<script type="application/json" id="universe">')[2]
        universe = json.loads(block.partition('</script>')[0])
        if ((folder/'published.txt').read_text('utf8').strip() != '已发布' or (folder/'rebuild_snapshot.pending').exists()
                or not (folder/'source.txt').read_text('utf8').strip() or summary.get('day') != day or summary.get('partial_snapshot')
                or not codes or title != heading or not body.strip() or universe.get('day') != day or universe.get('lists') != groups):
            raise ValueError('日期、行情或日期页不符')
    except (csv.Error, ValueError, TypeError, AttributeError, KeyError) as exc:
        raise ValueError(reason+'：日期、行情或名单与日期页待核') from exc


def published_after(home, last):
    return sorted(p.parent.name for p in (home/'data/daily').glob('????-??-??/published.txt')
                  if p.parent.name > str(last) and p.read_text('utf8').strip() == '已发布')


def verify_baseline(old, last):
    batch = old.parent
    ended, manifest = batch/'trial-ended', batch/'manifest.json'
    if (os.path.lexists(batch/'trial-active') or not ended.is_file() or ended.is_symlink()
            or not manifest.is_file() or manifest.is_symlink()
            or ended.read_text('utf8').strip() != hashlib.sha256(manifest.read_bytes()).hexdigest()):
        raise RuntimeError('缺少同批试跑退场回执或来源仍活跃')
    if ((old/'formal_enabled').exists() or (old/'publish_enabled').exists()
            or not (old/'private_jobs_enabled').is_file()):
        raise RuntimeError('旧目录运行模式变化')
    newer = published_after(old, last)
    if newer:
        raise ValueError('来源已有更新的收盘日 '+newer[-1]+'，请重新核定 last')
    verify_close(old, last)
    verify_close(FORMAL, last)
    if not (FORMAL/'formal_enabled').is_file():
        newer = published_after(FORMAL, last)
        if newer:
            raise ValueError('正式档已有更新的收盘日 '+newer[-1]+'，请重新核定 last')


def trial_permissions():
    flags = [p.name for p in ACTIVE.glob('*_enabled') if p.name != 'private_jobs_enabled']
    if flags or (ACTIVE/'data/backup_enabled').exists():
        raise RuntimeError('接续试跑目录存在额外授权开关，请核对')
    flag = ACTIVE/'private_jobs_enabled'
    if not flag.is_file() or flag.is_symlink():
        raise RuntimeError('接续目录未启用独立任务 private_jobs_enabled')


def ready():
    if not (ACTIVE/'prepared').is_file():
        return False
    old,last,start = handover()
    return (ACTIVE/'prepared').read_text('utf8') == f'{old}\n{last}\n{start}' and all((ACTIVE/key).is_file() for key in (
        'prepared', 'private_jobs_enabled', 'data/bars.csv.gz', 'data/picks.csv', 'data/track.csv',
        f'data/decision/D1/plans/{start}.json', '复盘/趋势研究.html'))


def prepare():
    import fcntl
    if (FORMAL/'formal_enabled').is_file():
        return
    OLD,LAST,START = handover()
    if NOW.date() < LAST or (NOW.date()==LAST and NOW.hour<15):
        raise RuntimeError('来源交易日尚未收盘')
    verify_baseline(OLD,LAST)
    trial_permissions()
    if ready():
        return
    if any(p.name != 'private_jobs_enabled' for p in ACTIVE.iterdir()):
        raise RuntimeError('接续目录不完整，保留原件待核')
    source = OLD/'data'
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
            shutil.copytree(OLD/name, root/name, ignore=shutil.ignore_patterns('cloud','local-backup','site','backup','site_key.json','*_enabled','*.lock'))
        # 离线重建只使用目标目录已经授予的权限。临时目录不会把任何授权标记迁回。
        (root/'private_jobs_enabled').hardlink_to(ACTIVE/'private_jobs_enabled')
        (root/'inbox').mkdir()
        trend = PRE/'state/data/trend_research'
        if trend.is_dir() and not (root/'data/trend_research').exists():
            shutil.copytree(trend,root/'data/trend_research',ignore=shutil.ignore_patterns('*_enabled'))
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
        (root/'prepared').write_text(f'{OLD}\n{LAST}\n{START}',encoding='utf8')
        trial_permissions()
        # prepared 最后落地，其他任务只能选取整套已核副本。
        with ExitStack() as rollback:
            for name in ('data','复盘','inbox','prepared'):
                (root/name).rename(ACTIVE/name)
                rollback.callback((ACTIVE/name).rename, root/name)
            rollback.pop_all()
    print('香港独立副本已建立', NOW.isoformat())


def publish_brief(day, url):
    import requests
    blob = url.partition('#')[2]
    if not re.fullmatch('[A-Za-z0-9_-]{70,2000}',blob):
        raise ValueError('简报密文链接无效')
    template = (ROOT/'reader/preopen.html').read_bytes()
    if hashlib.sha256(template).hexdigest() != '98b04dc7cc9c01e5d60e6c167d46571044625d4b690193b926ea3019a5c1b521':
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


def current_home(*, operational=False):
    old,last,start = handover()
    if NOW.date()<start:
        raise RuntimeError('未到接续交易日')
    verify_baseline(old,last)
    if (FORMAL/'formal_enabled').is_file():
        if (FORMAL/'prepared').exists() or (FORMAL/'formal_enabled').is_symlink():
            raise RuntimeError('正式目录含试跑接续标记或授权来源不符')
        from ashare import exchange_calendar
        # 接续目录本身可能缺整天。当日尚需运行收盘任务，不能先要求当天的输出。
        required = set(published_after(ACTIVE,last))
        # 试跑交接和启动验收仍逐日核对。接管后的业务只依赖自身原件，漏一天不能停掉下一日采集。
        if not operational:
            required.update(map(str,exchange_calendar.confirmed_sessions(start,NOW.date()-timedelta(days=1))))
        # 已确认的停运日只在没有收盘原件时留空。check-formal 仍逐日报告缺档。
        paused = set(json.loads((ROOT/'handover.json').read_bytes()).get('paused_sessions', []))
        for day in sorted(required):
            folder = FORMAL/'data/daily'/day
            if (day in paused and not (ACTIVE/'data/daily'/day/'published.txt').exists()
                    and not any((folder/file).exists() for file in ('market.csv','summary.json','picks.csv','published.txt'))
                    and not any((FORMAL/'复盘'/f'{day}.{ext}').exists() for ext in ('md','html'))):
                continue
            verify_close(FORMAL,day)
        return FORMAL
    trial_permissions()
    if not ready():
        raise RuntimeError('接续目录未就绪，请核对来源和退场记录')
    return ACTIVE


def formal_status():
    """只读盘点接管后的缺档。账本日期和预案存在性不代表业务验收通过。"""
    from ashare import exchange_calendar
    # 正式开关关闭时也要能在启动前列出全部缺档。
    old,last,start = handover()
    verify_baseline(old,last)
    today = NOW.date()
    through = today if NOW.hour >= 15 else today-timedelta(days=1)
    gaps = []
    for day in exchange_calendar.confirmed_sessions(start,through):
        try:
            verify_close(FORMAL,day)
        except (OSError,ValueError) as exc:
            gaps.append(dict(day=str(day), issue=str(exc)))
    data = FORMAL/'data'
    d1 = data/'decision/D1'
    books = {key:json.loads(path.read_bytes())['last_settled'] if path.is_file() else None
             for key,path in [('A1',data/'paper/ledger.json'),('A2',data/'paper-a2/ledger.json')]}
    books['D1'] = max((p.stem for p in (d1/'book').glob('????-??-??.json')),default=None)
    pending = sorted(p.stem for p in (d1/'plans').glob('????-??-??.json')
                     if p.stem<=str(through) and not (d1/'book'/p.name).is_file())
    flags = sorted(p.name for p in FORMAL.glob('*_enabled') if p.is_file())
    return dict(day=str(today), baseline=str(last), close_gaps=gaps, books=books,
                pending_d1=pending, today_plan_exists=(d1/'plans'/f'{today}.json').is_file(),
                enabled=flags, data_backup_enabled=(data/'backup_enabled').is_file(),
                calendar=exchange_calendar.coverage_warning(today))


def research(source):
    from ashare import exchange_calendar, paths
    if source != FORMAL or not paths.research_jobs():
        raise ValueError('未开启正式研究')
    if exchange_calendar.is_session(NOW.date()) is not True:
        return
    folder = source/'data/automation'/str(NOW.date())
    folder.mkdir(parents=True, exist_ok=True)
    receipt = folder/f'{NOW:%H%M}-research.json'
    if receipt.exists():
        raise ValueError('研究批次已有回执')
    result = dict(start=NOW.isoformat(), job='research', steps={}, code=None)
    with receipt.open('x') as f:
        json.dump(result,f)
    jobs = []
    if NOW.hour < 9:
        jobs.append(('indices', ['ashare.premarket','--indices-only']))
    jobs.append(('forward', ['ashare.forward_daily','--fetch']))
    trial = Path.home()/'ashare-lab'/f'links-{NOW:%Y%m%d}'/'state/data/market-links/links.sqlite'
    if NOW.hour >= 15 and not trial.is_file():
        jobs.append(('links', ['ashare.market_links', str(NOW.date()), '--online', '--close-check']))
    jobs.append(('quality', ['ashare.market_readiness']))
    if trial.is_file():
        jobs[-1][1].extend(['--links-db',str(trial)])
    phase = '盘前' if NOW.hour < 9 else '晚间'
    evolution = ['ashare.evolution','run','--phase',phase]
    if phase=='晚间' and paths.enabled('relay') and paths.enabled('evolution_ai'):
        evolution.append('--ai')
    jobs.append(('evolution',evolution))
    if NOW.hour >= 21:
        jobs.append(('screen', ['ashare.evo_screen']))
    jobs.append(('report',['ashare.web_research']))
    for name, command in jobs:
        log = folder/f'{NOW:%H%M}-research-{name}.log'
        with log.open('xb') as output:
            try:
                proc = subprocess.run([sys.executable,'-B','-m',*command],cwd=ROOT/'app',
                                      stdout=output,stderr=subprocess.STDOUT,
                                      timeout={'forward':1500, 'screen':900}.get(name,360))
                code = proc.returncode
            except subprocess.TimeoutExpired:
                code = 124
        result['steps'][name] = code
        if name == 'forward' and code == 2:
            # 只有本次执行输出的待发布记录才是上游延迟，不能把 CLI 参数错误当成正常等待。
            lines = log.read_bytes().splitlines()
            try:
                status = json.loads(lines[-1]) if lines else {}
                if status.get('state') in ('waiting', 'late', 'sealed') and status.get('pending_days'):
                    result['forward_waiting'] = {key:status[key] for key in ('day','target_day','pending_days')}
            except (ValueError, AttributeError, KeyError):
                pass
        if name=='quality' and code==0:
            try:
                quality = json.loads(log.read_bytes())
                result['quality'] = quality['status']
                result['gaps'] = quality['gaps']
            except (ValueError,KeyError):
                result['steps'][name] = 1
        result['end'] = datetime.now(NOW.tzinfo).isoformat()
        if name=='report':
            failures = [k for k,v in result['steps'].items() if v and not (k=='forward' and 'forward_waiting' in result)]
            result['code'] = 1 if failures else 2 if 'forward_waiting' in result else 0
        temp = receipt.with_suffix('.tmp')
        temp.write_text(json.dumps(result, ensure_ascii=False),encoding='utf8')
        temp.replace(receipt)
    print(result['start'],result['steps'],result.get('quality'),flush=True)
    if result['code']:
        raise SystemExit(result['code'])


def night_regime():
    from ashare import bars, daily, exchange_calendar, paths, regime, resource_guard
    day = NOW.date() - timedelta(days=1)
    if exchange_calendar.is_session(day) is not True:
        return
    folder = paths.DATA/'automation'/str(NOW.date())
    receipt = folder/'regime.json'
    previous = json.loads(receipt.read_bytes()) if receipt.exists() else {}
    if previous.get('code') == 0:
        return
    result = dict(day=str(day), start=NOW.isoformat(), code=None, publish=previous.get('publish',False))
    def save():
        daily._write_text(json.dumps(result,ensure_ascii=False),receipt)
    save()
    try:
        verify_close(FORMAL,day)
        batch = daily._live_batch()
        dates = bars.dates(bars.load())
        if not dates or dates[-1] != str(day) or batch[0] != str(day):
            raise ValueError('收盘与日线批次不一致')
        if regime.stale(day, dates):
            result['publish'] = True
            save()
            with resource_guard.heavy('regime'):
                result['through'] = regime.rebuild(log=daily.log)['through']
            if result['through'] != str(day):
                raise ValueError('相似日数据日期不符')
        if result['publish']:
            if daily._live_batch() != batch:
                raise ValueError('收盘批次已变化')
            daily.write_doc_pages()
            if not daily.refresh_live():
                raise RuntimeError('规则页发布未完成')
        result['code'] = 0
    except Exception as exc:
        result.update(code=1, error=type(exc).__name__)
        raise
    finally:
        result['end'] = datetime.now(NOW.tzinfo).isoformat()
        save()


def send_scout(pre, state, notice):
    day = date.fromisoformat(notice['day'])
    start = datetime.fromisoformat(notice['minute'])
    end = datetime.fromisoformat(notice['until'])
    key = f"scout-{day:%Y%m%d}-{notice['digest'][:16]}"
    receipt = pre.WX/f'analysis-{key}.json'
    if receipt.exists():
        return

    def allowed(clock):
        return (clock.date() == day and start <= clock < end
                and all((state/f'{flag}_enabled').is_file() for flag in ('notify','formal','private_jobs','research_jobs'))
                and not (pre.WX/'trial-1217/confirmed').exists())

    if allowed(pre.now()):
        url = pre.link(notice['report'], (pre.ROOT/'reader.bin').read_bytes())
        pre.deliver_notice(receipt, key, f'{start:%H:%M}市场首选·点开核对时效', url, allowed)


def recover(now):
    from ashare import automation
    from deploy import hk_recovery
    finished = False
    try:
        result = hk_recovery.run(now)
        finished = True
        return result
    finally:
        if now.hour*60 + now.minute in hk_recovery.LATE_RECOVERY:
            automation.night_sync('recover', now, pending_only=not finished)


def independent_schedule(mode):
    selected = os.environ.get('UMA_SCHEDULE') == 'independent'
    if mode in ('preopen','resources','scout-local') and selected != (FORMAL/'independent_enabled').is_file():
        raise RuntimeError('独立调度开关和任务入口不一致')
    if selected and not all((FORMAL/f'{flag}_enabled').is_file() for flag in ('formal','private_jobs','core_only')):
        raise RuntimeError('独立调度缺少主线开关')
    return selected


def close_scan(source, at, *, after_feed, research):
    from ashare import evo_store, finance_packet, scout
    day = str(at.date())
    folder = source/'data/automation'/day
    receipt = folder/('2045-scout-local.json' if after_feed else '2015-scout-local.json')
    if receipt.exists():
        scan = json.loads(receipt.read_bytes())
    else:
        batch = finance_packet.closing_feed(day, NOW.replace(second=0, microsecond=0), at) if after_feed else None
        local = scout.build(day,query_industry=False,industry_at=at if after_feed else None)
        if local.get('universe'):
            local = finance_packet.bind(local, at, feed=batch)
        scan = dict(local,at=at.isoformat(),ready=bool(local.get('universe')))
        evo_store.seal(receipt,scan)
    if not scan.get('ready') or scan.get('day') != day:
        raise ValueError('本地收盘初筛缺行情')
    if research:
        from ashare import million_jobs
        result = million_jobs.research(scan,at)
        if result['status'] not in ('已有预案','主动空仓','无合适机会','缺资料'):
            raise RuntimeError(result['status'])


def run(mode, args=()):
    sys.path.insert(0,str(ROOT/'app'))
    if mode=='check-handover':
        parser = argparse.ArgumentParser(description='只读核对接续基准，不选择运行目录')
        parser.add_argument('--source')
        parser.add_argument('--last')
        options = parser.parse_args(args)
        configured = (ROOT/'handover.json').is_file()
        candidate = options.source is not None or options.last is not None
        result = dict(configured=configured, candidate=candidate, formal_enabled=(FORMAL/'formal_enabled').is_file(),
                      continuation_private_jobs_enabled=(ACTIVE/'private_jobs_enabled').is_file())
        try:
            old,last,start = handover_dates(options.source,options.last) if candidate else handover()
            result.update(source=str(old), last=str(last), start=str(start))
            verify_baseline(old,last)
        except (OSError, RuntimeError, ValueError) as exc:
            print(json.dumps(dict(result,baseline_ok=False,issue=str(exc)),ensure_ascii=False))
            raise SystemExit(1) from None
        print(json.dumps(dict(result,baseline_ok=True),ensure_ascii=False))
        return
    if args:
        raise ValueError('只有 check-handover 接受候选来源参数')
    if mode=='check-formal':
        print(json.dumps(formal_status(),ensure_ascii=False))
        return
    independent = independent_schedule(mode)
    if mode=='resources':
        os.environ['ASHARE_HOME'] = str(FORMAL)
        from ashare import resource_guard
        from deploy import observer
        ok, detail = resource_guard.monitor(NOW)
        root = FORMAL/'data/automation'
        folder = root/str(NOW.date())
        state = folder/'incidents.json'
        notified = root/'alert-state.json'
        checks, details = {'resources':ok}, {'resources':detail}
        marker = FORMAL/'resource_jobs_enabled'
        if not independent and marker.is_file() and NOW.hour >= 2:
            from ashare import exchange_calendar
            day = NOW.date()-timedelta(days=1)
            if (marker.stat().st_mtime < NOW.replace(hour=1,minute=10,second=0,microsecond=0).timestamp()
                    and exchange_calendar.is_session(day) is True):
                file = folder/'regime.json'
                job = json.loads(file.read_bytes()) if file.exists() else {}
                if job.get('code') is not None or (NOW.hour,NOW.minute) >= (4,40):
                    checks['regime'] = job.get('code') == 0 and job.get('day') == str(day)
                    details['regime'] = f'{day} 相似日检查或更新未通过，保留最近有效结果。'
        opened = json.loads(state.read_bytes())['open'] if state.exists() else {}
        known = json.loads(notified.read_bytes()) if notified.exists() else {}
        if all(checks.values()) and not (checks.keys() & (opened.keys() | known.keys())):
            return
        folder.mkdir(parents=True, exist_ok=True)
        events = observer.record(state, NOW, checks)
        result = dict(at=NOW.isoformat(), checks={observer.LABELS[k]:v for k,v in checks.items()}, plan={},
                      details=details, events=events, resources_only=True)
        (folder/f'{NOW:%H%M}-inspect.json').write_text(json.dumps(result,ensure_ascii=False),encoding='utf8')
        if (FORMAL/'notify_enabled').is_file() and (FORMAL/'formal_enabled').is_file():
            subprocess.run(['/usr/bin/python3','-I','-B',str(ROOT/'hk_runtime.py'),'alert'],check=True,timeout=100)
        return
    if mode=='inspect':
        from deploy import hk_probe, observer
        os.environ['PATH'] = str(ROOT/'bin')+os.pathsep+os.environ['PATH']
        core = (FORMAL/'core_only_enabled').is_file()
        plan = observer.schedule(NOW,formal=True,core=core)
        extra = set()
        unified = (FORMAL/'unified_enabled').is_file()
        if core and (FORMAL/'independent_enabled').is_file():
            os.environ['ASHARE_HOME'] = str(FORMAL)
            additions = observer.independent_plan(NOW,FORMAL,required=unified)
            plan.update(additions)
            extra.update(additions)
            extra.add('resources')
            if unified:
                extra.update(('wealth','switches','health'))
        records = hk_probe.snapshot(plan,lambda: current_home(operational=True))
        checks = observer.assess(NOW,plan,records)
        # 本机自检不能证明外部连通性或校时。
        for key in ('00','clock'):
            checks.pop(key,None)
        folder = FORMAL/'data/automation'/str(NOW.date())
        details = {}
        if unified and '26' in plan:
            absent = [k for k in hk_probe.UNIFIED_SWITCHES if not (FORMAL/f'{k}_enabled').is_file()]
            checks['switches'] = not absent
            details['switches'] = '未开启：'+'、'.join(absent) if absent else '必要开关已核'
        if checks.get('runtime') and NOW.hour >= 16 and '03' in plan:
            from deploy import hk_recovery
            try:
                quality = hk_recovery.inspect_day(str(NOW.date()))
                for key, (ok, detail) in quality.items():
                    if key in ('trend','model','feed','backup','bars','ai','flow','decision') or NOW.hour >= 21:
                        checks[key] = ok
                        details[key] = detail
                checks['quality'] = True
            except Exception as exc:
                checks['quality'] = False
                details['quality'] = type(exc).__name__
        health = None
        if 'switches' in checks and NOW.strftime('%H:%M') in ('22:35','23:50'):
            from ashare import day_health
            try:
                health = day_health.inspect(NOW,plan,records,checks)
            except Exception as exc:
                health = dict(status='原件复核中断',missing=[type(exc).__name__])
            checks['health'] = not health['missing']
            details['health'] = health['status']+'：'+'、'.join(health['missing']) if health['missing'] else health['status']
            if '策略进化' in health['missing']:
                details['health'] += '。'+health['strategy']['策略进化']
        events = observer.record(folder/'incidents.json',NOW,checks,core=core,extra=extra)
        result = dict(at=NOW.isoformat(),checks={observer.LABELS[k]:v for k,v in checks.items()},plan=plan,details=details,events=events)
        if health is not None:
            result['health'] = health
        (folder/f'{NOW:%H%M}-inspect.json').write_text(json.dumps(result,ensure_ascii=False),encoding='utf8')
        print(result['at'],[name for name,ok in result['checks'].items() if not ok])
        if (FORMAL/'notify_enabled').is_file() and (FORMAL/'formal_enabled').is_file():
            subprocess.run(['/usr/bin/python3','-I','-B',str(ROOT/'hk_runtime.py'),'alert'],check=True,timeout=100)
        return
    if mode=='alert':
        from deploy import observer
        sys.path.insert(0,str(PRE))
        import hk_preopen as pre
        pre.STATE,pre.DATA = FORMAL,FORMAL/'data'
        observer.send_changes(pre, NOW)
        return
    if mode in ('midday','close','feed'):
        raise ValueError(f'旧入口 {mode} 已停用，请按 hk_schedule.py 的当分钟 tick 调度')
    if mode=='prepare':
        return prepare()
    source = current_home(operational=True)
    if not (source/'private_jobs_enabled').is_file():
        raise RuntimeError('未启用独立任务')
    os.environ['ASHARE_HOME']=str(source)
    million = source == FORMAL and all((source/f'{flag}_enabled').is_file() for flag in ('independent','million_writer'))
    pulse = source==FORMAL and all((source/f'{flag}_enabled').is_file() for flag in ('independent','unified','research_jobs'))
    if mode=='session-review':
        if not independent or not pulse:
            raise RuntimeError('未开启统一版交易日研究')
        from ashare import exchange_calendar, paths, session_review
        if exchange_calendar.is_session(NOW.date()) and not paths.paused(NOW.date()):
            if '09:15' <= NOW.strftime('%H:%M') <= '09:25':
                # 整分启动时腾讯五档多为上分钟，沿用固定行情采样秒数，每档仍只取一次。
                from ashare.minute import SAMPLE_SECOND
                delay = (NOW.replace(second=SAMPLE_SECOND,microsecond=0)-datetime.now(NOW.tzinfo)).total_seconds()
                if delay > 0:
                    time.sleep(delay)
            session_review.collect(NOW)
        return
    if mode=='million':
        if not independent or not million:
            raise RuntimeError('未接管百万模拟账本')
        from ashare import ai_million, million_jobs
        book = ai_million.update(NOW, online=True)
        evidence = million_jobs.evidence(str(NOW.date()))
        ai_million._save(source/'data/automation'/str(NOW.date())/'1630-million.json', evidence)
        from ashare import million_forward
        million_forward.after_close(book,NOW)
        if evidence['issues']:
            raise ValueError('、'.join(evidence['issues']))
        return
    if mode == 'day-notice':
        if source != FORMAL or not (source/'core_only_enabled').is_file():
            raise RuntimeError('仅正式最小流程允许推送日终状态')
        sys.path.insert(0,str(PRE))
        import hk_preopen as pre
        pre.STATE,pre.DATA = source,source/'data'
        from deploy import observer
        return observer.send_day(pre, NOW, json.load(sys.stdin))
    if mode == 'scout-notice':
        if source != FORMAL:
            raise RuntimeError('仅正式目录允许推送')
        sys.path.insert(0,str(PRE))
        import hk_preopen as pre
        return send_scout(pre, source, json.load(sys.stdin))
    if mode=='research':
        return research(source)
    if mode=='scout-local':
        if (not independent or source != FORMAL or not (source/'scout_local_enabled').is_file()
                or not (source/'research_jobs_enabled').is_file()):
            raise RuntimeError('未开启本地初筛')
        from ashare import exchange_calendar, paths
        if NOW.strftime('%H:%M') != '20:15' or exchange_calendar.is_session(NOW.date()) is not True or paths.paused(NOW.date()):
            return
        day = str(NOW.date())
        folder = source/'data/automation'/day
        early = folder/'2015-scout-local.json'
        fresh = not early.exists()
        close_scan(source, NOW, after_feed=False,
                   research=not pulse and million and (source/'million_relay_enabled').is_file())
        if pulse and fresh and json.loads(early.read_bytes()).get('market_sha256'):
            # 12 分钟的既有任务内串行限时，各源失败只影响末版对应字段。
            results = {}
            for task, seconds in [('industry',60), ('links',165), ('commodities',30), ('context',180), ('notice',105)]:
                try:
                    proc = subprocess.run([sys.executable,'-B','-m','ashare.finance_collect',day,task],
                                          cwd=ROOT/'app',timeout=seconds,stderr=subprocess.DEVNULL)
                    results[task] = proc.returncode
                except subprocess.TimeoutExpired:
                    results[task] = 124
                except OSError as exc:
                    results[task] = type(exc).__name__
                print(day, '公开资料补采', task, results[task], flush=True)
            from ashare import evo_store
            evo_store.seal(folder/'2015-finance.json', dict(day=day, steps=results, finished=datetime.now(NOW.tzinfo).isoformat()))
        return
    if mode=='preopen':
        import fcntl
        sys.path.insert(0,str(PRE))
        import hk_preopen as pre
        pre.STATE,pre.DATA = source,source/'data'
        send = pre.send
        def send_brief(day,text,url):
            if independent and not pre.independent_notify():
                raise RuntimeError('独立盘前通知已关闭')
            if url and (source/'publish_enabled').is_file():
                try:
                    url = publish_brief(day,url)
                except Exception as exc:
                    print(day,'短地址未发布，保留加密全文链接',type(exc).__name__)
            return send(day,text,url)
        with (PRE/'job.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if independent:
                if source != FORMAL:
                    raise RuntimeError('独立盘前仅使用正式目录')
                pre.independent_morning(NOW, deliver=send_brief)
            else:
                pre.main('morning',deliver=send_brief)
        return
    if mode=='wealth':
        with (ROOT/'wealth.log').open('ab') as log:
            subprocess.run([sys.executable,'-B',str(ROOT/'hk_wealth.py'),'live'],check=True,timeout=600,
                           stdout=log,stderr=subprocess.STDOUT)
        return
    os.environ['PATH'] = str(ROOT/'bin')+os.pathsep+os.environ['PATH']
    os.environ.update(GIT_AUTHOR_NAME='AI-UMA Hong Kong', GIT_COMMITTER_NAME='AI-UMA Hong Kong',
                      GIT_AUTHOR_EMAIL='hk@users.noreply.github.com', GIT_COMMITTER_EMAIL='hk@users.noreply.github.com')
    from ashare import duty
    if mode=='regime':
        if source != FORMAL or not (source/'resource_jobs_enabled').is_file():
            raise ValueError('未开启独立相似日更新')
        return night_regime()
    if mode=='brief':
        import fcntl
        from ashare import ai_relay, automation, exchange_calendar
        day = str(NOW.date())
        if source == FORMAL and exchange_calendar.is_session(NOW.date()) is True and automation._ready(day):
            with (source/'comment.lock').open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                print(day,ai_relay.scheduled_close(day),flush=True)
        return
    if mode=='recover':
        if source != FORMAL:
            raise RuntimeError('仅正式目录允许自动恢复')
        return recover(NOW)
    if mode not in ('tick','guard'):
        raise ValueError(mode)
    jobs = duty.due(NOW,mode=='guard')
    if jobs:
        with ThreadPoolExecutor(len(jobs)) as pool:
            codes = list(pool.map(lambda job:duty.launch(job,NOW), jobs))
        # 统一版只在末次补数成功后发起深研，20:15 的原始初筛保留供对照。
        if (pulse and 'feed' in jobs and NOW.strftime('%H:%M') == '20:45' and not codes[jobs.index('feed')]
                and (source/'scout_local_enabled').is_file()):
            from ashare import paths
            at = datetime.now(NOW.tzinfo)
            if not paths.paused(NOW.date()) and at < NOW.replace(hour=21,minute=45,second=0,microsecond=0):
                try:
                    close_scan(source, at, after_feed=True,
                               research=million and (source/'million_relay_enabled').is_file())
                finally:
                    finished = datetime.now(NOW.tzinfo)
                    if ((source/'data/automation'/str(at.date())/'2045-scout-local.json').is_file()
                            and finished.date()==at.date()):
                        from deploy import hk_recovery
                        try:
                            hk_recovery.sync_close(finished)
                        except Exception as exc:
                            print('末版财富同步待接续',type(exc).__name__,flush=True)
        if 'window' in jobs and not codes[jobs.index('window')] and NOW.strftime('%H:%M') == '09:28':
            # 竞价补采完成后先锁名单，独立进程使用财富树；失败不以午后账户补写。
            subprocess.run([sys.executable,'-B',str(ROOT/'hk_wealth.py'),'freeze'],check=True,timeout=85)
        review = None
        if pulse and 'capture' in jobs:
            from ashare import paths, session_review
            at = datetime.now(NOW.tzinfo)
            if not paths.paused(NOW.date()) and at.strftime('%Y%m%d%H%M')==NOW.strftime('%Y%m%d%H%M'):
                review = session_review.run(at)
        if (million and 'capture' in jobs and not codes[jobs.index('capture')] and (not pulse or review)
                and (source/'notify_enabled').is_file() and (source/'million_relay_enabled').is_file()):
            import fcntl
            from ashare import million_jobs
            sys.path.insert(0,str(PRE))
            import hk_preopen as pre
            with (ROOT/'million.lock').open('a') as lock:
                fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                million_jobs.monitor(pre,pre.now(),session=review)
        if review and (source/'notify_enabled').is_file():
            from ashare import wechat_brief
            sys.path.insert(0,str(PRE))
            import hk_preopen as pre
            wechat_brief.risk(pre,source/'data',review)
        if (source == FORMAL and 'capture' in jobs and not codes[jobs.index('capture')]
                and (source/'notify_enabled').is_file() and not (source/'core_only_enabled').is_file()):
            folder = source/'data/minute'/str(NOW.date())
            eligibility = folder/'scout-eligibility.json'
            if eligibility.is_file() and json.loads(eligibility.read_bytes())['eligibility']['plans']:
                from ashare import scout_minute
                notice = scout_minute.notice(NOW.replace(second=0,microsecond=0))
                if notice:
                    subprocess.run(['/usr/bin/python3','-I','-B',str(ROOT/'hk_runtime.py'),'scout-notice'],
                                   input=json.dumps(notice).encode(),check=True,timeout=50)
        if any(codes):
            print(NOW.isoformat(),dict(zip(jobs,codes)),flush=True)
            raise SystemExit(1)


if __name__=='__main__':
    run(sys.argv[1],sys.argv[2:])
