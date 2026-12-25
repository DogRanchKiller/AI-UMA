"""日终只读对账。重放模拟原件，单列前向证据，不把巡检成功解释为策略有效。"""
from datetime import date, datetime

from . import bars, daily, deadlines, decision_auto, decision_sim, exchange_calendar, paper, paths, patterns
from .lab import attribution, iteration, promotion


ERRORS = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, ArithmeticError)


def seal_ok(plan, day, target):
    try:
        return plan['day'] == day and decision_sim._seal_target(
            plan, datetime.fromisoformat(plan['sealed']), str(target)) == target
    except ERRORS:
        return False


def balanced(book, day):
    try:
        account = book['account']
        positions = account['positions'].values()
        return (book['day'] == day and account['cash'] >= 0 and not any(p.get('stale') for p in positions)
                and account['cash'] + sum(p['cost'] for p in positions) == decision_auto.CAPITAL + book['realized']
                and account['cash'] + sum(p['qty'] * p['mark'] for p in positions) == book['equity'])
    except ERRORS:
        return False


def settled(ledger, name, day):
    try:
        v = ledger['verdict']['account']
        last = ledger['days'][-1]
        finished = len(ledger['days']) == ledger['account'].get('end_n')
        return (ledger['last_settled'] == last and (last == day or finished and last < day) and not ledger['blocked']
                and ledger['account']['id'] == name and not ledger['code_changed']
                and len(ledger['days']) == len(ledger['agent']['equity']) == v['n']
                and ledger['agent']['equity'][-1] == v['equity']
                and paper._money(v['equity']) - paper._money(ledger['account']['capital']) == paper._money(v['vs_capital']))
    except ERRORS:
        return False


def _amount(value):
    return '—' if value is None else f'{value:,.2f}'


def order_evidence(root, signal):
    """调用方先核资料包和订单，推送凭证另列，远端受理时刻另核。"""
    action = '已交单'
    try:
        order = paper._read(root/'orders'/f'{signal}.json')
        action = '主动无委托' if order['order']['action'] == 'none' else '有委托'
        proof = paper._read(root/'orders'/f'{signal}.receipt.json')
        received = datetime.fromisoformat(order['received_at'])
        stamp = datetime.fromisoformat(proof['local_time'])
        if (proof['pushed'] is True and proof.get('commit') and received <= stamp
                and stamp < datetime.fromisoformat(signal+'T19:00:00+08:00')):
            return action+'，截止前有本地推送回执'
        return action+'，推送结果或回执时间待核'
    except ERRORS:
        return action+'，交单回执缺失或异常，待核'


