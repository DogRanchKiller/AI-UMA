"""从香港主站已采集的档案生成金融核对回执与财富助手输入。"""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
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


def ai_brief(pre, day, slot):
    data = ROOT/'state/data'
    from ashare import session_review
    cutoff = datetime.strptime(f'{day} {slot}', '%Y-%m-%d %H%M').replace(tzinfo=session_review.BJ)
    review = session_review.latest(data,cutoff) if slot!='1630' else {}
    if review and review['at'][11:16] < {'0830':'08:00','1135':'11:30','1430':'14:25'}[slot]:
        review = {}
    if review and slot=='0830':
        stamp = review['prior']
        rows = [['上日收盘',f"{stamp} · {review['plan']} · 观察池 {review['universe']} 只"]]
        answer = dict(summary=review['reason'] or '盘前研究'+review['research'],
                      counter='、'.join(review['gaps']) or '竞价与盘中行情尚待核对',verify='竞价后重新核对价格和资金')
    elif slot in ('0830','1630'):
        record = pre.close_record(data,day,previous=slot=='0830')
        answer = record['answer']
        rows = [['上日收盘' if slot=='0830' else '收盘统计',record['packet']['facts']]]
        stamp = record['packet']['date']
    else:
        earlier, later = ('1100','1130') if slot=='1135' else ('1359','1429')
        def sample(hm):
            batch = pre.read(data/'minute'/str(day)/'slots'/(hm+'.json'))
            if batch['day']!=str(day) or batch['minute']!=hm[:2]+':'+hm[2:]:
                raise ValueError('wrong_minute')
            return {code:r['price'] for code,r in batch['rows'].items() if not r['issues']
                    and r['quote_at'][:12]==day.strftime('%Y%m%d')+hm and r['price']>0}
        first, last = sample(earlier), sample(later)
        common = first.keys() & last.keys()
        if not common:
            raise ValueError('no_pairs')
        up = sum(last[c]>first[c] for c in common)
        down = sum(last[c]<first[c] for c in common)
        facts = f'跟踪样本近30分钟共{len(common)}只两端可比，上涨{up}只，下跌{down}只，持平{len(common)-up-down}只。仅代表样本。'
        stamp = f'{day} {later[:2]}:{later[2:]}'
        answer = pre.ai_relay.ask('仅据样本描述变化，不外推全市场，不预测，不给交易指令。返回 summary、counter、verify 三个字段，各一句中文，写观察、局限和下次核对点。',
                                  {'time':stamp,'facts':facts},timeout=18)
        rows = [['样本变化',facts]]
    if review:
        sectors = '、'.join(f"{s['industry']} {s['net']/10000:+.0f}万" for s in review['sectors'][:3]) or '待核'
        focus = '、'.join(r['name'] or r['code'] for r in review['ranked'][:3]) or '暂无首选'
        held = '、'.join(f"{c[2:]} {r['action']}" for c,r in review['holdings'].items()) or '未列持仓'
        rows[0][1] += (f"。{review['phase']} {review['at'][11:16]} 版 {review['id'][:10]} · {review['plan']}。"
                       f"观察 {focus}。行业样本净额 {sectors}。模拟持仓 {held}。")
    for key,title in [('summary','AI 观察'),('counter','局限'),('verify','待核对')]:
        text = answer[key]
        if not isinstance(text,str) or not text.strip() or '://' in text:
            raise ValueError('invalid_analysis')
        rows.append([title,text.strip()])
    return [str(day),stamp,rows]


def notify(slot):
    # 系统 Python 发送微信，不加载依赖 pandas 的行情封存模块。
    sys.path.insert(0,str(ROOT))
    import hk_runtime as runtime
    sys.path.insert(0,str(runtime.PRE))
    import hk_preopen as pre
    clock = pre.now()
    day = clock.date()
    from ashare import wechat_brief
    unified = (ROOT/'state/unified_enabled').is_file()
    if slot not in (wechat_brief.SLOTS if unified else NOTICES) or clock.strftime('%H%M')!=slot:
        raise ValueError('outside_window')
    if exchange_calendar.is_session(day) is not True:
        print('closed_or_unverified',day)
        return
    state = runtime.current_home(operational=True)
    if state!=ROOT/'state':
        raise ValueError('formal_only')
    def allowed(t):
        return (t.date()==day and t.strftime('%H%M')==slot
                and (not unified or all((state/f'{flag}_enabled').is_file() for flag in ('independent','core_only','unified')))
                and all((state/f'{flag}_enabled').is_file() for flag in ('formal','private_jobs','notify'))
                and not (pre.WX/'trial-1217/confirmed').exists())
    if not allowed(clock):
        raise ValueError('wealth_notify_disabled')
    key = f'{day:%Y%m%d}-wealth-{slot}'
    if unified:
        if slot=='0830' and (pre.WX/f'analysis-{day:%Y%m%d}-preopen.json').exists():
            return
        version = report = None
        try:
            version, report = wechat_brief.scheduled(state/'data',clock)
        except (OSError,ValueError,KeyError,TypeError) as exc:
            print(day,slot,'决策待核',type(exc).__name__,flush=True)
            if slot=='2200':
                version,report = wechat_brief._failure_report(state/'data',clock,'资料、时间或版本核验失败')
        return wechat_brief.send(pre,state/'data',clock,key,wechat_brief.SLOTS[slot],version,report,allowed)
    receipt = pre.WX/f'analysis-{key}.json'
    if pre.recorded(receipt):
        return
    text,url = wealth_notice(day,slot),''
    if (state/'relay_enabled').is_file():
        os.environ['ASHARE_HOME'] = str(state)
        try:
            report = ai_brief(pre,day,slot)
            pre.dump(pre.ROOT/'reports'/f'{day}-wealth-{slot}.json',report)
            url = pre.link(report,(pre.ROOT/'reader.bin').read_bytes())
            text = f'{day:%m/%d}{NOTICES[slot]}·AI分析点开看全文'
        except (OSError,ValueError,KeyError,TypeError,ImportError) as exc:
            print(day,slot,'AI 全文未完成',type(exc).__name__,flush=True)
            text = NOTICES[slot]+'·AI全文待核'
    pre.deliver_notice(receipt,'ai-'+key,text,url,allowed)


