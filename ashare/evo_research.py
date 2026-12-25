"""进化课题的最小研究包、受限策略提案、独立审查及本机授权。"""
from argparse import Namespace
from datetime import datetime, timedelta
import json
from pathlib import Path
from time import perf_counter
from unicodedata import normalize

from . import ai_relay, evo_governance, evo_trials, evolution
from .evo_store import digest, root


def packet(book, version=None):
    if not book.reports:
        raise ValueError('请先生成研究日报')
    report = book.reports[max(book.reports)]
    data = dict(day=report['day'], close=report['close'], tags=report['tags'], summary=report['summary'])
    if version:
        row = book.versions[version]
        data['review'] = {k: row[k] for k in ('spec', 'version', 'criteria', 'training_summary', 'holdout',
                                                'independent_summary', 'summary', 'counter', 'gaps', 'registered', 'engine')}
        data['review']['samples'] = evo_governance.evidence(row)
        data['review']['forward'] = [{k: r[k] for k in ('start', 'end', 'net', 'market', 'base', 'stress',
                                                         'drawdown', 'n')} for r in row['forward']]
    else:
        data['topics'] = [{k: t[k] for k in ('id', 'title', 'detail')} for t in book.queue()
                          if t['area'] in (1, 2, 3, 4, 5, 11) and not t.get('local_only')
                          and t['status'] != '验证中'][:8]
        data['existing'] = [v['spec'] for v in list(book.versions.values())[-20:]]
        # 在原六条内留出反例位置。影子账户、本人反馈与导入意见不进模型包。
        examples = []
        forward = report.get('followup', {}).get('forward')
        if forward and forward['timely']:
            examples.append(dict(kind='策略', title='R21 程序观察', detail=(
                f"{forward['day']} 候选 {forward['candidates']} 条，全部方案未选 {forward['omitted']} 条。"
                f"累计放弃后涨 {forward['missed']}、未涨 {forward['counter']}，入选后跌 {forward['lost']}。"
                '观察期重叠，未扣费，不能据此认定误判。')))
        contrast = next((t for t in book.tasks.values() if t.get('track_pairs') and not t.get('local_only')), None)
        pair = contrast.get('pair') if contrast else None
        paired = bool(pair and pair['close'] == report['close'])
        if paired:
            start = len(examples)
            for role in ('missed', 'counter'):
                case = book.cases[pair[role]['case']]
                examples.append({k: case[k] for k in ('kind', 'title', 'detail')})
        elif not contrast:
            for kind in ('遗漏', '失败'):
                case = next((c for c in reversed(book.cases.values()) if c['kind'] == kind
                             and c['source'].startswith('data/daily/') and c['source'].endswith('/market.csv')), None)
                if case:
                    examples.append({k: case[k] for k in ('kind', 'title', 'detail')})
        # 仅带回本机规则结算的公开行情数字，不拼接任务全文、个人记录或导入意见。
        for case in reversed(book.cases.values()):
            row = book.versions.get(case['source'])
            if case.get('settlement') and case['kind'] == '失败' and row and row['origin'] == '本机规则':
                examples.append({k: case[k] for k in ('kind', 'title', 'detail')})
                break
        ordinary = [{k: c[k] for k in ('kind', 'title', 'detail')} for c in reversed(book.cases.values())
                    if c['kind'] in ('环境', '策略') and not c['source'].startswith('data/research/evo-r21/')][:6]
        cases = (examples + ordinary)[:6]
        budget = len(json.dumps(ordinary, ensure_ascii=False).encode())
        while len(json.dumps(cases, ensure_ascii=False).encode()) > budget:
            cases.pop()
        if paired and len(cases) == start + 1:
            cases.pop()
        data['cases'] = cases or ordinary
    return dict(data, fingerprint=digest(data))


def _text(value, length=500):
    if type(value) is not str or not value.strip() or not value.isprintable() or len(value) > length:
        raise ValueError('需要有效的简短说明')
    return value.strip()


def _same(a, b):
    return normalize('NFKC', a).strip().casefold() == normalize('NFKC', b).strip().casefold()