def _paper(name, day, frame):
    with paper._account_dir(name):
        root = paths.PAPER
        ledger = paper._read(root/'ledger.json')
        account = paper._read(root/'account.json')
        if not settled(ledger, name, day) or ledger['account'] != account:
            raise ValueError('结算日期、账户或余额不符')
        if any(paper._digest(paths.ROOT/'docs'/file) != digest for file, digest in account['spec_sha256'].items()):
            raise ValueError('规格摘要不符')
        index = {r['day']: float(r['close']) for r in paper._rows(root/'hs300.csv') if r['day'] <= day}
        market = sorted(set(frame.loc[frame.date <= day, 'date']) | index.keys())
        records = [r for r in paper._orders() if r['order']['signal_day'] < day]
        orders, lookup, days, _, blocked, packs, discarded = paper._timeline(records, account, frame, market, index)
        if blocked or ledger['days'] != days or len(records) != len(orders):
            raise ValueError('原包、交单或交易日不符')
        agent, mirror, shadow = paper._comparison(orders, lookup, days, account, discarded)
        curve = paper._index_curve(account['start'], days, index, account['capital'])
        nights = paper._rank_nights(days, packs, orders, lookup, account, discarded)
        v = paper._verdict(len(days), account, agent, shadow)
        v['text'] = v['text'].replace('A1', name)
        if (agent != ledger['agent'] or mirror != ledger['mirror'] or shadow != ledger['shadow']
                or v != ledger['verdict']['account']
                or curve != ledger['hs300'] or nights != ledger['ranking']['series']):
            raise ValueError('成交、净值或基准与原包重放不符')
        if name == 'A2' and ledger['ranking_extra'] != paper._ranking_extra(nights, packs, days, lookup, account, discarded):
            raise ValueError('剔除连板基准不符')
    evidence = []
    for signal, target in zip([account['start'], *days], days):
        issue = deadlines.order_status(signal, name)
        if target in orders:
            if issue:
                raise ValueError(f'{signal} 收单时刻或原单校验异常')
            status = order_evidence(root, signal)
        elif issue in (deadlines._NO_PACK, deadlines._NO_ORDER):
            status = '缺单，' + ('无资料包' if issue == deadlines._NO_PACK else '已封包')
        else:
            raise ValueError(f'{signal} 交单与结算不符，{issue}')
        trial = (paths.DATA/'ai-trial'/signal/f'{name}.json').is_file()
        evidence.append(f'|{signal}|{target}|{status}|{"有，不计交单" if trial else "—"}|')
    fees = sum((t['buy_fee'] or 0) + (t['sell_fee'] or 0) for t in agent['trades'])
    flag = '（估值待核）' if agent['undetermined'] else ''
    return [f'## {name} · {len(days)}/{account["end_n"]} 个结算日{flag}', '',
            f'已结算对应的交单 {len(orders)}/{len(days)} 晚，完成 {v["round_trips"]} 笔往返，成交税费 {fees:.2f} 元。'
            f'权益 {_amount(v["equity"])} 元，较本金 {v["vs_capital"]:+.2f} 元。', '',
            f'期末持仓 {len(agent["positions"])} 只。主动无委托可能仍有持仓。远端受理时间另核。', '',
            '|信号日|结算日|正式交单|试跑草稿|', '|---|---|---|---|', *evidence, '',
            f'同票机械卖出 {_amount(mirror["equity"][-1])} 元，沪深 300 {_amount(curve[-1] if curve else None)} 元，'
            f'{len(shadow["final"])} 个随机替身中位数 {_amount(shadow["p50"][-1])} 元（{sum(shadow["undetermined"])} 个待核）。', '',
            '未到观察终点，不能按当前领先或落后判断有效。' if len(days) < account['end_n'] else v['text'], '']


def _decision(day):
    d1, books, events = attribution._records(paths.DATA, day)
    if d1['invalid'] or not books or max(books) != day or any(p['target'] <= day for p in d1['pending']):
        raise ValueError('封存或结算缺失、时窗或原指令不符')
    state = dict(account=dict(cash=decision_auto.CAPITAL, positions={}), peak=decision_auto.CAPITAL,
                 realized=0, cohorts=[])
    previous = None
    for stamp, book in books.items():
        if previous and str(exchange_calendar.next_session(previous)) != stamp:
            raise ValueError(f'{previous} 至 {stamp} 结算日不连续')
        previous = date.fromisoformat(stamp)
        file = decision_sim._root()/'plans'/f'{stamp}.json'
        plan = paper._read(file) if file.exists() else None
        actual = decision_sim._advance(stamp, plan, state, decision_sim._market(stamp))
        # 事后补齐的竞价、分钟核对不能替换当晚留存的旁证。
        if any(actual[k] != book[k] for k in ('planned','trades','account','equity','peak','draw','realized','results','cohorts')):
            raise ValueError(f'{stamp} 账本与原行情重放不符')
        state = actual
    if not balanced(state, day):
        raise ValueError('权益或持仓待核')
    a = d1['account']
    realized = '尚无卖出' if a['realized_yuan'] is None else f"已实现盈亏 {a['realized_yuan']:+.2f} 元"
    if state['account']['positions']:
        realized += f"，持仓浮盈亏 {(state['equity']-decision_auto.CAPITAL-state['realized'])/100:+.2f} 元"
    lines = [f"## D1 · {a['sessions']} 个结算日", '',
             f"成交 {a['fills']} 笔，税费 {a['fees_yuan']:.2f} 元，{realized}。按收盘市值计权益 {_amount(a['equity_yuan'])} 元，"
             f"较本金 {(state['equity']-decision_auto.CAPITAL)/100:+.2f} 元。", '',
             '开盘按原预案区间执行，涨停不买、跌停不卖、遵守 T+1。以下按开盘各一手扣双边费用，缺价或受限剔除，不计入账户。', '',
             '|期限|成交组可比/未到期/排除|日均净收益 %|成交减等待（百分点）|配对日|','|---|---|---|---|---|']
    for h, groups in attribution._official(books, events, {d:i for i,d in enumerate(books)}).items():
        fill, wait = groups['D1 成交'], groups['等待']
        lines.append(f"|{h} 日|{fill['n']}/{fill['pending']}/{fill['excluded']}|{_amount(fill['net_pct'])}|"
                     f"{_amount(wait['fill_minus_group_pp'])}|{wait['paired_days']}|")
    return lines + ['']


