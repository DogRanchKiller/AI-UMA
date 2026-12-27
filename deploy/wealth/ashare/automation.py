"""本机定时补漏、日终核对和离线周检。"""
import argparse
import csv
import json
import re
import subprocess
import sys
from datetime import date, datetime, timedelta

from . import (allocation, board, daily, deadlines, decision_feed, exchange_calendar, flow_audit, focus_forward, income_forward, local_backup, online,
                p0_forward, paper, paths, relay, report, run_status, sim_review, sources, strategy_review, web, web_doc)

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
        typical = len(daily.load_info())
        batch = flow_audit.batch(folder, True, typical)
        if batch.rows.empty:
            return ''
        pct = batch.rows.pct.dropna()
        if pct.empty:
            return ''
        scope = '午间快照中主板' if batch.quotes_ok and typical else '午间覆盖不足，仅统计已取到的主板股票：'
        text = f'{scope}上涨 {pct.gt(0).sum()} 家，下跌 {pct.lt(0).sum()} 家，涨跌幅中位数 {pct.median():+.2f}%。'
        if typical and batch.ok and batch.source == '东财' and batch.count == len(batch.rows):
            return text + f'主力合计 {batch.rows.net_main.sum()/1e8:+.1f} 亿元。'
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
    if sys.platform == 'linux':
        # Linux 主任务由调度器持有同名文件锁，补采前只探测，不等待。
        import fcntl
        job = {'竞价':'auction', '午间':'midday', '盘后':'close'}[name]
        with (paths.HOME / f'{job}.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            return False
    # runs.jsonl 在推送前就会写入，原任务是否结束以 Windows 为准。
    cmd = (f"$task = Get-ScheduledTask -TaskPath '\\' -TaskName 'AI股市分析-{name}' -ErrorAction Stop\n"
           "if ($task.State -in 'Running','Queued') { 'busy' } else { 'idle' }")
    result = subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',cmd],
                            check=True, capture_output=True, timeout=15)
    return result.stdout.strip() != b'idle'


def _auction_check(day, collect):
    folder = paths.day_dir(day)
    snap = sources.saved_table(folder/'auction.csv')
    collected = False
    if not _auction_valid(snap):
        if not collect:
            raise ValueError('竞价快照缺失，已过采集时间')
        _call('ashare','auction')
        collected = True
        snap = sources.saved_table(folder/'auction.csv')
        if not _auction_valid(snap):
            raise ValueError('竞价补采后仍无有效快照')
    page = paths.REPORTS/'最新.html'
    section = f'<section id="auction" class="auction" data-day="{day}">'
    if (not (folder/'auction_picks.csv').is_file() or not page.is_file()
            or section not in page.read_text(encoding='utf8')):
        daily._publish_auction(date.fromisoformat(day), snap, '当日竞价存档', recover=True)
        if not daily.refresh_live() and paths.PUSH_ENABLED:
            raise ValueError('已从竞价存档恢复本机对照，手机页面待更新')
        return 'ok', '已从当日存档恢复竞价页'
    record = _read(paths.DATA/'status.json').get('online',{})
    if record.get('at','') >= day+' 09:25' and record.get('result') == 'error':
        online.retry_pending(daily.log)
        if _read(paths.DATA/'status.json').get('online',{}).get('result') != 'ok':
            raise ValueError('本机竞价已出，手机页面补推未成功')
        return 'ok', '竞价页已补推'
    return ('ok', '竞价补采已核') if collected else ('skip', '已有竞价快照和对照页，无需补采')


def _window(day, clock):
    if '09:28' <= clock < '09:35':
        if _running('竞价'):
            return 'skip', '竞价原任务仍在执行'
        return _auction_check(day, clock < '09:30')
    elif '11:43' <= clock < '11:50' or '12:15' <= clock < '12:25':
        folder = paths.day_dir(day)
        typical = len(daily.load_info())
        if flow_audit.batch(folder, True, typical).ok:
            return 'skip', '已有有效午间快照，无需补采'
        if _running('午间'):
            return 'skip', '午间原任务仍在执行'
        _call('ashare','midday')
        noon = flow_audit.batch(folder, True, typical)
        if not noon.ok:
            raise ValueError(f'午间补采后仍待核，{noon.detail}，13:00 截止')
        _note(day, 'noon', refresh_only=True)
        return 'ok', '午间补采已核'
    elif '15:55' <= clock < '16:05' or '18:05' <= clock < '18:15':
        if _ready(day):
            return 'skip', '已有盘后发布，无需补跑'
        if _running('盘后'):
            return 'skip', '盘后原任务仍在执行'
        _call('ashare','close')
        if not _ready(day):
            raise ValueError('盘后补跑后仍缺当日发布或行情，模拟账户无法封包')
        return 'ok', '盘后补跑已核'
    elif '18:25' <= clock < '19:00':
        accounts = ('A1',) if clock < '18:35' else ('A1','A2')
        issues = deadlines.paper_issues(day,accounts)
        if issues:
            raise ValueError('19:00 交单截止，' + '、'.join(issues))
        return 'ok', '、'.join(accounts) + ' 模拟交单已核'
    missing = []
    folder = paths.day_dir(day)
    if clock >= '09:35' and not _auction_valid(sources.saved_table(folder/'auction.csv')):
        missing.append('竞价')
    if clock >= '12:25' and not flow_audit.batch(folder, True, len(daily.load_info())).ok:
        missing.append('午间')
    if clock >= '18:15' and not _ready(day):
        missing.append('盘后')
    if clock >= '19:00':
        missing.extend(deadlines.paper_issues(day, ('A1','A2')))
    detail = '缺档或待核：' + '、'.join(missing) if missing else '已过窗口未发现缺档'
    return 'skip', f'{clock} 不在补采窗口，跳过；{detail}'


