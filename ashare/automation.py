"""本机定时补漏、日终核对和离线周检。"""
import argparse
import json
import re
import subprocess
import sys
from datetime import date, datetime

from . import board, daily, deadlines, exchange_calendar, flow_audit, local_backup, online, paper, paths, run_status, sources, web_doc

MINUTE_START = '2026-12-14'  # 本机 12-13 注册，首个应采交易日；不能按首份成功文件推断。


def _read(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8-sig'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _ready(day):
    folder = paths.day_dir(day)
    marker = folder/'published.txt'
    frame = sources.saved_table(folder/'market.csv', require_date=True)
    return (marker.is_file() and marker.read_bytes().strip() == '已发布'.encode()
            and _read(folder/'summary.json').get('day') == day and not (folder/'rebuild_snapshot.pending').exists()
            and frame is not None and not frame.empty and {'name','pct','amount','close'} <= set(frame))


def _text(day, slot):
    folder = paths.day_dir(day)
    if slot == 'noon':
        frame = sources.saved_table(folder/'midday.csv')
        if frame is None or frame.empty or not {'name','pct'} <= set(frame):
            return ''
        kind = sources.source_kind(sources.saved_source(folder, frame, midday=True))
        batch = frame[frame.name.map(board.tradable_name)]
        pct = batch.pct.dropna()
        if pct.empty:
            return ''
        flow = sources.flow_values(batch, kind)
        text = f'午间快照中主板上涨 {pct.gt(0).sum()} 家，下跌 {pct.lt(0).sum()} 家，涨跌幅中位数 {pct.median():+.2f}%。'
        if kind == '东财' and flow.notna().all() and len(frame) >= .95*len(daily.load_info()) > 0:
            return text + f'主力合计 {flow.sum()/1e8:+.1f} 亿元。'
        return text + '主板主力合计未核实。'
    if not _ready(day):
        return ''
    s = _read(folder/'summary.json')
    parts = [f'{name} {s[k]} 家' if s.get(k) is not None else f'{name}未取到'
             for name,k in [('上涨','up'),('下跌','down'),('涨停','zt'),('炸板','zb'),('跌停','dt')]]
    text = '收盘' + '，'.join(parts) + '。'
    if s.get('zb_rate') is not None:
        text += f"炸板率 {s['zb_rate']:.1%}。"
    if s.get('net_main') is not None and flow_audit.inspect(day, len(daily.load_info())).board_total:
        text += f"主板主力合计 {s['net_main']:+.1f} 亿元。"
    else:
        text += '主板主力合计未核实。'
    return text


def _call(*args):
    subprocess.run([sys.executable, '-X', 'utf8', '-m', *args], cwd=paths.ROOT, check=True)


def _running(name):
    # runs.jsonl 在推送前就会写入，原任务是否结束以 Windows 为准。
    cmd = (f"$task = Get-ScheduledTask -TaskPath '\\' -TaskName 'AI股市分析-{name}' -ErrorAction Stop\n"
           "if ($task.State -in 'Running','Queued') { 'busy' } else { 'idle' }")
    result = subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',cmd],
                            check=True, capture_output=True, timeout=15)
    return result.stdout.strip() != b'idle'


def _auction_check(day, collect):
    folder = paths.day_dir(day)
    snap = sources.saved_table(folder/'auction.csv')
    if not _auction_valid(snap):
        if not collect:
            raise ValueError('竞价快照缺失，已过采集时间')
        _call('ashare','auction')
        snap = sources.saved_table(folder/'auction.csv')
        if not _auction_valid(snap):
            raise ValueError('竞价补采后仍无有效快照')
    page = paths.REPORTS/'最新.html'
    section = f'<section id="auction" class="auction" data-day="{day}">'
    if (not (folder/'auction_picks.csv').is_file() or not page.is_file()
            or section not in page.read_text(encoding='utf8')):
        daily._publish_auction(date.fromisoformat(day), snap, '当日竞价存档')
        if not daily.refresh_live():
            raise ValueError('已从竞价存档恢复本机对照，手机页面待更新')
        return
    record = _read(paths.DATA/'status.json').get('online',{})
    if record.get('at','') >= day+' 09:25' and record.get('result') == 'error':
        online.retry_pending(daily.log)
        if _read(paths.DATA/'status.json').get('online',{}).get('result') != 'ok':
            raise ValueError('本机竞价已出，手机页面补推未成功')


