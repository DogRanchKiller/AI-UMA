"""独立扫描的事前盲审和次日市场计划。授权与风险结论只由调用方提供。"""
import json
import re
from collections import Counter
from datetime import timedelta
from unicodedata import normalize

from . import ai_relay, board, decision_auto, paths, scout_archive as store, scout_eligibility as gate
from .lab.review import ROLES
from .scout_eligibility import _require


def _name(text):
    return normalize('NFKC', text).strip().casefold()


def _strategy(data, code, key, now, *, replay=False):
    at, digest, s = gate._latest(gate._strategy_dir(key), '策略准入凭证', now, replay=replay)
    gate._validate_strategy(s, at)
    _require(s['id'] == key and s['status'] == 'active', '策略未开放、受限或已暂停')
    _require(at <= gate._time(data['at']) and gate._time(s['expires']) > now, '策略凭证晚于封存或已过期')
    stock = data['scan']['universe'][code]
    _require(board.is_main(code) and board.tradable_name(stock['name']) and s['group'] in stock['groups'],
             '不在该策略适用的主板候选组')
    return digest


def _routes(data, grant):
    _require(grant.get('version') == data['version'] and grant.get('allow_cost') is True,
             '缺本版逐股双模型调用及费用授权')
    _require(gate._text(grant, 'study', 'review') and _name(grant['study']) != _name(grant['review']),
             '缺两路不同的已授权模型')
    routes = {'study': grant.get('analyst'), 'review': grant.get('challenger')}
    _require(ROLES.get(routes['study']) == 'analyst' and ROLES.get(routes['review']) == 'challenge',
             '未明确分配研究及反方角色')
    return routes


def _counterquotes(data, code):
    company = data['companies'][code]
    risks = [r['risk'] for r in data['scan']['candidates'] if r['code'] == code]
    return {s for s in [*risks, *company['against'], *company['caution']]
            if s.strip() and s not in ('待复核', '持续性、经营依据及延迟后能否成交待核')}


def _proof(event, reviewer):
    proof = event.get('receipt', {})
    model = event['grant'][event['role']]
    _require(proof.get('reviewer') == reviewer and proof.get('model') == proof.get('returned') == event['model'] == model
             and gate._text(proof, 'actual_model', 'version') and _name(proof['actual_model']) == _name(model),
             '缺实际模型、版本或与授权不符')
    for key in ('response_id', 'context_id'):
        _require(re.fullmatch('[0-9a-f]{64}', proof.get(key, '')), '缺响应或独立上下文凭证')
    return proof


def pair_issue(data, code, history):
    """逐股各一次，无纠正调用。按扫描时段复核中转外层回执，不沿用晚间盲评的 21 点起限。"""
    try:
        events = {r['role']: r for r in history}
        _require(len(history) == 2 and events.keys() == store.ROLES.keys(), '缺唯一的研究及反方双回执')
        study, review = events['study'], events['review']
        _require(all(r['status'] == '已返回' for r in history), '研究或反方失败、过时或引用不符')
        grant = study.get('grant', {})
        routes = _routes(data, grant)
        _require(grant == review.get('grant') and gate._text(grant, 'id', 'certificate'), '双回执策略或授权不一致')
        end = max(gate._time(r['ended']) for r in history)
        _require(_strategy(data, code, grant['id'], end, replay=True) == grant['certificate'],
                 '复核时策略凭证不符')
        a, b = (_proof(events[k], v) for k, v in routes.items())
        _require(all(a[k] != b[k] for k in ('response_id', 'context_id')), '响应或上下文重复')
        left, right = study['answer'], review['answer']
        _require(right['quote'] in _counterquotes(data, code) and _name(left['quote']) != _name(right['quote'])
                 and _name(left['counter']) != _name(right['counter']), '缺独立反方证据或反证重复')
    except gate.BAD as exc:
        return str(exc) if isinstance(exc, gate._Blocked) else '独立复核原件不完整'
    return ''