def _note_plan(day, slot):
    """仅当同日同档的已发文本与自动稿逐字相符时，才允许自动改写。"""
    notes = _read(paths.NOTES)
    items = notes.get('items', []) if notes.get('day') == day else []
    old = next((x.get('text') for x in items if isinstance(x,dict) and x.get('slot') == daily.NOTE_SLOTS[slot]), None)
    file = paths.DATA/'automation'/f'{day}-{slot}.txt'
    if not old:
        return file, old, None
    try:
        draft = file.read_text(encoding='utf8')
    except (OSError, UnicodeError):
        draft = None
    return file, old, _text(day, slot) if draft == old else None


def _note(day, slot, *, refresh_only=False):
    file, old, text = _note_plan(day, slot)
    if old and (text is None or old == text):
        if paths.PUSH_ENABLED and (paths.DATA/'online_repack.pending').exists():
            online.retry_pending(daily.log)
        return
    if not old:
        if refresh_only:
            return
        text = _text(day, slot)
    if not text:
        raise ValueError(f'{day} {daily.NOTE_SLOTS[slot]}缺同日快照')
    # 命令可能在写入前失败，也可能已写入、刷新页面时失败。凭据跟随实际落盘的正文。
    pending = file.with_suffix('.pending')
    daily._write_text(text, pending)
    try:
        _call('ashare','note',slot,str(pending))
    finally:
        notes = _read(paths.NOTES)
        written = notes.get('day') == day and any(x.get('text') == text and x.get('slot') == daily.NOTE_SLOTS[slot]
                                                   for x in notes.get('items', []))
        if written:
            pending.replace(file)
        else:
            pending.unlink(missing_ok=True)
    if not written:
        raise ValueError('点评未写入')


def _blind(day, stage, *, details=None):
    from .lab import blind, review
    folder = paths.DATA/'research'/'model-lab'/'blind'/day
    source = None
    if day >= blind.START:
        try:
            source = blind.packets(folder)
        except blind.ERRORS:
            return '0/3，题包缺失、超窗或封存不符'
    completed = empty = 0
    imported = {(item['case_id'],item['horizon'],answer['reviewer']):answer
                for item in stage.get('checks',[]) if item['date'] == day for answer in item['answers']}
    pending = False
    for reviewer, role in review.ROLES.items():
        answer_path = folder/'answers'/f'{reviewer}.json'
        try:
            rows = blind.verified(folder, reviewer, source[role]) if source else review.submitted(answer_path)
        except blind.ERRORS:
            if details is not None:
                packet = folder/f'{role}.json'
                try:
                    stamp = datetime.fromtimestamp(packet.stat().st_mtime, decision_feed.BJ)
                except OSError:
                    details.append(f'{reviewer} 上游题包未就绪')
                else:
                    if answer_path.exists() or not isinstance(_read(packet).get('answers'),list):
                        details.append(f'{reviewer} 题包、答卷或限时回执未通过校验')
                    elif stamp.strftime('%Y-%m-%d %H:%M') >= day+' 21:38':
                        details.append(f'{reviewer} 缺答卷，现存题包修改于截止后 {stamp:%m-%d %H:%M}')
                    else:
                        details.append(f'{reviewer} 有题未交')
            continue
        completed += bool(rows)
        empty += not rows
        for row in rows:
            answer = imported.get((row['case_id'],row['horizon'],reviewer))
            if not answer or any(answer.get(k) != row.get(k) for k in ('role','p_net_positive','evidence','risk','invalidate','check')):
                pending = True
    if pending:
        return f'{completed}/3，待计入模型'
    return '无题' if empty == 3 else f'{completed}/3'


def _embedded(html, key):
    block = html.split(f'id="{key}"',1)[1].split('>',1)[1]
    data, end, _ = block.partition('</script>')
    if not end:
        raise ValueError('页面数据不完整')
    return json.loads(data)


def _local_pages(day, feed, check):
    from . import dialogue, messages, radar, web_radar, web_stock

    stamp = decision_feed.batch_time(feed.get('updated'))
    valid = (feed.get('day') == day and stamp and str(stamp.date()) == day
             and isinstance(feed.get('reports'), dict) and isinstance(feed.get('news'), dict))
    version = web_stock.disclosure_version(feed) if valid else None
    errors = (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError)
    days = []
    current = None
    if day >= MINUTE_START:
        try:
            days = web_radar.recent(paths.DATA/'minute')
            # 次日盘中恢复时，首页已显示新行情，日终报告仍核最近一次收盘。
            current = next((item for item in days if item['day'] == day), None)
            if current is None:
                raise ValueError('回放错日')
            outside = [s for s in current['stocks'].values() if s['outside']]
            seen = sum(s['valid'] > 0 for s in outside)
            expected = sum(s['expected'] for s in outside)
            received = sum(s['valid'] for s in outside)
            replay = current['reconstructed']
            turns = current.get('rounds', [])
            full = sum(t['batches'] == current['period'] and t['valid'] == t['expected'] for t in turns)
            complete = current.get('start') == '09:30' and current['through'] == '15:00' and full > 0
            incomplete = [f"{t['start']}–{t['end']} 缺 {t['expected']-t['valid']} 点" for t in turns
                          if t['valid'] < t['expected'] and 'start' in t and 'end' in t]
            check('名单外轮巡', not replay and complete and seen == len(outside) and received == expected > 0,
                  f"截至 {current['through']}，名单外 {seen}/{len(outside)} 只，{received}/{expected} 个报价点" +
                  ('，旧档回放' if replay else f"，从 {current.get('start') or '待核'} 起完整 {full} 轮") +
                  ('，缺点轮次不作连续比较。'+'，'.join(incomplete) if incomplete else ''))
        except errors:
            check('名单外轮巡',False,'缺当日完整轮巡核对')

    for name, key in [('个股分析','stock-data'), ('行情问答','evidence'), ('盘中跟踪','radar-data'), ('消息中心','messages')]:
        if day < MINUTE_START and name in ('盘中跟踪','消息中心'):
            continue
        try:
            page = _embedded((paths.REPORTS/f'{name}.html').read_text(encoding='utf8'),key)
            if name in ('盘中跟踪','消息中心'):
                expected = messages.payload(days) if name == '消息中心' else dict(days=days,kinds=radar.KINDS)
                ok = current is not None and page == json.loads(json.dumps(expected,ensure_ascii=False))
                detail = f"与回放一致，截至 {current['through']}" if ok else '日期、进度或回放内容不符'
            else:
                ok = bool(version and page['day'] == day and page['updated'] == stamp.strftime('%H:%M')
                          and page.get('disclosureVersion') == version and page.get('stocks'))
                if name == '行情问答':
                    base = _read(paths.DATA/'dialogue/close.json')
                    ok = ok and page == dict(base, **dialogue.live_evidence(day, days))
                detail = f"补数 {page.get('updated','—')}" if ok else '收盘、补数或问答依据不符'
            check(name+'页',ok,detail)
        except errors:
            check(name+'页',False,'页面或对应原档缺失、无效')


