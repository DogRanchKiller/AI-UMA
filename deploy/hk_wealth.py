"""从香港主站已采集的档案生成金融核对回执与财富助手输入。"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
import csv
import fcntl
import gzip
import json
import os
import sys
import tempfile


ROOT = Path(__file__).resolve().parent
TREE = ROOT/'state/data/wt/finance-1217'
sys.path.insert(0, str(TREE))
sys.path.extend([str(ROOT.parent/'deps-1218'), '/usr/lib/python3/dist-packages'])
from ashare import exchange_calendar


NOTICES = {'0830':'晨报','1135':'午间','1430':'尾盘','1630':'收盘'}


def wealth_notice(day, slot):
    """只取非个人的研究覆盖与行情状态。早档只读前一交易日，盘前分析由 08:45 单独发送。"""
    data = ROOT/'state/data'
    title = NOTICES[slot]
    try:
        if slot=='0830':
            previous = day-timedelta(days=1)
            while exchange_calendar.is_session(previous) is False:
                previous -= timedelta(days=1)
            if exchange_calendar.is_session(previous) is not True:
                raise ValueError('unknown_session')
            research = json.loads((ROOT/'office/close-research'/f'{previous}.json').read_bytes())
            folder = data/'acceptance/wealth/W02/hongkong'/str(previous)
            done = (folder/'final.done').read_text(encoding='utf8')
            if (research['day']!=str(previous) or research['mode']!='live' or research['issues']
                    or not research['final'] or done!=f"{previous} final {research['final'][:12]}"):
                raise ValueError('unverified_research')
            counts = research['counts']
            if len(counts)!=5 or any(n is not None and (type(n) is not int or n<0) for n in counts.values()):
                raise ValueError('invalid_counts')
            ready = sum(n is not None for n in counts.values())
            return f'晨报·{previous:%m/%d}研究可核{ready}/5类'
        if slot in ('1135','1430'):
            minute = '11:30' if slot=='1135' else '14:29'
            snapshot = json.loads((data/'minute'/str(day)/'slots'/(minute.replace(':','')+'.json')).read_bytes())
            if snapshot['day']!=str(day) or snapshot['minute']!=minute or not snapshot['rows']:
                raise ValueError('stale_minute')
            rows = list(snapshot['rows'].values())
            valid = sum(row['issues']==[] and row['quote_at'][:12]==day.strftime('%Y%m%d')+minute.replace(':','')
                        for row in rows)
            state = '已采集' if valid==len(rows) else '部分缺失' if valid else '待核'
            return f'{title}·{minute}报价{state}'
        folder = data/'acceptance/wealth/W02/hongkong'/str(day)
        done = (folder/'close.done').read_text(encoding='utf8')
        market = json.loads((ROOT/'office/market.json').read_bytes())
        if market['marketDay']!=str(day) or not done.startswith(f'{day} close '):
            raise ValueError('stale_close')
        return '收盘·行情已封存，晚版研究待出'
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return title+('·上日研究待核' if slot=='0830' else '·行情待核')


def notify(slot):
    # 系统 Python 发送微信，不加载依赖 pandas 的行情封存模块。
    sys.path.insert(0,str(ROOT))
    import hk_runtime as runtime
    sys.path.insert(0,str(runtime.PRE))
    import hk_preopen as pre
    clock = pre.now()
    day = clock.date()
    if slot not in NOTICES or clock.strftime('%H%M')!=slot:
        raise ValueError('outside_window')
    if exchange_calendar.is_session(day) is not True:
        print('closed_or_unverified',day)
        return
    state = runtime.current_home()
    if state!=ROOT/'state':
        raise ValueError('formal_only')
    def allowed(t):
        return (t.date()==day and t.strftime('%H%M')==slot
                and all((state/f'{flag}_enabled').is_file() for flag in ('formal','private_jobs','notify'))
                and not (pre.WX/'trial-1217/confirmed').exists())
    if not allowed(clock):
        raise ValueError('wealth_notify_disabled')
    key = f'{day:%Y%m%d}-wealth-{slot}'
    pre.deliver_notice(pre.WX/f'analysis-{key}.json','ai-'+key,wealth_notice(day,slot),'',allowed)


def market(data, office, day, dest):
    from ashare import bars, brief
    folder = data/'daily'/day
    summary = json.loads((folder/'summary.json').read_bytes())
    if summary['day'] != day or summary.get('partial_snapshot') or (folder/'rebuild_snapshot.pending').exists():
        raise ValueError('收盘行情未齐')
    page = (data.parent/'复盘/个股分析.html').read_text('utf8')
    stocks, fallback, _ = brief._stocks(day,page)
    if not stocks:
        raise ValueError('等待同日个股页 '+day)
    with (folder/'picks.csv').open(encoding='utf-8-sig',newline='') as f:
        batch = brief.build(day,list(csv.DictReader(f)),summary,page)
    groups = {key:[row['code'] for group in entries for row in group['rows']]
              for key,entries in batch['groups'].items()}
    src = data/'brief'/f'{day}.json'
    if src.is_file():
        saved = json.loads(src.read_bytes())
        if saved['day']!=day:
            raise ValueError('简报日期不符')
        groups = saved['groups']
    codes = sorted(set().union(*groups.values()))
    feed = data/'decision'/f'{day}.json'
    news = json.loads(feed.read_bytes()).get('news',{}) if feed.is_file() else {}
    rows,detail = {},{}
    for code in codes:
        q = stocks[code]
        rows[code] = [q['name'],q['industry'],q['pct'],q['nets'][-1]]
        titles = [r['day']+' '+r['title'] for r in news.get(code,{}).get('rows',[]) if r['day']<=day]
        detail[code] = dict(news=titles,ma=q['ma20'],volume=q['volume'])
    prices = bars.load(data/'bars.csv.gz')
    prices = prices[prices.code.isin(codes)&(prices.date<=day)&(prices.volume>0)].sort_values('date')
    for code,frame in prices.groupby('code'):
        if not frame.date.is_unique or frame.date.iloc[-1]!=day or frame.close.iloc[-1]!=stocks[code]['close']:
            raise ValueError('个股与日线不符 '+code)
        detail[code]['bars'] = frame[['date',*bars.PRICE]].values.tolist()
    if not rows or any('bars' not in d for d in detail.values()):
        raise ValueError('简报缺日线')
    root = dest.parents[3]
    if root != data:
        # 旧试跑没有简报模块。只在独立接续目录生成，保留来源目录的原件。
        for name in ('daily','research','decision','bars.csv.gz'):
            if not (root/name).exists():
                (root/name).symlink_to(data/name, target_is_directory=(data/name).is_dir())
        if not (root.parent/'复盘').exists():
            (root.parent/'复盘').symlink_to(data.parent/'复盘',target_is_directory=True)
        (root/'brief').mkdir(exist_ok=True)
        local = root/'brief'/f'{day}.json'
        local.with_suffix('.tmp').write_text(json.dumps(dict(day=day,groups=groups)))
        local.with_suffix('.tmp').replace(local)
    raw = json.dumps(detail,ensure_ascii=False,allow_nan=False,separators=(',',':'))
    version = sha256(raw.encode()).hexdigest()[:16]
    payload = dict(marketDay=day,summary=rows,groups=groups,quoteVersion=version,industryFallback=fallback)
    with tempfile.TemporaryDirectory(dir=office) as tmp:
        path = Path(tmp)
        (path/'quotes.js').write_text(f'window.trialQuotes={raw};window.quoteVersion="{version}";','utf8')
        (path/'market.json').write_text(json.dumps(payload,allow_nan=False),'utf8')
        for name in ('quotes.js','market.json'):
            (path/name).replace(office/name)
    return len(rows)


def archive(data, dest, day, stage, stamp, mode):
    from ashare import finance_watch, finance_sessions, finance_intraday, wealth_market
    folder = dest/day
    existing = list(folder.glob(stage+'-*.json.gz'))
    if existing:
        seal, = existing
        raw = gzip.decompress(seal.read_bytes())
        report = json.loads(raw)
        revision = report['receipt']
        if (seal.name != stage+'-'+sha256(raw).hexdigest()+'.json.gz' or report['mode']!=mode
                or report['day']!=day or report['stage']!=stage or len(revision)!=64
                or sha256((folder/(revision+'.json')).read_bytes()).hexdigest()!=revision):
            raise ValueError('原封存档校验失败')
        print(day,stage,'复用已核验封存档')
        return
    previous = finance_watch._previous(day)
    until = finance_watch.STAGES[stage][1]
    finance_sessions._DAILY = data/'daily'
    finance_intraday.MINUTES = data/'minute'
    late = mode=='live' and datetime.fromisoformat(stamp).strftime('%H%M') > finance_watch.STAGES[stage][0]
    issues = ['LATE'] if late else []
    reports = finance_watch._inspect(day, stage, previous, issues)
    minutes, daily = reports['minutes'], reports['daily']
    if not daily['files'] or not minutes['files']:
        raise ValueError(f'缺金融原档 {day} {stage} {issues}')
    result = wealth_market.audit(data/'minute'/day, until)
    if {day+'/'+k:v for k,v in result['files'].items() if k.startswith(('slots/', 'radar/'))} != minutes['files']:
        raise ValueError('财富核对与金融原档摘要不一致')
    for channel, values in result['summary'].items():
        check = minutes['channels'][channel]
        if values['valid'] != check['valid'] or values['touched'] != check['valid_symbols']:
            raise ValueError('有效报价数不符 '+channel)
    inputs = {f'{base}/{k}':v for base,part in [('minute',minutes),('daily',daily)] for k,v in part['files'].items()}
    for name, digest in inputs.items():
        if sha256((data/name).read_bytes()).hexdigest() != digest:
            raise ValueError('核对期间原档变化 '+name)
    folder.mkdir(parents=True,exist_ok=True)
    receipt = json.dumps(dict(day=day,stage=stage,checked_at=stamp,issues=issues,**reports),sort_keys=True).encode()
    revision = sha256(receipt).hexdigest()
    result.update(mode=mode,stage=stage,checked_at=stamp,receipt=revision,issues=issues,inputs=inputs,
                  daily=daily,forward_eligible=False)
    raw = json.dumps(result,ensure_ascii=False,sort_keys=True,allow_nan=False).encode()
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        path = Path(tmp)
        (path/'receipt').write_bytes(receipt)
        (path/'seal').write_bytes(gzip.compress(raw,mtime=0))
        (path/'receipt').replace(folder/(revision+'.json'))
        (path/'seal').replace(folder/(stage+'-'+sha256(raw).hexdigest()+'.json.gz'))
    print(day,stage,mode,'inputs',len(inputs),'gaps',len(result['gaps']),'issues',issues)


def live(now, data, dest, office):
    from ashare import finance_watch, wealth_feed
    day = now.date().isoformat()
    hm = now.strftime('%H%M')
    due = [key for key,(start,_) in finance_watch.STAGES.items() if start<=hm]
    if not due:
        return
    stage = due[-1]
    done = dest/day/(stage+'.done')
    with (office/'wealth.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        if done.is_file():
            return
        try:
            archive(data,dest,day,stage,now.isoformat(),'live')
            if stage in ('close','final'):
                print('收盘行情',market(data,office,day,dest))
            events = wealth_feed.inputs(office,dest)['events']
            if not events['gap'].startswith(f'{day} {stage} '):
                raise ValueError('财富输入与本档不一致')
            if stage=='final':
                print(wealth_feed.record_close(office,dest))
                if not (office/'close-research'/f'{day}.json').is_file():
                    raise ValueError('尚无当日收盘研究')
            done.write_text(events['gap'])
            print(now.isoformat(),stage,'已封存')
        except Exception as exc:
            print('ALERT',now.isoformat(),stage,type(exc).__name__,flush=True)
            raise


if __name__ == '__main__':
    os.umask(0o077)
    now = datetime.now(timezone(timedelta(hours=8)))
    mode = sys.argv[1]
    if mode == 'notify' and len(sys.argv)==3:
        try:
            notify(sys.argv[2])
        except Exception as exc:
            raise SystemExit('wealth_notify_failed_'+type(exc).__name__) from None
    elif mode == 'replay':
        archive(ROOT/'state/data',ROOT/'replay','2026-12-17','final',now.isoformat(),mode)
    elif mode == 'live':
        if exchange_calendar.is_session(now.date()) is not True:
            sys.exit(0)
        data = Path(os.environ['ASHARE_HOME'])/'data'
        dest = data/'acceptance/wealth/W02/hongkong'
        live(now,data,dest,ROOT/'office')
    else:
        raise ValueError(mode)