def _instruction(review):
    if review:
        return ('独立复核样本、事前标准、缺数、时间泄漏、极端盈利和成交约束。证据不足必须拒绝。'
                '仅返回 {"passed":布尔值,"reason":"反证和结论"}。')
    return ('依据市场和研究课题提出一个与原规则不同的可证伪实验。仅返回以下字段：'
            'topic 为 topics 的一个 id（无课题时为空字符串），counter 为反例及否定条件，'
            'spec 为含 id(S加三位数字)、name、reason、rule 的对象，沿用 existing 的规则结构，'
            'pool 取 first/ladder/pullback/breakout/zt/picks/market，ranges 取 pct/amount/flow_pct/'
            'boards/breaks/auction_pct/breadth/repair 的闭区间，rank 为个股字段，top 1至20，hold 1至3。'
            '可选 indicator 对象含 name、hypothesis、expression，公式仅对 pct、turnover、vol_ratio、'
            'amount、net_main 使用四则运算。不要建议更改风控或调用外部程序。')


def _receive(book, now, request, result, model, trusted, actions):
    if type(result) is not dict:
        raise ValueError('答复须为对象')
    day = now.date().isoformat()
    report = book.reports[day]
    current = packet(book, request.get('review', {}).get('version'))
    if current['fingerprint'] != request['fingerprint']:
        raise ValueError('答复对应的研究资料已经变化')
    if 'review' in request:
        if set(result) != {'passed', 'reason'} or type(result['passed']) is not bool:
            raise ValueError('复核字段不合规')
        version = request['review']['version']
        v = book.versions[version]
        review = dict(version=version, reviewer=model, at=day, reason=_text(result['reason']),
                      passed=result['passed'], trusted=trusted, evidence=request['fingerprint'],
                      samples=request['review']['samples'])
        if trusted:
            if _same(model, v['owner']):
                raise ValueError('需独立模型审查')
            v['review'] = review
            if not review['passed']:
                v.update(limited=False, active=False, paused=True)
                if book.current_proposal(v):
                    book.conclude(v['topic'], now, False, review['reason'], version)
        else:
            v['opinion'] = review
        actions.append(f"{v['spec']['id']} {'模型复核' if trusted else '导入意见'} · {review['reason']}")
        if not result['passed']:
            book.remember(dict(kind='失败', title=v['spec']['name'] + ' · 审查异议',
                               detail=review['reason'], source=version), day)
    else:
        if set(result) not in ({'topic', 'counter', 'spec'}, {'topic', 'counter', 'spec', 'indicator'}):
            raise ValueError('提案格式无效')
        key = result['topic']
        if key not in ([t['id'] for t in request['topics']] or ['']):
            raise ValueError('课题未包含在封包内')
        counter = _text(result['counter'])
        spec = evo_trials.validate(result['spec'])
        if any(v['spec']['rule'] == spec['rule'] for v in book.versions.values()):
            raise ValueError('相同规则已登记')
        lab = None
        if 'indicator' in result:
            from . import evo_lab
            lab = evo_lab.experiment(result['indicator'], report['close'], root())
            actions.append(lab['detail'])
        version = evolution._register(book, spec, report, model, now, actions, counter=counter,
                                      origin='已配置中转' if trusted else '外部导入')
        book.versions[version].update(topic=key, lab=lab, provenance=request['fingerprint'])
        if key:
            t = book.tasks[key]
            t['history'].append(dict(at=now.isoformat(), model=model, version=version, note=counter))
            t['status'] = '验证中'
    evolution.recheck(book, report, now)
    evolution._advance(book, report, now, actions)
    return version


def activity(book, now):
    """只投影当天进化账的真实结果。自动尝试包括失败，导入意见单列。"""
    day = str(now.date())
    entries = [e for e in book.log if e['at'][:10] == day and datetime.fromisoformat(e['at']) <= now]
    completed = [e for e in entries if e.get('via') == '已配置中转' and e.get('result')]
    return dict(day=day, proposed=sum(e['phase'] == '策略研发' for e in completed),
                reviewed=sum(e['phase'] == '独立复核' for e in completed),
                imported=sum(e['phase'] == '外部导入' for e in entries),
                failed=sum(e['phase'] == '研究失败' and e.get('via') == '已配置中转' for e in entries),
                attempted=any(e.get('automatic') for e in entries),
                pending_review=[v['version'] for v in book.versions.values() if v['level'] == 4
                                and not v['review'] and v['origin'] != '外部导入'])