def _decision_page(day, version, feed):
    from . import lens_trend

    try:
        html = (paths.REPORTS/'决策.html').read_text(encoding='utf8')
        data = _embedded(html, 'desk-data')
        if (data['day'] != day or f'{day} 收盘' not in html or not version or version[:12] not in html
                or '自动研究记录' not in html or not data['stocks']):
            return False, '行情日期、研究版本或记录不符'
        stamp = decision_feed.batch_time(feed.get('updated'))
        if not stamp or str(stamp.date()) != day or data['feed'].get('updated') != feed['updated']:
            return False, '缺当日补数或页面仍使用旧批次'
        if day < MINUTE_START:
            return True, f'补数 {stamp:%H:%M}'
        if not (paths.DATA/'minute'/day/'detail.csv').is_file():
            return False, '缺分钟明细，无法核对盘中区间'
        expected = lens_trend._minute_rows(day, data['stocks'])
        details = data['insights']['trend']['byCode']
        actual = {code: table['rows'] for code, item in details.items() for table in item['tables']
                  if table['title'] == '当日盘中快照'}
        if actual != expected:
            return False, f'盘中区间与分钟明细不符，页面 {len(actual)} 只，原档 {len(expected)} 只'
        return True, f'补数 {stamp:%H:%M}，盘中区间 {len(actual)} 只与原档一致'
    except (OSError, ValueError, IndexError, KeyError, TypeError, AttributeError):
        return False, '决策页或研究明细缺失、无效'


def _page_ok(name, day, version):
    if name == '决策':
        return _decision_page(day, version, decision_feed.read(day))[0]
    try:
        html = (paths.REPORTS/f'{name}.html').read_text(encoding='utf8')
        if name == '最新':
            return _recap_ok(day, html)
        if name in ('盘中','明日','因子研究'):
            key = {'盘中':'page-data','明日':'rc-data','因子研究':'factor-data'}[name]
            payload = _embedded(html,key)
            # through 是首次登记日，登记后每天继续增长的是复盘存档。
            if name == '因子研究':
                return payload.get('archive', {}).get('end') == day
            if name == '盘中' and paths.NOTES.is_file() and payload.get('notes') != daily._notes():
                return False
            return payload.get('day') == day
        return {'历史':f'到 {day}，','发现':f'交易日截至 {day}。','模拟':f'最后结算到 {day}'}[name] in html
    except (OSError, ValueError, IndexError, AttributeError):
        return False


def _brief_check(day):
    from . import brief

    try:
        page = _embedded((paths.REPORTS/'盘中.html').read_text(encoding='utf8'), 'page-data')
        source = daily.live_data({k: (paths.REPORTS/f'{name}.html').read_text(encoding='utf8')
                                  for k, name in [('复盘', '最新'), ('个股分析', '个股分析')]})
        if source['day'] != day or page.get('day') != day or page.get('brief') != source['brief']:
            return False, '简报与当日四榜或个股原档不同批'
        return brief.check(day, source['brief'], sources.saved_table(paths.day_dir(day)/'market.csv', require_date=True))
    except (daily.Skip, OSError, ValueError, TypeError, KeyError, IndexError, AttributeError):
        return False, '简报页面、归档或行情缺失或损坏'


def _recap_ok(day, latest):
    reports = paths.REPORTS
    page = (reports/f'{day}.html').read_text(encoding='utf8')
    text = (reports/f'{day}.md').read_text(encoding='utf8')
    current = (reports/'最新.md').read_text(encoding='utf8')
    if (page.count(web.AUCTION_SLOT) != 1 or (daily._page_universe(page) or {}).get('day') != day
            or not text.startswith(f'# {report._day(day)} 主板复盘\n') or not text.partition('\n')[2].strip()):
        return False
    extra_md, extra_html = daily._read_extra(day)
    expected = relay.insert_html(page, extra_html)
    base = relay.insert_md(text, extra_md)
    if latest == expected:
        return current == base
    # 次日开盘后重看上个交易日，允许两个格式同时带上同日竞价段。
    head, _, tail = expected.partition(web.AUCTION_SLOT)
    if not latest.startswith(head) or not latest.endswith(tail):
        return False
    section = latest[len(head):len(latest)-len(tail)]
    match = re.fullmatch(r'<section id="auction" class="auction" data-day="(\d{4}-\d\d-\d\d)">.*</section>',section,re.S)
    title, _, body = base.partition('\n')
    return bool(match and match[1] == str(exchange_calendar.next_session(date.fromisoformat(day)))
                and current.startswith(f'{title}\n\n## 今早竞价（{report._day(match[1])} 9:25，昨晚名单）\n')
                and current.endswith(body.lstrip('\n')))


