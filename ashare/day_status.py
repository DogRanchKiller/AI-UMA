"""最小自动流程。日终按原件判断，扩展任务和分钟缺档单列。"""
from datetime import date, datetime, timedelta
import json
import re
import subprocess

from . import (automation, backup, daily, day_seal, deadlines, decision_feed, duty, exchange_calendar, flow_audit,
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
    if not all(checks[key]['ok'] for key in ('收盘原件','封存','结算','成绩单')):
        return 0
    prior = date.fromisoformat(day) - timedelta(days=1)
    while exchange_calendar.is_session(prior) is False or paths.paused(prior):
        prior -= timedelta(days=1)
    return 1 + _latest(paths.DATA/'mainline'/str(prior)).get('streak', 0)


def inspect(day):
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
    check('交单', all(v in ('主动空仓','有单') for v in orders.values()),
          '；'.join(f'{k} {v}' for k,v in orders.items()), '缺次日模拟指令', '19:00 后不能补交')
    ledger = books(day)
    check('结算', all(ok for ok,_ in ledger.values()), '；'.join(f'{k} {v}' for k,(_,v) in ledger.items()),
          '模拟权益待核', '原件齐后可重核')
    check('次日预案', *next_plan(day), 'D1 缺次日依据', '当晚可补，过期不补录')
    extras = {}
    check('成绩单', *card_check(day, extras=extras), '对照或结论不完整', '可按原账重算，失败保留上期')
    missing = [key for key,row in checks.items() if not row['ok']]
    status = '失败' if {'收盘原件','结算'}.intersection(missing) else '部分缺失' if missing else '正常'
    minute = automation._read(paths.DATA/'minute'/day/'check.json')
    for job in ('noon','comment',*duty.FORWARD):
        receipts = (paths.DATA/'automation'/day).glob(f'????-{job}.json')
        extras[job] = '已完成' if any(automation._read(f).get('code') == 0 for f in receipts) else '缺成功回执'
    picks = automation._read(paths.DATA/'ai-runs'/day/'picks.json')
    packet = picks.get('packet')
    extras['每日精选'] = '已留档' if isinstance(packet,dict) and packet.get('date') == day else '缺当日精选'
    note = (f"有效报价 {minute.get('valid','—')}/{minute.get('expected','—')}，缺档 {minute.get('missing_slots',[])}"
            if minute else '缺分钟核对结果，错过窗口不能恢复')
    return dict(day=day, status=status, missing=missing, checks=checks, streak=_streak(day, checks),
                extras=extras, minute=note)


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
    try:
        md = (folder/'成绩单.md').read_text(encoding='utf8')
        valid = bool(card) and md == scorecard._markdown(card)
    except scorecard.BAD_INPUT:
        valid = False
    if valid:
        equity = '、'.join(f"{k} {scorecard._money(card['accounts'][k].get('equity'))}" for k in scorecard.ACCOUNTS)
        rows.append(['模拟权益（元）', equity])
        conclusion = md.partition('\n## 模拟账户')[0].rstrip()
        rows.append([f'成绩单 · 截至 {source}', conclusion+'\n\n完整成绩单留在 scorecard/成绩单.md'])
    else:
        rows.append(['模拟权益及成绩单','未取到'])
    return [day, source, rows]


def _send(state):
    if not paths.enabled('notify'):
        return
    subprocess.run(['/usr/bin/python3','-I','-B',str(paths.HOME.parent/'hk_runtime.py'),'day-notice'],
                   input=json.dumps(notice(state),ensure_ascii=False).encode(),check=True,timeout=100)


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
                steps[name] = result if name == 'scorecard' else '完成'
            except Exception as exc:
                steps[name] = type(exc).__name__
            daily._write_text(json.dumps(steps,ensure_ascii=False), folder/'repairs.json')
        repair(now, attempt)
        state = inspect(day)
        daily._write_text(json.dumps(state,ensure_ascii=False,indent=2), folder/'audit.json')
        return state
    previous = _latest(folder)
    try:
        state = inspect(day)
    except Exception as exc:
        state = dict(day=day,status='失败',missing=['总状态'],streak=0,extras={},
                     checks={'总状态':dict(ok=False,detail=f'核对失败 {type(exc).__name__}',impact='当日未核',repair='可重新核对')})
    if not previous and now.strftime('%H:%M') > '22:15':
        state.update(status='失败', missing=[*state['missing'],'日终时限'])
        state['checks']['日终时限'] = dict(ok=False,detail='22:15 未生成状态',impact='未按时报告',repair='已补核')
    if previous and all(previous.get(k) == v for k,v in state.items()):
        backup.sync_mainline(daily.log)
        return previous
    state['at'] = now.isoformat()
    target = folder/(f'status-{now:%H%M%S%f}.json' if previous else 'status.json')
    with target.open('x',encoding='utf8') as stream:
        json.dump(state,stream,ensure_ascii=False,indent=2)
    try:
        if previous.get('status') != state['status']:
            _send(state)
    finally:
        backup.sync_mainline(daily.log)
    return state
