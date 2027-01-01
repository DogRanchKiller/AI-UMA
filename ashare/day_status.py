"""最小自动流程。日终按原件判断，扩展任务和分钟缺档单列。"""
from datetime import date, datetime, timedelta
import json
import re
import subprocess

from . import (automation, backup, daily, day_seal, deadlines, decision_feed, duty, evo_store, exchange_calendar, flow_audit,
                paths, run_status, scorecard, sim_review, sources)

EXTRA_SOURCES = {'每日精选', '三日模型', '五日模型', 'R21', '盲评', '因子', '首页行业', 'P0', '回踩', '策略进化'}
NOTICE_DETAIL = 32


def close_check(day):
    # picks.csv 没有日期列；close_archive 用日期页的 day 和逐榜代码顺序核验归属。
    return run_status.close_archive(day, automation._ready)


def books(day):
    checks = {}
    for name, folder in (('A1','paper'),('A2','paper-a2')):
        ledger = automation._read(paths.DATA/folder/'ledger.json')
        ok = (ledger.get('last_settled') == day and sim_review.settled(ledger, name, day)
              and not ledger.get('flags') and not any(p.get('signal_day','') < day for p in ledger.get('pending', [])))
        checks[name] = (ok, '已核' if ok else f"结算截至{ledger.get('last_settled') or '未知'}，日期、净值、指纹或待核标记未通过")
    root = paths.DATA/'decision/D1'
    page = root/'book'/f'{day}.json'
    plan = root/'plans'/f'{day}.json'
    if page.exists():
        book = automation._read(page)
        ok = sim_review.balanced(book, day) and (not book.get('trades') or plan.is_file())
        detail = ('已核' if plan.is_file() else '无当日预案，账页已核，非主动空仓') if ok else '账页余额、估值或成交依据待核'
    elif plan.exists():
        ok, detail = False, '当日有预案，缺账页'
    else:
        prior = max((p for p in (root/'book').glob('????-??-??.json') if p.stem < day), default=None)
        previous = automation._read(prior) if prior else {}
        ok = not prior or (sim_review.balanced(previous, prior.stem) and not previous['account']['positions'])
        detail = '未见当日预案，无待结算指令或持仓，非主动空仓' if ok else '无当日预案，前账或持仓估值待核'
    if ok:
        missing = min((p.stem for p in (root/'plans').glob('????-??-??.json')
                       if p.stem < day and not (root/'book'/p.name).is_file()), default=None)
        if missing:
            ok, detail = False, f'{missing} 有预案但缺账页，结算待核'
    checks['D1'] = ok, detail
    return checks


def next_plan(day):
    target = exchange_calendar.next_session(date.fromisoformat(day))
    if not target:
        return False, '交易日历待核'
    plan = automation._read(paths.DATA/'decision/D1/plans'/f'{target}.json')
    ok = sim_review.seal_ok(plan, day, target)
    return ok, f'{target} 已封存' if ok else f'{target} 缺预案或封存时间、版本待核'


def card_check(day, *, allow_partial=False, extras=None):
    folder = paths.DATA/'scorecard'
    card = automation._read(folder/'scorecard.json')
    through = card.get('through')
    if through != day:
        return False, f'缺当天成绩单，现有截至{through or "未知"}'
    try:
        if (folder/'成绩单.md').read_bytes() != scorecard._markdown(card).encode():
            return False, 'JSON 与 Markdown 不符'
        for file in (folder/'scorecard.json',folder/'成绩单.md'):
            generated = datetime.fromtimestamp(file.stat().st_mtime, scorecard.BJ).date()
            if str(generated) != day:
                return False, f'{file.name} 文件日期为{generated}，非当日生成'
    except scorecard.BAD_INPUT:
        return False, '成绩单文件缺失或格式待核'
    if card.get('inputs') != scorecard._inputs():
        return False, '成绩单生成后原件有变化'
    missing = []
    for issue in card['issues']:
        # _build 的原件摘要错误以相对路径开头；其余只认完整来源名，未知问题仍归主线。
        source, sep, _ = issue.partition('：')
        if (sep and source in EXTRA_SOURCES) or re.fullmatch(r'ai-runs/\d{4}-\d\d-\d\d/picks\.json：无法读取原件摘要', issue):
            if extras is not None:
                extras.setdefault('成绩单', []).append(issue)
        else:
            missing.append(issue)
    if missing and not allow_partial:
        return False, '部分来源缺失：'+'；'.join(missing)
    return True, f'截至{day}，两份相符'


