"""只读核对匿名首卷、实际推理回执和到期结果。代号不代表模型身份。"""
from collections import Counter, defaultdict
from datetime import date, datetime
from hashlib import sha256
from itertools import combinations
import re

from . import bars, paper, paths, research_audit as audit, review_receipts
from .lab import blind, review


def _model_receipt(folder, name, role, answers):
    path = paths.DATA/'ai-runs'/folder.name/f'{name}.receipt.json'
    if not path.is_file():
        return {}, '缺模型调用回执'
    try:
        proof = paper._read(path)
        at = datetime.fromisoformat(proof['at'])
        collected = paper._read(folder/'receipts'/f'{name}.json')
        if (proof['trial'] is not False or not blind._inside(at, folder.name, '21:00', '21:38')
                or at > datetime.fromisoformat(collected['at']) or proof.get('error') or proof.get('timeout')
                or proof.get('reviewer') != name or proof.get('role') != role
                or proof.get('seal_sha256') != collected['seal']
                or proof['input_sha256'] != paper._digest(folder/f'{role}.json')
                or proof['output_sha256'] != collected['answer']):
            return {}, '调用失败、超时或回执与原卷不符'
        info, reason = review_receipts.verify_calls(proof, answers, at)
        if not reason:
            info['started'] = datetime.fromisoformat(proof['calls'][0]['started_at'])
            info['collected'] = datetime.fromisoformat(collected['at'])
            if info['started'] < datetime.fromisoformat(paper._read(folder/'seal.json')['at']):
                reason = '调用早于封包'
        for key in ('cost', 'ms'):
            value = proof.get(key)
            info[key] = value if type(value) is int and value >= 0 else None
        return info, reason
    except blind.ERRORS:
        return {}, '模型调用回执损坏或不完整'


def _batch(folder, packets, gaps):
    stamp = folder.name
    forward = stamp >= blind.START
    slots, replies, calls = {}, {}, {}
    for name, role in review.ROLES.items():
        slot = slots[name] = dict(role=role, received=0, call_matched=False, cost=None, ms=None, issues=[])
        try:
            answers = blind.verified(folder, name, packets[role])
        except blind.ERRORS:
            if not (folder/'answers'/f'{name}.json').is_file():
                slot['issues'].append('缺卷')
            else:
                slot['issues'].append('题号缺失、重复或答卷与回执不符')
            continue
        replies[name] = {r['case_id']: r for r in answers}
        slot['received'] = len(answers)
        if forward and answers:
            info, reason = _model_receipt(folder, name, role, answers)
            calls[name] = info
            slot.update(call_matched=not reason, cost=info.get('cost'), ms=info.get('ms'))
            if reason:
                slot['issues'].append(reason)
    for name, role in review.ROLES.items():
        if role == 'challenge' and slots[name]['call_matched']:
            if any(not slots[k]['call_matched'] or calls[k]['collected'] > calls[name]['started']
                   for k,v in review.ROLES.items() if v == 'analyst'):
                slots[name]['issues'].append('反方调用前未核齐独立答卷')
    for a, b in combinations(calls, 2):
        for key, label in [('model', '请求模型重复'), ('actual_model', '实际模型重复'),
                           ('response_id', '响应凭证重复'), ('context_id', '上下文重复')]:
            if calls[a].get(key, set()) & calls[b].get(key, set()):
                slots[a]['issues'].append(f'与 {b} {label}')
                slots[b]['issues'].append(f'与 {a} {label}')
    for name, slot in slots.items():
        if slot['issues']:
            gaps.append(f"{stamp} {name} {'，'.join(slot['issues'])}")
    return slots, replies


_LABELS = {**blind.FIELDS, 'r5': '5日涨幅', 'r20': '20日涨幅', 'r60': '60日涨幅',
           'gap_ma60': '距60日线', 'gap_high20': '距20日高点', 'gap_low20': '距20日低点',
           'atr_pct': '波动幅度', 'is_limit': '涨停状态'}


