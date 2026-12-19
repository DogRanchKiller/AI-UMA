"""从本机模型研究档案提出待验证课题，只读复核三日环境方案。"""
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from statistics import fmean

from . import decision_sim, exchange_calendar, paths, patterns, sources as saved
from .lab import learning, promotion
from .lab.adaptive import WAIT, pct


_BJ = timezone(timedelta(hours=8))
_BAD = (OSError, ValueError, KeyError, TypeError, AttributeError, OverflowError)
_ROOT = 'research/model-lab'


def _count(n):
    if type(n) is not int or n < 0:
        raise ValueError('计数异常')
    return n


def _finite(v):
    if type(v) not in (int, float) or not math.isfinite(v):
        raise ValueError('指标缺失')
    return v


def _locked(at, day):
    stamp = datetime.fromisoformat(at)
    if stamp.tzinfo is None:
        return False
    local = stamp.astimezone(_BJ)
    return local.date().isoformat() == day and local.hour >= 15


def _topics(stages, day, gaps):
    topics = []
    try:
        r = stages['9']['metrics']['rejected']
        n, gains, losses = map(_count, (r['trades'], r['gains'], r['losses']))
        if gains + losses > n or n != r['days']:
            raise ValueError
        if gains:
            topics.append(dict(title='失败过滤是否错过可保留的机会',
                detail=f'历史过滤掉的 {n} 笔中错过 {gains} 笔盈利，也避开 {losses} 笔亏损，净均 {pct(_finite(r["trade_pct"]))}。',
                hypothesis='仅对收盘突破前20日高点且量比至少1.5的信号放宽过滤，三日扣费净均会提高。',
                reject='新样本同日对照原过滤，保留亏损和空仓。净均未提高或最大回撤扩大即否定。'))
    except _BAD:
        gaps.append('过滤记录缺失或盈亏笔数不符，无法判断错过与避损。')
    try:
        stage = stages['7']
        missed = stage['omissions']
        if len(missed) != _count(stage['metrics']['unanswered']) or any(
            date.fromisoformat(c['date']) > date.fromisoformat(day) or c['answers'] != []
            or c['origin'] not in ('历史回顾', '限时封存') for c in missed
        ):
            raise ValueError
        if missed:
            sealed = sum(c['origin'] == '限时封存' for c in missed)
            topics.append(dict(title='盲评漏答能否减少',
                detail=f'无人作答 {len(missed)} 题，历史回顾 {len(missed)-sealed} 题，限时封存 {sealed} 题。缺答不计作判断错误。',
                hypothesis='按剩余时限优先分配未答题，可以提高三方按时交齐率。',
                reject='后续同期限题随机分组，与原顺序同预算对照。按时交齐率未提高即否定，逾期补答不计。'))
    except _BAD:
        gaps.append('盲评遗漏明细缺失或时点、数量不符。')
    return topics


def _deadline(start, sessions):
    if not exchange_calendar.is_session(start):
        raise ValueError
    for _ in range(sessions):
        start = exchange_calendar.next_session(start)
        if start is None:
            raise ValueError
    return start


def _rolling(stage, day):
    # 五日模型有逐日样本外配对。只核对结算窗口和报告均值，不借给三日方案。
    metrics, pairs = stage['metrics'], stage['paired']
    if (metrics['horizon'] != 5 or not pairs or len(pairs) != _count(metrics['paired_days'])
            or len(pairs) > learning._VALID or metrics['train_days'] < learning._MIN_TRAIN):
        raise ValueError
    last = None
    for pair in pairs:
        signal, end = date.fromisoformat(pair['date']), date.fromisoformat(pair['end'])
        deadline = _deadline(signal, learning._WAIT)
        if ((last and signal <= last) or not exchange_calendar.is_session(end)
                or not _deadline(signal, 6) <= end <= deadline <= date.fromisoformat(day)):
            raise ValueError
        last = signal
    stats = dict(days=len(pairs))
    for key in ('model', 'base'):
        mean = fmean(_finite(pair[key]) for pair in pairs)
        if not math.isclose(mean, _finite(metrics[key + '_pct']), abs_tol=1e-9):
            raise ValueError
        stats[key] = mean
    return stats


def _forward(entry, day):
    pending, settled = entry['pending'], entry['settled']
    if pending.keys() & settled.keys():
        raise ValueError
    for signal in (*pending, *settled):
        row = settled.get(signal)
        lock = pending[signal] if signal in pending else row['lock']
        start = date.fromisoformat(signal)
        if not (entry['registered'] < signal <= day and exchange_calendar.is_session(start)
                and _locked(lock['at'], signal) and lock['base'] in lock['universe']
                and (lock['model'] is None or lock['model'] in lock['universe'])):
            raise ValueError
        if signal in pending:
            continue
        end = _deadline(start, WAIT)
        if (row['date'] != signal or row['end'] != end.isoformat()
                or not end <= date.fromisoformat(row['settled']) <= date.fromisoformat(day)
                or (row['model'] is None) != (lock['model'] is None)):
            raise ValueError
        _finite(row['base'])
        _finite(row['market'])
        if row['model'] is not None:
            _finite(row['model'])
    return promotion._stats(settled.values())