def market(data, office, day, dest, *, final_batch=False, cutoff=None):
    from ashare import bars, brief
    folder = data/'daily'/day
    src = data/'brief'/f'{day}.json'
    feed = data/'decision'/f'{day}.json'
    stock_page = data.parent/'复盘/个股分析.html'
    inputs = (folder/'summary.json',folder/'picks.csv',stock_page,data/'bars.csv.gz',src,feed)
    def batch_stamp():
        return [p.stat().st_mtime_ns if p.is_file() else None for p in inputs]
    before = batch_stamp()
    summary = json.loads((folder/'summary.json').read_bytes())
    if summary['day'] != day or summary.get('partial_snapshot') or (folder/'rebuild_snapshot.pending').exists():
        raise ValueError('收盘行情未齐')
    page = stock_page.read_text('utf8')
    stocks, fallback, _ = brief._stocks(day,page)
    if not stocks:
        raise ValueError('等待同日个股页 '+day)
    if src.is_file():
        saved = json.loads(src.read_bytes())
        if saved['day']!=day:
            raise ValueError('简报日期不符')
        groups = saved['groups']
    else:
        from ashare import daily
        picks = daily._read_csv(folder/'picks.csv')
        if picks is None:
            raise FileNotFoundError(folder/'picks.csv')
        rows = picks.astype(object).where(picks.notna(),None).to_dict('records')
        batch = brief.build(day,rows,summary,page)
        groups = {key:[row['code'] for group in entries for row in group['rows']]
                  for key,entries in batch['groups'].items()}
    codes = sorted(set().union(*groups.values()))
    decision = json.loads(feed.read_bytes()) if feed.is_file() else {}
    binding = {}
    if cutoff and cutoff.strftime('%H%M') >= '2045':
        from ashare import close_proof, finance_packet
        scan = close_proof.final_scan(data,day,cutoff)
        at = datetime.fromisoformat(scan['at'])
        finance_packet.read(scan, at)
        decision = finance_packet.closing_feed(day,at.replace(hour=20,minute=45,second=0,microsecond=0),at)
        binding = close_proof.binding(data,day,scan,cutoff)
        final_batch = True
    if decision and decision.get('day') != day:
        raise ValueError('决策日期不符')
    if final_batch:
        from ashare import decision_feed, web_stock
        stamp = decision_feed.batch_time(decision.get('updated'))
        if not src.is_file() or not stamp or str(stamp.date()) != day:
            raise ValueError('等待同日简报与决策补数')
        stock = json.loads(page.partition('<script type="application/json" id="stock-data">')[2].partition('</script>')[0])
        if stock.get('updated') != stamp.strftime('%H:%M') or stock.get('disclosureVersion') != web_stock.disclosure_version(decision):
            raise ValueError('个股页与决策补数不同批')
    news = decision.get('news',{})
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
    payload = dict(marketDay=day,summary=rows,groups=groups,industryFallback=fallback,
                   decisionUpdated=decision.get('updated'), **binding)
    # 财富服务以 quoteVersion 热更新。同日简报仅调整分组时，K 线明细可能完全一致。
    digest = sha256(raw.encode())
    digest.update(json.dumps(payload,allow_nan=False).encode())
    version = payload['quoteVersion'] = digest.hexdigest()[:16]
    with tempfile.TemporaryDirectory(dir=office) as tmp:
        path = Path(tmp)
        (path/'quotes.js').write_text(f'window.trialQuotes={raw};window.quoteVersion="{version}";','utf8')
        (path/'market.json').write_text(json.dumps(payload,allow_nan=False),'utf8')
        if before != batch_stamp() or (folder/'rebuild_snapshot.pending').exists():
            raise ValueError('生成期间收盘资料已变化')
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
    frozen = wealth_market.frozen_groups(data, day)
    if frozen is None:
        issues.append('GROUP_SNAPSHOT_MISSING')
    result = wealth_market.audit(data/'minute'/day, until, frozen=frozen)
    if {day+'/'+k:v for k,v in result['files'].items() if k.startswith(('slots/', 'radar/'))} != minutes['files']:
        raise ValueError('财富核对与金融原档摘要不一致')
    for channel, values in result['summary'].items():
        check = minutes['channels'][channel]
        if values['valid'] != check['valid'] or values['touched'] != check['valid_symbols']:
            raise ValueError('有效报价数不符 '+channel)
    inputs = {f'{base}/{k}':v for base,part in [('minute',minutes),('daily',daily)] for k,v in part['files'].items()}
    inputs.update({f'minute/{day}/{k}':v for k,v in result['files'].items() if k in ('plan.json','radar-base.json')})
    for name, digest in inputs.items():
        if sha256((data/name).read_bytes()).hexdigest() != digest:
            raise ValueError('核对期间原档变化 '+name)
    folder.mkdir(parents=True,exist_ok=True)
    receipt = json.dumps(dict(day=day,stage=stage,checked_at=stamp,issues=issues,
                              group_snapshot=result['group_snapshot'],**reports),sort_keys=True).encode()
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


