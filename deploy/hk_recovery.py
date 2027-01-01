"""香港收盘后按实际产物接续；不重放错过的实时窗口和模拟订单。"""
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
import subprocess
import sys

from ashare import (ai_relay, allocation, automation, backup, bars, daily, decision_feed,
                    exchange_calendar, flow_audit, fund_repair, online, paths, run_status)
from .hk_schedule import LATE_RECOVERY


def wealth_status(day, *, cutoff=None):
    office = paths.HOME.parent/'office'
    file, quotes = office/'market.json', office/'quotes.js'
    record = automation._read(file)
    if record.get('marketDay') != day or not record.get('summary'):
        return False, f"财富行情截至 {record.get('marketDay','未知')}，等待 {day} 收盘。"
    version = record.get('quoteVersion')
    if not version or not quotes.is_file() or not quotes.read_text('utf8').endswith(f'window.quoteVersion="{version}";'):
        return False, '财富行情与报价版本不符。'
    folder = paths.day_dir(day)
    feed = paths.DATA/'decision'/f'{day}.json'
    brief = paths.DATA/'brief'/f'{day}.json'
    sources = {'日线':paths.BARS, '名单':folder/'picks.csv', '收盘':folder/'summary.json',
               '决策':feed, '简报':brief, '个股页':paths.REPORTS/'个股分析.html'}
    if cutoff:
        from ashare import close_proof, finance_packet, web_stock
        scan = close_proof.final_scan(paths.DATA,day,cutoff)
        at = datetime.fromisoformat(scan['at'])
        decision = finance_packet.closing_feed(day,at.replace(hour=20,minute=45,second=0,microsecond=0),at)
        binding = close_proof.binding(paths.DATA,day,scan,cutoff)
        sources.pop('决策')
    else:
        decision = automation._read(feed)
    missing = [name for name,path in sources.items() if not path.is_file()]
    if missing:
        return False, '财富行情缺少原件：'+'、'.join(missing)
    stamp = min(file.stat().st_mtime_ns,quotes.stat().st_mtime_ns)
    newer = [name for name,path in sources.items() if path.stat().st_mtime_ns > stamp]
    if newer:
        return False, '财富行情早于'+'、'.join(newer)+'，待同步。'
    saved = automation._read(brief)
    updated = decision_feed.batch_time(decision.get('updated'))
    if (decision.get('day') != day or not updated or str(updated.date()) != day
            or record.get('decisionUpdated') != decision['updated']):
        return False, '财富行情与决策补数批次不符。'
    if (saved.get('day') != day or not saved.get('groups') or record.get('groups') != saved['groups']
            or set(record['summary']) != set().union(*saved['groups'].values())):
        return False, '财富行情与简报名单不符。'
    if cutoff:
        page = sources['个股页'].read_text('utf8')
        stock = automation._embedded(page,'stock-data')
        if stock.get('day')!=day or stock.get('disclosureVersion')!=web_stock.disclosure_version(decision):
            return False, '个股页与末次补数不同批'
        research = automation._read(office/'close-research'/f'{day}.json')
        binding.update(quoteVersion=version,decisionUpdated=decision['updated'])
        if any(record.get(k)!=v or research.get(k)!=v for k,v in binding.items()):
            return False, '财富行情、研究与末次补数或决策版本不符'
        if (research.get('day')!=day or research.get('mode')!='live'
                or research.get('brief')!=sha256(brief.read_bytes()).hexdigest()
                or research.get('page')!=sha256(page.encode()).hexdigest()):
            return False, '财富收盘研究与简报或个股页不同批'
    return True, f'财富行情截至 {day}，决策补数 {updated:%H:%M}，分时封存另核。'