def _check(stats, name, batches, trades):
    n, t = _count(stats['batches']), _count(stats['trades'])
    if t > n:
        raise ValueError
    reasons = []
    if n < batches or t < trades:
        reasons.append(f'{name}不重叠 {n}/{batches} 批，成交 {t}/{trades} 批，样本不足')
    if not n:
        if any(stats[k] is not None for k in ('net', 'base', 'market', 'stressed', 'drawdown')):
            raise ValueError
    else:
        net, base, market, stress, dd = (_finite(stats[k]) for k in ('net', 'base', 'market', 'stressed', 'drawdown'))
        if dd < 0:
            raise ValueError
        if net <= max(0, base, market):
            reasons.append(f'{name}净均 {pct(net)}，须为正且超过原四项 {pct(base)} 和全样本 {pct(market)}')
        if stress <= 0:
            reasons.append(f'{name}双倍成本净均 {pct(stress)}，未转正')
        if dd > 20:
            reasons.append(f'{name}最大回撤 {dd:.2f}% 超过 20%')
    return reasons


def _audit(book, report, day):
    version = report['version']
    entry = book['versions'][version]
    gate = report['stages']['9']['gate']
    cutoff, registered = entry['cutoff'], entry['registered']
    if (book['latest'] != day or not date.fromisoformat(cutoff) <= date.fromisoformat(registered) <= date.fromisoformat(day)
            or any(gate[k] != entry[k] for k in ('registered', 'history', 'years', 'wins'))):
        raise ValueError
    years, wins = _count(entry['years']), _count(entry['wins'])
    if wins > years:
        raise ValueError
    history = {k: entry['history'][k] for k in ('batches', 'trades', 'net', 'base', 'market', 'stressed', 'drawdown')}
    past = _check(history, '历史', 100, 50)
    if years < 3 or wins * 3 < years * 2:
        past.append(f'达标年度 {wins}/{years}，至少需 3 年且三分之二达标')
    forward = _forward(entry, day)
    pending = len(entry['pending'])
    if gate['forward'] != forward or gate['pending'] != pending:
        raise ValueError
    live = _check(forward, '前向', 30, 20)
    return dict(cutoff=cutoff, registered=registered, history=history, forward=forward,
                pending=pending, history_ok=not past, forward_ok=not live, reasons=past + live)


def _slot(bars, start):
    # 入场不可核时只在保守情景留现金。入场后无法退出，不能把持仓改记为现金。
    entry = bars[start]
    if not entry or not bars[start-1] or entry['prev'] != bars[start-1]['close']:
        return '入场待核', None, 0.
    blocked = entry['op'] == entry['up']
    status = '开盘涨停' if blocked else '可执行估算'
    if (any(not b or b['prev'] != a['close'] for a, b in zip(bars[start:], bars[start+1:]))
            or bars[-1]['op'] == bars[-1]['down']):
        return (status, None, 0.) if blocked else ('退出待核', None, None)
    net = (bars[-1]['op'] / entry['op'] - 1 - patterns.COST) * 100
    return status, net, 0. if blocked else net


def _tail(values):
    # 仅作事后敏感性分析，不据此改变当日选样。按全部可计笔数取前 5%，只去正收益。
    ordered = sorted(values, reverse=True)
    positive = [v for v in ordered if v > 0]
    top = positive[:math.ceil(len(ordered) / 20)]
    kept = ordered[len(top):]
    return dict(n=len(values), mean=fmean(values) if values else None, removed=len(top),
                share=sum(top) / sum(positive) * 100 if positive else None,
                trimmed=fmean(kept) if kept else None, cash=sum(kept) / len(values) if values else None)


