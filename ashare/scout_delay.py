"""封存名单的次日分钟对照。仅汇总本机已确认的操作，独立于资格和账本。"""
import json
from collections import Counter
from datetime import date, datetime, time
from math import ceil
from statistics import median

from . import board, decision_auto, exchange_calendar, paths, scout_archive as store
from . import scout_eligibility as eligibility, scout_slots


def _stats(values):
    if not values:
        return None
    return dict(n=len(values), net=round(median(values), 4), worst=round(min(values), 4))


def _duration(start, end):
    if (start.date() != end.date() or end < start or
            not exchange_calendar.is_session(start.date()) or
            any(not (time(9, 30) <= t.time() < time(11, 30) or time(13) <= t.time() < time(14, 57))
                for t in (start, end))):
        raise ValueError('操作时间不符')
    lunch = 90 if start.hour < 12 <= end.hour else 0
    return ceil((end - start).total_seconds() / 60) - lunch


def _personal(data, start, now):
    """按委托汇总实付与实收。未核清余仓不按比例推算收益。"""
    path = paths.DATA / 'scout-execution' / 'confirmed.json'
    prior, actual, net = [], [], []
    counts = Counter()
    if path.is_file():
        try:
            rows = json.loads(path.read_bytes(), object_pairs_hook=eligibility._unique)
            if not isinstance(rows, list):
                raise ValueError
        except eligibility.BAD:
            return [], dict(invalid=1)
        visible = []
        for r in rows:
            try:
                if r.get('confirmed') is not True:
                    continue
                known = eligibility._time(r['confirmed_at'])
                if known > now:
                    continue
                if not isinstance(r['id'], str) or not r['id'].strip():
                    raise ValueError
                visible.append((known, r))
            except eligibility.BAD:
                counts['invalid'] += 1
        ids = Counter(r['id'] for _, r in visible)
        earlier = Counter(r['id'] for known, r in visible if known < start)
        for known, r in visible:
            try:
                seen, sent = (eligibility._time(r[k]) for k in ('seen', 'sent'))
                if known < sent or (earlier if known < start else ids)[r['id']] != 1:
                    raise ValueError
                minutes = _duration(seen, sent)
                if known < start:
                    prior.append(minutes)
                    continue
                if sent.date() != start.date() or r['version'] != data['version']:
                    continue
                if r['code'] not in data['scan']['universe']:
                    raise ValueError
                qty, filled, paid = (r[k] for k in ('qty', 'filled', 'paid'))
                if (any(type(x) is not int for x in (qty, filled, paid)) or qty <= 0 or qty % 100 or
                        not 0 <= filled <= qty or paid < 0 or bool(filled) != bool(paid)):
                    raise ValueError
                if filled:
                    bought = eligibility._time(r['bought'])
                    if (not sent <= bought <= min(known, start.replace(hour=15, minute=0))
                            or time(11, 30) < bought.time() < time(13)):
                        raise ValueError
                if any(k in r for k in ('sold', 'received', 'sold_qty')):
                    sold = eligibility._time(r['sold'])
                    if (not filled or sold.date() <= sent.date() or sold > known or
                            not (time(9, 25) <= sold.time() <= time(11, 30) or time(13) <= sold.time() <= time(15)) or
                            not exchange_calendar.is_session(sold.date()) or type(r['received']) is not int
                            or r['received'] < 0 or type(r['sold_qty']) is not int or not 0 < r['sold_qty'] <= filled):
                        raise ValueError
                    if r['sold_qty'] == filled:
                        net.append((r['received'] / paid - 1) * 100)
                actual.append(minutes)
                counts['filled'] += int(filled > 0)
                counts['partial'] += int(0 < filled < qty)
            except eligibility.BAD:
                counts['invalid'] += 1
    if actual:
        counts.update(n=len(actual), minutes=median(actual))
        return prior, dict(counts, result=_stats(net))
    return prior, dict(counts)


def _exits(code, base, days, now):
    """独立尝试 D+2、D+3 收盘退出。缺中间基准不能跳过除权核对。"""
    prices = {}
    previous = base
    for i, (label, quotes, suspended, issue) in enumerate(days, 1):
        day = label.split()[-1]
        if issue or day > str(now.date()) or (day == str(now.date()) and now.time() < time(15)):
            break
        row = quotes.get(code)
        if code in suspended and (not row or not row.volume):
            if i == 1:
                break
            continue
        if (code in suspended or not row or not board.tradable_name(row.name) or not row.volume > 0
                or row.preclose != previous):
            break
        low, high = board.limit_down(previous), board.limit_up(previous)
        if not low <= row.close <= high:
            break
        previous = row.close
        if i > 1 and row.close > low:
            prices[i] = round(row.close * 100) - 1
    return prices


