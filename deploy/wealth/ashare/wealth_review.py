"""仅复盘已确认样例。账本金额为分，外部日线和基金报价为元，收益均为小数。"""
from collections import Counter
import csv
from datetime import date, datetime, timedelta, timezone
import gzip
import json
from math import exp, expm1, fsum, isfinite

from .exchange_calendar import is_session, next_session
from .wealth_book import _value, replay
from .wealth_research import follow_exit


def xirr(flows):
    """投资者视角，合并同日现金流。在 log(1+r) 轴上隔离根，非唯一时不选根。"""
    daily = Counter()
    for day, amount in flows:
        daily[date.fromisoformat(day)] += amount
    days = sorted(d for d in daily if daily[d])
    if len(days) < 2:
        return None, '日期不足或无解'
    terms = [((d-days[0]).days/365, daily[d]) for d in days]

    def roots(points):
        changes = sum(a*b < 0 for (_,a),(_,b) in zip(points,points[1:]))
        if not changes:
            return []
        # 除去首次变号前一项的指数因子，导数少一次变号，其零点分隔单调区间。
        if changes > 1:
            pivot = next(t for (t,a),(_,b) in zip(points,points[1:]) if a*b<0)
            scale = points[-1][0]-points[0][0]
            turns = roots([(t, (t-pivot)*v/scale) for t,v in points if t!=pivot])
        else:
            turns = []

        def value(x):
            origin = points[0 if x >= 0 else -1][0]
            return fsum(v*exp((origin-t)*x) for t,v in points)

        bounds = [-36., *turns, 700.]
        found = [x for x in turns if abs(value(x)) <= 1e-12*max(abs(v) for _,v in points)]
        for lo,hi in zip(bounds,bounds[1:]):
            left = value(lo)
            if left*value(hi) >= 0:
                continue
            for _ in range(70):
                mid = (lo+hi)/2
                if value(mid)*left > 0:
                    lo = mid
                else:
                    hi = mid
            found.append((lo+hi)/2)
        return sorted(found)

    if sum(a*b<0 for (_,a),(_,b) in zip(terms,terms[1:]))>100:
        return None, '多次反向现金流，唯一性待核'
    result = roots(terms)
    if len(result)!=1:
        return None, '多解' if result else '无解或超出范围'
    return expm1(result[0]), ''


def funding(events, state, benchmark):
    first, last = state['curve'][0], state['curve'][-1]
    contributions = [(first['at'][:10], first['equity'])]
    contributions.extend((e['at'][:10], e['amount']) for e in events if e['kind']=='flow')
    invested = sum(v for _,v in contributions)
    end = last['at'][:10]
    span = (date.fromisoformat(end)-date.fromisoformat(first['at'][:10])).days
    result = dict(invested=invested, fees=state['fees'], days=span, at=last['at'], profit=None,
                  gain=None, annual=None, benchmark=None, reason='期末估值待核')
    if state['disputes'] or last['equity'] is None or state['risk']=='待重估':
        return result
    flows = [(d,-v) for d,v in contributions]+[(end,last['equity'])]
    annual, reason = xirr(flows) if span>=365 else (None,'不足一年，展示区间结果')
    result.update(profit=last['equity']-invested,gain=last['gain'],annual=annual,reason=reason)
    units = 0
    for d,v in contributions:
        if d not in benchmark or end not in benchmark:
            return result
        units += v/benchmark[d]
        if units < 0:
            return result
    result['benchmark'] = round(units*benchmark[end])-invested
    return result


def _visible(rows, at):
    """一日多版只取截止时刻已可见的最后一版。"""
    series = {}
    for r in rows:
        day, seen = r['day'], r['visible']
        if day>at[:10] or seen>at:
            continue
        if date.fromisoformat(day).isoformat()!=day or datetime.fromisoformat(seen).tzinfo is not None:
            raise ValueError('复盘资料须用北京时间')
        if day not in series or series[day]['visible']<seen:
            series[day] = r
    return series


def positive(x):
    return type(x) in (int,float) and isfinite(x) and x>0