def _decision_coverage(day, feed, plan, research):
    keys = ('reports','quotes','news','funds')
    if feed.get('day') != day or not feed.get('updated') or not all(isinstance(feed.get(k),dict) for k in keys):
        return False, '缺同日资料'
    rows = plan.get('rows') if plan.get('day') == day else None
    if plan and not isinstance(rows,list):
        return False, '缺同日预案明细'
    expected = {r['code'] for r in rows or [] if isinstance(r,dict) and isinstance(r.get('code'),str)}
    needed = {f['code'] for f in allocation.build(day)['funds']}
    covered = {code for code in needed if isinstance(feed['funds'].get(code),dict) and feed['funds'][code].get(day)}
    counts = []
    for key in keys[:3]:
        available = {code for code, record in feed[key].items() if isinstance(record,dict) and record}
        counts.append(len(available & expected) if expected else len(available))
    detail = '，'.join(f'{n} {v}' for n,v in zip(('财报','估值','公告','ETF'),[*counts,len(covered)]))
    if rows:
        complete = len(expected) == len(rows) and min(counts) == len(expected)
        detail += f'，预案 {len(expected)} 只'
    else:
        complete = isinstance(research.get('count'),int) and min(counts) >= research['count'] == research.get('checked')
    at = decision_feed.batch_time(feed['updated'])
    if not at or str(at.date()) != day:
        return False, detail + '，非当日补数或时间无效'
    if plan.get('sealed'):
        sealed = decision_feed.batch_time(plan['sealed'])
        if not sealed or at > sealed or plan.get('dataTime') != feed['updated']:
            return False, detail + '，补数与封存依据不符'
    return bool(needed and covered == needed and complete), detail + f'，当日 {at:%H:%M}'


def _weekly_checks(day, check, *, as_of=None):
    # 周六重算上周最后一个交易日。周内不拿当天收盘要求周报实时更新。
    when = date.fromisoformat(day)
    today = as_of or date.today()
    cutoff = min(when, today - timedelta(days=(today.weekday() - 5) % 7 + 1))
    while exchange_calendar.is_session(cutoff) is False:
        cutoff -= timedelta(days=1)
    def current(stamp):
        return stamp >= str(cutoff) and (as_of is None or stamp <= str(as_of))

    for name in ('体检','规则'):
        file = paths.REPORTS/f'{name}.html'
        match = re.search(r'到 (\d{4}-\d\d-\d\d) 的日线',file.read_text(encoding='utf8',errors='replace')) if file.is_file() else None
        stamp = match[1] if match else ''
        check(name+'周检',current(stamp),stamp)
    end = _read(paths.DATA/'research'/'method-study.json').get('end','')
    check('方法验证周检',current(end),end)
    file = paths.DATA/'position_study'/'报告.md'
    stamp = str(datetime.fromtimestamp(file.stat().st_mtime).date()) if file.is_file() else ''
    check('仓位退出周检',current(stamp),f'生成于 {stamp}' if stamp else '')


def _auction_valid(frame):
    return frame is not None and not frame.empty and {'name','pct','close','amount'} <= set(frame)


def _tracking_coverage(day):
    # 同一只股票可以跨榜。未到期或停牌的结果允许留空，只核对是否入账。
    try:
        expected = set()
        for summary in sorted(paths.DAILY.glob('????-??-??/summary.json')):
            stamp = summary.parent.name
            if stamp > day:
                break
            rows = daily._read_csv(summary.parent/'picks.csv')
            if rows is None:
                return False, f'{stamp} 缺当日名单'
            if rows.duplicated(['list','code']).any():
                return False, f'{stamp} 同榜重复'
            expected.update((stamp,group,code) for group,code in zip(rows['list'],rows.code))
        for name in ('picks.csv','track.csv'):
            ledger = daily._read_csv(paths.DATA/name)
            if ledger is None:
                return False, f'缺 {name}'
            if name == 'track.csv' and not {'day1','d2','d3','exit'} <= set(ledger):
                return False, '跟踪账缺结果列'
            keys = ledger.loc[ledger.date <= day,['date','list','code']]
            actual = set(keys.itertuples(index=False,name=None))
            if expected != actual or len(keys) != len(actual):
                return False, f'{name} 缺 {len(expected-actual)} 条，多 {len(actual-expected)} 条，重复 {len(keys)-len(actual)} 条'
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return False, '名单或跟踪账无法核对'
    return (paths.day_dir(day)/'summary.json').is_file(), f'逐日名单、总账、跟踪账共 {len(expected)} 条'


