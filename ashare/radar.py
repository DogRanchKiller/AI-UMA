"""本机主板分批观察。固定名单先留档，轮巡和回放只用当时能取得的资料。"""
import csv
import json
import math
from collections import Counter
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd

from . import bars, board, discover, exchange_calendar, flow_audit, minute_review, paths, patterns, scout_monitor
from .daily import _write_text

BJ = timezone(timedelta(hours=8))
KINDS = ('昨日行业最高板再封', '稳步上涨', '横盘净流入', '强势回调后回流', '放量突破平台', '回调低吸', '突破跟进', '趋势中继')
# 保持旧档的条件下标；突破跟进的盘中量价依据就是平台突破，只记一次变化。
TIMING_ALIAS = 6


def _save(data, path):
    _write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':')), path)


def universe():
    info = paths.DATA / 'info.csv'
    if not info.is_file():
        return {}
    with info.open(encoding='utf-8-sig', newline='') as f:
        return {r['code']: r['name'] for r in csv.DictReader(f)
                if board.is_main(r['code']) and board.tradable_name(r['name'])}


def _history(day, codes):
    # 只接受此前连续 24 个市场交易日。遇到整日缺档不向前借一天。
    cursor = date.fromisoformat(day)
    days = []
    while len(days) < 24:
        cursor -= timedelta(days=1)
        opened = exchange_calendar.is_session(cursor)
        if opened is None:
            return {}, ''
        if opened:
            days.insert(0, str(cursor))
    b = bars.load(paths.DATA / 'bars.csv.gz')
    b = b[b.date.lt(day) & b.code.isin(codes)]
    b = b[~b.duplicated(['code','date'], keep=False) & b.close.gt(0) & b.adj.gt(0) & b.volume.gt(0)]
    counts = b.groupby('code').size()
    x = b[b.date.isin(days) & b.code.isin(counts[counts >= patterns.MIN_BARS - 1].index)]
    base = {}
    for code, g in x.sort_values('date').groupby('code'):
        if len(g) != 24:
            continue
        raw, high, low, adj, volume = g[['close','high','low','adj','volume']].to_numpy(float).T
        if not np.isfinite([raw,high,low,adj,volume]).all() or (high < raw).any() or not 0 < low[-1] <= raw[-1]:
            continue
        p = raw * adj / adj[-1]
        avg = None if patterns.volume_break(pd.Series(adj[-4:] / adj[-5:-1] - 1)).any() else float(volume[-5:].mean())
        base[code] = dict(last=float(raw[-1]), five=p[-5:].tolist(), start=float(p[-20]), sum9=float(p[-9:].sum()),
                          sum19=float(p[-19:].sum()), earlier=float(p[:20].mean()),
                          high=float(max(high[-20:] * adj[-20:]) / adj[-1]), low=float(low[-1]), avg=avg)
    prior = days[-1]
    summary = paths.day_dir(prior)/'summary.json'
    if summary.is_file():
        previous = json.loads(summary.read_bytes())
        if previous.get('day') == prior:
            for code, (sector, level, top) in discover._archive(prior, previous).get('ladder', {}).items():
                if code in base and level == top:
                    base[code]['leader'] = [sector, level]
    batch = flow_audit.inspect(prior, len(codes)).close
    if not batch.issue and batch.source == '东财':
        for code, net in batch.rows.net_main.dropna().items():
            if code in base:
                base[code]['net'] = float(net)
    return base, prior


def prepare(folder, fixed, start, batch):
    target = folder / 'radar-base.json'
    if target.exists():
        return json.loads(target.read_bytes())
    names = universe()
    if not names:
        return None
    other = sorted(names.keys() - set(fixed))
    # 每分钟最多两批；按计划档位而非成功次数轮换，失败不重打。
    size = 2 * batch
    groups = [other[i:i+size] for i in range(0, len(other), size)]
    history, prior = _history(folder.name, names.keys() | set(fixed))
    data = dict(day=folder.name, start=start, prior=prior, names=names, groups=groups, history=history)
    _save(data, target)
    return data


def rotation(base, i):
    groups = base['groups']
    return groups[(i - base['start']) % len(groups)] if groups and i >= base['start'] else []