def _latest(folder):
    file = max(folder.glob('status-*.json'), default=folder/'status.json')
    return automation._read(file)


def _streak(day, checks):
    # 只表示主线的连续性，不参与正式五日验收。统一版不继承旧流程的连续数。
    unified = paths.unified()
    if unified:
        from deploy.hk_probe import UNIFIED_CHECKS
        if not UNIFIED_CHECKS <= checks.keys() or any(row.get('ok') is not True for row in checks.values()):
            return 0
    million = '百万模拟' in checks
    if (million and not checks['百万模拟']['ok']) or not all(checks[key]['ok'] for key in ('收盘原件','封存','结算','成绩单')):
        return 0
    prior = date.fromisoformat(day) - timedelta(days=1)
    while exchange_calendar.is_session(prior) is False or (not million and paths.paused(prior)):
        prior -= timedelta(days=1)
    previous = _latest(paths.DATA/'mainline'/str(prior))
    if unified:
        from deploy.hk_probe import consistent_report
        if previous.get('missing') != [] or not consistent_report(previous,str(prior)):
            return 1
    if not million and '百万模拟' in previous.get('checks', {}):
        return 1
    if million and (not exchange_calendar.is_session(prior) or paths.paused(prior)
                    or not previous.get('checks', {}).get('百万模拟', {}).get('ok')):
        return 1
    return 1 + previous.get('streak', 0)


def minute_summary(day):
    from .minute import SLOTS
    result = automation._read(paths.DATA/'minute'/day/'check.json')
    valid, expected = result.get('valid'), result.get('expected')
    missing = result.get('missing_slots')
    if (result.get('day') != day or type(valid) is not int or type(expected) is not int
            or not 0 <= valid <= expected or not expected or not isinstance(missing, list)
            or not all(hm in SLOTS for hm in missing) or len(set(missing)) != len(missing)):
        return '缺分钟核对结果，有效报价占比待核'
    note = (f'已采 {len(SLOTS)-len(missing)}/{len(SLOTS)} 档，重点股有效报价 '
            f'{valid:,}/{expected:,}（{valid/expected:.2%}）')
    if missing:
        note += '，缺档 ' + '、'.join(missing[:5]) + (' 等' if len(missing) > 5 else '')
    if result.get('market_issue'):
        note += '，收盘对照待核'
    return note