def _before(rows, at):
    prior = date.fromisoformat(at[:10])-timedelta(days=1)
    bars = _visible(rows, at)
    result = []
    while len(result)<10:
        trading = is_session(prior)
        if trading is None:
            break
        if trading:
            r = bars.get(prior.isoformat(),{})
            candle = r.get('ohlc',[])
            if len(candle)!=4 or not all(map(positive,candle)) or r['visible']<r['day']+'T15:00':
                break
            o,h,l,c = candle
            if not l<=min(o,c)<=max(o,c)<=h:
                break
            result.append([r['day'],o,h,l,c])
        prior -= timedelta(days=1)
    return result[::-1]


def transactions(events, state, bars, totals, benchmark, at):
    orders = state['orders']
    fees = {(e['day'],e['deal']):e['fee'] for e in events if e['kind']=='fee'}
    net, rows, remaining = Counter(), [], {}
    for lot in events[0].get('lots',[]):
        net[lot['code']] -= lot['cost']
    for i,e in enumerate(events):
        kind, day = e['kind'], e['at'][:10]
        if kind=='order':
            remaining[e['id']] = e['qty']
        elif kind=='dividend':
            net[e['code']] += e['amount']
            rows.append(dict(at=e['at'],code=e['code'],label='分红及送转',cash=e['amount'],qty=e.get('bonus',0)))
        elif kind in ('cancel','reject'):
            order = orders[e['order']]
            rows.append(dict(at=e['at'],code=order['code'],label='未成交 · '+order['status'],
                             qty=remaining.pop(e['order']),cash=None))
        elif kind=='fill':
            order = orders[e['order']]
            if e['order'] in remaining:
                remaining[e['order']] -= e['qty']
            code = order['code']
            after = state['history'][i]['positions'].get(code,0)
            before = state['history'][i-1]['positions'].get(code,0)
            buy = order['side']=='buy'
            label = ('加仓' if before else '首买') if buy else ('减仓' if after else '清仓')
            fee = fees.get((day,e['deal']),e['fee'])
            cash = _value(e['qty'],e['price'])*(-1 if buy else 1)-fee
            net[code] += cash
            series = totals.get(code,{})
            sessions = [day]
            while len(sessions)<=60 and sessions[-1]<at[:10]:
                nxt = next_session(date.fromisoformat(sessions[-1]))
                if not nxt or nxt.isoformat()>at[:10]:
                    break
                sessions.append(nxt.isoformat())
            forward = follow_exit(day,sessions,series,benchmark)
            start = _visible(bars.get(code,[]),at).get(day,{}).get('ohlc')
            for point in forward.values():
                point['difference'] = None
                if point['stock'] is not None and start and positive(start[-1]):
                    # 只撤销这一笔，其余现金保留。按全收益折算期末持有价值，不假设另有退出成交。
                    hold = round(e['qty']*start[-1]*100*(1+point['stock']))
                    point['difference'] = cash+(hold if buy else -hold)
            rows.append(dict(at=e['at'],code=code,label=label,qty=e['qty'],fee=fee,price=e['price'],
                             cash=cash,closed=net[code] if not after and not state['disputes'] else None,
                             bars=_before(bars.get(code,[]),e['at']),forward=forward))
            if not after:
                net[code] = 0
    for key,qty in remaining.items():
        if qty:
            rows.append(dict(at=at,code=orders[key]['code'],label='未成交 · 待核余单',qty=qty,cash=None))
    return rows


def review(events, market, at):
    from .wealth_allocation import allocation, lookthrough
    visible = [e for e in events if e['at']<=at]
    if not visible:
        raise ValueError('所选时间尚未开账')
    state = replay(visible[0]['account'],visible)
    mark = next(e for e in reversed(visible) if e['kind'] in ('open','flow','mark'))
    bars = market.get('bars',{})
    benchmark = {d:r['total'] for d,r in _visible(market.get('benchmark',[]),at).items()
                 if positive(r.get('total')) and r['visible']>=d+'T15:00'}
    def levels(cutoff):
        return {c:{d:r['total'] for d,r in _visible(series,cutoff).items()
                   if positive(r.get('total')) and r['visible']>=d+'T15:00'} for c,series in bars.items()}

    return dict(at=at,version=len(visible),funding=funding(visible,state,benchmark),
                trades=transactions(visible,state,bars,levels(at),benchmark,at),
                exposure=lookthrough(state,mark,market.get('holdings',{}),levels(mark['at'])),
                funds=allocation(market,benchmark,at))


