"""只读核对题包与答卷。路由仅返回候选顺序，不能执行模型给出的指令。"""
from collections import defaultdict
from hashlib import sha256
import json
from math import isfinite
from statistics import fmean
import time

from .lab import blind, review


def blind_report(root, day, checks):
    ctx = dict(out=root, day=day)
    answers = blind.load(ctx)
    groups = defaultdict(list)
    for row in answers:
        groups[row['case_id']].append(row)
    cases = []
    for date, packet in ctx['archive'].items():
        for template in packet['answers']:
            key = template['case_id']
            replies = groups[key]
            missing = sorted(review.ROLES.keys()-{a['reviewer'] for a in replies})
            outcome = checks.get(key, {})
            end = outcome.get('exit')
            net = None
            if (end and date < end <= day and outcome['date']==date and outcome['horizon']==template['horizon']
                    and outcome['facts']==packet['facts'][key] and outcome['net_pct'] is not None
                    and isfinite(outcome['net_pct'])):
                net = outcome['net_pct']
            cases.append(dict(case_id=key, date=date, horizon=template['horizon'], answers=replies,
                              missing=missing, exit=end, net_pct=net))
    today = [c for c in cases if c['date']==day]
    return dict(total=len(cases), answered=sum(bool(c['answers']) for c in cases),
                missing=sum(len(c['missing']) for c in cases), issues=ctx['blind_issues'],
                received=[k for k in review.ROLES if today and all(k not in c['missing'] for c in today)],
                today=len(today), abstained=sum(a['role']=='analyst' and a['p_net_positive'] is None for a in answers),
                historical=sum(c['date']<blind.START for c in cases), forward=blind._scores(cases))


def score(answer, expected):
    if not isinstance(answer,dict):
        return dict(quality=0, missing=sorted(expected), exact=False)
    correct = [k for k,v in expected.items() if k in answer and type(answer[k]) is type(v) and answer[k]==v]
    extra = answer.keys()-expected.keys()-{'counter'}
    return dict(quality=len(correct)/len(expected), missing=sorted(expected.keys()-answer.keys()),
                mismatched=sorted((answer.keys() & expected.keys())-set(correct)), extra=sorted(extra),
                exact=len(correct)==len(expected) and not extra)


def rank(history, task, versions, minimum):
    """同一任务只认核实的当前版本，按不同试题计分，失败重试不增加样本量。"""
    groups = defaultdict(list)
    for r in history:
        model = r.get('returned')
        if (r['task']==task and model and r.get('version') and versions.get(model)==r['version']
                and r.get('requested', model)==model and r.get('actual_model')==model
                and type(r.get('ms')) is int and r['ms']>=0 and r.get('packet') and not r.get('invalid')):
            groups[model].append(r)
    metrics = []
    for model,rows in groups.items():
        first = {}
        for row in sorted(rows,key=lambda v:v['start']):
            first.setdefault(row['packet'],row)
        quality = fmean(0 if r.get('error') or r.get('abstain') or r.get('exact') is False
                        else r['quality'] for r in first.values())
        costs = [r.get('cost') for r in rows]
        metrics.append(dict(model=model, n=len(first), quality=quality, ms=fmean(r['ms'] for r in rows),
                            failures=sum(bool(r.get('error')) for r in rows),
                            abstained=sum(bool(r.get('abstain')) for r in rows),
                            cost=sum(costs) if all(type(c) is int and c>=0 for c in costs) else None))
    passed = [r for r in metrics if r['n']>=minimum and r['quality']==1 and r['cost'] is not None]
    passed.sort(key=lambda r:(r['failures']/r['n'],r['ms'],r['cost']/r['n']))
    return dict(metrics=metrics, order=[r['model'] for r in passed])


def route(previous, order, versions, packet, task, budget, ceiling, request, expected):
    """在每次试调前预留费用。仅全部独立交卷且通过确定性复核时返回试用顺序。"""
    receipts, seen, reasons = [], set(), []
    spent = 0
    if len(order)<2 or len(set(order))!=len(order):
        reasons.append('独立模型不足')
    for model in order if not reasons else ():
        limit = ceiling.get(model)
        if type(budget) is not int or type(limit) is not int or limit<0 or spent+limit>budget:
            reasons.append('预算不足或费用待核')
            break
        start = time.time_ns()//10**6
        try:
            r = request(model,packet)
        except (OSError,ValueError) as exc:
            reason = '超时' if isinstance(exc,TimeoutError) else '调用失败'
            r = dict(error=reason)
        record = dict(requested=model,packet=packet,task=task,start=start,ms=time.time_ns()//10**6-start,
                      cost=None,returned=None,version=None)
        if not isinstance(r,dict) or not isinstance(r.get('returned'),str):
            reason = r.get('error') if isinstance(r,dict) else None
            reasons.append(reason or '缺返回模型')
            receipts.append(dict(record,error=reasons[-1],**score(None,expected)))
            spent += limit
            if reason:
                continue
            break
        actual = r.get('returned')
        result = score(r.get('answer'),expected)
        row = {**record, **r, **result, 'requested':model, 'start':start, 'ms':record['ms']}
        receipts.append(row)
        before = len(reasons)
        if type(r.get('cost')) is not int or not 0<=r['cost']<=limit:
            reasons.append('费用异常')
            row['invalid'] = True
            spent += r['cost'] if type(r.get('cost')) is int and r['cost']>limit else limit
            break
        spent += r['cost']
        if actual and actual in seen:
            reasons.append('模型重复')
        if (not actual or actual!=model or r.get('actual_model')!=model
                or not r.get('version') or r['version']!=versions.get(model)):
            reasons.append('模型或版本待核')
        if r.get('packet')!=packet or r.get('task')!=task:
            reasons.append('题包或任务不符')
        row['invalid'] = len(reasons)!=before
        if r.get('error') or r.get('abstain'):
            reasons.append('故障或弃评')
        elif not result['exact']:
            reasons.append('与独立复算分歧')
        seen.add(actual)
    return dict(order=list(previous if reasons else order),status='未复核' if reasons else '试用对照通过',
                reasons=reasons,receipts=receipts,committed=spent)