def _replay(day, rows, gaps, sources):
    daily = paths.DAILY
    markets, picks, cases = {}, {}, []
    for marker in sorted(daily.glob('????-??-??/published.txt')):
        folder = marker.parent
        signal = folder.name
        if signal > day:
            continue
        try:
            if marker.read_text(encoding='utf-8').strip() != '已发布':
                continue
            summary = json.loads((folder / 'summary.json').read_bytes())
            if summary['day'] != signal or not exchange_calendar.is_session(date.fromisoformat(signal)):
                raise ValueError
            market = decision_sim._market(signal)
            if not market:
                raise ValueError
            markets[signal] = market
            batch = saved.saved_table(folder / 'picks.csv')
            if batch is None or batch.empty or not {'close', 'list'} <= set(batch):
                raise ValueError
            weak = _count(summary['down']) > _count(summary['up'])
            picks[signal] = (weak, [(r.code, round(float(r.close)*100)) for r in batch.itertuples()])
        except _BAD:
            gaps.append(f'{signal} 收盘档、市场宽度或四榜无法核实。')
    pending = 0
    for signal, (weak, batch) in picks.items():
        window = [signal]
        while len(window) < 5 and window[-1] < day:
            following = exchange_calendar.next_session(date.fromisoformat(window[-1]))
            if not following or following.isoformat() > day:
                break
            window.append(following.isoformat())
        if len(window) < 5:
            pending += len(batch)
            continue
        for code, close in batch:
            bars = [markets.get(d, {}).get(code) for d in window]
            if not bars[0] or bars[0]['close'] != close:
                gaps.append(f'{signal} {code} 名单与收盘价不符，排除该笔。')
                continue
            status, theoretical, net = _slot(bars, 1)
            late_status, _, late = _slot(bars, 2)
            cases.append(dict(signal=signal, entry=window[1], end=window[-1], code=code, status=status,
                              theoretical=theoretical, net=net, weak=weak, late=late, late_status=late_status))
    if not cases:
        gaps.append(f'无已到第4个交易日的四榜逐笔对照，未到期 {pending} 笔。')
        return None

    def sample(status):
        return [c for c in cases if c['status'] == status]

    filled = sample('可执行估算')
    blocked = sample('开盘涨停')
    missing, stuck = len(sample('入场待核')), len(sample('退出待核'))
    full = _tail([c['theoretical'] for c in cases if c['theoretical'] is not None])
    executable = _tail([c['net'] for c in filled])
    cash = _tail([c['net'] for c in cases if c['net'] is not None])
    blocked_mean = _tail([c['theoretical'] for c in blocked if c['theoretical'] is not None])
    paired = [c for c in cases if c['net'] is not None and c['late'] is not None]
    base = _tail([c['net'] for c in paired])
    skip = _tail([0. if c['weak'] else c['net'] for c in paired])
    wait = _tail([c['late'] for c in paired])
    sources.append(f'daily/{cases[0]["signal"]} 至 {day} 已发布四榜 picks.csv、summary.json、market.csv')
    rows.append(dict(title='四榜历史压力测试 · 开盘能否成交', detail=(
        f'{len(picks)} 日名单，到期 {len(cases)} 笔，未到期 {pending} 笔。次日开盘至第4日开盘，往返扣 {patterns.COST:.1%}。'
        f'全样本可计价 {full["n"]} 笔净均 {pct(full["mean"])}，假定开盘涨停也能买入。'
        f'开盘涨停 {len(blocked)} 笔，排队未知，其中可计价 {blocked_mean["n"]} 笔理论净均 {pct(blocked_mean["mean"])}。'
        f'入场待核 {missing} 笔。两类剔除后可执行估算 {len(filled)} 笔净均 {pct(executable["mean"])}，'
        f'改为留现金 {cash["n"]} 笔净均 {pct(cash["mean"])}。退出待核 {stuck} 笔不计零。')))
    rows.append(dict(title='极端盈利依赖 · 仅作事后压力测试', detail=(
        f'分别剔除各组最高 5% 笔数中的盈利，向上取整。全样本去掉 {full["removed"]} 笔后净均 {pct(full["trimmed"])}。'
        f'可执行组前 {executable["removed"]} 笔贡献正收益的 {pct(executable["share"])}，'
        f'剔除后净均 {pct(executable["trimmed"])}，这些笔改留现金 {pct(executable["cash"])}。')))
    rows.append(dict(title='同批对照 · 每笔等额且不补位', detail=(
        f'双方退出均可核或未入场的 {len(paired)} 笔，开盘涨停或入场待核按留现金试算。'
        f'原名单次日开盘 {pct(base["mean"])}，信号日下跌家数更多时留现金 {pct(skip["mean"])}，'
        f'统一等至第2日开盘 {pct(wait["mean"])}，全程现金 0%。均在第4日开盘退出。'
        f'弱市留现金方案去极端盈利后 {pct(skip["trimmed"])}。信号可能重叠，仅比较单笔净均。')))
    for label, case in [('开盘涨停', next(iter(blocked), None)),
                        ('盈利', max(filled, key=lambda c: c['net'], default=None)),
                        ('亏损', min(filled, key=lambda c: c['net'], default=None)),
                        ('成交待核', next((c for c in cases if '待核' in c['status']), None))]:
        if not case or (label == '盈利' and case['net'] <= 0) or (label == '亏损' and case['net'] >= 0):
            continue
        rows.append(dict(title=f'逐笔回看 · {label}', code=case['code'], detail=(
            f'{case["signal"]} 名单，{case["entry"]} {case["status"]}，目标退出 {case["end"]}。'
            f'理论 {pct(case["theoretical"])}，保守情景 {pct(case["net"])}，等一天 {case["late_status"]} {pct(case["late"])}。')))
    gaps.append('日线无法核实开盘排队、逐单滑点和5至15分钟延迟。名单未逐笔封存决策时间，历史压力测试不计入前向。')
    return dict(mature=len(cases), pending=pending, full=full, executable=executable, cash=cash,
                blocked=len(blocked), missing=missing, stuck=stuck, base=base, skip=skip, wait=wait)