def _window(day, clock):
    if '09:28' <= clock < '09:35':
        if not _running('竞价'):
            _auction_check(day, clock < '09:30')
    elif '11:43' <= clock < '11:50' or '12:15' <= clock < '12:25':
        folder = paths.day_dir(day)
        typical = len(daily.load_info())
        if not flow_audit.batch(folder, True, typical).ok and not _running('午间'):
            _call('ashare','midday')
            noon = flow_audit.batch(folder, True, typical)
            if not noon.ok:
                raise ValueError(f'午间补采后仍待核，{noon.detail}，13:00 截止')
    elif '15:55' <= clock < '16:05' or '18:05' <= clock < '18:15':
        if not _ready(day) and not _running('盘后'):
            _call('ashare','close')
            if not _ready(day):
                raise ValueError('盘后补跑后仍缺当日发布或行情，模拟账户无法封包')
    elif '18:25' <= clock < '19:00':
        accounts = ('A1',) if clock < '18:35' else ('A1','A2')
        issues = deadlines.paper_issues(day,accounts)
        if issues:
            raise ValueError('19:00 交单截止，' + '、'.join(issues))


def _note(day, slot):
    notes = _read(paths.NOTES)
    if notes.get('day') == day and any(x.get('slot') == daily.NOTE_SLOTS[slot] for x in notes.get('items', [])):
        return
    text = _text(day, slot)
    if not text:
        raise ValueError(f'{day} {daily.NOTE_SLOTS[slot]}缺同日快照')
    file = paths.DATA/'automation'/f'{day}-{slot}.txt'
    daily._write_text(text, file)
    _call('ashare','note',slot,str(file))
    notes = _read(paths.NOTES)
    if notes.get('day') != day or not any(x.get('text') == text and x.get('slot') == daily.NOTE_SLOTS[slot]
                                         for x in notes.get('items', [])):
        raise ValueError('点评未写入')


def _blind(day, stage):
    from .lab import review
    folder = paths.DATA/'research'/'model-lab'/'blind'/day
    completed = empty = 0
    imported = {(item['case_id'],item['horizon'],answer['reviewer']):answer
                for item in stage.get('checks',[]) if item['date'] == day for answer in item['answers']}
    pending = False
    for reviewer in review.ROLES:
        try:
            rows = review.submitted(folder/'answers'/f'{reviewer}.json')
        except (OSError, ValueError, KeyError, TypeError):
            continue
        completed += bool(rows)
        empty += not rows
        for row in rows:
            answer = imported.get((row['case_id'],row['horizon'],reviewer))
            if not answer or any(answer.get(k) != row[k] for k in ('role','p_net_positive','evidence','risk','invalidate')):
                pending = True
    if pending:
        return f'{completed}/3，待计入模型'
    return '无题' if empty == 3 else f'{completed}/3'


def _page_ok(name, day, version):
    try:
        html = (paths.REPORTS/f'{name}.html').read_text(encoding='utf8')
        if name == '最新':
            return (daily._page_universe(html) or {}).get('day') == day
        if name == '决策':
            return (f'{day} 收盘' in html and bool(version) and version[:12] in html and '自动研究记录' in html)
        if name in ('盘中','明日','因子研究'):
            key = {'盘中':'page-data','明日':'rc-data','因子研究':'factor-data'}[name]
            data = html.split(f'id="{key}"',1)[1].split('>',1)[1].split('</script>',1)[0]
            return json.loads(data).get('through' if name == '因子研究' else 'day') == day
        return {'历史':f'到 {day}，','发现':f'交易日截至 {day}。','模拟':f'最后结算到 {day}'}[name] in html
    except (OSError, ValueError, IndexError, AttributeError):
        return False


def _weekly_checks(day, check):
    # 周六重算上周最后一个交易日。周内不拿当天收盘要求周报实时更新。
    from datetime import timedelta
    when = date.fromisoformat(day)
    cutoff = min(when, date.today() - timedelta(days=(date.today().weekday() - 5) % 7 + 1))
    while exchange_calendar.is_session(cutoff) is False:
        cutoff -= timedelta(days=1)
    for name in ('体检','规则'):
        file = paths.REPORTS/f'{name}.html'
        match = re.search(r'到 (\d{4}-\d\d-\d\d) 的日线',file.read_text(encoding='utf8',errors='replace')) if file.is_file() else None
        stamp = match[1] if match else ''
        check(name+'周检',stamp >= str(cutoff),stamp)
    end = _read(paths.DATA/'research'/'method-study.json').get('end','')
    check('方法验证周检',end >= str(cutoff),end)
    file = paths.DATA/'position_study'/'报告.md'
    stamp = str(datetime.fromtimestamp(file.stat().st_mtime).date()) if file.is_file() else ''
    check('仓位退出周检',stamp >= str(cutoff),f'生成于 {stamp}' if stamp else '')