def _research(day):
    from .lab.__main__ import version, markdown
    root = paths.DATA/'research'/'model-lab'
    report = paper._read(root/'latest.json')
    key = report['version']
    if report['day'] != day or key != version() or markdown(report) != (paths.REPORTS/'模型研究.md').read_text(encoding='utf8'):
        raise ValueError('研究日期、版本或导出正文不符')
    stages = report['stages']
    three = stages['9']['gate']
    metrics = stages['8']['metrics']
    five = metrics['gate']
    a = paper._read(root/'versions'/'three-day.json')['versions'][key]
    b = paper._read(root/'versions'/'registry.json')['versions'][key]
    if (any(a[k] != three[k] for k in ('registered','history','years','wins'))
            or len(a['pending']) != three['pending'] or promotion._stats(a['settled'].values()) != three['forward']
            or b['registered'] != metrics['registered'] or len(b['pending']) != metrics['pending']
            or iteration._stats(list(b['forward'].values())) != metrics['forward']
            or iteration._gate(b['forward']) != five):
        raise ValueError('前向批次或登记基准与研究报告不符')
    return [f'## 独立研究 · {key}', '',
            f'次日开盘进入，涨停或停牌不买；到期遇跌停或停牌最多顺延 3 日，复权后扣往返 {patterns.COST:.1%}。只计不重叠批次。', '',
            *three['lines'], '', f"五日模型对涨幅榜：{five['days']}/20 批，净差 {_amount(five['excess_pp'])} 个百分点，{five['verdict']}。", '',
            '匿名盲评（三方齐备，各期限至少 20 题）：'+'；'.join(f"{h} 日 {r['n']} 题，{r['verdict']}" for h,r in stages['7']['metrics']['forward'].items())+'。']


def write(day, checks):
    lines = [f'# 模拟与归因 · {day}', '', '对账只核原件与计算。缺单不等于主动空仓，未到期不记零，当晚交单另见自动运行。', '',
             'A1、A2 隔夜委托按日线保守撮合，开盘涨停不追，限价按穿价规则，跌停可能顺延。持仓权益预扣卖费。'
             '三个账户佣金万分之 2.5、最低 5 元，双边过户费十万分之一，卖出印花税万分之五。', '']
    frame = None
    for name in ('A1','A2','D1','模型研究'):
        label = name if name == '模型研究' else name+'结算'
        if label not in checks or not checks[label]['ok']:
            lines.extend([f'## {name} · 未启用或记录待核，暂不评估', ''])
            continue
        try:
            if name in ('A1','A2'):
                if frame is None:
                    frame = bars.load()
                lines.extend(_paper(name, day, frame))
            else:
                lines.extend(_decision(day) if name == 'D1' else _research(day))
        except ERRORS as exc:
            reason = str(exc) if type(exc) is ValueError else '原件缺失或格式异常'
            checks[label] = dict(ok=False, detail=reason)
            lines.extend([f'## {name} · 待核', '', reason, ''])
    text = '\n'.join(lines)+'\n'
    daily._write_text(text, paths.REPORTS/'模拟与归因.md')
    research = checks.get('模型研究', {}).get('ok', False)
    decision = checks.get('D1结算', {}).get('ok', False)
    if research or decision:
        from . import audit_report
        try:
            report = audit_report.write(day, frame, research=research, decision=decision)
            checks['盲评与成交复核'] = dict(ok=not report['issues'], detail='、'.join(report['issues']) or '本机逐笔复核已生成')
        except ERRORS as exc:
            checks['盲评与成交复核'] = dict(ok=False, detail=str(exc) if type(exc) is ValueError else '原件或复核文件待核')
    return text
