"""统一版晚间健康中心。只复核当天原件，不写账、不修复、不登记正式合格日。"""
from collections import defaultdict

from deploy import hk_probe, hk_schedule, observer
from . import automation, day_status, evo_store, paths, review_receipts, session_review


def _session(day, slots, now):
    folder = paths.DATA/'session-review'/day
    inputs, gaps, counts = {}, defaultdict(list), {}
    morning = {}
    for hm in slots['session-review']:
        key = hm.replace(':','')
        row = automation._read(folder/'inputs'/f'{key}.json')
        try:
            at = hk_probe.stamp(row['at'])
            if (row['day'] != day or row['slot'] != hm or str(at.date()) != day
                    or at.strftime('%H:%M') < hm or at > now):
                raise ValueError
            funds = row if 'flow' in row or '新浪资金待核' in row.get('gaps',[]) else None
            inputs[key] = (at,evo_store.digest(row),funds)
            if hm == '08:05':
                morning = row.get('study') or {}
        except (ValueError,KeyError,TypeError,AttributeError):
            gaps['研究输入'].append(hm)
    # 原档可与后续引用对齐，不代表当中的模型身份和费用也有证明。
    call = morning.get('receipt') or {}
    if not (morning.get('status') in ('独立研究','无合适机会') and morning.get('packet',{}).get('day') == day
            and call.get('model') == review_receipts.RESEARCH_MODELS['Cedar']
            and call.get('reviewer') == 'Cedar' and call.get('reasoning_effort') == 'high'
            and review_receipts.plan_verified(call)):
        gaps['盘前研究回执'].append('08:05')
    counts['研究输入'] = len(inputs)
    directory = paths.DATA/'minute'/day
    comparable = fixed = rotating = 0
    universe = previous = None
    for hm in slots['capture']:
        key = hm.replace(':','')
        row = automation._read(folder/f'{key}.json')
        try:
            at = hk_probe.stamp(row['at'])
            if at.strftime('%Y-%m-%d %H:%M') != day+' '+hm or at > now:
                raise ValueError
            quotes, tiers, conflicts = session_review._minute_quotes(directory,hm,at)
        except (OSError,ValueError,KeyError,TypeError,AttributeError,IndexError):
            previous = None
            gaps['报价时点或原件'].append(hm)
            gaps['盘中复评'].append(hm)
            continue
        # 与原复评共用同一秒的可见性、冲突和计划过滤，不能以轮巡补固定。
        n = sum(q['tier']=='slots' for q in quotes.values())
        m = len(quotes)-n
        fixed += n > 0
        rotating += m > 0
        if not n:
            gaps['固定报价'].append(hm)
        try:
            layers = row['layers']
            if not m and (tiers['radar'] or layers['radar']['expected']):
                gaps['轮巡报价'].append(hm)
            if universe is None:
                prior, version, universe = session_review._universe(paths.DATA,at)
            refs, funds = {}, None
            for name,(received,digest,batch) in sorted(inputs.items()):
                if received <= at:
                    refs[name] = digest
                    if batch is not None:
                        funds = batch
            snapshot = session_review._flow_snapshot(quotes,at,funds)
            flow = snapshot['flow']
            coverage = session_review._coverage(dict(snapshot,quotes=quotes,tiers=tiers,conflicts=conflicts),
                                                 row['focus'],row['holdings'],hm)
            expected = dict(day=day,prior=prior,version=version,universe=len(universe),refs=refs,layers=coverage,
                            covered=len(quotes.keys() & universe.keys()),flow_count=len(flow),
                            flow_zero=sum(v==0 for v in flow.values()),
                            **{k:snapshot[k] for k in ('flow_status','flow_rows','source','flow_at')})
            stamp = row.pop('id')
            if (stamp != evo_store.digest(row) or not refs or not expected['covered']
                    or any(row[k]!=v for k,v in expected.items())
                    or previous and hm not in ('09:30','13:00') and row['previous']!=previous):
                raise ValueError
            previous = stamp
            comparable += bool(flow)
        except (OSError,ValueError,KeyError,TypeError,AttributeError,ZeroDivisionError):
            previous = None
            gaps['盘中复评'].append(hm)
    counts.update(固定报价=fixed,轮巡报价=rotating,
                  盘中复评=len(slots['capture'])-len(gaps['盘中复评']),可比资金档=comparable)
    return counts, {k:v for k,v in gaps.items() if v}