def _auction_valid(frame):
    return frame is not None and not frame.empty and {'name','pct','close','amount'} <= set(frame)


def inspect_day(day):
    root, reports = paths.DATA, paths.REPORTS
    folder = paths.day_dir(day)
    decision = root/'decision'
    when = date.fromisoformat(day)
    next_day = exchange_calendar.next_session(when) if exchange_calendar.is_session(when) is True else None
    plan = _read(decision/'D1'/'plans'/f'{next_day}.json')
    research = _read(decision/'research'/f'{day}.json')
    lab = _read(root/'research'/'model-lab'/'latest.json')
    feed = _read(decision/f'{day}.json')
    notes = _read(paths.NOTES)
    slots = [it.get('slot') for it in notes.get('items',[]) if notes.get('day') == day and isinstance(it,dict) and it.get('text')]
    checks = {}
    def check(label, good, detail=''):
        checks[label] = dict(ok=bool(good), detail=detail)

    check('竞价',_auction_valid(sources.saved_table(folder/'auction.csv')))
    funds = flow_audit.inspect(day, len(daily.load_info()))
    check('午间',funds.noon.ok,funds.noon.detail)
    check('资金与行情',funds.close.ok,funds.close.detail)
    check('午后分拆',funds.split_ok,funds.split_detail)
    try:
        daily._check_picks(daily._read_csv(folder/'picks.csv'),day,(reports/'最新.html').read_text(encoding='utf8'))
        check('四榜',True)
    except (daily.Skip,OSError,ValueError,TypeError,AttributeError,KeyError):
        check('四榜',False)
    summary = _read(folder/'summary.json')
    check('涨跌停与炸板',all(summary.get(k) is not None for k in ('zt','dt','zb')) and not summary.get('pool_missing'))
    check('收盘发布',_ready(day))
    for slot in daily.NOTE_SLOTS.values():
        check(slot+'点评', slot in slots)
    if day >= MINUTE_START:
        minute = _read(root/'minute'/day/'check.json')
        detail = f"{minute.get('valid',0)}/{minute.get('expected','—')} 个报价点" if minute else '缺当日核对结果'
        stocks = list(minute.get('stocks', {}).values())
        if stocks:
            gaps = [s.get('longest_gap', 0) for s in stocks]
            delays = [s['max_delay_seconds'] for s in stocks if s.get('max_delay_seconds') is not None]
            detail += f"，{sum(g > 0 for g in gaps)} 只有缺档，最长缺 {max(gaps)} 档"
            if delays:
                detail += f"，有效报价最大延迟 {max(delays)} 秒"
        check('分钟采样与核对',minute.get('day') == day and minute.get('valid',0)>0 and not minute.get('market_issue')
              and minute.get('valid') == minute.get('expected') and not minute.get('missing_slots'),detail)
    for name in ('最新','明日','发现','历史','盘中','因子研究','模拟','决策'):
        check(name+'页',_page_ok(name,day,lab.get('version','')))
    keys = ('reports','quotes','news','funds')
    valid = feed.get('day') == day and feed.get('updated') and all(isinstance(feed.get(k),dict) for k in keys)
    if valid:
        counts = [len(feed[k]) for k in keys[:3]] + [sum(day in rows for rows in feed['funds'].values())]
        valid = counts[-1] >= 2 and min(counts[:3]) >= research.get('count',0) and research.get('count') == research.get('checked')
        detail = '，'.join(f'{n} {v}' for n,v in zip(('财报','估值','公告','ETF'),counts))
    else:
        detail = '缺同日资料'
    check('决策补数',valid,detail)
    check('八类自动研究',research.get('day') == day and len(research.get('groups',{})) == 8 and research.get('source') == feed.get('updated'),
          f"覆盖 {research.get('count','—')} 只，已查公告 {research.get('checked','—')} 只。{research.get('issue','')}")
    check('交易日历',next_day, f'下个交易日 {next_day}' if next_day else '无法确认当前或下个交易日，暂停封存预案')
    check('D1预案',next_day and plan.get('day') == day and plan.get('target') == str(next_day) and plan.get('sealed'),str(next_day or '交易日历待核'))
    if any(p.stem <= day for p in (decision/'D1'/'plans').glob('????-??-??.json')):
        check('D1结算',_read(decision/'D1'/'book'/f'{day}.json').get('day') == day)
    check('模型研究', lab.get('day') == day and 'split' in lab.get('stages',{}).get('9',{}) and (reports/'模型研究.md').is_file())
    blind = _blind(day,lab.get('stages',{}).get('7',{}))
    check('匿名盲评',blind in ('3/3','无题'),blind)
    for name, directory, start in [('A1','paper',paper.START),('A2','paper-a2',paper.A2_START)]:
        if day < start:
            continue
        ledger = _read(root/directory/'ledger.json')
        problem = deadlines.order_status(day,name)
        check(name+'模拟单',not problem,(problem+'，' if problem else '')+'19:00 截止')
        if day > start:
            check(name+'结算',ledger.get('last_settled') == day and not ledger.get('blocked'),ledger.get('last_settled') or '无结算')
    for name, key in [('线上更新','online'),('每日备份','backup')]:
        record = _read(root/'status.json').get(key,{})
        ok = record.get('result') == 'ok' and record.get('at','') >= day+' 15:00'
        if ok and key == 'backup':
            dest = root/'backup'/'daily'/day
            ok = all((folder/file).is_file() and (dest/file).is_file() and paper._digest(folder/file) == paper._digest(dest/file)
                     for file in ('market.csv','picks.csv','summary.json'))
        detail = record.get('at','')
        if not ok and key == 'backup':
            detail += '，核对备份状态及行情、名单、摘要副本'
        check(name,ok,detail)
    _weekly_checks(day,check)
    return checks