def unified_status(day, now):
    from ashare import close_proof
    try:
        late = now.strftime('%H%M') >= '2045'
        ok, detail = wealth_status(day,cutoff=now if late else None)
        if not ok:
            return False, detail
        folder = paths.DATA/'acceptance/wealth/W02/hongkong'/day
        issues = []
        for stage in (('close','final') if now.strftime('%H%M') >= '1936' else ('close',)):
            digest, gaps = close_proof.seal(folder,day,stage)
            issues.extend(stage+' '+gap for gap in gaps)
            if stage=='final':
                research = automation._read(paths.HOME.parent/'office/close-research'/f'{day}.json')
                if research.get('final')!=digest or research.get('issues')!=gaps:
                    return False,'晚版研究与封存不符'
        if issues:
            return False, '封存有缺口：'+'、'.join(issues)
        return True, detail
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, EOFError) as exc:
        return False, '财富核验失败：'+(str(exc) if isinstance(exc,ValueError) else type(exc).__name__)


def sync_close(now):
    """仅重建同日派生物。晚版到达后不再给早档补写完成标记。"""
    from ashare import close_proof, discover, evidence, finance_packet, web_stock
    day = str(now.date())
    if not paths.unified() or paths.paused(day) or datetime.now(now.tzinfo).date()!=now.date():
        raise ValueError('非当日统一运行')
    stage = 'final' if now.strftime('%H%M') >= '1936' else 'close'
    if not any((paths.DATA/'acceptance/wealth/W02/hongkong'/day).glob(stage+'-*.json.gz')):
        raise ValueError('未找到当档封存，不能补记完成')
    feed = decision_feed.read(day,previous_funds=False)
    if now.strftime('%H%M') >= '2045':
        scan = close_proof.final_scan(paths.DATA,day,now)
        at = datetime.fromisoformat(scan['at'])
        feed = finance_packet.closing_feed(day,at.replace(hour=20,minute=45,second=0,microsecond=0),at)
    file = paths.REPORTS/'个股分析.html'
    page = file.read_text('utf8') if file.is_file() else ''
    try:
        stock = automation._embedded(page,'stock-data')
    except (IndexError,ValueError):
        stock = {}
    if stock.get('day')!=day or stock.get('disclosureVersion')!=web_stock.disclosure_version(feed):
        data = discover.build(daily.load_info())
        if data['desk']['day']!=day or not daily.write_stock_page(data,daily.log,dict(day=day,feed=feed,flows=evidence.flows(day))):
            raise ValueError('同日个股页重建未完成')
    else:
        daily._record_close_brief(day,page)
    with (paths.HOME.parent/'wealth.log').open('ab') as log:
        subprocess.run([sys.executable,'-B',str(paths.HOME.parent/'hk_wealth.py'),'sync',day],
                       check=True,stdout=log,stderr=subprocess.STDOUT,timeout=300)