def _original(citation, documents, sealed_at):
    """只沿封存题面的转载关系追到原文。主张及正反方向取自原件标注，不采信答卷自报。"""
    try:
        key, claim = citation['source'], citation['claim']
        if not isinstance(claim, str) or not claim.strip():
            return None
        seen = set()
        while isinstance(key, str) and key.strip() and key not in seen:
            seen.add(key)
            doc = documents[key]
            at = datetime.fromisoformat(doc['at'])
            if at > sealed_at:
                return None
            if doc['origin'] != key:
                key, sealed_at = doc['origin'], at
                continue
            text = doc['text']
            annotation = doc['claims'][claim]
            quote, stance = annotation['quote'], annotation['stance']
            if (not isinstance(text, str) or not isinstance(quote, str) or not quote.strip() or quote not in text
                    or stance not in ('support', 'counter')):
                return None
            # 同一原文的不同镜像只算一份。原文、链接和内部编号都不进入网页。
            digest = sha256(''.join(text.split()).encode()).digest()
            return ('document', claim), digest, stance, quote
    except (KeyError, TypeError, ValueError, AttributeError):
        return None


def _check(answers, facts, documents, sealed_at):
    reasons = []
    votes = []
    refs = Counter()
    evidence = []
    unknown = 0
    for answer in answers:
        name = answer['reviewer']
        if answer['role'] == 'analyst':
            if answer['p_net_positive'] is None:
                reasons.append(f'{name} 弃评')
            else:
                votes.append(answer['p_net_positive'])
        lines = audit.sentences(answer, facts)
        cited = Counter(r['status'] for line in lines for r in line['refs'])
        refs.update(cited)
        for line in lines:
            for ref in line['refs']:
                if ref['status'] == '一致':
                    evidence.append((ref['field'], 'bars', 'support'))
                elif ref['status'] != '事实错误':
                    unknown += 1
        citations = answer.get('citations', [])
        if not isinstance(citations, list):
            citations = [None]
        quotes = set()
        for citation in citations:
            original = _original(citation, documents, sealed_at)
            if original:
                claim, digest, stance, quote = original
                evidence.append((claim, digest, stance))
                quotes.add(quote.strip())
            else:
                unknown += 1
                reasons.append(f'{name} 原文未核')
        # 可追到原文的引用不等于整段推断已核。只认与封存摘录相符的分句。
        statements = [line for line in lines if line['section'] == 'evidence']
        linked = any(line['text'].strip() in quotes for line in statements)
        unknown += sum(not line['refs'] and line['text'].strip() not in quotes for line in statements)
        if cited['事实错误']:
            reasons.append(f'{name} 引用错误')
        if cited['缺证'] or not (linked or any(r['status'] == '一致' for line in statements for r in line['refs'])):
            reasons.append(f'{name} 依据不足')
    for a, b in combinations(answers, 2):
        if all(a[k].strip() == b[k].strip() for k in ('evidence', 'risk', 'invalidate')):
            reasons.append(f"{a['reviewer']} 与 {b['reviewer']} 答卷内容重复")
    if votes and min(votes) < .5 < max(votes):
        reasons.append('方向分歧，需复核')
    return list(dict.fromkeys(reasons)), refs, evidence, unknown


def _coverage(cases):
    # 同一股票、日期的同一事实在不同期限的题上也只算一次。各指标共用本机行情来源。
    claims = defaultdict(lambda: defaultdict(set))
    roots = set()
    matched = unknown = 0
    for c in cases:
        unknown += c['unknown']
        for claim, origin, stance in c['evidence']:
            if origin == 'bars' and not c['verified']:
                unknown += 1
                continue
            key = (c['date'], c['code'], claim)
            claims[key][origin].add(stance)
            roots.add(origin)
            matched += 1
    single, confirmed, challenged = [], [], []
    for i, ((_, _, claim), sources) in enumerate(claims.items(), 1):
        label = _LABELS.get(claim, f'原文主张{i}')
        if isinstance(claim, tuple):
            label = {'签署': '合同签署', '交货': '交货安排', '回款': '回款情况', '履约': '履约情况',
                     '金额': '合同金额', '订单': '订单情况'}.get(claim[1], label)
        if any('counter' in stances for stances in sources.values()):
            challenged.append(label)
        elif len(sources) == 1:
            single.append(label)
        else:
            confirmed.append(label)
    unique = sum(map(len, claims.values()))
    return dict(origins=len(roots), documents=len(roots-{'bars'}), claims=len(claims),
                traced=matched, unique=unique, duplicates=matched-unique, unknown=unknown,
                single=single, confirmed=confirmed, challenged=challenged)