def _audit(day, repair):
    checks = inspect_day(day)
    actions = []
    def attempt(name, fn, *args, **kwargs):
        try:
            fn(*args, **kwargs)
            actions.append(name+'已执行')
        except Exception as exc:
            actions.append(f'{name}失败 {type(exc).__name__}')
            daily.log(f'{name}补漏失败 {type(exc).__name__} {str(exc)[:120]}')

    def missing(*names):
        return any(k in checks and not checks[k]['ok'] for k in names)

    if repair and missing('收盘发布','涨跌停与炸板','资金与行情','四榜','最新页','明日页'):
        # 已发布且使用原快照时 close 会跳过，页面本身丢失才要求重建。
        force = checks['收盘发布']['ok'] and missing('四榜','最新页','明日页')
        attempt('盘后复盘',_call,'ashare','close',*(['--force'] if force else []))
        checks = inspect_day(day)
    if repair and _ready(day):
        if missing('收盘后点评'):
            attempt('收评',_note,day,'close')
        if missing('分钟采样与核对'):
            attempt('分钟核对',_call,'ashare.minute','check','--day',day)
        if missing('因子研究页'):
            attempt('因子研究',_call,'ashare','factors')
        if missing('发现页','历史页'):
            attempt('发现与历史',_call,'ashare','discover')
        for account in ('A1','A2'):
            if missing(account+'结算') or (account == 'A1' and missing('模拟页')):
                attempt(account+'结算',_call,'ashare','paper','settle','--account',account)
        if missing('决策补数'):
            attempt('补数与决策',_call,'ashare.decision_feed')
            checks = inspect_day(day)
        elif missing('D1结算','八类自动研究') or (missing('D1预案') and not missing('交易日历')):
            attempt('决策结算',_call,'ashare.decision_feed','settle')
        lab = paths.DATA/'research'/'model-lab'
        latest = lab/'latest.json'
        if (missing('模型研究') or '待计入模型' in checks.get('匿名盲评',{}).get('detail','')
                or not latest.exists() or any(p.stat().st_mtime > latest.stat().st_mtime
                for p in (lab/'blind'/day/'answers').glob('*.json'))):
            from .lab.__main__ import refresh
            attempt('模型和盲评',refresh,expected_day=day)
        if actions or missing('决策页'):
            attempt('决策页',_call,'ashare.decision_feed','offline')
        checks = inspect_day(day)
        if missing('盘中页','线上更新') or any(a.startswith(('A1结算','A2结算','因子研究','发现与历史')) for a in actions):
            attempt('盘中与线上',_call,'ashare','live')
        if missing('每日备份'):
            from . import backup
            attempt('每日备份',backup.sync,daily.log,date.fromisoformat(day))
        checks = inspect_day(day)
    if '每日备份' in checks:
        try:
            if repair:
                local_backup.save(day)
            checks['本机备份'] = dict(ok=True, detail=local_backup.check(day))
        except (OSError, ValueError) as exc:
            checks['本机备份'] = dict(ok=False, detail=str(exc) if isinstance(exc, ValueError) else '读写失败，请检查冷备份目录')
    issues = [k for k,v in checks.items() if not v['ok']]
    lines = [f'# 自动运行核对 · {day}', '', f'核对时间 {datetime.now():%Y-%m-%d %H:%M}。待核 {len(issues)} 项。',
             '、'.join(issues), '', '、'.join(actions)]
    warning = exchange_calendar.coverage_warning(date.fromisoformat(day))
    if warning:
        lines += ['', '**交易日历**　' + warning]
    lines += flow_audit.report(day, len(daily.load_info()))
    lines += ['### 逐项核对', '', '|模块|结果|明细|','|---|---|---|']
    lines += [f"|{k}|{'已核' if v['ok'] else '待核'}|{v['detail'] or '—'}|" for k,v in checks.items()]
    lines += ['', '竞价、午间及分钟错过采集时间后不能恢复。模拟单截止后不补交。', '',
              '体检、规则、仓位退出和方法验证按周更新。个人账本使用浏览器已录入的真实流水。']
    text = '\n'.join(lines)+'\n'
    daily._write_text(text,paths.REPORTS/'自动运行.md')
    daily._write_text(web_doc.doc_page('自动运行',text,datetime.now()),paths.REPORTS/'自动运行.html')
    daily._write_text(json.dumps(dict(day=day,checks=checks,actions=actions),ensure_ascii=False),paths.DATA/'automation'/'latest.json')
    return issues + [a for a in actions if '失败' in a]


