"""对同版深研原件独立作答。保留分歧，研究意见不能替代成交条件。"""
from datetime import datetime, timezone, timedelta

from . import active_research, ai_relay, evo_store, review_receipts
from .lab.review import ROLES


CHALLENGE = active_research.REVIEW + '''
先按以上要求独立给出完整研究，再站在反方逐股找最强反证。除上述字段外，在同一 JSON 对象中另加 checks。
checks 是每只股票完整代码到对象的映射，不得遗漏。每项包含 verdict（只能填「保留观察」「存疑」「否决」）、
against（带事实的反证）、invalidation（放弃条件）、refs（用到的该股原始字段名数组，如 ["minute"]，不含 profile）。'''
BJ = timezone(timedelta(hours=8))


def consult(packet, calls, save, ask=None, *, screens=()):
    ask = ask or ai_relay.ask_decision
    stocks = packet['stocks']
    for name, role in ROLES.items():
        prompt = CHALLENGE if role == 'challenge' else active_research.REVIEW
        call = calls[name] = dict(role=role, started_at=datetime.now(BJ).isoformat(), status='请求结果待核',
                                  packet_digest=evo_store.digest(packet))
        save()
        try:
            answer = ask(name, prompt, packet, receipt=call)
            call['answer'] = answer
            active_research.validate_review(answer, stocks)
            if role == 'challenge':
                checks = answer['checks']
                if not isinstance(checks, dict) or checks.keys() != stocks.keys():
                    raise ValueError('反方未覆盖全批')
                for code, item in checks.items():
                    if (item['verdict'] not in ('保留观察','存疑','否决')
                            or not all(isinstance(item[k], str) and item[k].strip() for k in ('against','invalidation'))
                            or not isinstance(item['refs'], list) or not item['refs']
                            or not set(item['refs']) <= stocks[code].keys() - {'profile'}):
                        raise ValueError('反证或引用不完整')
            call['status'] = '已答'
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            call['status'] = ('答卷无效' if 'answer' in call else '请求结果待核' if isinstance(exc,OSError)
                              or '超时' in str(exc) else '调用失败')
            call['error'] = type(exc).__name__
            if isinstance(exc, ValueError) and str(exc).startswith('AI 中转 HTTP '):
                call['http'] = str(exc).partition('HTTP ')[2][:3]
        save()
    return combine(packet, calls, screens=screens)


def combine(packet, calls, *, screens=()):
    accepted = {k:v['answer'] for k,v in calls.items() if v['status']=='已答'}
    ranks = {k:{r['code']:dict(r, rank=i) for i,r in enumerate(a['ranked'],1)}
             for k,a in accepted.items() if 'ranked' in a}
    checks = accepted.get('Maple',{}).get('checks',{})
    digest = evo_store.digest(packet)
    issues = review_receipts.research_issues(calls, digest, screens)
    complete = len(ranks)==3 and checks.keys()==packet['stocks'].keys()
    if not complete:
        issues.append('三路独立分析或反方逐股答卷不全')
    verified = not issues
    status = ('研究失败' if not ranks else '缺答降级' if not complete else
              '三方已答，回执待核' if not verified else '三方回执已核')
    decisions, ranked, excluded = {}, [], {}
    for code in packet['stocks']:
        opinions = {k:r.get(code) or dict(reason=accepted[k]['excluded'][code]) for k,r in ranks.items()}
        picks = [v for v in opinions.values() if 'rank' in v]
        challenge = checks.get(code)
        if not picks:
            reason = '研究员未提名' if ranks else '研究员缺答'
        elif challenge and challenge['verdict']=='否决':
            reason = '反方否决，仅保留研究记录'
        elif len(picks)<len(ranks):
            reason = '提名分歧，暂不采纳'
        elif not complete:
            reason = '缺答，仅保留观察'
        elif challenge['verdict']=='存疑':
            reason = '反方存疑，等待补证'
        elif max(p['low'] for p in picks)>min(p['high'] for p in picks):
            reason = '观察区间无交集，暂不采纳'
        else:
            reason = '共同提名，取区间交集' + ('，回执待核' if not verified else '')
            ranked.append(dict(code=code, low=max(p['low'] for p in picks), high=min(p['high'] for p in picks),
                               reason='；'.join(p['reason'] for p in picks), against=challenge['against'],
                               invalidation='；'.join(p['invalidation'] for p in [*picks,challenge]),
                               refs=sorted(set().union(*(p['refs'] for p in [*picks,challenge]))-{'profile'}),
                               rank_sum=sum(p['rank'] for p in picks)))
        decisions[code] = dict(reason=reason, opinions=opinions, challenge=challenge)
        excluded[code] = reason
    ranked.sort(key=lambda r:r['rank_sum'])
    for row in ranked:
        del excluded[row['code']]
    costs = [c.get('cost_fen') for c in calls.values()]
    cost = sum(costs) if len(costs)==3 and all(type(v) is int and v>=0 for v in costs) else None
    panel = dict(version=packet['version'], cutoff=packet['cutoff'], digest=digest, issues=issues, cost_fen=cost,
                 status=status, verified=verified, decisions=decisions, calls=calls)
    panel['id'] = evo_store.digest(panel)
    empty = ('无合适机会' if verified and all(accepted[k].get('empty')=='无合适机会' for k in ranks) else '缺资料')
    return panel, dict(reason=status+'。三路共同提名按名次之和排序，反方存疑或否决不纳入。', ranked=ranked,
                       excluded=excluded, empty=empty)