def inspect(now, plan, records, checks):
    day = str(now.date())
    folder = paths.DATA/'automation'/day
    schedule = hk_schedule.coverage(now.date(),unified=True)
    slots, tasks = defaultdict(list), {}
    for event in schedule['events']:
        job, hm = event['job'], event['at']
        slots[job].append(hm)
        if event['mode'] not in ('tick','guard'):
            continue
        task = tasks.setdefault(job,dict(ok=0,failed=[],missing=[]))
        receipt = automation._read(folder/(hm.replace(':','')+'-'+job+'.json'))
        try:
            start, end = hk_probe.stamp(receipt['start']), hk_probe.stamp(receipt['end'])
            if (receipt['job'] != job or start.strftime('%Y-%m-%d %H:%M') != day+' '+hm
                    or not start <= end <= now or type(receipt['code']) is not int):
                raise ValueError
            if receipt['code'] == 0:
                task['ok'] += 1
            else:
                task['failed'].append(hm)
        except (ValueError,KeyError,TypeError):
            task['missing'].append(hm)
    products = {k:dict(due=due, at=records[k][1] if k in records else None, ok=checks.get(k) is True)
                for k,due in plan.items()}
    missing = [observer.LABELS[k] for k in checks.keys() | plan.keys() if checks.get(k) is not True]
    # 重试档按批保留失败，独立分钟与值守不能用另一分钟的成功替代。
    for job, task in tasks.items():
        if task['missing'] or not task['ok'] or (job in ('capture','guard') and task['failed']):
            missing.append(job+' 任务回执')
    counts, gaps = _session(day,slots,now)
    missing.extend(gaps)
    recovery = {}
    for hm in slots['recover']:
        receipt = automation._read(folder/(hm.replace(':','')+'-recover.json'))
        try:
            start, end = hk_probe.stamp(receipt['start']), hk_probe.stamp(receipt['end'])
            before, after = receipt['before'], receipt['after']
            pending = [k for k,(ok,_) in after.items() if not ok]
            if start.hour*60+start.minute in hk_schedule.LATE_RECOVERY[1:] and receipt.get('report_pending') != []:
                pending.append('report')
            finished = (receipt['day'] == day and start.strftime('%Y-%m-%d %H:%M') == day+' '+hm
                        and start <= end <= now and isinstance(receipt['steps'],dict)
                        and {'bars','paper','d1','feed','wealth'} <= before.keys() == after.keys()
                        and all(type(ok) is bool for checks_at in (before,after) for ok,_ in checks_at.values())
                        and receipt['pending'] == pending)
        except (KeyError,ValueError,TypeError,AttributeError):
            finished = False
        recovery[hm] = dict(finished=finished, pending=receipt.get('pending'), steps=receipt.get('steps',{}))
        if not finished:
            missing.append(hm+' 恢复回执')
    # 早档的失败保留；只由本次原件重核决定是否恢复，不能沿用“执行完成”。
    prior = []
    for hm in slots['inspect']:
        if hm >= now.strftime('%H:%M'):
            break
        saved = automation._read(folder/(hm.replace(':','')+'-inspect.json'))
        if (not str(saved.get('at','')).startswith(day+'T'+hm+':') or not saved.get('checks')
                or saved.get('resources_only') or saved['checks'].get(observer.LABELS['switches']) is not True):
            missing.append(hm+' 巡检或必要开关')
        prior.extend(saved.get('health',{}).get('missing',[]))
    state = day_status.inspect(day,now=now)
    business = state['checks']
    if not hk_probe.consistent_report(state,day):
        missing.append('日终核对缺项或矛盾')
    missing.extend(hk_probe.UNIFIED_CHECKS-business.keys())
    missing.extend(k for k,row in business.items() if row['ok'] is not True)
    strategy = state['extras']
    if strategy.get('当日实验已核') is not True:
        missing.append('策略进化')
    final = now.strftime('%H:%M') == '23:50'
    status = '有缺口' if missing else '机器复核通过，正式资格待核' if final else '待终检'
    return dict(day=day,status=status,final=final,expected=schedule['counts'],tasks=tasks,products=products,
                originals=counts,gaps=gaps,business=business,minute=state['minute'],
                strategy={k:strategy.get(k) for k in ('当日实验已接续','当日实验已核','当日实验输入缺口','策略进化','R21')},
                recovery=recovery,missing=sorted(set(missing)),recovered=sorted(set(prior)-set(missing)),
                manual=['正式版本与切换日','本人微信实收','本人阅读','Safari 真机','关机独立运行'])
