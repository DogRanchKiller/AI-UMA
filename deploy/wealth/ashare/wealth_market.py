"""W02 只读联验。沿用采集前锁定的名单、轮巡顺序与报价校验，不以日档修补分钟档。"""
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json

from . import finance_intraday, finance_window, minute, radar


def quote(sample, scheduled, previous=None, adjacent=False):
    """仅向下游交付当档可核值，异常返回原因，禁止沿用上次成交价。"""
    row = finance_intraday._quote(sample, scheduled)
    if row is None:
        return None, ['缺报价' if sample is None else '非白名单行']
    hm = scheduled.strftime('%H:%M')
    minute._compare(row, previous, hm, adjacent)
    if row['issues']:
        labels = set(row['issues'])
        detail = finance_window._time_issue(sample, scheduled)
        if detail:
            labels.discard('时点不符')
            labels.add(detail)
        return None, sorted(labels)
    return row, []


def audit(folder, until, positions=(), active=()):
    """按交易分钟统计间隔，含首尾等待，另列逐股连续漏采次数。"""
    day = folder.name
    files = {}

    def read(name):
        raw = (folder/name).read_bytes()
        files[name] = sha256(raw).hexdigest()
        return json.loads(raw, object_pairs_hook=finance_intraday._unique)

    plan, base = read('plan.json'), read('radar-base.json')
    if plan['day'] != day or base['day'] != day or plan['reconstructed'] or base['prior'] >= day:
        raise ValueError('缺事前名单或日期不符')
    fixed = set(plan['codes'])
    outside = [c for group in base['groups'] for c in group]
    if fixed.intersection(outside) or len(set(outside)) != len(outside) or len(fixed) != len(plan['codes']):
        raise ValueError('重复计划代码')
    slots = minute.SLOTS[:minute.SLOTS.index(until[:2]+':'+until[2:])+1]
    funds = {}
    if until >= '1300' and (folder/'radar-noon.json').exists():
        funds = read('radar-noon.json')
        if funds.get('day') != day or funds.get('source') not in ('新浪', '东财'):
            funds = {}
    summary, signals, gaps, table, clocks = {}, [], [], [], []
    for channel, universe in [('slots', sorted(fixed)), ('radar', outside)]:
        rotating = channel == 'radar'
        last, states, rounds = {}, {}, []
        counts, valid, halted, run, longest, interval = (Counter() for _ in range(6))
        reasons = Counter()
        for i, hm in enumerate(slots):
            codes = radar.rotation(base, i) if rotating else universe
            if not codes:
                continue
            if hm == '13:00':
                states.clear()
            if rotating and (i-base['start']) % len(base['groups']) == 0:
                rounds.append(dict(start=hm, batches=0, expected=0, valid=0))
            scheduled = datetime.fromisoformat(day+'T'+hm).replace(tzinfo=minute.BJ)
            key = hm.replace(':', '')
            name = f'{channel}/{key}.json'
            problem = None
            try:
                doc = read(name)
                if (not isinstance(doc, dict) or doc.get('day') != day or doc.get('minute') != hm
                        or doc.get('source') != '腾讯' or not isinstance(doc.get('rows'), dict)):
                    raise ValueError
                rows = doc['rows']
            except (OSError, ValueError) as exc:
                problem = '缺档' if isinstance(exc, FileNotFoundError) else '档案无效'
                rows = {}
            for clock in sorted((folder/'clocks'/channel).glob(key+'-*.json')):
                rel = clock.relative_to(folder).as_posix()
                batches = read(rel)
                if clock.stem != key+'-'+files[rel]:
                    raise ValueError('时钟记录摘要不符')
                clocks.append(dict(channel=channel, minute=hm, revision=files[rel], batches=batches))
            ok = 0
            for code in codes:
                counts[code] += 1
                old_i, old = last.get(code, (-1, None))
                raw = rows.get(code)
                row, errors = quote(raw, scheduled, old, not rotating and old_i == i-1)
                if row is None:
                    errors = [problem] if problem else errors
                    reasons.update(errors)
                    if '停牌' in errors:
                        halted[code] += 1
                    run[code] += 1
                    longest[code] = max(longest[code], run[code])
                    gaps.append(dict(code=code, channel=channel, minute=hm, issues=errors,
                                     quoted=raw.get('quote_at') if isinstance(raw, dict) else None,
                                     received=raw.get('collected_at') if isinstance(raw, dict) else None,
                                     price=None, trigger=False))
                    states.pop(code, None)
                    continue
                ok += 1
                valid[code] += 1
                interval[code] = max(interval[code], i-old_i if old else i)
                run[code] = 0
                last[code] = i, row
                at = hm+':'+row['quote_at'][-2:]
                available = funds if hm >= '13:00' and funds.get('available','99') <= at else {}
                result = None if radar._issue(raw, day, hm, None) else radar.conditions(base['history'].get(code), raw, available, code)
                previous = states.pop(code, set())
                current = {j for j, v in enumerate(result[0]) if v and j != radar.TIMING_ALIAS} if result else set()
                if previous != current:
                    signals.append(dict(code=code, minute=hm, channel=channel, quoted=row['quote_at'],
                                        received=row['collected_at'], price=row['price'], revision=files[name],
                                        on=[radar.KINDS[j] for j in sorted(current-previous)],
                                        off=[radar.KINDS[j] for j in sorted(previous-current)],
                                        basis=result[1] if result else '历史或昨收不足', reason='仅观察，未获个人使用批准'))
                states[code] = current
            table.append(dict(channel=channel, minute=hm, expected=len(codes), valid=ok,
                              revision=files.get(name), unexpected=sorted(rows.keys()-set(codes))))
            if rotating:
                r = rounds[-1]
                r.update(end=hm, batches=r['batches']+1, expected=r['expected']+len(codes), valid=r['valid']+ok)
        suspended = {c for c in universe if counts[c] and counts[c] == halted[c]}
        traded = set(universe)-suspended
        for c in traded:
            interval[c] = max(interval[c], len(slots)-1-last[c][0] if c in last else len(slots))
        expected = sum(counts.values())
        denominator = expected-sum(halted[c] for c in suspended)
        total = sum(valid.values())
        summary[channel] = dict(expected=expected, valid=total, raw_symbols=len(universe), touched=len(valid),
                                tradable_symbols=len(traded), tradable_points=denominator,
                                coverage=total/denominator if denominator else None,
                                reach=len(valid)/len(traded) if traded else None,
                                only_suspended=sorted(suspended), reasons=dict(reasons),
                                max_consecutive=max((longest[c] for c in traded), default=None),
                                max_interval=max((interval[c] for c in traded), default=None), rounds=rounds,
                                complete=sum(r['batches'] == len(base['groups']) and r['valid'] == len(outside) for r in rounds),
                                symbols={c: [counts[c], valid[c], longest[c], interval[c] if c in traded else None] for c in universe})
    groups = {}
    for label, codes in [('D1持仓', positions), ('D1活跃计划', active)]:
        groups[label] = {c: summary['slots']['symbols'].get(c) for c in codes}
    return dict(day=day, until=until, source='腾讯', files=files, summary=summary, groups=groups,
                slots=table, gaps=gaps, signals=signals, clocks=clocks, exchange_time=None,
                repairs=[], fallback='该档不可触发，收盘资料仅作收盘参考')