def inspect(day, *, now=None):
    checks = {}

    def check(name, ok, detail, impact, repair):
        checks[name] = dict(ok=bool(ok), detail=detail, impact='' if ok else impact, repair='' if ok else repair)

    check('收盘原件', *close_check(day), '不交单、不结算当天', '当日可补收盘，过期不补造事前记录')
    folder = paths.day_dir(day)
    missed = []
    if not automation._auction_valid(sources.saved_table(folder/'auction.csv')):
        missed.append('竞价')
    try:
        noon = flow_audit.batch(folder, True, len(daily.load_info())).ok
    except sim_review.ERRORS:
        noon = False
    if not noon:
        missed.append('午间')
    check('竞价、午间', not missed, '、'.join(missed)+'缺有效快照' if missed else '当日快照已核', '缺盘中对照', '错过窗口不能恢复')
    try:
        sealed = day_seal.check(day)
    except sim_review.ERRORS:
        sealed = False, '清单或对象无法读取'
    check('封存', *sealed, '不能完整追溯', '当日可追加，旧批次不能补造')
    orders = {}
    for name, root in (('A1','paper'),('A2','paper-a2')):
        issue = deadlines.order_status(day, name)
        record = automation._read(paths.DATA/root/'orders'/f'{day}.json')
        orders[name] = issue or ('主动空仓' if record['order']['action'] == 'none' else '有单')
    submitted = all(v in ('主动空仓','有单') for v in orders.values())
    if orders['A2'] == '主动空仓' and automation._read(paths.DATA/'paper-a2/inputs'/day/'state.json').get('positions'):
        orders['A2'] = '无新委托，仍有持仓'
    check('交单', submitted, '；'.join(f'{k} {v}' for k,v in orders.items()), '缺次日模拟指令', '19:00 后不能补交')
    ledger = books(day)
    check('结算', all(ok for ok,_ in ledger.values()), '；'.join(f'{k} {v}' for k,(_,v) in ledger.items()),
          '模拟权益待核', '原件齐后可重核')
    check('次日预案', *next_plan(day), 'D1 缺次日依据', '当晚可补，过期不补录')
    extras = {}
    check('成绩单', *card_check(day, extras=extras), '对照或结论不完整', '可按原账重算，失败保留上期')
    if paths.unified():
        from . import close_proof, strategy_daily
        now = now or datetime.now(decision_feed.BJ)
        extras.update(strategy_daily.status(day,now))
        from deploy.hk_recovery import unified_status
        check('财富收盘', *unified_status(day,now),
              '简报、财富研究或末版同步待核', '只接续同日派生结果，原档缺口保留')
        target = exchange_calendar.next_session(date.fromisoformat(day))
        plan = automation._read(paths.DATA/'ai_million/research'/f'{target}.json')
        if plan.get('day')!=day or plan.get('target')!=str(target):
            issue = close_proof.study_failure(paths.DATA,day,now)
        elif plan.get('status')!=('已有预案' if plan.get('reports') else '主动空仓'):
            issue = plan.get('status') or '预案状态待核'
        else:
            issue = close_proof.audit(paths.DATA,plan)
        check('次日独立审核', not issue, issue or plan['status'], '不能计作已核研究', '核对当晚资料和三方独立回执')
    if (paths.HOME/'million_writer_enabled').is_file():
        from . import million_jobs
        proof = million_jobs.evidence(day)
        check('百万模拟', not proof['issues'], '、'.join(proof['issues']) or proof['delivery'],
              '模拟成绩或运行证据待核', '核验预案、受理回执、收盘价及日结')
    missing = [key for key,row in checks.items() if not row['ok']]
    status = '失败' if {'收盘原件','结算'}.intersection(missing) else '部分缺失' if missing else '正常'
    for job in ('noon','comment',*duty.FORWARD):
        receipts = (paths.DATA/'automation'/day).glob(f'????-{job}.json')
        extras[job] = '已完成' if any(automation._read(f).get('code') == 0 for f in receipts) else '缺成功回执'
    picks = automation._read(paths.DATA/'ai-runs'/day/'picks.json')
    packet = picks.get('packet')
    extras['每日精选'] = '已留档' if isinstance(packet,dict) and packet.get('date') == day else '缺当日精选'
    return dict(day=day, status=status, missing=missing, checks=checks, streak=_streak(day, checks),
                extras=extras, minute=minute_summary(day))


def repair(now, attempt):
    """值守和日终共用补漏顺序。调用方持有锁并逐步留回执。"""
    day, clock = str(now.date()), now.strftime('%H:%M')
    ready = close_check(day)[0]
    if not ready:
        attempt('close', automation._call, 'ashare','close')
        ready = close_check(day)[0]
    elif '18:00' <= clock < '21:40':
        # 已有合格收盘档时不会再调用 close；补上尚未执行的首次封存。
        attempt('closing', day_seal.save, now, closing=True)
    if ready:
        ledger = books(day)
        for name in ('A1','A2'):
            if not ledger[name][0]:
                attempt(name, automation._call, 'ashare','paper','settle','--account',name)
        planned = next_plan(day)[0]
        feed = automation._read(paths.DATA/'decision'/f'{day}.json')
        stamp = decision_feed.batch_time(feed.get('updated'))
        fresh = feed.get('day') == day and stamp and str(stamp.date()) == day
        if not ledger['D1'][0] or (not planned and (clock >= '20:45' or not fresh)):
            args = ['settle'] if planned or fresh and stamp.strftime('%H:%M') >= '20:45' else []
            attempt('feed', automation._call, 'ashare.decision_feed', *args)
        if clock >= '21:40' and paths.unified() and paths.enabled('research_jobs'):
            from . import strategy_daily
            attempt('strategy', strategy_daily.advance, day)
    if clock >= '21:40':
        if not card_check(day, allow_partial=True)[0]:
            attempt('scorecard', scorecard.run)
        attempt('seal', day_seal.save, now)