def _forward_check(day, now=None):
    from . import factors, patterns, user_picks
    version = factors._version()
    root = paths.DATA/'factors'/version[:16]
    reg = _read(root/'registration.json')
    now = now or datetime.now(user_picks.BJ)
    try:
        through = reg['through']
        stamp = date.fromisoformat(through)
        at = datetime.fromisoformat(reg['at'])
        if (reg['version'] != version or reg['cost'] != patterns.COST or reg['windows'] != list(factors.WINDOWS)
                or (version.startswith('ffb2249b9cfafd8b') and through!='2026-12-11')
                or reg['definitions'] != json.loads(json.dumps(factors.definitions())) or through > day
                or not datetime.fromisoformat(through+'T15:00+08:00') <= at <= now
                or not (root/'history.json').is_file()):
            return False,'因子登记或历史参照不符'
        fields = set(factors.definitions()) - set(factors.AUCTION)
        count = total = paused = 0
        while stamp < date.fromisoformat(day):
            stamp += timedelta(days=1)
            session = exchange_calendar.is_session(stamp)
            if session is None:
                return False,f'{stamp} 交易日历未覆盖'
            if not session:
                continue
            signal = str(stamp)
            start = datetime.fromisoformat(signal+'T15:00+08:00')
            if at >= start:
                return False,f'{signal} 收盘前未登记'
            folder = paths.day_dir(signal)
            if paths.paused(signal) and not (root/f'{signal}.json').exists():
                paused += 1
                continue
            if _read(folder/'summary.json').get('day') != signal:
                return False,f'{signal} 缺当日复盘'
            picks = daily._read_csv(folder/'picks.csv')
            if picks is None:
                return False,f'{signal} 缺名单'
            expected = {}
            for group in factors.ORDER:
                for row in picks[picks['list']==group].itertuples():
                    if board.is_main(row.code) and board.tradable_name(row.name):
                        expected.setdefault(row.code,group)
            path = root/f'{signal}.json'
            if not path.exists():
                if not expected:
                    continue
                if signal==day and start <= now < user_picks._cutoff(signal,[]):
                    return False,f'{signal} 窗内缺封存'
                return False,f'{signal} 缺封存，禁止事后补录'
            batch = _read(path)
            locked = datetime.fromisoformat(batch['at'])
            rows = batch['rows']
            if (batch['day']!=signal or batch['version']!=version or not start <= locked < user_picks._cutoff(signal,[])
                    or locked>now or not rows or len(rows)!=len(expected)
                    or {r['code']:r['list'] for r in rows} != expected
                    or any(r['date']!=signal or set(r)!=fields|{'date','code','list','mood','flow_source'}
                           or any(r[k] not in (0,1,None) and not (k=='reverse' and r[k]==-1) for k in fields) for r in rows)):
                return False,f'{signal} 封存日期、版本、时点或名单不符'
            count += 1
            total += len(rows)
        text = (paths.REPORTS/'因子研究.html').read_text(encoding='utf8')
        data = json.loads(text.split('id="factor-data"',1)[1].split('>',1)[1].split('</script>',1)[0])
        if (data['version']!=version[:8] or data['through']!=through or data['at']!=reg['at'] or data['errors']
                or data['forward']['locked']!=count or data['forward']['n']!=total):
            return False,'封存与因子页汇总不符'
        return True,f'{version[:8]} 历史截至 {through}，已封存 {count} 日 {total} 条' + (f'，停采 {paused} 日没有封存' if paused else '')
    except (OSError,ValueError,TypeError,KeyError,AttributeError,IndexError):
        return False,'登记、封存或页面无法核对'


def inspect_day(day):
    return _inspect_day(day, weekly_as_of=None)


