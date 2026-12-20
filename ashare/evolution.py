"""本机进化中心。研究刷新、独立封存、AI 提案及审查均由同一个入口记账。"""
import argparse
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from time import perf_counter

from . import evo_governance as governance, exchange_calendar, paths
from .evo_store import BJ, Book, digest, root, seal, writer

PHASES = ('盘前', '盘中', '收盘', '晚间', '周检', '月检', '事件')


def _account(now):
    from .trading import Journal
    directory = paths.DATA / 'trading'
    if not (directory / 'events').is_dir():
        return '未接入账户回读', True, []
    try:
        journal = Journal(directory, now)
        state = journal.state
        problems = journal.blockers()
        urgent = state['sync_error'] or state['report_error'] or any('待核' in r or '待回读' in r for r in problems)
    except (OSError, ValueError, KeyError, TypeError):
        problems, urgent = ['本机交易记录无法核对'], True
    details = '、'.join(problems) or '脱敏快照核验通过'
    findings = [dict(area=8, title='复核账户与委托回读', detail=details, source='trading/events',
                     priority=0)] if urgent else []
    return details, bool(problems), findings


def _inspect(book, now, phase):
    from . import evo_exit, evo_health, evo_market, research_followup
    day = now.date().isoformat()
    account, blocked, alerts = _account(now)
    market = evo_market.analyze(day)
    report = dict(day=day, close=market['day'], tags=market['tags'], summary=market['summary'],
                  scores={'账户核对': account}, gaps=[], models=[], blocked=blocked, selected=[], tasks=[])
    followup = research_followup.snapshot(now)
    report['followup'] = {key: followup[key] for key in ('scout', 'forward')}
    sources = [market, evo_health.inspect_day(day), followup]
    if blocked and not alerts:
        alerts.append(dict(area=8, priority=1, title='核对账户可用性', detail=account, source='trading/events'))
    if phase not in ('盘前', '盘中', '事件'):
        sources.append(evo_exit.study(day))
        from . import trade_review, trading
        try:
            journal = trading.Journal(paths.DATA / 'trading', now)
            sources.append(trade_review.summarize(journal))
        except (OSError, ValueError, KeyError, TypeError, OverflowError):
            report['gaps'].append('影子交易账或收盘资料无法核对，暂不计算影子成绩。')
    if calendar_gap := exchange_calendar.coverage_warning(now.date()):
        alerts.append(dict(area=14, priority=1, title='核对跨年交易日历', detail=calendar_gap,
                           source='ashare/exchange_calendar.py'))
    for item in sources:
        report['scores'].update(item.get('scores', {}))
        report['models'].extend(item.get('models', []))
        report['gaps'].extend(item.get('gaps', []))
        alerts.extend(item.get('findings', []))
        for case in item.get('cases', []):
            book.remember(case, day)
    report['gaps'] = list(dict.fromkeys(report['gaps']))
    if market['day']:
        alerts.append(dict(area=4, priority=2, title='验证情绪修复与资金连续性',
                           detail=f"截至 {market['day']}，按环境分组复核首板、回调、突破和连续流入，保留失败样本。",
                           source='evolution/registrations'))
    for item in alerts:
        key = book.observe(item, day)
        if key not in report['tasks']:
            report['tasks'].append(key)
        if item['priority'] == 0:
            report['blocked'] = True
            book.remember(dict(kind='故障', **{k: item[k] for k in ('title', 'detail', 'source')}), day)
    return report


