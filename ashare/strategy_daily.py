"""统一版日终仅用本地收盘档接续已登记实验；R21 只核原链。"""
from datetime import date, datetime, timedelta

from . import evo_store, exchange_calendar, paths, research_followup


PHASE = '统一版收盘实验'


def advance(day):
    from . import day_status, evo_trials, evolution

    now = datetime.now(evo_store.BJ)
    if (not paths.unified() or not paths.enabled('research_jobs') or paths.paused(day)
            or str(now.date()) != day or now.hour < 15 or exchange_calendar.is_session(now.date()) is not True
            or not day_status.close_check(day)[0]):
        return False
    with evo_store.writer() as book:
        if any(e['phase'] == PHASE and e['at'][:10] == day for e in book.log):
            return True
        if not any(not v['retired'] for v in book.versions.values()):
            return False
        evo_trials.refresh()
        days, _ = evo_trials._window(paths.DAILY, day)
        if not days or days[-1].day != day or not days[-1].quotes or 'picks' not in days[-1].pools:
            return False
        # 不生成可用于授权的完整研究日报，也不调用账户、提案和筛选任务。
        report = dict(day=day, close=day, tasks=[], tags=[], scores={}, blocked=True, selected=[])
        actions = []
        evolution._advance(book, report, now, actions)
        if datetime.now(evo_store.BJ).date() != now.date():
            return False
        return book.save(now, PHASE, actions or ['已核对，未新增批次'], gaps=days[-1].gaps)


def _missing(last, day):
    dates = list(exchange_calendar.confirmed_sessions(date.fromisoformat(last)+timedelta(days=1),
                                                      date.fromisoformat(day)))
    return f'，缺 {len(dates)} 个交易日（{dates[0]} 起）' if dates else ''


def status(day, now):
    result = {'当日实验已接续':False, '当日实验已核':False, '当日实验输入缺口':None}
    try:
        cutoff = evo_store.datetime.fromisoformat(day+'T23:59:59.999999+08:00')
        book = evo_store.Book(as_of=min(now,cutoff))
        dates = sorted({e['at'][:10] for e in book.log if e['phase'] == PHASE and e['at'][:10] <= day}
                       | {r['close'] for d,r in book.reports.items() if d <= day and r.get('close') and r['close'] <= d})
        versions = list(book.versions.values())
        counts = [sum(len(v[k]) for v in versions) for k in ('training','independent','forward')]
        pending = [v['pending']['day'] for v in versions if v['pending']]
        old = f'，最早 {min(pending)}' if pending else ''
        missing = _missing(dates[-1], day) if dates else '，暂无接续记录'
        last = dates[-1] if dates else '未见'
        gaps = [gap for a,b in zip(dates, dates[1:])
                if (gap := _missing(a, str(date.fromisoformat(b)-timedelta(days=1))))]
        result['策略进化'] = (f'截至 {last}{missing}，{len(versions)} 版，历史/独立/前向 '
                              f'{counts[0]}/{counts[1]}/{counts[2]}，待结算 {len(pending)}{old}'
                              + ('；最近断档'+gaps[-1] if gaps else ''))
        pages = [e for e in book.log if e['phase'] == PHASE and e['at'][:10] == day]
        if len(pages) == 1 and pages[0]['actions'] and evo_store.datetime.fromisoformat(pages[0]['at']) <= now:
            issues = pages[0].get('gaps')
            result['当日实验已接续'] = True
            result['当日实验输入缺口'] = issues
            result['当日实验已核'] = issues == [] and paths.enabled('research_jobs')
            if issues:
                result['策略进化'] += '；当日已接续，输入缺口：'+'；'.join(issues)
            elif issues is None:
                result['策略进化'] += '；当日已接续，输入缺口清单待核'
        else:
            result['策略进化'] += '；当日缺接续页' if not pages else '；当日接续页重复或时点、动作待核'
        if not paths.enabled('research_jobs'):
            result['策略进化'] += '；研究接续未开启'
    except research_followup.BAD:
        result['策略进化'] = '进化账或批次待核'
    try:
        rows = list(research_followup._records(now))
        rows = [r for r in rows if r['day'] <= day]
        if rows:
            last = rows[-1]['day']
            skipped = [d for r in rows for d in r['skipped']]
            result['R21'] = (f'末封 {last}{_missing(last, day)}，及时封存 {sum(r["timely"] for r in rows)} 次，'
                             f'观察 {rows[-1]["observed"]} 日含跳过 {len(skipped)} 日，不折算前向批次')
        else:
            result['R21'] = '缺原始前向封存'
    except research_followup.BAD:
        result['R21'] = '登记或封存链待核'
    return result