def build(day: str) -> dict:
    root = paths.DATA / _ROOT
    gaps, rows, sources = [], [], []
    result = dict(summary=f'{day} 缺可核的同日实验，暂停晋级判断。', rows=rows, gaps=gaps,
                  sources=sources, topics=[], audit=None, rolling=None, stress=None)
    try:
        report = json.loads((root / 'latest.json').read_bytes())
        if report['day'] != day:
            gaps.append(f'{day} 无同日模型研究档，其他日期的结论不能代用。')
            return result
        version = report['version']
        runs = json.loads((root / 'versions/registry.json').read_bytes())['runs']
        if (not re.fullmatch('[0-9a-f]{16}', version) or report['stages']['8']['metrics']['replay'] is not False
                or not any(r['day'] == day and r['version'] == version and r['replay'] is False
                           and _locked(r['at'], day) for r in reversed(runs))):
            raise ValueError
    except _BAD:
        gaps.append('模型研究档或版本运行记录缺失、损坏，或无法确认同版当日收盘运行。')
        return result
    sources.extend([f'{_ROOT}/latest.json · {day} · {version}', f'{_ROOT}/versions/registry.json'])
    topics = result['topics'] = _topics(report['stages'], day, gaps)
    try:
        book = json.loads((root / 'versions/three-day.json').read_bytes())
        audit = _audit(book, report, day)
    except _BAD:
        gaps.append('三日登记账缺失，或版本、历史、前向锁定时间与结算结果无法核对。')
        verdict = '证据待核，拒绝晋级'
    else:
        sources.append(f'{_ROOT}/versions/three-day.json')
        result['audit'] = audit
        history, forward = audit['history'], audit['forward']
        audit['eligible'] = False
        audit['reasons'].append('三日环境方案仅有历史汇总，缺原始逐笔选择和成交压力测试，四榜对照不能替代')
        verdict = '拒绝晋级'
        rows.append(dict(title=f'三日环境方案 · {verdict}', detail=(
            f'历史截至 {audit["cutoff"]}，{history["batches"]} 批，净均 {pct(history["net"])}。'
            f'{audit["registered"]} 登记，前向待核 {audit["pending"]} 日，已结算不重叠 {forward["batches"]} 批。'
            + '。'.join(audit['reasons']))))
        if history['batches'] and history['drawdown'] > 20:
            topics.insert(0, dict(title='弱市减少参与能否降低回撤',
                detail=f'历史批末最大回撤 {history["drawdown"]:.2f}%，弱市是否为主因待验。',
                hypothesis='仅在信号日下跌家数多于上涨家数时改为空仓，可减少三日方案回撤且不降低净均。',
                reject='在未参与设计的时段与原方案同日配对，空仓计零，缺数待核。回撤未降低或扣费净均下降即否定。'))
    try:
        rolling = _rolling(report['stages']['6'], day)
    except _BAD:
        gaps.append('五日滚动样本外配对、结算窗口或统计值无法核实。')
    else:
        result['rolling'] = rolling
        rows.append(dict(title='五日模型 · 滚动样本外', detail=(
            f'核对 {rolling["days"]} 个配对日，模型净均 {pct(rolling["model"])}，涨幅榜 {pct(rolling["base"])}。'
            '持有期可能重叠，不计入三日方案前向成绩。')))
    result['stress'] = _replay(day, rows, gaps, sources)
    gaps.append('历史滚动样本可能反复用于选题，缺未参与设计的独立样本封存和该版本的反方审核结论。')
    for topic in topics:
        rows.append(dict(title='待验证 · ' + topic['title'], detail=topic['detail'] + topic['hypothesis'] + topic['reject']))
    result['summary'] = f'提出 {len(topics)} 项待验证课题，三日环境方案{verdict}。实验结果不证明实盘收益。'
    return result