def build(day: str) -> dict:
    day = date.fromisoformat(day).isoformat()
    root = paths.DATA/'research/model-lab/blind'
    rows, gaps, batches, cases = [], [], [], []
    days = audit.sessions(blind.START, day)
    cutoff = days[119] if len(days) > 120 else day
    if cutoff < day:
        gaps.append(f'{cutoff} 之后为留验段，未展开')
    for folder in sorted(root.glob('????-??-??')):
        stamp = folder.name
        if stamp > cutoff or not re.fullmatch(r'\d{4}-\d\d-\d\d', stamp):
            continue
        forward = stamp >= blind.START
        try:
            packets = blind.packets(folder)
            packet = packets['analyst']
            seal = paper._read(folder/'seal.json') if forward else {}
            documents = packet.get('sources', {})
            if not isinstance(documents, dict) or documents != packets['challenge'].get('sources', {}):
                documents = {}
                gaps.append(f'{stamp} 两类题包的来源清单不符，原文引用未核')
            for key, facts in packet['facts'].items():
                audit.check_facts(facts, packets['challenge']['facts'][key])
        except blind.ERRORS:
            gaps.append(f'{stamp} 题面或封存未通过核验')
            continue
        slots, replies = _batch(folder, packets, gaps)
        n = len(packet['answers'])
        missing = sorted(review.ROLES.keys() - replies.keys())
        batch = dict(day=stamp, forward=forward, tasks=n, slots=slots, missing=n*len(missing),
                     distinct=bool(forward and n and all(not s['issues'] for s in slots.values())),
                     received=sum(s['received'] > 0 for s in slots.values()),
                     calls=sum(s['call_matched'] for s in slots.values()))
        batches.append(batch)
        if not forward:
            continue
        for item in packet['answers']:
            key = item['case_id']
            answers = [values[key] for values in replies.values()]
            facts = packet['facts'][key]
            reasons, refs, evidence, unknown = _check(answers, facts, documents.get(key, {}),
                                                       datetime.fromisoformat(seal['at']))
            if missing:
                reasons.append('缺有效卷 ' + '、'.join(missing))
            if not batch['distinct']:
                reasons.append('模型独立性未核')
            cases.append(dict(date=stamp, code=seal['cases'][key]['code'], horizon=item['horizon'], case_id=key,
                              answers=answers, missing=missing, facts=facts, verified=False, net_pct=None,
                              status='日线待核', reasons=reasons, refs=dict(refs), evidence=evidence, unknown=unknown))
    today = next((b for b in batches if b['day'] == day), None)
    if not today:
        gaps.append(f'{day} 无可核题包，历史收卷不替代当日研究')
    elif not today['tasks']:
        gaps.append(f'{day} 题包为空')

    # 从截断日线复算，避免使用最新报告中晚于查询日的结果。
    if cases:
        try:
            frame = bars.load(paths.DATA/'bars.csv.gz')
            frame = frame.loc[frame.date.str.fullmatch(r'\d{4}-\d\d-\d\d', na=False) & (frame.date <= cutoff)]
            if frame.empty:
                raise ValueError('无日线')
            end = frame.date.max()
            if end < cutoff:
                gaps.append(f'日线仅至 {end}，后续结果待核')
            issues = []
            audit._labels(frame, paths.DATA, audit.sessions(frame.date.min(), end), cases, issues)
            if issues:
                gaps.append(f'{len(issues)} 项题面与日线未核实')
        except blind.ERRORS:
            gaps.append('日线复算未完成，暂停评分')
            for c in cases:
                c.update(verified=False, net_pct=None, status='日线待核')
    scores = blind._scores(cases)
    scored = sum(x['n'] for x in scores.values())
    history = sum(b['tasks'] for b in batches if not b['forward'])
    missing = sum(b['missing'] for b in batches if b['forward'])
    calls = sum(b['calls'] for b in batches)
    current = [c for c in cases if c['date'] == day]
    coverage = _coverage(current)
    disputed = {(c['date'], c['code'], claim) for c in cases for claim, _, stance in c['evidence']
                if stance == 'counter'}
    for c in cases:
        c['coverage'] = _coverage([c])
        if any((c['date'], c['code'], claim) in disputed for claim, _, _ in c['evidence']):
            c['reasons'].append('出现反证，暂停相关判断并重评')
        if c['coverage']['unknown']:
            c['reasons'].append(f"{c['coverage']['unknown']} 处未核")
    independent = bool(today and today['distinct'] and not any(
        '答卷内容重复' in reason for c in current for reason in c['reasons']))
    ready = sum(c['verified'] and not c['reasons'] for c in current)
    state = '回执显示三路模型和上下文不同' if independent else '模型独立性待核'
    if not current:
        scope = '当日证据覆盖未知'
    else:
        scope = (f"当日可追溯 {coverage['origins']} 个来源，{coverage['claims']} 项主张，"
                 f"其中单一来源 {len(coverage['single'])} 项，存在反证 {len(coverage['challenged'])} 项")
        if not coverage['claims'] or coverage['single'] or coverage['unknown']:
            gaps.append('当日单源或无法追本的主张缺少独立佐证，暂缓依赖这些主张的判断。')
        if coverage['challenged']:
            gaps.append('当日出现反证，需重评相关主张，模型一致也不能消除冲突。')
        if not coverage['documents']:
            gaps.append('当日没有可追溯的公告原文引用，公告及转载关系未核。')
        rows.append(dict(title='当日事实来源与覆盖', detail=(
            f"{scope}。可追溯引用 {coverage['traced']} 处，按来源和主张合并 {coverage['duplicates']} 处重复，"
            f"保留 {coverage['unique']} 组。未核 {coverage['unknown']} 处。"
            '同一股票各期限共用日线，衍生指标只算一个行情来源。原文按封存记录追溯，未核内容不作佐证。')))
    review_state = f'当日 {ready}/{len(current)} 题通过答卷与回执检查' if current else '当日无题可核'
    rows.append(dict(title='分工与资格', detail='普通核算由程序复算。重要研究由 Birch、Cedar 各自分析，Maple 查反证，不投方向票。'
                     f'{review_state}。模型分工独立性和事实来源分开核验。匿名成绩不用于品牌排名。'))
    if today and today['forward'] and today['tasks']:
        for name, slot in today['slots'].items():
            cost = '待核' if slot['cost'] is None else f"{slot['cost']} 分"
            elapsed = '待核' if slot['ms'] is None else f"{slot['ms']} 毫秒"
            slot_state = '，'.join(slot['issues']) or '调用回执已匹配'
            rows.append(dict(title=f"{name} · {'分析' if slot['role']=='analyst' else '反方'}",
                             detail=f"限时收卷 {slot['received']}/{today['tasks']} 题，{slot_state}。费用{cost}，耗时{elapsed}。"))
    if cases:
        if current and not independent:
            gaps.append('当日独立研究凭证不足，暂缓依赖三方审核的决策')
        if any(x['n'] < 20 for x in scores.values()):
            gaps.append('各期限分别要求至少 20 道不重叠到期题，未达标期限不判效果')
    for c in reversed(cases):
        reason = '，'.join(c['reasons']) or ('回执与引用检查通过' if c['verified'] else '题面待核')
        cov = c['coverage']
        labels = '。'.join(text+'为'+'、'.join(cov[key]) for text, key in (
            ('单一来源主张', 'single'), ('多份原文支持的主张', 'confirmed'), ('存在反证的主张', 'challenged')) if cov[key])
        rows.append(dict(title=f"{c['date']} · {c['horizon']} 日盲评",
                         detail=f"{c['status']}。{cov['traced']} 处可追溯引用合并为 {cov['unique']} 组，"
                                f"来自 {cov['origins']} 个来源。{labels or '暂无可追溯主张'}。{reason}。"))
    rows.append(dict(title='历史回看', detail=f"{history} 题，缺 {sum(b['missing'] for b in batches if not b['forward'])} 份逐题答复，不计前向成绩。"))
    collection = (f"当日收卷 {today['received']}/3，完整调用凭证 {today['calls']}/3"
                  if today and today['forward'] and today['tasks'] else '当日无可核前向题')
    return dict(summary=f'{collection}，前向 {len(cases)} 题，缺 {missing} 份逐题答复，匿名可评分 {scored} 题。'
                        f'累计匹配调用回执 {calls} 份，{state}。{scope}。',
                rows=rows, gaps=gaps, sources=['data/research/model-lab/blind/ 按日题包、原卷与限时回执',
                    'data/ai-runs/ 按日正式推理回执', 'data/bars.csv.gz 与 data/daily/ 截止日行情'],
                batches=batches, forward=scores, historical=history, independent=independent, reviewed=ready,
                coverage=coverage if current else None,
                cases=[{k:c[k] for k in ('date','horizon','verified','status','reasons','refs','coverage')} for c in cases])