def _inspect_day(day, *, weekly_as_of):
    root, reports = paths.DATA, paths.REPORTS
    folder = paths.day_dir(day)
    decision = root/'decision'
    when = date.fromisoformat(day)
    next_day = exchange_calendar.next_session(when) if exchange_calendar.is_session(when) is True else None
    plan = _read(decision/'D1'/'plans'/f'{next_day}.json')
    research = _read(decision/'research'/f'{day}.json')
    lab = _read(root/'research'/'model-lab'/'latest.json')
    feed = _read(decision/f'{day}.json')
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
    check('名单跟踪',*_tracking_coverage(day))
    check('简报归档',*_brief_check(day))
    summary = _read(folder/'summary.json')
    check('涨跌停与炸板',all(summary.get(k) is not None for k in ('zt','dt','zb')) and not summary.get('pool_missing'))
    check('收盘发布',*run_status.close_archive(day, _ready))
    for slot, label in daily.NOTE_SLOTS.items():
        _, old, expected = _note_plan(day,slot)
        if not old:
            check(label+'点评',False,'缺同日点评')
        elif expected is None:
            check(label+'点评',True,'保留原稿，未确认是自动稿')
        elif not expected:
            check(label+'点评',False,'自动稿缺可核快照')
        else:
            check(label+'点评',old == expected,'与快照一致' if old == expected else '自动稿与快照不符')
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
        if minute.get('missing_slots'):
            detail += '，整档缺失 ' + '、'.join(minute['missing_slots'][:10])
        file = root/'minute'/day/'detail.csv'
        if minute.get('valid') != minute.get('expected') and file.is_file():
            with file.open(encoding='utf-8-sig',newline='') as stream:
                bad = [f"{r['minute']} {r['code']} {r['issues']}" for r in csv.DictReader(stream)
                       if r.get('day') == day and r.get('issues') and r.get('minute') and r.get('code')]
            if bad:
                detail += '，不可比较 ' + '、'.join(bad[:8]) + (' 等' if len(bad)>8 else '')
        check('分钟采样与核对',minute.get('day') == day and minute.get('valid',0)>0 and not minute.get('market_issue')
              and minute.get('valid') == minute.get('expected') and not minute.get('missing_slots'),detail)
    _local_pages(day,feed,check)
    for name in ('最新','明日','发现','历史','盘中','因子研究','模拟'):
        check(name+'页',_page_ok(name,day,lab.get('version','')))
    check('决策页',*_decision_page(day,lab.get('version',''),feed))
    check('因子前向',*_forward_check(day))
    check('首页行业前向',*focus_forward.check(day))
    check('短线三项前向',*p0_forward.check(day))
    check('红利低波前向',*income_forward.check(day))
    check('决策补数',*_decision_coverage(day,feed,plan,research))
    groups = research.get('groups')
    source = decision_feed.batch_time(research.get('source'))
    check('八类自动研究',source and str(source.date()) == day and research.get('day') == day and isinstance(groups,dict) and set(groups) == set(strategy_review.METHODS)
          and bool(research.get('source')) and research['source'] == feed.get('updated')
          and isinstance(research.get('count'),int) and research['count'] == research.get('checked')
          and (not plan or (isinstance(plan.get('rows'),list) and research['count'] == len(plan['rows']))),
          f"覆盖 {research.get('count','—')} 只，已查公告 {research.get('checked','—')} 只。{research.get('issue','')}")
    check('交易日历',next_day, f'下个交易日 {next_day}' if next_day else '无法确认当前或下个交易日，暂停封存预案')
    sealed = next_day and sim_review.seal_ok(plan,day,next_day)
    check('D1预案',sealed,str(next_day or '交易日历待核') + ('' if sealed else '，封存时间、日期或版本待核'))
    if any(p.stem <= day for folder in ('plans','book') for p in (decision/'D1'/folder).glob('????-??-??.json')):
        ok = sim_review.balanced(_read(decision/'D1'/'book'/f'{day}.json'),day)
        detail = '现金、持仓与权益相符' if ok else '结算日期、现金、持仓或权益待核'
        if not ok:
            latest = max((p for p in (decision/'D1/book').glob('????-??-??.json') if p.stem < day), default=None)
            if latest and sim_review.balanced(book := _read(latest), latest.stem):
                detail += f'，{latest.stem} 账面持仓 {len(book["account"]["positions"])} 只'
            if (decision/'D1/plans'/f'{day}.json').is_file() and not (decision/'D1/book'/f'{day}.json').exists():
                detail += f'，{day} 已有预案，尚未结算'
        check('D1结算',ok,detail)
    check('模型研究', lab.get('day') == day and 'split' in lab.get('stages',{}).get('9',{}) and (reports/'模型研究.md').is_file(),
          '只核记录，效果见下方模拟与归因')
    now = datetime.now(decision_feed.BJ).strftime('%Y-%m-%d %H:%M')
    details = []
    blind = _blind(day,lab.get('stages',{}).get('7',{}),details=details)
    if details:
        details.append('已过 21:38 截止' if now >= day+' 21:38' else '21:38 截止')
    check('匿名盲评',blind in ('3/3','无题'),'，'.join([blind,*details]))
    for name, directory, start in [('A1','paper',paper.START),('A2','paper-a2',paper.A2_START)]:
        if day < start:
            continue
        ledger = _read(root/directory/'ledger.json')
        problem = deadlines.order_status(day,name)
        detail = problem or sim_review.order_evidence(root/directory, day)
        if (root/'ai-trial'/day/f'{name}.json').is_file():
            detail += '，另有试跑草稿，不计交单'
        if problem == deadlines._NO_PACK:
            if not checks['收盘发布']['ok']:
                detail += '，上游复盘未就绪'
            else:
                stamp = datetime.fromtimestamp((folder/'published.txt').stat().st_mtime, decision_feed.BJ)
                if stamp.strftime('%Y-%m-%d %H:%M') >= day+' 19:00':
                    detail += f'，现存发布标记修改于截止后 {stamp:%m-%d %H:%M}'
        if problem and now >= day+' 19:00':
            detail += '，已过 19:00 截止'
        else:
            detail = (detail+'，' if detail else '')+'19:00 截止'
        check(name+'模拟单',not problem,detail)
        if day > start:
            ok = sim_review.settled(ledger,name,day)
            detail = day if ok else '结算日、账户、指纹或净值待核'
            last = ledger.get('last_settled')
            agent = ledger.get('agent')
            positions = agent.get('positions') if isinstance(agent,dict) else None
            if not ok and isinstance(last,str) and last < day and isinstance(positions,(list,dict)):
                detail += f'，账本截至 {last}，持仓 {len(positions)} 只，{day} 尚未结算'
            check(name+'结算',ok,detail)
    for name, key in [('线上更新','online'),('每日备份','backup')]:
        record = _read(root/'status.json').get(key,{})
        ok = record.get('result') == 'ok' and record.get('at','') >= day+' 15:00'
        if ok and key == 'backup':
            dest = root/'backup'/'daily'/day
            ok = all((folder/file).is_file() and (dest/file).is_file() and paper._digest(folder/file) == paper._digest(dest/file)
                     for file in ('market.csv','picks.csv','summary.json'))
            archive = root/'brief'/f'{day}.json'
            copy = root/'backup'/'brief'/archive.name
            ok = ok and archive.is_file() and copy.is_file() and paper._digest(archive) == paper._digest(copy)
        detail = record.get('at','')
        if ok and key == 'backup':
            from . import backup
            ok,detail = backup.check_receipt(day)
        if key == 'online':
            verified, reason = online.check_receipt(day,feed)
            ok = ok and verified
            detail = '，'.join(filter(None,[detail,reason]))
        if not ok and key == 'backup':
            detail += '，核对备份状态及行情、名单、摘要、简报副本'
        check(name,ok,detail)
    _weekly_checks(day,check,as_of=weekly_as_of)
    return checks