def _call_pair(data, code, request):
    _require(request, '缺指定的事前策略准入凭证及逐股双模型调用、费用授权')
    _require(request.get('id'), '缺指定的事前策略准入凭证')
    digest = _strategy(data, code, request['id'], store._now())
    routes = _routes(data, request)
    _require(paths.enabled('relay'), '当前实例未启用外部模型')
    _require(_counterquotes(data, code), '封存中缺具体反方证据')
    grant = {k: request[k] for k in ('version', 'id', 'allow_cost', 'analyst', 'challenger', 'study', 'review')}
    grant['certificate'] = digest
    if request.get('policy'):
        raw = (paths.HOME/'scout-approvals/market.json').read_bytes()
        _require(store._digest(raw) == request['policy'], '逐股授权后策略或中转配置已变')
        grant['policy'] = request['policy']
    for role, reviewer in routes.items():
        config = ai_relay.settings(reviewer=reviewer, scout=True) if grant.get('policy') else ai_relay.settings(reviewer=reviewer)
        _require(config['model'] == grant[role], '已配置模型与逐股授权不符')
    day, version = data['day'], data['version']
    for role, reviewer in routes.items():
        current = store.load(day, version)
        start = store._now()
        store._check_time(day, start, 'seal')
        _require(not current['changed'] and _strategy(current, code, grant['id'], start) == digest,
                 '原件或策略已变动')
        event = dict(day=day, version=version, code=code, started=start.isoformat(), role=role, grant=grant)
        status = store._request(current, store.packet(current, code), event, reviewer=reviewer)
        _require(status == '已返回', status)
        _proof(event, reviewer)
        _require(event['answer']['verdict'] == '继续研究', '存在疑点或否决')


def _start(day, stage):
    gate._require_research()
    data = store.first_seal(day)
    _require(data and data.get('independent') is True and 'market' in data, '缺独立扫描首版事前封存')
    report = dict(day=day, version=data['version'], target=data['target'], stage=stage, reasons=[], stocks={})
    return data, report


def _finish(report):
    report['at'] = store._now().isoformat()
    raw = store._encode(report)
    folder = paths.DATA / 'scout' / report['day'] / report['version']
    file = folder / f"{report['stage']}-{store._digest(raw)}.json"
    if not file.exists():
        with file.open('xb') as out:
            out.write(raw)
    return report


def _candidates(data, report):
    result = store.results(data, store._now().date())
    if data['changed'] or result['invalid']:
        report['reasons'].append('原件或回执待核')
        return
    for code, row in data['market'].items():
        gaps = store.packet(data, code)['gaps']
        if row['eligible'] is not True or gaps or not row.get('entry'):
            report['stocks'][code] = dict(status=row['status'] if not row['eligible'] else '待核',
                                          reasons=gaps or row['reasons'] or ['缺一手情景'])
            continue
        item = report['stocks'][code] = dict(status='待核', reasons=[])
        yield code, item, result