def noon(folder, clock):
    # 固定午后首次可见的午间批次，旧档没有日期校验时不倒填资金。
    path = folder / 'radar-noon.json'
    if path.is_file():
        return json.loads(path.read_bytes())
    daily = paths.day_dir(folder.name)
    if not (daily / 'midday.sha256').is_file():
        return {}
    batch = flow_audit.batch(daily, True, 0)  # 只比较逐股有效净额，不汇总成主板资金。
    if batch.issue:
        return {}
    data = dict(day=folder.name, source=batch.source, nets=batch.rows.net_main.dropna().to_dict(),
                available=clock().astimezone(BJ).strftime('%H:%M:%S'))
    _save(data, path)
    return data


def conditions(b, q, funds, code):
    """盘中只判断形态。净额、行业板数和收盘风险空间不以腾讯价格代替。"""
    pre, price, low = q.get('preclose'), q['price'], q.get('low')
    if not b or not pre:
        return None
    scale = pre / b['last']
    p = price / scale
    five = b['five'] + [p]
    ma5, ma10, ma20 = sum(five[1:])/5, (b['sum9']+p)/10, (b['sum19']+p)/20
    r5, r20 = (p/five[0]-1)*100, (p/b['start']-1)*100
    trend = r20 > 0 and p > ma20
    mid = trend and ma20 > b['earlier']
    up = sum(y > x * (1 + 1e-8) for x, y in zip(five, five[1:]))
    spread = (max(five)/min(five)-1)*100
    dip = (five[-2]/max(five[:-2])-1)*100
    vx = q['volume']/b['avg'] if b['avg'] and abs(1/scale-1) <= .20 + 1e-12 else None
    crossed = p > b['high'] * (1 + 1e-8)
    net = funds.get('nets', {}).get(code)
    same = funds.get('source') == '东财' and 'net' in b and net is not None
    sealed = minute_review._sealed(q)
    leader = b.get('leader')
    breakout = crossed and (None if vx is None else vx >= 1.5)
    checks = [False if sealed is False else True if sealed and leader else None,
              mid and r5 > 0 and up >= 4,
              abs(r5) <= 1 and spread <= 3 and (None if net is None else net > 0),
              mid and dip <= -4 and price > pre and (None if not same else b['net'] < 0 < net),
              breakout,
              trend and price >= ma10*scale and (None if not low or vx is None else b['low']*scale <= low <= ma10*scale and vx < 1),
              breakout,
              trend and r5 > 0 and ma5 > ma10 > ma20 and p >= ma5 and (None if vx is None else vx >= 1)]
    # 时机项只标量价线索，不能把午间累计净额当作此刻的资金或收盘确认。
    fmt = lambda n: '缺' if n is None else f'{n:.2f}'
    evidence = (f'现价 {price:.2f}，前高 {b["high"]*scale:.2f}，累计量 / 前五日均量 {fmt(vx)}；'
                f'5 日 {r5:+.2f}%（{up} 天涨，收盘区间 {spread:.2f}%），20 日 {r20:+.2f}%，昨回落 {dip:.2f}%；'
                f'均线 5 / 10 / 20 日 {ma5*scale:.2f} / {ma10*scale:.2f} / {ma20*scale:.2f}，'
                f'五日前 20 日线 {b["earlier"]*scale:.2f}，今低 {fmt(low)}，昨低 {b["low"]*scale:.2f}；'
                + (f'{funds["source"]}午间净额 {net/1e4:+.1f} 万' if net is not None else '午间资金待核')
                + (f'，昨东财 {b["net"]/1e4:+.1f} 万' if same else '')
                + (f'；昨日{leader[0]}最高 {leader[1]} 板（含并列）' if leader else '')
                + (f'；现封涨停 {q["limit_up"]:.2f}、卖一为零，今日排名待核' if sealed else '；未封住涨停' if sealed is False else '；封板待核'))
    return checks, evidence, mid and r5 > 1 and r20 > 1


def _rows(folder, sub, hm):
    try:
        slot = json.loads((folder/sub/(hm.replace(':','')+'.json')).read_bytes())
        if (isinstance(slot, dict) and slot.get('day') == folder.name and slot.get('minute') == hm
                and slot.get('source') == '腾讯' and isinstance(slot.get('rows'), dict)):
            return slot['rows']
    except (OSError, ValueError):
        pass
    return None