def run(job, now):
    day, clock = str(now.date()), now.strftime('%H:%M')
    if job == 'report':
        latest = max((p.parent.name for p in paths.DAILY.glob('????-??-??/summary.json') if p.parent.name <= day),default=day)
        daily.log(f'{latest} 自动运行核对，待核 {"、".join(_audit(latest,False)) or "无"}')
        return
    if job == 'weekly':
        if now.weekday() < 5:
            return
        from . import checkup, position_study
        failures = []
        try:
            checkup.main(daily.log)
            daily.write_doc_pages()
        except Exception as exc:
            failures.append(f'体检和规则 {exc}')
        try:
            if not (paths.DATA/'position_study'/'registration.json').is_file():
                raise ValueError('仓位退出实验原登记缺失')
            position_study.main([])
        except Exception as exc:
            failures.append(f'仓位实验 {exc}')
        run('report',now)
        if failures:
            raise RuntimeError('、'.join(failures))
        return
    session = exchange_calendar.is_session(now.date())
    if session is False:
        return
    if session is None and not _ready(day) and not flow_audit.batch(paths.day_dir(day), True, len(daily.load_info())).ok:
        raise ValueError(exchange_calendar.coverage_warning(now.date()))
    if job == 'window':
        if session is not True:
            raise ValueError('交易日历待更新，无法确认补采窗口')
        _window(day,clock)
    elif job == 'morning' and '08:00' <= clock < '09:15':
        _call('ashare','reveal')
    elif job == 'noon' and '11:35' <= clock < '13:00':
        _note(day,'noon')
    elif job == 'close' and '15:40' <= clock < '20:45':
        _note(day,'close')
    elif job == 'audit' and clock >= '21:30':
        issues = _audit(day,True)
        if issues:
            raise ValueError('待核 ' + '、'.join(issues) + '，详见复盘/自动运行.md')
    else:
        return
    daily.log(f'{day} {job} 完成')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('job',choices=['morning','noon','close','audit','report','weekly','window'])
    job = parser.parse_args().job
    if paths.HOME != paths.ROOT:
        raise RuntimeError('仅在本机目录运行')
    try:
        run(job,datetime.now())
    except Exception as exc:
        run_status.record('automation','error',str(exc))
        daily.log(f'{job} 自动任务失败 {exc}')
        raise
    if job != 'report':
        run_status.record('automation','ok',job)


if __name__ == '__main__':
    main()