def authorize(data, file, log):
    """仅将已授权的市场研究范围绑定到本次首封、具体策略及股票。"""
    raw = (paths.HOME/'scout-approvals/market.json').read_bytes()
    policy = json.loads(raw, object_pairs_hook=gate._unique)
    now = store._now()
    store._check_time(data['day'], now, 'seal')
    _require(not data['changed'] and data['independent'] and policy['allow_cost'] is True,
             '缺独立首封或本次市场研究授权')
    routes = dict(analyst='Birch', challenger='Maple', study=policy['models']['Birch'],
                  review=policy['models']['Maple'], version=data['version'], allow_cost=True, policy=store._digest(raw))
    _routes(data, routes)
    strategies = {}
    issues = Counter()
    for folder in sorted((paths.DATA/'scout-eligibility/strategies').glob('*')):
        try:
            at, _, s = gate._latest(folder, '策略准入凭证', now)
            gate._validate_strategy(s, at)
            _require(s['id'] == folder.name and s['status'] == 'active' and at <= gate._time(data['at'])
                     and gate._time(s['expires']).date().isoformat() >= data['target'], '策略未开放或有效期不符')
            strategies.setdefault(s['group'], []).append(s['id'])
        except gate.BAD:
            issues['策略待核'] += 1
    if not strategies:
        issues['缺覆盖首封和次日的有效策略凭证'] += 1
    grants = {}
    for code, row in data['market'].items():
        if not row['eligible'] or not row.get('entry') or store.packet(data, code)['gaps']:
            issues.update(row['reasons'])
            continue
        ids = [i for group in data['scan']['universe'][code]['groups'] for i in strategies.get(group, [])]
        if not ids or not _counterquotes(data, code):
            issues['无匹配策略' if not ids else '缺具体反方证据'] += 1
            continue
        grants[code] = dict(routes, id=ids[0])
    folder = paths.DATA/'scout'/data['day']/data['version']
    summary = dict(day=data['day'], target=data['target'], version=data['version'], at=now.isoformat(),
                   scanned=len(data['scan']['universe']), candidates=len(data['market']),
                   eligible=sum(row['eligible'] for row in data['market'].values()), strategies=strategies,
                   authorized=len(grants), issues=issues)
    encoded = store._encode(summary)
    (folder/f'authorization-{store._digest(encoded)}.json').write_bytes(encoded)
    log(f"{data['day']} 独立扫描 {summary['scanned']} 只，程序候选 {summary['eligible']} 只，"
        f"有效策略组 {len(strategies)}，授权 {len(grants)} 只，主要缺口 {issues.most_common(4)}")
    file.parent.mkdir(parents=True, exist_ok=True)
    with file.open('xb') as out:
        out.write(store._encode(grants))


def review(day, *, grants=None):
    """grants 按代码提供 version、id、analyst、challenger、study、review 和 allow_cost=True。
    缺授权不读取中转设置。已调用（含失败）不重复收费。
    """
    data, report = _start(day, 'review')
    try:
        store._check_time(day, store._now(), 'seal')
    except ValueError as exc:
        report['reasons'].append(str(exc))
        return _finish(report)
    for code, item, result in _candidates(data, report):
        try:
            if code not in result['states']:
                _call_pair(data, code, (grants or {}).get(code, {}))
                data = store.load(day, data['version'])
                result = store.results(data, store._now().date())
            gate._receipts(data, result, code)
            grant = result['states'][code]['history'][0]['grant']
            _require(_strategy(data, code, grant['id'], store._now()) == grant['certificate'], '策略凭证已变动')
            item.update(status='事前复核通过', id=grant['id'])
        except gate.BAD as exc:
            item['reasons'].append(str(exc) if isinstance(exc, gate._Blocked) else '策略、授权配置或回执待核')
    return _finish(report)


def _market_check(data, code, p, now):
    """以当前卖一和封存情景做一手风险复算。仅市场计划，不读取或分配个人资金。"""
    entry = data['market'][code]['entry']
    at = gate._time(p['minute'])
    _require(at == now.replace(second=0, microsecond=0), '本分钟固定报价尚未到达')
    _, ask, last = gate._quote(data, code, at, now)
    stop = (entry['high'] * 93 + 50) // 100
    target = entry['target']
    upper = round(board.limit_up(data['scan']['universe'][code]['close']) * 100)
    _require(stop < min(last, ask) and max(last, ask) < upper and ask + 1 <= entry['high'],
             '已触及保护价、涨停或计入滑点后超出封存上限')
    fee = 100 + decision_auto.fees((ask + 1) * 100)
    cost = ask * 100 + fee
    gain = (target - 1) * 100 - decision_auto.fees((target - 1) * 100, True) - cost
    loss = cost - (stop - 1) * 100 + decision_auto.fees((stop - 1) * 100, True)
    _require(gain >= loss > 0, '双边费用和滑点后一手盈亏比不足 1∶1')
    until = min(gate._window(now), at + timedelta(minutes=2))
    _require(until >= now + timedelta(minutes=1), '本时段有效窗口不足一分钟')
    basis = (f'卖一 {ask/100:.2f}，保护价 {stop/100:.2f}，双边各计一分滑点及费用。'
             f'一手情景收益 {gain/100:.2f} 元，损失 {loss/100:.2f} 元。T+1 当日不可卖，跳空可能扩大损失。')
    return dict(p, fee=fee, stop=stop, monitor=True, until=until.isoformat(),
                risk=dict(passed=True, reviewer='市场一手风险复算 v1', basis=basis))


