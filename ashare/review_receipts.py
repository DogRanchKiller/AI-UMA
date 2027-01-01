"""盲评调用凭证。只采信服务响应外层元数据，不从答卷、代号或本地任务号推断身份。"""
from datetime import datetime
from hashlib import sha256
from time import monotonic_ns


RESEARCH_MODELS = {'Birch':'gemini-4-neon', 'Cedar':'gpt-6.3-astra', 'Maple':'claude-opus-5-6'}


def plan_verified(call):
    return (call.get('model') == call.get('actual_model') == call.get('returned') and bool(call.get('model'))
            and all(call.get(k) for k in ('response_id','context_id','version'))
            and type(call.get('cost_fen')) is int and call['cost_fen'] >= 0)


def screen_verified(call):
    return (plan_verified(call) and call['model'] == RESEARCH_MODELS['Cedar'] and bool(call.get('answer'))
            and call.get('reasoning_effort') == 'high' and call.get('reviewer') == 'Cedar'
            and call.get('scope') == 'decision' and all(call.get('trace',{}).get(k)
                                                       for k in ('request_sha256','response_sha256')))


def research_issues(calls, digest, screens=()):
    """核对深研外层回执；正式探针也从原件重算，不信任已保存的 verified。"""
    if calls.keys() != RESEARCH_MODELS.keys() or any(c.get('status') != '已答' for c in calls.values()):
        return ['缺答']
    issues = []
    if any(not screen_verified(c) for c in screens):
        issues.append('初研模型、上下文或费用待核')
    for name, model in RESEARCH_MODELS.items():
        call = calls[name]
        if (not all(call.get(k) == model for k in ('actual_model','model','returned'))
                or call.get('reviewer') != name or call.get('reasoning_effort') != 'high'
                or call.get('scope') != 'decision' or not (call.get('version') or '').strip()):
            issues.append(name+' 实际模型或版本待核')
        if not digest or call.get('packet_digest') != digest or not all(
                call.get('trace', {}).get(k) for k in ('request_sha256','response_sha256')):
            issues.append(name+' 同版请求或响应待核')
        if type(call.get('cost_fen')) is not int or call['cost_fen'] < 0:
            issues.append(name+' 费用待核')
    for key, label in (('response_id','响应'),('context_id','独立上下文')):
        ids = {c[key] for c in calls.values() if c.get(key)}
        if len(ids) != 3:
            issues.append(label+'凭证缺失或重复')
        screen_ids = {c[key] for c in screens if c.get(key)}
        if len(screen_ids) != len(screens):
            issues.append('初研批次'+label+'凭证缺失或重复')
        if ids & screen_ids:
            issues.append('发现与深研复用'+label+'凭证')
    return issues


def ask_logged(instruction, packet, receipt):
    """每日单路研究沿用盲评的外层响应取证，失败也保留已取得的凭证。"""
    from . import ai_relay
    started = monotonic_ns()
    try:
        return ai_relay._ask(instruction, packet, timeout=240, receipt=receipt)
    finally:
        receipt['ms'] = (monotonic_ns() - started) // 1_000_000
        receipt['cost'] = receipt.get('cost_fen')


def record_response(receipt, result, *, secret=None):
    if not isinstance(result, dict):
        raise ValueError('模型响应须为 JSON 对象')

    def text(field):
        value = result.get(field)
        if not isinstance(value, str) or (secret and secret in value):
            return ''
        return value.strip()

    receipt.update(returned=text('model'), actual_model=text('actual_model'),
                   version=text('model_version') or text('modelVersion'))
    for field, key in (('id', 'response_id'), ('context_id', 'context_id')):
        value = text(field)
        if value:
            receipt[key] = sha256(value.encode()).hexdigest()

    # 仅记录有明确单位的金额。通用 cost 没有币种，不能折算为人民币分。
    usage = result.get('usage')
    if isinstance(usage, dict):
        for key in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cost_fen'):
            value = usage.get(key)
            if type(value) is int and value >= 0:
                receipt[key] = value


def accepted(calls, rows):
    """保留最终调用身份，耗时与费用合计包含本轮结构纠正。"""
    evidence = dict(calls[-1], calls=calls, ms=sum(c['ms'] for c in calls),
                    quality=dict(accepted_rows=len(rows), corrected=len(calls) > 1,
                                 estimates=sum(r['p_net_positive'] is not None for r in rows)))
    for key in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cost_fen'):
        evidence[key] = sum(c[key] for c in calls) if all(key in c for c in calls) else None
    evidence['cost'] = evidence.pop('cost_fen')
    return evidence


def verify_calls(proof, rows, at):
    """全部尝试参与跨角色查重。只在本角色的明细、身份和汇总均相符时计一份完整凭证。"""
    ids = {key:set() for key in ('model', 'actual_model', 'response_id', 'context_id')}
    calls = proof.get('calls')
    if not isinstance(calls, list) or len(calls) not in (1, 2):
        return ids, '缺完整调用明细'
    reason = ''
    for entry in [proof, *calls]:
        for key, values in ids.items():
            value = entry.get(key, '').strip()
            if value:
                values.add(value.casefold() if key in ('model', 'actual_model') else value)
        if not all(entry.get(k, '').strip() for k in ('model', 'returned', 'actual_model', 'version', 'response_id')):
            reason = '缺实际模型、版本或响应凭证'
        elif not entry.get('context_id', '').strip():
            reason = '缺独立上下文凭证'
        elif entry['model'] != entry['returned']:
            reason = '请求与返回模型待核'
    if reason:
        return ids, reason
    start = at.replace(hour=21, minute=0, second=0, microsecond=0)
    for attempt, call in enumerate(calls, 1):
        when = datetime.fromisoformat(call['started_at'])
        if (type(call['attempt']) is not int or call['attempt'] != attempt or not start <= when <= at
                or call.get('error') or call.get('timeout') or type(call['ms']) is not int or call['ms'] < 0):
            return ids, '调用顺序、时间或状态不符'
        start = when
        for key in ('prompt_tokens', 'completion_tokens', 'total_tokens', 'cost_fen'):
            if key in call and (type(call[key]) is not int or call[key] < 0):
                return ids, '调用用量或费用不符'
    if len(ids['model']) != 1 or len(ids['actual_model']) != 1 or any(c['version'] != proof['version'] for c in calls):
        return ids, '调用期间模型或版本变化'
    if len(ids['response_id']) < len(calls):
        return ids, '纠正调用响应凭证重复'
    summary = accepted(calls, rows)
    if any(summary[key] != proof.get(key) for key in ('attempt', 'started_at', 'model', 'returned', 'actual_model',
            'response_id', 'context_id', 'quality', 'ms', 'cost', 'prompt_tokens', 'completion_tokens', 'total_tokens')):
        return ids, '逐次调用与最终回执不一致'
    return ids, ''