def _local_market(data, events, cutoff):
    """本地行情只从留档后使用。后补复权序列用于事后观察，交易前只画当时可见的原价。"""
    def seen(path):
        return datetime.fromtimestamp(path.stat().st_mtime,timezone(timedelta(hours=8))).replace(tzinfo=None)

    codes = {e['code'] for e in events if e['kind'] in ('order','fill') and e['at']<=cutoff.isoformat() and 'code' in e}
    bars = {c:[] for c in codes}
    for path in sorted((data/'daily').glob('????-??-??/market.csv')):
        stamp = seen(path)
        if not codes or stamp>cutoff:
            continue
        with path.open(encoding='utf-8-sig') as handle:
            for row in csv.DictReader(handle):
                if row['code'] in codes and row['trade_date']==path.parent.name and row['volume']:
                    values = [row[k] for k in ('open','high','low','close')]
                    if all(values) and float(row['volume'])>0:
                        bars[row['code']].append(dict(day=row['trade_date'],visible=stamp.isoformat(),ohlc=list(map(float,values))))
    path = data/'bars.csv.gz'
    if codes and path.exists() and (stamp:=seen(path))<=cutoff:
        with gzip.open(path,'rt',encoding='utf-8-sig') as handle:
            for line in handle:
                fields = line.rstrip().split(',')
                if fields[1] in codes and fields[9] and float(fields[7])>0:
                    bars[fields[1]].append(dict(day=fields[0],visible=stamp.isoformat(),
                        ohlc=list(map(float,fields[2:6])),total=float(fields[5])*float(fields[9])))
    index = data/'research/long-audit/indices/H00300.json'
    benchmark = []
    if index.exists() and (stamp:=seen(index))<=cutoff:
        benchmark = [dict(day=date.fromisoformat(r['tradeDate']).isoformat(),visible=stamp.isoformat(),total=r['close'])
                     for r in json.loads(index.read_bytes()) if r['indexCode']=='H00300' and r['tradeDate']>='20250101']
    funds = {}
    for path in sorted((data/'decision').glob('????-??-??.json')):
        if seen(path)>cutoff:
            continue
        packet = json.loads(path.read_bytes())
        for code,series in packet.get('funds',{}).items():
            for day,(price,nav,target,*sources) in series.items():
                funds.setdefault(code,[]).append(dict(day=day,price=price,nav=nav,nav_day=day,target=target,
                    visible=max(packet['updated'],seen(path).isoformat()),source=' / '.join(filter(None,sources))))
    return dict(bars=bars,benchmark=benchmark,funds=funds)


def read_review(root, archives, events, at):
    now = datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)
    cutoff = datetime.fromisoformat(at) if at else now
    if cutoff.tzinfo or cutoff>now:
        raise ValueError('请选择已过去的北京时间')
    path = root/'review-market.json'
    market = json.loads(path.read_bytes()) if path.exists() else (
        _local_market(archives.parents[3],events,cutoff) if archives else {})
    if archives:
        for file in sorted((archives.parents[1]/'R04').glob('????-??-??/baskets.json')):
            if file.parent.name>cutoff.date().isoformat():
                continue
            for code,b in json.loads(file.read_bytes())['baskets'].items():
                if b['balanced'] and b['day']==file.parent.name and b['fund']==code:
                    seen = datetime.fromisoformat(b['observed']).astimezone(timezone(timedelta(hours=8)))
                    market.setdefault('holdings',{}).setdefault('sh'+code,[]).append(dict(
                        day=b['day'],visible=seen.replace(tzinfo=None).isoformat(),source='申赎清单估算',
                        weights={c:r['weight'] for c,r in b['components'].items()}))
    return review(events,market,cutoff.isoformat())