def notice(state):
    day = state['day']
    folder = paths.DATA/'scorecard'
    card = automation._read(folder/'scorecard.json')
    source = card.get('through') or '未知'
    missing = []
    for key in state['missing']:
        detail = state['checks'][key]['detail']
        if len(detail) > NOTICE_DETAIL:
            detail = detail[:NOTICE_DETAIL-1]+'等'
        missing.append(f'{key}：{detail}')
    rows = [['总状态', state['status']], ['缺口', '；'.join(missing) or '无']]
    if state.get('minute'):
        rows.append(['盘中采集', state['minute']])
    try:
        md = (folder/'成绩单.md').read_text(encoding='utf8')
        valid = bool(card) and (md == scorecard._markdown(card) or md == scorecard._markdown(card, legacy=True))
    except scorecard.BAD_INPUT:
        valid = False
    if valid:
        accounts = card['accounts']
        simple = scorecard.is_simple_card(card)
        amounts = []
        for name in scorecard.ACCOUNTS:
            account = accounts.get(name) or {}
            if simple:
                text = scorecard._money(account['equity'])
            else:
                _, text = scorecard.equity_text(account, card['through'])
            amounts.append(f'{name} {text}')
        equity = '、'.join(amounts)
        rows.append(['模拟权益（元）', equity])
        conclusion = md.partition('\n## 模拟账户')[0].rstrip()
        rows.append([f'成绩单 · 截至 {source}', conclusion+'\n\n完整成绩单留在 scorecard/成绩单.md'])
    else:
        rows.append(['模拟权益及成绩单','未取到'])
    return [day, source, rows]


def _send(state, *, window=None):
    if not paths.enabled('notify'):
        return
    report = notice(state)
    if window:
        # 恢复任务先补数再核对，微信子进程启动时可能已过调度分钟。
        report = dict(report=report, window=window)
    subprocess.run(['/usr/bin/python3','-I','-B',str(paths.HOME.parent/'hk_runtime.py'),'day-notice'],
                   input=json.dumps(report,ensure_ascii=False).encode(),check=True,timeout=100)


def run(job, now):
    day = str(now.date())
    if exchange_calendar.is_session(now.date()) is not True or paths.paused(day):
        return
    folder = paths.DATA/'mainline'/day
    folder.mkdir(parents=True, exist_ok=True)
    if job == 'audit':
        steps = {}
        def attempt(name, fn, *args, **kwargs):
            try:
                result = fn(*args, **kwargs)
                steps[name] = result if name == 'scorecard' else '未补入' if result is False else '完成'
            except Exception as exc:
                steps[name] = type(exc).__name__
            daily._write_text(json.dumps(steps,ensure_ascii=False), folder/'repairs.json')
        repair(now, attempt)
        state = inspect(day)
        daily._write_text(json.dumps(state,ensure_ascii=False,indent=2), folder/'audit.json')
        return state
    first = folder/'status.json'
    records = sorted(folder.glob('status-*.json'),reverse=True)
    if first.exists():
        records.append(first)
    previous = {}
    damaged = False
    for path in records:
        saved = automation._read(path)
        if saved.get('day') == day and saved.get('status') in ('正常','部分缺失','失败'):
            previous = saved
            break
        damaged = True
        daily.log(f'日终状态 {path.name} 损坏待核，保留原件，另存本次核对')
    try:
        state = inspect(day)
    except Exception as exc:
        state = dict(day=day,status='失败',missing=['总状态'],streak=0,extras={},
                     checks={'总状态':dict(ok=False,detail=f'核对失败 {type(exc).__name__}',impact='当日未核',repair='可重新核对')})
    if not previous and now.strftime('%H:%M') > '22:15':
        state.update(status='失败', missing=[*state['missing'],'日终时限'])
        state['checks']['日终时限'] = dict(ok=False,detail='22:15 未生成状态',impact='未按时报告',repair='已补核')
    if not damaged and previous and all(previous.get(k) == v for k,v in state.items()):
        state = previous
    else:
        state['at'] = now.isoformat()
        target = folder/f'status-{now:%H%M%S%f}.json' if records else first
        if damaged and target == records[0]:
            target = folder/f'status-{now + timedelta(microseconds=1):%H%M%S%f}.json'
        evo_store.seal(target,state)
    window = now.strftime('%H:%M')
    try:
        if window in ('22:20','22:31') and paths.enabled('notify'):
            try:
                _send(state, window=window)
            except Exception as exc:
                daily.log(f'日终微信恢复窗口 {window} 待核：{type(exc).__name__}')
        elif previous.get('status') != state['status']:
            _send(state)
    finally:
        backup.sync_mainline(daily.log)
    return state