def panel(history, previous, versions, minimum, task, evidence, expected, budget, ceiling, submit,
          reviewer, checks):
    """同题独立试调。每路只读题面，反方在收卷后检查脱敏答卷和独立反例。"""
    ranking = rank(history,task,versions,minimum)
    analysts = [m for m in ranking['order'] if m!=reviewer]
    raw = json.dumps(evidence,ensure_ascii=False,sort_keys=True,allow_nan=False)
    packet = sha256(raw.encode()).hexdigest()

    def send(model, digest):
        return submit(model,task,digest,json.loads(raw))

    trial = route(previous,analysts,versions,packet,task,budget,ceiling,send,expected)
    trial.update(task=task,packet=packet,ranking=ranking,expected=expected)
    rows = trial['receipts']
    identities = {r['actual_model'].strip().casefold() for r in rows if isinstance(r.get('actual_model'), str)}
    sources = set()
    if isinstance(evidence, list):
        for item in evidence:
            if not isinstance(item,dict):
                continue
            origin = item.get('origin') or item.get('source_id') or item.get('source')
            if isinstance(origin,str) and origin.strip():
                sources.add(origin.strip().casefold())
        if not sources:
            trial['reasons'].append('资料来源待核')
    trial['independence'] = dict(models=len(identities), sources=sorted(sources),
                                 source_status='来源待核' if not sources else '同源' if len(sources)==1 else '多来源')
    if len(sources) == 1:
        trial['reasons'].append('同源资料，需另核独立依据')
    if len(rows)!=len(analysts) or len(rows)<2 or any(r.get('invalid') or r.get('error') or r.get('abstain') or
            r['returned']!=model or r['version']!=versions[model] or r['packet']!=packet or r['task']!=task
            or not isinstance(r.get('answer'),dict) or r.get('missing') for model,r in zip(analysts,rows)):
        return trial
    if len(identities)!=len(rows) or any(not _distinct(rows, key) for key in ('response_id','context_id')):
        trial['reasons'].append('分析模型、响应或独立上下文待核')
        trial.update(order=list(previous),status='未复核')
        return trial
    limit = ceiling.get(reviewer)
    if not reviewer or not versions.get(reviewer) or not checks:
        trial['reasons'].append('缺独立反方')
    elif type(limit) is not int or limit<0 or trial['committed']+limit>budget or '费用异常' in trial['reasons']:
        trial['reasons'].append('反方预算不足或费用待核')
    else:
        review = dict(evidence=json.loads(raw),answers=[{k:r['answer'][k] for k in expected if k in r['answer']}
                      if isinstance(r.get('answer'),dict) else None for r in rows])
        key = sha256(json.dumps(review,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        start = time.time_ns()//10**6
        try:
            reply = submit(reviewer,'反方复核',key,review)
        except (OSError,ValueError):
            reply = None
        reply = reply if isinstance(reply,dict) else {}
        trial['review'] = dict(reply,requested=reviewer,start=start,ms=time.time_ns()//10**6-start,
                               **score(reply.get('answer'),checks))
        fee = reply.get('cost')
        trial['committed'] += fee if type(fee) is int and fee>=0 else limit
        if (reply.get('returned')!=reviewer or reply.get('version')!=versions[reviewer] or
                reply.get('actual_model')!=reviewer or reviewer.strip().casefold() in identities or
                any(not _distinct([*rows,reply], key) for key in ('response_id','context_id')) or
                reply.get('task')!='反方复核' or reply.get('packet')!=key or reply.get('abstain') or
                reply.get('error') or type(fee) is not int or not 0<=fee<=limit or not trial['review']['exact']):
            trial['reasons'].append('反方未通过独立复算或身份费用待核')
    if trial['reasons']:
        trial.update(order=list(previous),status='未复核')
    return trial


def _distinct(rows, key):
    values = {r[key].strip() for r in rows if isinstance(r.get(key),str) and r[key].strip()}
    return len(values)==len(rows)