def plan(day, *, checks=None, fixed=None):
    """day 为选股日。先返回 drafts；checks 按代码提交本次草稿及经复核的 fee、stop、monitor、until、risk。
    不推定风险通过，不自动覆盖已有计划或撤回记录。
    """
    data, report = _start(day, 'plan')
    drafts = report['drafts'] = {}
    now = store._now()
    try:
        _require(str(now.date()) == data['target'], '仅限封存对应的次交易日')
        gate._window(now)
        _require(not any(gate._plan_dir(data).glob('*.json')), '已有市场计划或撤回记录，需另行复核')
    except gate._Blocked as exc:
        report['reasons'].append(str(exc))
        return _finish(report)
    for code, item, result in _candidates(data, report):
        try:
            gate._receipts(data, result, code)
            history = result['states'][code]['history']
            grant = history[0]['grant']
            p = gate.prepare(day, data['version'], code, grant['id'])['plans'][code]
            _require(p['certificate'] == grant['certificate'], '复核后策略凭证变动')
            entry = data['market'][code]['entry']
            _require(p['price'] <= entry['high'], '卖一超过封存情景上限')
            answers = {e['role']: e['answer'] for e in history}
            p['fit'] = answers['study']['finding'] + '；反证：' + answers['review']['counter']
            drafts[code] = p
        except gate.BAD as exc:
            item['reasons'].append(str(exc) if isinstance(exc, gate._Blocked) else '回执、凭证或分钟行情待核')
    entries = {c: data['market'][c]['entry'] for c in drafts}
    live = checks is None and fixed is not None
    if live:
        checks = {}
    rows = {}
    for rank, code in enumerate(sorted(entries, key=lambda c: (-entries[c]['score'], -entries[c]['ratio'], c)), 1):
        p, entry = drafts[code], entries[code]
        p.update(rank=rank, why=f"封存情景综合分 {entry['score']}，一手盈亏比 {entry['ratio']}，同批 {rank}/{len(entries)}")
        try:
            if live:
                _require(code in fixed, '未绑定首采固定批次')
                grant = result['states'][code]['history'][0]['grant']
                raw = (paths.HOME/'scout-approvals/market.json').read_bytes()
                _require(grant.get('policy') == store._digest(raw) and json.loads(raw)['risk_review'] is True,
                         '缺本版盘中风险复核授权')
                checks[code] = _market_check(data, code, p, now)
            check = (checks or {}).get(code)
            _require(check, '缺本次风险复核、含滑点费用或时限')
            _require(all(check.get(k) == v for k, v in p.items() if k not in ('fee', 'stop', 'monitor', 'until', 'risk')),
                     '复核与当前分钟、策略、回执或顺位不符')
            row = p | {k: check[k] for k in ('fee', 'stop', 'monitor', 'until', 'risk')}
            _require(row['stop'] >= (entry['high'] * 93 + 50) // 100, '保护价低于封存情景')
            _require(row['fee'] >= decision_auto.fees(row['price'] * 100), '费用低于一手买入费用')
            rows[code] = row
        except gate.BAD as exc:
            report['stocks'][code]['reasons'].append(str(exc) if isinstance(exc, gate._Blocked) else '本次风险资料不完整')
    if rows and rows.keys() == checks.keys():
        try:
            report['digest'] = gate.record('plan', dict(day=day, target=data['target'], version=data['version'], plans=rows))
            for code in rows:
                report['stocks'][code]['status'] = '市场计划已登记'
        except gate.BAD as exc:
            report['reasons'].append(str(exc) if isinstance(exc, gate._Blocked) else '市场计划原件无法核实')
    elif checks:
        report['reasons'].append('提交的整批复核未全部通过')
    return _finish(report)