def live(now, data, dest, office, *, sync=False):
    from ashare import close_proof, finance_watch, paths, wealth_feed
    day = now.date().isoformat()
    hm = now.strftime('%H%M')
    due = [key for key,(start,_) in finance_watch.STAGES.items() if start<=hm]
    if not due:
        return
    stage = due[-1]
    unified = paths.unified() and stage in ('close','final')
    if sync and (not unified or not list((dest/day).glob(stage+'-*.json.gz'))):
        raise ValueError('接续须有当日当档原始封存')
    done = dest/day/(stage+'.done')
    print(now.isoformat(),stage,'接续' if sync else '开始',flush=True)
    with (office/'wealth.lock').open('a') as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            print(now.isoformat(),stage,'财富任务执行中，本次跳过，完成以封存回执为准',flush=True)
            return
        if done.is_file() and not sync:
            return
        step = '核对封存'
        try:
            archive(data,dest,day,stage,now.isoformat(),'live')
            if stage in ('close','final'):
                step = '核对同日简报'
                if unified and not (data/'brief'/f'{day}.json').is_file():
                    raise ValueError('缺当日收盘简报')
                step = '同步行情'
                print('收盘行情',market(data,office,day,dest,cutoff=now if unified else None,
                                      final_batch=unified and stage=='final'),flush=True)
            step = '核验财富输入'
            events = wealth_feed.inputs(office,dest)['events']
            if not events['gap'].startswith(f'{day} {stage} '):
                raise ValueError('财富输入与本档不一致')
            if stage=='final':
                step = '收盘研究'
                print(wealth_feed.record_close(office,dest,day=day if unified else None),flush=True)
                if not (office/'close-research'/f'{day}.json').is_file():
                    raise ValueError('尚无当日收盘研究')
            step = '核验完成标记'
            end = datetime.now(now.tzinfo)
            if unified and end.date()!=now.date():
                raise ValueError('跨日停止恢复')
            if not done.exists():
                done.write_text(events['gap'],encoding='utf8')
            digest, issues = close_proof.seal(dest/day,day,stage)
            print(end.isoformat(),stage,'已完成',digest[:12],'待核项',issues,flush=True)
        except Exception as exc:
            print('ALERT',datetime.now(now.tzinfo).isoformat(),stage,step,type(exc).__name__,flush=True)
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
    elif mode == 'freeze':
        from ashare import wealth_market
        wealth_market.freeze()
    elif mode == 'replay':
        archive(ROOT/'state/data',ROOT/'replay','2026-12-17','final',now.isoformat(),mode)
    elif mode == 'market':
        data = Path(os.environ['ASHARE_HOME'])/'data'
        if data != ROOT/'state/data' or not (data.parent/'formal_enabled').is_file():
            raise ValueError('仅更新正式财富行情')
        with (ROOT/'office/wealth.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            print('财富行情',market(data,ROOT/'office',str(now.date()),data/'acceptance/wealth/W02/hongkong',
                                   final_batch=now.strftime('%H%M') >= '2138'))
    elif mode in ('live','sync'):
        if exchange_calendar.is_session(now.date()) is not True:
            sys.exit(0)
        data = Path(os.environ['ASHARE_HOME'])/'data'
        dest = data/'acceptance/wealth/W02/hongkong'
        if mode=='sync' and (data != ROOT/'state/data' or sys.argv[2:] != [str(now.date())]):
            raise ValueError('只允许当日正式接续')
        live(now,data,dest,ROOT/'office',sync=mode=='sync')
    else:
        raise ValueError(mode)