def inspect_day(day, *, now=None):
    data, folder = paths.DATA, paths.day_dir(day)
    read = automation._read
    result = {}
    if paths.core_only():
        from ashare import day_status
        result['bars'] = day_status.close_check(day)
        books = day_status.books(day)
        result['paper'] = (all(books[k][0] for k in ('A1','A2')), '；'.join(k+' '+books[k][1] for k in ('A1','A2')))
        result['d1'] = books['D1']
        feed = read(data/'decision'/f'{day}.json')
        stamp = decision_feed.batch_time(feed.get('updated'))
        result['feed'] = (bool(feed.get('day') == day and stamp and str(stamp.date()) == day), '补数批次 '+str(stamp or '缺失'))
        if paths.unified():
            result['wealth'] = unified_status(day, now or datetime.now(decision_feed.BJ))
        if paths.enabled('backup'):
            result['backup'] = backup.check_receipt(day)
        return result

    def check(key, fn):
        try:
            ok, detail = fn()
            result[key] = (bool(ok), detail)
        except Exception as exc:
            result[key] = (False, f'原件缺失或无法核验（{type(exc).__name__}）')

    def fresh(file, *sources):
        return file.stat().st_mtime_ns >= max(p.stat().st_mtime_ns for p in sources)

    def prices():
        frame = bars.load()
        end = date.fromisoformat(day)
        days = list(exchange_calendar.confirmed_sessions(end-timedelta(days=40), end))
        frame = frame[frame.date >= str(days[0])]
        missing = bars.missing_days(frame, days, frame.date.min())
        holes = bars.isolated_gaps(frame,days)
        unresolved = 0
        for stamp,codes in holes.items():
            _, halted = bars.daypack(frame,stamp,daily.log,offline=True)
            unresolved += len(codes - halted)
        known = set(zip(frame.code,frame.date))
        traded = daily._trade_evidence(days)
        absent = sum((code,d) not in known for code,dates in traded.items() for d in dates)
        batch = frame[frame.date == day]
        invalid = batch.adj.isna().sum() + batch.adj.le(0).sum()
        summary = read(folder/'summary.json')
        archived, detail = run_status.close_archive(day, automation._ready)
        good = (archived and not summary.get('partial_snapshot') and not summary.get('missing_bar_days')
                and not summary.get('pool_missing') and daily._has_pools(end) and not unresolved and not absent
                and not missing and not invalid and not batch.empty and not frame.duplicated(['date','code']).any()
                and not (data/'bar_repair.json').exists() and fresh(folder/'summary.json', paths.BARS, folder/'market.csv'))
        return good, (f'日线 {len(batch)} 行，复权待核 {invalid} 行，覆盖不足 {len(missing)} 日，'
                      f'缺成交 {absent} 行，单日断点待核 {unresolved} 处。' + ('' if archived else detail))

    feed_path = data/'decision'/f'{day}.json'
    feed = read(feed_path)
    def coverage():
        stamp = decision_feed.batch_time(feed.get('updated'))
        wanted = set(daily._read_csv(folder/'picks.csv').code)
        reports = {c for c,r in feed['reports'].items() if r.get('profit') is not None and
                   r['period'] <= r['published'] <= day}
        quotes = {c for c,r in feed['quotes'].items() if r.get('pe') or r.get('pb')}
        news = {c for c,r in feed['news'].items() if isinstance(r.get('rows'),list)}
        absent = [len(wanted - valid) for valid in (reports, quotes, news)]
        return (feed['day'] == day and stamp and str(stamp.date()) == day and not any(absent)
                and fresh(feed_path, folder/'picks.csv')), f'名单 {len(wanted)} 只，财报、估值、公告分别缺 {absent}。'

    def funds():
        funds = allocation.build(day)['funds']
        gaps = []
        for fund in funds:
            rows = feed['funds'].get(fund['code'], {})
            start = date.fromisoformat(fund['rows'][-1][0]) + timedelta(days=1)
            for stamp in exchange_calendar.confirmed_sessions(start, date.fromisoformat(day)):
                row = rows.get(str(stamp), [])
                if len(row) < 3 or not all(v and v > 0 for v in row[:3]):
                    gaps.append(f"{fund['code']} {stamp}")
        return bool(funds) and not gaps, (f'ETF 收盘价、净值、全收益缺 {len(gaps)} 个基金交易日。'
                                         + '、'.join(gaps[:4]))

    def page(name, element):
        file = paths.REPORTS/f'{name}.html'
        payload = automation._embedded(file.read_text('utf8'), element)
        ok = payload['day'] == day and bool(payload['stocks']) and fresh(file, paths.BARS, folder/'summary.json')
        if element == 'desk-data':
            ok = ok and payload['feed']['updated'] == feed['updated'] and fresh(file, feed_path)
        return ok, f"{name}截至 {payload['day']}，需与最新资料同批。"

    def model():
        file = data/'research/model-lab/latest.json'
        record = read(file)
        return (record['day'] == day and 'split' in record['stages']['9'] and fresh(file, paths.BARS, folder/'summary.json')
                and (paths.REPORTS/'模型研究.md').is_file()), f"模型样本截至 {record['day']}，旧结果不算当日完成。"

    def ai():
        files = sorted((data/'ai-runs'/day).glob('close-*.json'))
        latest = read(files[-1])
        return (latest['packet']['date'] == latest['answer']['date'] == day and latest['packet']['facts']
                == automation._text(day,'close')), '收盘 AI 需与当前市场统计一致。'

    def flow():
        batch = flow_audit.inspect(day, len(daily.load_info()))
        if batch.close.source == '新浪' and read(folder/'summary.json').get('flow_count') != batch.close.count:
            return False, batch.close.detail + '，名单资金待重算'
        return batch.close.ok, batch.close.detail + ('，主板合计已核' if batch.board_total else '，主板合计未核')

    def books():
        ledgers = [read(data/name/'ledger.json') for name in ('paper','paper-a2')]
        ok = all(x['last_settled'] == day and not x['flags'] and not x['blocked'] and
                 not any(p['signal_day'] < day for p in x['pending']) for x in ledgers)
        return ok, '模拟结算截至当日' if ok else '模拟结算有待核项，交单仍须通过独立核账。'

    check('bars', prices)
    check('flow', flow)
    check('feed', coverage)
    check('fund', funds)
    check('trend', lambda: page('趋势研究','research'))
    check('model', model)
    check('decision', lambda: page('决策','desk-data'))
    check('wealth', lambda: wealth_status(day))
    check('ai', ai)
    check('paper', books)
    check('d1', lambda: (read(data/'decision/D1/book'/f'{day}.json').get('day') == day,
                         '历史结算未接续，正式预案暂停，行情研究继续。'))
    if paths.enabled('backup'):
        check('backup', lambda: backup.check_receipt(day))
    if paths.PUSH_ENABLED:
        check('site', lambda: online.check_receipt(day, feed))
    return result