def automatic(book, now):
    day = str(now.date())
    if (day not in book.reports or evolution.phase_at(now) in ('盘中', '盘前')
            or any(e.get('automatic') and e['at'][:10] == day for e in book.log)):
        return
    report = book.reports[day]
    if not report['close'] or any(t['priority'] == 0 for t in book.queue()):
        return
    pending = activity(book, now)['pending_review']
    if pending:
        model = ai_relay.settings()['model']
        for version in pending:
            if not _same(model, book.versions[version]['owner']):
                return research(book, now, Namespace(action='review', version=version), automatic=True)
    if packet(book)['topics']:
        research(book, now, Namespace(action='propose'), automatic=True)


def research(book, now, args, *, automatic=False):
    start = perf_counter()
    if now.date().isoformat() not in book.reports or evolution.phase_at(now) == '盘中':
        raise ValueError('请在盘外使用当天日报研究')
    trusted = args.action != 'import'
    if trusted:
        version = getattr(args, 'version', None)
        model = ai_relay.settings()['model']
        if version and _same(model, book.versions[version]['owner']):
            raise ValueError('请由独立模型复核')
    else:
        from .trading import _load
        envelope = _load(args.file)
        if set(envelope) != {'model', 'fingerprint', 'version', 'result'}:
            raise ValueError('外部研究凭据无效')
        version = envelope['version']
        model = _text(envelope['model'], 80)
    request = packet(book, version)
    actions = []
    if not trusted and envelope['fingerprint'] != request['fingerprint']:
        raise ValueError('提案与当前封包不一致')
    try:
        result = (ai_relay.ask(_instruction(bool(version)), request) if trusted else envelope['result'])
        if trusted and ai_relay.settings()['model'] != model:
            raise ValueError('研究期间配置模型发生变化')
        if trusted:
            returned = now + timedelta(seconds=perf_counter()-start)
            if returned.date() != now.date() or evolution.phase_at(returned) == '盘中':
                raise ValueError('模型返回已跨日或进入盘中')
            now = returned
        key = _receive(book, now, request, result, model, trusted, actions)
    except (ValueError, TypeError, OSError, KeyError, OverflowError) as exc:
        # 未完成的接收过程不提交中间状态。
        from .evo_store import Book
        prior = Book()
        prior.save(now, '研究失败', ['未形成有效结果，保留上次记录'], model=model, error=type(exc).__name__,
                   via='已配置中转' if trusted else '外部导入',
                   fingerprint=request['fingerprint'], automatic=automatic, seconds=round(perf_counter()-start, 3))
        raise
    book.save(now, ('独立复核' if version else '策略研发') if trusted else '外部导入', actions,
              model=model, version=key, automatic=automatic,
              request=request, result=result, via='已配置中转' if trusted else '外部导入', cost=None,
              seconds=round(perf_counter()-start, 3))


def control(book, now, op, version, reason):
    row = book.versions[version]
    day = str(now.date())
    note = _text(reason)
    if row['retired']:
        raise ValueError('已淘汰版本不能重新启用')
    if op == 'resume' and not row['paused']:
        raise ValueError('只能恢复手动暂停或复核暂停的研究')
    if op not in ('pause', 'retire') and row['engine'] != digest(Path(evo_trials.__file__).read_text('utf8')):
        raise ValueError('旧实现不能再次启用')
    if op in ('limit', 'activate'):
        if day not in book.reports:
            raise ValueError('需先核对当日研究证据')
        check = evo_governance.assess(row, day)
        if (not check['reviewed'] or not row['review'].get('trusted') or row['paused']
                or check['level'] != (5 if op == 'activate' else 4)):
            raise ValueError('独立验证或前序授权不足')
        row['active' if op == 'activate' else 'limited'] = True
    elif op in ('pause', 'resume', 'retire'):
        row.update(paused=op == 'pause', retired=op == 'retire', limited=False, active=False)
    else:
        raise ValueError('未知版本操作')
    result = evo_governance.assess(row, day)
    row.update(level=result['level'], reviewed=result['reviewed'], reason=result['reason'])
    if day in book.reports:
        evolution.recheck(book, book.reports[day], now)
    label = dict(pause='暂停', resume='恢复研究', retire='淘汰', limit='限定研究', activate='正式研究')
    book.save(now, '版本管理', [f"{row['spec']['id']} · {label[op]} · {note}"], version=version)