def _issue(q, day, hm, last):
    if not isinstance(q, dict) or not isinstance(q.get('issues'), list):
        return '缺报价'
    if q['issues']:
        return '、'.join(q['issues'])
    try:
        stamp = q['quote_at']
        received = datetime.fromisoformat(q['collected_at'])
        if (received.utcoffset() != BJ.utcoffset(None) or received.strftime('%Y-%m-%d %H:%M') != day+' '+hm
                or len(stamp) != 14 or not stamp.isascii() or not stamp.isdigit()
                or stamp[:12] != received.strftime('%Y%m%d%H%M') or int(stamp[-2:]) > received.second):
            return '报价或接收时间不符'
        if not board.tradable_name(q.get('name') or ''):
            return '名称不适用'
        for k in ('price', 'volume', 'amount'):
            if not math.isfinite(q[k]) or q[k] <= 0:
                return '价量额无效'
        if last and (q['volume'] < last['volume'] or q['amount'] < last['amount'] or q.get('preclose') != last.get('preclose')):
            return '累计量额倒退或昨收变化'
    except (KeyError, TypeError, ValueError):
        return '报价字段无效'
    return ''


def replay(folder, plan, base, slots, *, monitor=None):
    day = folder.name
    if plan['day'] != day or base['day'] != day:
        raise ValueError('主板轮巡计划日期不符')
    fixed = set(plan['codes'])
    fixed_codes = sorted(fixed)
    names = base['names']
    stocks = {c: dict(name=names.get(c,''), outside=c not in fixed, valid=0, expected=0, events=[])
              for c in sorted(fixed | names.keys()) if board.is_main(c)}
    funds = {}
    path = folder/'radar-noon.json'
    if path.is_file():
        funds = json.loads(path.read_bytes())
        if funds.get('day') != day:
            funds = {}
    last, states, issues, missing = {}, {}, Counter(), []
    gaps, rounds = [], []
    for i, hm in enumerate(slots):
        samples = {}
        if hm == '13:00':
            states.clear()
            for s in stocks.values():
                if s['outside'] and s.get('checks'):
                    s.update(issue='午后尚未轮到', checks=None, rising=False)
        for sub, codes in [('slots', fixed_codes), ('radar', rotation(base, i))]:
            if not codes:
                continue
            if sub == 'radar':
                if (i - base['start']) % len(base['groups']) == 0:
                    rounds.append(dict(start=hm, batches=0, expected=0, valid=0))
                turn = rounds[-1]
                turn.update(end=hm, batches=turn['batches']+1, expected=turn['expected']+len(codes))
            rows = _rows(folder, sub, hm)
            partial = Counter()
            if rows is None:
                missing.append(hm + (' 固定' if sub == 'slots' else ' 轮巡'))
            for c in codes:
                s = stocks[c]
                s['expected'] += 1
                s['at'] = hm
                q = rows.get(c) if rows else None
                problem = '缺档或档案无效' if rows is None else _issue(q, day, hm, last.get(c))
                if monitor and c in monitor.watch:
                    # 初筛价格对照独立于雷达形态，不要求另有连续 24 日日线。
                    samples[c] = q, problem
                if not problem:
                    last[c] = q
                    s['valid'] += 1
                    s['name'] = q['name']
                    stamp = q['quote_at']
                    at = f'{hm}:{stamp[-2:]}'
                    received = q['collected_at'][11:19]
                    s.update(lastValid=at, lastReceived=received, delay=int(received[-2:])-int(stamp[-2:]))
                    if sub == 'radar':
                        turn['valid'] += 1
                    f = funds if hm >= '13:00' and funds.get('available','99') <= at else {}
                    result = conditions(base['history'].get(c), q, f, c)
                    if not result:
                        problem = '连续日线、上市天数或昨收不足'
                else:
                    s.setdefault('missed', []).append(hm)
                old = states.get(c)
                if problem:
                    issues[problem] += 1
                    if rows is not None:
                        partial[problem] += 1
                    if old and any(v is True for v in old):
                        s['events'].append(dict(at=hm, label='缺数中断', basis=problem, on=[], off=[]))
                    states.pop(c, None)
                    s.update(issue=problem, checks=None, rising=False)
                    continue
                checks, evidence, rising = result
                changed = [j for j,v in enumerate(checks) if j != TIMING_ALIAS and (not old or old[j] != v)]
                on = [j for j in changed if checks[j]]
                off = [j for j in changed if old and old[j] and checks[j] is False]
                lost = [j for j in changed if old and old[j] and checks[j] is None]
                s.update(issue='', at=at, received=received, checks=checks, basis=evidence, rising=rising)
                if on or off or lost:
                    label = '重新观察' if not old and s['events'] else '首次观察' if not old else '条件变化'
                    s['events'].append(dict(at=at, received=received, price=q['price'], label=label,
                                            basis=evidence, on=on, off=off, lost=lost))
                states[c] = checks
            if partial:
                gaps.append([hm, '固定' if sub == 'slots' else '轮巡', dict(partial)])
        if monitor:
            monitor.observe(hm, samples)
    positions = {hm:i for i,hm in enumerate(slots)}
    for s in stocks.values():
        if s['valid']:
            s['age'] = len(slots)-1-positions[s['lastValid'][:5]]
    return dict(day=day, through=slots[-1], prior=base['prior'], stocks=stocks, missing=missing, issues=issues, rounds=rounds,
                funds=funds.get('source','') if slots[-1] >= '13:00' else '',
                nets=len(funds.get('nets',{})) if slots[-1] >= '13:00' else 0,
                period=len(base['groups']), start=slots[base['start']] if base['start'] < len(slots) else '',
                reconstructed=base.get('reconstructed',False), uncovered=base.get('uncovered',0), gaps=gaps)