def _audit(day, repair, *, archive=False):
    if archive and (repair or paths.PUSH_ENABLED):
        raise ValueError('历史验收仅允许离线副本')
    checks = _inspect_day(day,weekly_as_of=date.fromisoformat(day)) if archive else inspect_day(day)
    actions = []
    income_issue = ''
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
        from . import ai_relay
        if any((paths.DATA/'ai-runs').glob('????-??-??/close-*.json')):
            attempt('AI 收盘复核',ai_relay.review_close,day)
        if missing('午休点评') and _note_plan(day,'noon')[2]:
            attempt('午评更正',_note,day,'noon',refresh_only=True)
        if missing('收盘后点评'):
            attempt('收评',_note,day,'close')
        if missing('分钟采样与核对','名单外轮巡'):
            attempt('分钟核对',_call,'ashare.minute','check','--day',day)
        if missing('盘中跟踪页','消息中心页'):
            from . import web_radar
            attempt('跟踪与消息离线重建',web_radar.write,paths.DATA/'minute')
        if missing('因子研究页') or checks.get('因子前向',{}).get('detail','').endswith(('窗内缺封存','封存与因子页汇总不符')):
            attempt('因子研究',_call,'ashare','factors')
        if missing('首页行业前向'):
            focus_forward.check(day,update=True)
        if missing('短线三项前向'):
            p0_forward.check(day,update=True)
        if missing('发现页','历史页'):
            attempt('发现与历史',_call,'ashare','discover')
        for account in ('A1','A2'):
            if missing(account+'结算') or (account == 'A1' and missing('模拟页')):
                attempt(account+'结算',_call,'ashare','paper','settle','--account',account)
        if missing('决策补数') or checks.get('红利低波前向',{}).get('detail')==f'缺双基准开收盘 {day}':
            attempt('补数与决策',_call,'ashare.decision_feed')
            checks = inspect_day(day)
        elif missing('D1结算','八类自动研究') or (missing('D1预案') and not missing('交易日历')):
            attempt('决策结算',_call,'ashare.decision_feed','settle')
        if missing('红利低波前向'):
            ok,detail = income_forward.check(day,update=True)
            if not ok:
                income_issue = detail
        lab = paths.DATA/'research'/'model-lab'
        latest = lab/'latest.json'
        if (missing('模型研究') or '待计入模型' in checks.get('匿名盲评',{}).get('detail','')
                or not latest.exists() or any(p.stat().st_mtime > latest.stat().st_mtime
                for p in (lab/'blind'/day/'answers').glob('*.json'))):
            from .lab.__main__ import refresh
            attempt('模型和盲评',refresh,expected_day=day)
        if actions or missing('决策页','个股分析页','行情问答页'):
            attempt('决策页',_call,'ashare.decision_feed','offline')
        checks = inspect_day(day)
        if missing('盘中页','简报归档','线上更新') or any(a.startswith(('A1结算','A2结算','因子研究','发现与历史')) for a in actions):
            if paths.PUSH_ENABLED:
                attempt('盘中与线上',_call,'ashare','live')
            elif missing('盘中页','简报归档'):
                attempt('试跑盘中页',daily.refresh_live)
            checks = inspect_day(day)
        if paths.enabled('backup') and missing('每日备份'):
            from . import backup
            attempt('每日备份',backup.sync,daily.log,date.fromisoformat(day))
        checks = inspect_day(day)
    if income_issue:
        checks['红利低波前向'] = dict(ok=False,detail=income_issue)
    review = sim_review.write(day,checks)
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
    if archive:
        lines += [f'历史回放，周检按封存交易日 {day} 计算。']
    warning = exchange_calendar.coverage_warning(date.fromisoformat(day))
    if warning:
        lines += ['', '**交易日历**　' + warning]
    lines += flow_audit.report(day, len(daily.load_info()))
    lines += ['### 逐项核对', '', '|模块|结果|明细|','|---|---|---|']
    lines += [f"|{k}|{'已核' if v['ok'] else '待核'}|{v['detail'] or '—'}|" for k,v in checks.items()]
    lines += ['', '竞价、午间及分钟错过采集时间后不能恢复。模拟单截止后不补交。', '',
              '体检、规则、仓位退出和方法验证按周更新。个人账本使用浏览器已录入的真实流水。']
    lines += ['', '### 模拟与归因', re.sub(r'^## (.+)$', r'**\1**', review.partition('\n')[2], flags=re.M)]
    text = '\n'.join(lines)+'\n'
    daily._write_text(text,paths.REPORTS/'自动运行.md')
    daily._write_text(web_doc.doc_page('自动运行',text,datetime.now()),paths.REPORTS/'自动运行.html')
    daily._write_text(json.dumps(dict(day=day,checks=checks,actions=actions),ensure_ascii=False),paths.DATA/'automation'/'latest.json')
    return issues + [a for a in actions if '失败' in a]


def night_sync(job, now, *, pending_only=False):
    """核对后的独立回执。业务未完成时只补推已提交的包，发布异常不传回主流程。"""
    try:
        day = str(now.date())
        if (not paths.core_only() or not paths.PUSH_ENABLED or not paths.enabled('publish')
                or not paths.private_jobs() or exchange_calendar.is_session(now.date()) is not True
                or paths.paused(day)):
            return
        folder = paths.DATA/'automation'/day
        if job == 'recover' and not _read(folder/f'{now:%H%M}-recover.json').get('end'):
            pending_only = True
        if pending_only and not (paths.DATA/'online_repack.pending').is_file():
            return
        start = datetime.now(now.tzinfo)
        deadline = now.replace(hour=22, minute=44, second=0, microsecond=0)
        if job == 'recover':
            # 22 点恢复外层限时 8 分钟，给回执和退出留 30 秒。
            deadline = min(deadline, now + timedelta(minutes=7, seconds=30))
        elif job == 'report':
            deadline = min(deadline, now.replace(hour=22, minute=19, second=45, microsecond=0))
        else:
            deadline = min(deadline, now.replace(hour=22, minute=4, second=45, microsecond=0))
        budget = min(180, int((deadline-start).total_seconds()))
        if start.date() != now.date() or budget <= 0:
            return
        target = folder/f'{now:%H%M}-night-{job}.json'
        mode = 'pending' if pending_only else 'refresh'
        receipt = dict(day=day, job=job, mode=mode, start=start.isoformat(), timeout=budget, result='running')
        daily._write_text(json.dumps(receipt), target)
        proof = paths.DATA/'online_receipt.json'
        previous = _read(proof).get('commit')
        command = [sys.executable, '-B', '-c', 'import sys; from ashare import daily; '
                   'sys.exit(0 if daily.refresh_night(*sys.argv[1:]) else 1)', day, mode]
        # 香港用调度器已有的 timeout 收整组进程，包括 Git 和传输子进程。
        if sys.platform == 'linux':
            command = ['timeout', '-k', '5s', f'{budget}s', *command]
        try:
            code = subprocess.run(command, cwd=paths.ROOT, timeout=budget+10).returncode
            receipt.update(code=code, result='timeout' if code in (124,137) else 'error')
            if code == 0:
                sent = _read(proof)
                if sent.get('day') == day and sent.get('commit'):
                    receipt.update(result='unchanged' if previous == sent['commit'] else 'ok',
                                   commit=sent['commit'], pages_v=sent['pages_v'])
        except subprocess.TimeoutExpired:
            receipt.update(result='timeout', code=124)
        except Exception as exc:
            receipt.update(result='error', error=type(exc).__name__)
        receipt['end'] = datetime.now(now.tzinfo).isoformat()
        daily._write_text(json.dumps(receipt), target)
    except Exception as exc:
        print(f'夜间同步回执未完成：{type(exc).__name__}', file=sys.stderr)