def _register(book, spec, report, owner, now, actions, *, parent=None, origin='本机规则', counter=''):
    from . import evo_trials
    spec = evo_trials.validate(spec)
    gates = governance.criteria()
    engine = digest(Path(evo_trials.__file__).read_text('utf8'))
    version = digest([spec['rule'], engine, gates])[:16]
    if version in book.versions:
        return version
    if not report['close']:
        raise ValueError('缺完整收盘档，不能登记')
    previous = next((v for v in reversed(book.versions.values()) if v['spec']['id'] == spec['id']), None)
    if parent is None and previous:
        parent = previous['version']
    record = dict(spec=spec, version=version, owner=owner, criteria=gates, engine=engine, parent=parent,
                  origin=origin, counter=counter, training=[], independent=[],
                  registered=now.date().isoformat(), at=now.isoformat(), cutoff=report['close'],
                  environments=report['tags'], groups=[], forward=[], pending=None, signals=[], review=None,
                  limited=False, active=False, paused=False, retired=False, level=1, reason='已登记，等待验证')
    # 先封存门槛。试验中断后仍按首份登记恢复，不能用后来的资料倒填时间。
    path = root() / 'registrations' / f'{version}.json'
    if path.exists():
        original = json.loads(path.read_bytes())
        if original != record:
            if (any(original[k] != record[k] for k in record if k not in ('at', 'registered', 'cutoff', 'environments'))
                    or original['registered'] > record['registered'] or original['cutoff'] > report['close']):
                raise ValueError('候选版本与原登记冲突')
            record = original
    else:
        seal(path, record)
    result = evo_trials.evaluate(spec, record['cutoff'])
    record['training'] = [item for item in result['samples'] if item['part'] == 'history'
                          and governance._valid(item, '', record['cutoff'])]
    record.update(history=result['history'], holdout=result['holdout'], gaps=result['gaps'],
                  samples=result['samples'], overlap=result['overlap'])
    book.versions[version] = record
    actions.append(f"登记 {spec['id']} · {spec['name']}（{version[:8]}）")
    book.remember(dict(kind='策略', title=spec['name'], detail=spec['reason'],
                       source=f'registrations/{version}.json'), record['registered'])
    return version


def _risk_groups(industries):
    # 只增加保守的相关性分组，不据行业标签推断具体供货或客户关系。
    chains = {'新能源车': ('汽车', '锂', '电池', '充电桩'), '电子制造': ('半导体', '电子', '元件', '光学', '芯片'),
              '算力': ('通信', '计算机', '半导体', '软件', '服务器'), '地产建设': ('房地产', '建材', '建筑', '水泥'),
              '光伏': ('光伏', '硅料', '逆变器', '储能')}
    return industries + ['相关产业链·' + name for name, words in chains.items()
                         if any(word in group for group in industries for word in words)]


def _advance(book, report, now, actions):
    from . import evo_trials
    day, close = report['day'], report['close']
    can_lock = (close == day and now.hour >= 15 and exchange_calendar.is_session(now.date()) is True)
    engine = digest(Path(evo_trials.__file__).read_text('utf8'))
    for v in book.versions.values():
        if v['retired']:
            continue
        spec, old = v['spec'], v['level']
        if v['engine'] != engine:
            v.update(level=7, active=False, limited=False, reason='实验实现已更新，旧规则停止接收样本')
            if old != 7:
                actions.append(f"{spec['id']} 旧实现转观察")
            continue
        pending = v['pending']
        if pending and close and pending['day'] < close:
            outcome = evo_trials.settle(spec, pending['day'], pending['codes'], close)
            if outcome is not None:
                if not pending['day'] <= outcome['start'] <= outcome['end'] <= close:
                    raise ValueError('前向结算区间错误')
                v[pending['stage']].append(dict(outcome, signal=pending))
                v['pending'] = None
                v['review'] = None
                actions.append(f"{spec['id']} 结算 {pending['day']} 的{pending['label']}样本")
                if outcome['net'] is not None:
                    book.remember(dict(kind='成功' if outcome['net'] > 0 else '失败', title=spec['name'],
                                       detail=f"{pending['label']}批次 {pending['day']} 净收益 {outcome['net']:+.2f}%",
                                       source=v['version']), day)
        verdict = governance.assess(v, day)
        level, reason = verdict['level'], verdict['reason']
        v.update(training_summary=governance._summary(v['training']),
                 independent_summary=governance._summary(v['independent']))
        stage, label = {1: ('training', '历史补样'), 2: ('independent', '独立验证')}.get(level, ('forward', '前向影子'))
        failed = level in (1, 2) and '样本不足' not in reason
        if failed:
            v.update(retired=True, active=False, limited=False)
            level, reason = 8, '未过事前标准，停止该版本 · ' + reason
            book.remember(dict(kind='失败', title=spec['name'], detail=reason, source=v['version']), day)
        if (can_lock and day > v['registered'] and not v['pending'] and v.get('signal_day') != day
                and 1 <= level <= 6 and all(not v[k] or v[k][-1]['end'] < day for k in ('training', 'independent', 'forward'))):
            result = evo_trials.evaluate(spec, day)
            v.update(signal_day=day, signals=result['signals'])
            if v['signals']:
                v['groups'] = _risk_groups(evo_trials.groups(v['signals'], day))
                v['pending'] = dict(day=day, codes=v['signals'], at=now.isoformat(), tags=report['tags'], stage=stage, label=label)
                actions.append(f"{spec['id']} 锁定 {len(v['signals'])} 只{label}样本")
        if not v['paused'] and (old in (5, 6, 7) and level < 4):
            level, reason = 7, '已降级观察 · ' + reason
            v.update(active=False, limited=False)
        if level == 4:
            v.update(active=False, limited=False)
        v.update(level=level, reason=reason, summary=verdict['forward'], reviewed=verdict['reviewed'])
        if v.get('topic') and (failed or (verdict['reviewed'] and not v['paused'])):
            book.conclude(v['topic'], now, verdict['reviewed'], reason, v['version'])
        if old != level:
            actions.append(f"{spec['id']} L{old} → L{level} · {reason}")
    _select(book, report, now)