def review(folder, plan, slots, history, days):
    path = folder/'radar-base.json'
    if path.is_file():
        base = json.loads(path.read_bytes())
    elif (folder/'radar.json').is_file():
        # 旧日只有固定档，保留原回放范围和截止档，不能补造轮巡、午后报价或盘中可见资金。
        old = json.loads((folder/'radar.json').read_bytes())
        if not old.get('reconstructed') or old['day'] != folder.name:
            raise ValueError('缺当日轮巡基准，不能重建正式回放')
        end = slots.index(old['through'])+1
        remaining = slots[end:]
        slots = slots[:end]
        names = {c:s['name'] for c,s in old['stocks'].items()}
        daily, prior = _history(folder.name, plan['codes'])
        base = dict(day=folder.name, start=len(slots), names=names, groups=[], history=daily,
                    prior=prior, reconstructed=True, uncovered=len(remaining))
    else:
        outcomes(folder.parent, history, days)
        if paths.research_jobs():
            monitor = scout_monitor.Monitor(folder.name, closed=True)
            _save(monitor.finish(None), folder/'scout-monitor.json')
        return
    update(folder, plan, base, slots, history=history, days=days)


def update(folder, plan, base, slots, *, history=None, days=None):
    monitor = scout_monitor.Monitor(folder.name, closed=history is not None) if paths.research_jobs() else None
    result = replay(folder, plan, base, slots, monitor=monitor)
    _save(result, folder/'radar.json')
    if monitor:
        _save(monitor.finish(result['through']), folder/'scout-monitor.json')
    if history is not None:
        outcomes(folder.parent, history, days)
    from . import web_radar
    web_radar.write(folder.parent)


def outcomes(root, history, days):
    from .daily import _write_csv
    checks = {}
    for path in sorted(root.glob('????-??-??/radar.json')):
        if path.parent.name not in days:
            continue
        data = json.loads(path.read_bytes())
        if data['day'] != path.parent.name:
            raise ValueError('轮巡回放日期不符')
        events = []
        for code, s in data['stocks'].items():
            seen = set()
            for e in s['events']:
                for j in e['on']:
                    if j != TIMING_ALIAS and j not in seen:
                        events.append(dict(day=data['day'], code=code, name=s['name'], kind=KINDS[j],
                                           minute=e['at'][:5], quote_at=data['day']+' '+e['at'],
                                           collected_at=data['day']+' '+e['received'], price=e['price'], basis=e['basis']))
                        seen.add(j)
        checks[data['day']] = dict(events=events)
    records = minute_review._outcomes(checks, history, days)
    fields = minute_review.EVENT_FIELDS + [f'{k}_{n}' for n in (1,2,3) for k in ('day','status','pct')]
    _write_csv(pd.DataFrame(records, columns=fields), root/'radar-events.csv')