def _selection_round(day):
    """同晚只建一次包。模型只返回决策，时点、组别和来源由本地封存。"""
    from . import ai_relay, daily_picks, selection_study as study
    root = paths.DATA/'selection-study'
    folder = root/day
    if not folder.exists():
        study.pack(root, day)
    if not (paths.HOME/'selection_relay_enabled').is_file() or not daily_picks._relay_ready():
        return
    if not study._record(folder, 'rule')['eligible']:
        raise ValueError('规则原件未通过核对')
    for group in ('ai','joint'):
        if (folder/group/'receipt.json').exists():
            continue
        try:
            packet = study._packet(folder,group)
            model = ai_relay.settings()['model']
            reply = ai_relay.ask(packet['instruction'],packet)
            if not isinstance(reply,dict) or set(reply) != {'decision','codes','reason'}:
                raise ValueError('答复字段不符')
            now = paper._now()
            answer = study._sealed(day=day, group=group, packet_sha256=packet['sha256'],
                                   at=now.isoformat(), model=model, **reply)
            study._check_answer(answer,packet,now)
            receipt = study._sealed(packet_sha256=packet['sha256'], received_at=now.isoformat(), answer=answer)
            paper._write(folder/group/'receipt.json',receipt,exclusive=True)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            daily.log(f'{day} 三组研究 {group} 未封存：{type(exc).__name__}')


def run(job, now):
    day, clock = str(now.date()), now.strftime('%H:%M')
    failed = None
    if paths.core_only() and job in ('audit','report'):
        from . import day_status
        if (job == 'audit' and clock >= '21:30') or (job == 'report' and clock >= '22:15'):
            try:
                day_status.run(job, now.astimezone())
            finally:
                night_sync(job, now)
        return
    if job == 'report':
        target = now.date()
        while exchange_calendar.is_session(target) is False:
            target -= timedelta(days=1)
        if exchange_calendar.is_session(target) is None:
            raise ValueError(exchange_calendar.coverage_warning(target))
        issues = _audit(str(target),False)
        daily.log(f'{target} 自动运行核对，待核 {"、".join(issues) or "无"}')
        if issues:
            raise ValueError(f'{target} 日终未通过：'+ '、'.join(issues))
        return
    if job == 'weekly':
        if now.weekday() < 5:
            return
        from . import checkup, position_study, resource_guard
        failures = []
        try:
            with resource_guard.heavy('weekly'):
                checkup.main(daily.log)
            daily.write_doc_pages()
        except Exception as exc:
            failures.append(f'体检和规则 {exc}')
        try:
            if not (paths.DATA/'position_study'/'registration.json').is_file():
                raise ValueError('仓位退出实验原登记缺失')
            with resource_guard.heavy('weekly'):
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
        status, detail = _window(day,clock)
        daily.log(f'{day} window {detail}')
        return status, detail
    elif job == 'morning' and '08:00' <= clock < '09:15':
        try:
            _call('ashare','reveal')
        finally:
            if not paths.core_only() and paths.research_jobs():
                _call('ashare.premarket')
        return 'ok', '盘前流程完成'
    elif job == 'noon' and '11:35' <= clock < '13:00':
        _note(day,'noon')
    elif job == 'close' and '15:40' <= clock < '20:45':
        _note(day,'close')
        if session is True:
            from . import ai_relay, daily_picks
            daily.log(f'{day} AI 收盘分析：{ai_relay.scheduled_close(day)}')
            try:
                daily.log(f'{day} AI 每日精选：{daily_picks.scheduled(day)}')
            except (OSError, ValueError, KeyError) as exc:
                # 傍晚首轮日线常未到齐，留给 19 点那轮；精选出错不能拦住收评和补推。
                daily.log(f'{day} AI 每日精选未生成：{exc}')
                failed = exc if clock >= '19:00' else None
            if (paths.DATA/'online_repack.pending').exists():
                online.retry_pending(daily.log)
            if clock >= '19:00' and (paths.HOME/'selection_study_enabled').is_file():
                try:
                    _selection_round(day)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    daily.log(f'{day} 三组研究未就绪：{type(exc).__name__}')
    elif job == 'audit' and clock >= '21:30':
        issues = _audit(day,True)
        if issues:
            raise ValueError('待核 ' + '、'.join(issues) + '，详见复盘/自动运行.md')
    else:
        return
    if job in ('noon','close') and paths.PUSH_ENABLED and (paths.DATA/'online_repack.pending').exists():
        raise ValueError('点评已写入，线上页仍待补推')
    if failed:
        raise ValueError(f'每日精选未生成：{failed}')
    daily.log(f'{day} {job} 完成')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('job',choices=['morning','noon','close','audit','report','weekly','window'])
    job = parser.parse_args().job
    if not paths.private_jobs():
        raise RuntimeError('此目录未启用自动核对')
    try:
        result = run(job,datetime.now())
    except Exception as exc:
        run_status.record('automation','error',str(exc))
        daily.log(f'{job} 自动任务失败 {exc}')
        raise
    if job in ('window','morning'):
        status, detail = result or ('skip', '休市或不在执行时段，跳过')
        run_status.record('automation',status,job + ' ' + detail)
    elif job != 'report':
        run_status.record('automation','ok',job)


if __name__ == '__main__':
    main()