def _group(codes, quotes, universe, exits, immediate):
    counts = Counter()
    known, executable = set(), set()
    returns = {2: {}, 3: {}}
    for code in codes:
        q = quotes.get(code)
        stock = universe[code]
        if (not q or q['preclose'] != round(stock['close'] * 100)
                or q['name'] != board.clean_name(stock['name'])):
            counts['unknown'] += 1
            continue
        if q['status'] != 'unknown':
            known.add(code)
        if q['status'] != 'ok':
            counts[q['status']] += 1
            continue
        if q['shares'] < 100 or q['ask'] + 1 > round(board.limit_up(stock['close']) * 100):
            counts['insufficient'] += 1
            continue
        counts['ok'] += 1
        executable.add(code)
        buy = (q['ask'] + 1) * 100
        paid = buy + decision_auto.fees(buy)
        for i, price in exits[code].items():
            sell = price * 100
            returns[i][code] = ((sell - decision_auto.fees(sell, True)) / paid - 1) * 100
    rotating = sum(1 for code in known if quotes[code].get('rotating'))
    result = dict(total=len(codes), counts=dict(counts), fixed=len(known)-rotating, rotating=rotating)
    if immediate is not None:
        original, available, base_returns = immediate
        common = original & known
        result['matched'] = dict(known=len(common), both=len(available & executable),
                                 lost=len((available & common) - executable),
                                 gained=len((executable & common) - available))
    for i, values in returns.items():
        stats = _stats(list(values.values()))
        if stats and immediate is not None:
            base = base_returns[i]
            matched = values.keys() & base.keys()
            if matched:
                stats.update(pairs=len(matched), delta=round(median(values[c] - base[c] for c in matched), 4))
        result[f'd{i}'] = stats
    return result, (known, executable, returns)


def _windows(data, receipts, now, delays):
    """复用准入审核逐分钟检查原计划。新批次或撤回使旧窗口结束。"""
    if data['mode'] != 'seal' or data['changed'] or receipts['invalid']:
        return []
    batches = []
    try:
        for file in eligibility._plan_dir(data).glob('*.json'):
            raw = file.read_bytes()
            record = json.loads(raw, object_pairs_hook=eligibility._unique)
            at = eligibility._time(record['at'])
            if at > now:
                continue
            batch = record['payload']
            if (record['schema'] != 1 or file.stem != store._digest(raw) or str(at.date()) != data['target']
                    or any(batch[k] != data[k] for k in ('version', 'day', 'target'))):
                raise ValueError
            eligibility._batch_fields(batch['plans'], at)
            batches.append((at, batch['plans']))
        if len({at for at, _ in batches}) != len(batches):
            raise ValueError
    except eligibility.BAD:
        return ['计划原件或时点冲突，窗口待核。']
    batches.sort()
    lines = []
    for index, (at, plans) in enumerate(batches):
        for code, p in plans.items():
            until = eligibility._time(p['until'])
            if index + 1 < len(batches):
                until = min(until, batches[index + 1][0])
            states = []
            for label, minutes in delays:
                point = scout_slots.delayed(at, minutes, until)
                if point is None:
                    reason = '已过窗口'
                elif point > now:
                    reason = '未到'
                else:
                    try:
                        eligibility._verify(data, receipts, code, p, at, point, replay=True)
                        if minutes:
                            eligibility._quote(data, code, point.replace(second=0, microsecond=0), point)
                        reason = '仍有效'
                    except eligibility.BAD as exc:
                        reason = str(exc) if isinstance(exc, eligibility._Blocked) else '资料待核'
                states.append(f'{label} {reason}')
            lines.append(f'{code} {at:%H:%M:%S} 至 {until:%H:%M:%S}，{(until-at).total_seconds()//60:.0f} 分钟。'
                         + '，'.join(states))
    return lines


def compare(data, receipts, days, today):
    start = datetime.combine(date.fromisoformat(data['target']), time(9, 30), store.BJ)
    now = min(store._now(), datetime.combine(today, time.max, store.BJ))
    universe = data['scan']['universe']
    forward = data['mode'] == 'seal' and not data['changed'] and not receipts['invalid']
    result = dict(target=data['target'], forward=forward, rows=[], windows=[], actual={}, prior=0)
    if now < start:
        return result
    prior, result['actual'] = _personal(data, start, now)
    delays = [('即时' if not m else f'{m} 分', m) for m in (0, 5, 10, 15, 30)]
    if prior:
        result['prior'] = len(prior)
        minutes = ceil(median(prior))
        delays.append((f'本人 {minutes} 分', minutes))
    result['windows'] = _windows(data, receipts, now, delays)
    candidates = {c for c, r in universe.items() if r['groups']}
    groups = {'候选': candidates, '落选': universe.keys() - candidates}
    exits = {c: _exits(c, r['close'], days, now) for c, r in universe.items()}
    immediate = {}
    for label, minutes in delays:
        point = scout_slots.delayed(start, minutes, start.replace(hour=14, minute=57))
        if not point or point > now:
            result['rows'].append(dict(label=label, issue='已过窗口' if not point else '未到时点'))
            continue
        quotes = scout_slots.snapshot(data['target'], point, now)
        row = dict(label=label, at=point.strftime('%H:%M'), groups={})
        for name, codes in groups.items():
            if codes:
                row['groups'][name], values = _group(codes, quotes, universe, exits, immediate.get(name))
                immediate.setdefault(name, values)
        result['rows'].append(row)
    return result