def _select(book, report, now):
    day = str(now.date())
    eligible = [v for v in book.versions.values() if v.get('signal_day') == day and v['signals']
                and v['level'] == 6 and governance.assess(v, day)['level'] == 6]
    ready = report['close'] == day and now.hour >= 15 and exchange_calendar.is_session(now.date()) is True
    report['selected'] = governance.select(eligible, report['tags'], report['blocked'] or not ready)


def recheck(book, report, now):
    account, blocked, alerts = _account(now)
    report['scores']['账户核对'] = account
    for item in alerts:
        key = book.observe(item,report['day'])
        if key not in report['tasks']:
            report['tasks'].append(key)
    report['blocked'] = blocked or any(book.tasks[k]['priority'] == 0 and book.tasks[k]['area'] != 8
                                       for k in report['tasks'])
    _select(book,report,now)


def _periods(book, day, actions):
    current = date.fromisoformat(day)
    for name, start in [('周检', current-timedelta(days=current.weekday())), ('月检', current.replace(day=1))]:
        key = str(start)
        if any(row.get('periods', {}).get(name) == key for row in reversed(book.log)):
            continue
        since = (start-timedelta(days=7)) if name == '周检' else (start-timedelta(days=1)).replace(day=1)
        past = [v for d, v in book.reports.items() if str(since) <= d < key]
        changes = [e for e in book.log if str(since) <= e['at'][:10] < key]
        if past:
            outcomes = [r for v in book.versions.values() for r in v['forward'] if str(since) <= r['end'] < key]
            actions.append(f"{name} · 上期 {len(past)} 个记录日，{len(changes)} 次更新，"
                           f"{sum(bool(r['gaps']) for r in past)} 日有资料缺口，前向影子 {len(outcomes)} 期，"
                           f"其中 {sum(r['net'] > max(0, r['base'], r['market']) for r in outcomes)} 期净收益为正且超过两个对照")
        yield name, key