def run(now):
    import fcntl
    from contextlib import ExitStack
    if exchange_calendar.is_session(now.date()) is not True or now.hour < 15:
        return
    day = str(now.date())
    folder = paths.DATA/'automation'/day
    folder.mkdir(parents=True,exist_ok=True)
    target = folder/f'{now:%H%M}-recover.json'
    receipt = dict(day=day, start=now.isoformat(), steps={})
    minute = now.hour*60+now.minute
    late = minute >= 21*60+38
    following = minute in LATE_RECOVERY[1:]
    core = paths.core_only()
    if core and paths.paused(day):
        return
    prior = []
    if late:
        if target.exists():
            return
        for slot in LATE_RECOVERY:
            if slot < minute:
                prior.append(automation._read(folder/f'{slot//60:02d}{slot%60:02d}-recover.json'))
        if not core and minute == LATE_RECOVERY[-1] and prior[-1].get('end') and 'wealth' not in prior[-1]['pending']:
            return
    previous_steps = {key for item in prior for key in item.get('steps',{})}
    recheck = any(item.get('end') for item in prior)
    if not core and prior and 'report_pending' in prior[-1]:
        receipt['report_pending'] = prior[-1]['report_pending']

    def save():
        daily._write_text(json.dumps(receipt, ensure_ascii=False), target)

    def same_day_now():
        current = datetime.now(now.tzinfo)
        if current.date() != now.date():
            receipt['stopped'] = '跨日停止恢复'
            save()
            raise ValueError('跨日停止恢复')
        return current

    def attempt(key, fn, *args, **kw):
        same_day_now()
        # 前档超时也保留已发起的补数和发布记录。后档只接续未做的步骤，行情可单独重建。
        if not core and key in previous_steps and key not in ('wealth','decision','report'):
            return
        if key == 'report' and 'report_pending' in receipt:
            return
        if late:
            receipt['steps'][key] = '执行中'
            save()
        try:
            result = fn(*args, **kw)
            receipt['steps'][key] = result if key == 'scorecard' else '未补入' if result is False else '执行完成'
        except Exception as exc:
            receipt['steps'][key] = type(exc).__name__
            daily.log(f'自动恢复 {key} 未完成：{type(exc).__name__}')
        save()

    def report():
        # 核对只读原始业务档，保留 22:15 当时的退出码和回执。
        if core:
            state = day_status.run('report', now)
            receipt['report_pending'] = state['missing']
        else:
            receipt['report_pending'] = automation._audit(day,False)

    def command(*args):
        subprocess.run([sys.executable, '-B', '-m', *args], cwd=paths.ROOT, check=True)

    def comment():
        # 无需改稿时留到最后一次性发布，避免重打包仍是旧补数的页面。
        _, old, text = automation._note_plan(day,'close')
        if not old or (text and text != old):
            automation._note(day,'close')

    with ExitStack() as stack:
        locks = ('close','decision','audit','report','scorecard') if core else ('close','decision','comment','audit','report')
        for name in locks:
            lock = stack.enter_context((paths.HOME/f'{name}.lock').open('a'))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                receipt['busy'] = name
                save()
                return
        checks = receipt['before'] = inspect_day(day,now=now) if paths.unified() else inspect_day(day)
        save()
        if core:
            from ashare import day_status
            day_status.repair(now, attempt)
            if paths.unified() and late:
                from ashare import strategy_daily
                receipt['research'] = strategy_daily.status(day, same_day_now())
            if (paths.unified() and not checks['wealth'][0] and not checks['wealth'][1].startswith('封存有缺口')
                    and day_status.close_check(day)[0]):
                attempt('wealth', sync_close, same_day_now())
            if paths.enabled('backup') and not checks['backup'][0] and day_status.close_check(day)[0]:
                attempt('backup', backup.sync, daily.log, now.date())
            if following:
                attempt('report', report)
            receipt['after'] = inspect_day(day,now=same_day_now()) if paths.unified() else inspect_day(day)
            receipt['pending'] = [key for key,(ok,_) in receipt['after'].items() if not ok]
            if following and receipt.get('report_pending') != []:
                receipt['pending'].append('report')
            receipt['end'] = same_day_now().isoformat()
            save()
            return
        if not recheck and not checks['bars'][0] and automation._ready(day):
            attempt('bars',daily.ensure_bars,now.date())
        if not recheck and (not checks['bars'][0] or not checks['flow'][0]):
            attempt('close', command, 'ashare', 'close')
            checks = inspect_day(day)
        ready = automation._ready(day)
        if not recheck and ready:
            if not checks['paper'][0] and 'close' not in receipt['steps']:
                for account in ('A1','A2'):
                    attempt(account,command,'ashare','paper','settle','--account',account)
            if not checks['ai'][0]:
                attempt('ai', ai_relay.scheduled_close, day)
            attempt('comment', comment)
            if late and checks['feed'][0] and not checks['fund'][0]:
                if 'nav' not in previous_steps:
                    attempt('nav', fund_repair.fill_nav, day)
                    checks = inspect_day(day)
            elif (not checks['feed'][0] or not checks['fund'][0]) and 'feed' not in previous_steps:
                next_day = exchange_calendar.next_session(now.date())
                if (any((paths.DATA/'scout'/day).glob('*/scan.json')) or
                        (next_day and (paths.DATA/'decision/D1/plans'/f'{next_day}.json').is_file())):
                    receipt['feed_skip'] = '已有预案或扫描原档，保留原批次'
                else:
                    attempt('feed', command, 'ashare.decision_feed')
                    checks = inspect_day(day)
            if not checks['trend'][0]:
                attempt('trend', command, 'ashare.trend_research')
            if not checks['model'][0]:
                attempt('model', command, 'ashare.lab')
            if (not checks['decision'][0] or 'model' in receipt['steps']
                    or receipt['steps'].get('nav') == '执行完成'):
                attempt('decision', command, 'ashare.decision_feed', 'offline')
            if paths.enabled('research_pages') and receipt['steps'].keys() - {'comment','nav'}:
                attempt('research', command, 'ashare.web_research')
            if paths.enabled('backup') and not checks['backup'][0]:
                attempt('backup', backup.sync, daily.log, now.date())
            if paths.PUSH_ENABLED and (not checks['site'][0] or receipt['steps'].keys() & {'trend','model','decision','research'}):
                attempt('publish', command, 'ashare', 'live')
        if ready and (not checks['wealth'][0] or receipt['steps'].keys() & {'publish','decision','feed'}):
            attempt('wealth',subprocess.run,[sys.executable,'-B',str(paths.HOME.parent/'hk_wealth.py'),'market'],check=True)
        if following and (automation._read(folder/'2215-report.json').get('code') != 0
                          or receipt['steps'].keys() - {'comment','wealth'}):
            attempt('report',report)
        receipt['after'] = inspect_day(day) if receipt['steps'] else checks
        receipt['end'] = same_day_now().isoformat()
        receipt['pending'] = [key for key,(ok,_) in receipt['after'].items() if not ok]
        if receipt.get('report_pending') or ('report' in receipt['steps'] and 'report_pending' not in receipt):
            receipt['pending'].append('report')
        save()
        print(day, receipt['steps'], '待核', receipt['pending'], flush=True)