def refresh(book, now, phase):
    start = perf_counter()
    actions = []
    if phase_at(now) == '盘中' and phase not in ('盘中', '事件'):
        phase = '盘中'
    report = _inspect(book, now, phase)
    day = report['day']
    heavy = phase not in ('盘前', '盘中', '事件') and phase_at(now) != '盘中'
    if heavy and report['close']:
        from . import evo_trials
        evo_trials.refresh()
        for spec in evo_trials.templates(report['tags']) + evo_trials.variants(report['tags']):
            _register(book, spec, report, '本机规则', now, actions)
    if heavy:
        _advance(book, report, now, actions)
    if report['blocked']:
        report['selected'] = []
    previous = book.reports.get(day)
    if not heavy and previous:
        report['scores'] = {**previous['scores'], **report['scores']}
        report['tasks'] = list(dict.fromkeys(report['tasks'] + previous['tasks']))
        report['gaps'] = list(dict.fromkeys(report['gaps'] + previous['gaps']))
        _select(book, report, now)
    book.reports[day] = report
    periods = dict(_periods(book, day, actions)) if heavy else {}
    if previous != report:
        new = [book.tasks[k]['title'] for k in report['tasks'] if not previous or k not in previous['tasks']]
        actions.append(f"核对 {len(report['tasks'])} 项研究线索，资料缺口 {len(report['gaps'])} 项")
        actions.extend(new[:4])
    elif not any(e['phase'] == phase and e['at'][:10] == day for e in book.log):
        actions.append('已核对，暂无新的研究证据')
    book.save(now, phase, actions, periods=periods, seconds=round(perf_counter()-start, 3))
    return report


def phase_at(now):
    if exchange_calendar.is_session(now.date()) is not True:
        return '晚间'
    hm = now.hour * 100 + now.minute
    if hm < 930:
        return '盘前'
    if hm < 1500:
        return '盘中'
    return '收盘' if hm < 1800 else '晚间'


def run(phase=None, *, ai=False):
    from . import web_evolution
    with writer() as book:
        now = datetime.now(BJ)
        phase = phase or phase_at(now)
        report = refresh(book, now, phase)
        if ai and phase in ('晚间', '周检', '月检', '收盘') and phase_at(now) != '盘中':
            from . import evo_research
            try:
                evo_research.automatic(book, now)
            except (ValueError, TypeError, OSError, KeyError, OverflowError):
                web_evolution.write(Book())
                raise
        web_evolution.write(book)
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(dest='action', required=True)
    run_cmd = cmd.add_parser('run')
    run_cmd.add_argument('--phase', choices=PHASES)
    run_cmd.add_argument('--ai', action='store_true', help='本次允许使用既有中转，自动研究每天至多一次')
    resolve = cmd.add_parser('resolve')
    resolve.add_argument('task')
    resolve.add_argument('status', choices=('已验证', '已否定'))
    resolve.add_argument('evidence')
    cmd.add_parser('status')
    cmd.add_parser('ask').add_argument('question')
    cmd.add_parser('page')
    cmd.add_parser('propose')
    cmd.add_parser('review').add_argument('version')
    cmd.add_parser('import').add_argument('file', type=Path)
    cmd.add_parser('packet').add_argument('version', nargs='?')
    for op in ('pause', 'retire', 'resume', 'limit', 'activate'):
        control = cmd.add_parser(op)
        control.add_argument('version')
        control.add_argument('reason')
    args = parser.parse_args(argv)
    from . import evo_research, web_evolution
    if args.action == 'run':
        run(args.phase, ai=args.ai)
    elif args.action == 'page':
        web_evolution.write(Book())
    elif args.action == 'ask':
        print(web_evolution.answer(Book(), args.question))
        return
    elif args.action == 'packet':
        print(json.dumps(evo_research.packet(Book(), args.version), ensure_ascii=False))
        return
    elif args.action != 'status':
        with writer() as book:
            now = datetime.now(BJ)
            if args.action == 'resolve':
                note = evo_research._text(args.evidence)
                if book.conclude(args.task, now, args.status == '已验证', note, '本机复核'):
                    book.save(now, '课题结论', [book.tasks[args.task]['title'] + ' · ' + args.status + ' · ' + note])
            elif args.action in ('propose', 'review', 'import'):
                evo_research.research(book, now, args)
            else:
                evo_research.control(book, now, args.action, args.version, args.reason)
            web_evolution.write(book)
    book = Book()
    print(f'本机研究 · {len(book.log)} 次更新 · {len(book.queue())} 项待研究 · {len(book.versions)} 个版本')


if __name__ == '__main__':
    main()
