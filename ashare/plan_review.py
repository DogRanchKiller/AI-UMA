"""本机计划核验：读原版预案与各时点独立存档，不用日线补早盘。"""
from __future__ import annotations

import csv
import json
import math
from datetime import date, datetime, time

from . import board, exchange_calendar, paths, sources, user_picks


def _snapshots(target, codes):
    folder = paths.day_dir(target)
    result = {c: {} for c in codes}
    for key in ('auction', 'midday'):
        frame = sources.saved_table(folder / f'{key}.csv')
        if frame is None or not {'name', 'amount', 'pct'} <= set(frame):
            continue
        for row in frame[frame.code.isin(codes)].itertuples():
            if not isinstance(row.name, str) or not board.tradable_name(row.name):
                continue
            try:
                pct, amount = float(row.pct), float(row.amount)
                price = float(getattr(row, 'close', 0)) if key == 'auction' else None
            except (ValueError, TypeError):
                continue
            if not (math.isfinite(pct) and 0 < amount < math.inf):
                continue
            if price is None or 0 < price < math.inf:
                result[row.code][key] = dict(pct=pct, price=price)
    return result


def _minutes(target, codes):
    """每半天只传有效采样的首尾、极值和时刻；快照之间发生什么未知。"""
    from .minute import SLOTS

    path = paths.DATA / 'minute' / target / 'detail.csv'
    result = {}
    if not path.is_file():
        return result
    slots = set(SLOTS)
    try:
        with path.open(encoding='utf-8-sig', newline='') as f:
            for row in csv.DictReader(f):
                code, hm = row['code'], row['minute']
                if (code not in codes or row['day'] != target or hm not in slots or row['issues'] or row['error']
                        or row['quote_at'][:12] != target.replace('-', '') + hm.replace(':', '')):
                    continue
                try:
                    price, pre = float(row['price']), float(row['preclose'])
                except (ValueError, TypeError):
                    continue
                if not (0 < price < math.inf and 0 < pre < math.inf):
                    continue
                part = 'am' if hm < '12:00' else 'pm'
                sample = result.setdefault(code, {}).setdefault(part, dict(n=0, pre=pre, first=hm))
                if sample['pre'] != pre or hm <= sample.get('at', ''):
                    sample['conflict'] = True
                    continue
                if price < sample.get('low', math.inf):
                    sample.update(low=price, lowAt=hm)
                if price > sample.get('high', 0):
                    sample.update(high=price, highAt=hm)
                sample.update(at=hm, price=price, n=sample['n'] + 1)
    except (OSError, ValueError, KeyError, TypeError, csv.Error):
        return {}
    return result


def _original(day):
    path = paths.REPORTS / f'{day}.html'
    if not path.is_file():
        return None
    html = path.read_text(encoding='utf-8')

    def block(key):
        _, found, tail = html.partition(f'<script type="application/json" id="{key}">')
        return json.loads(tail.partition('</script>')[0]) if found else {}

    uni, auto = block('universe'), block('plan-auto')
    if uni.get('day') != day or not auto:
        return None
    if uni['id'] != user_picks.universe_id(uni['lists']):
        raise ValueError('名单版本不符')
    return uni, auto


def _four_lists(day, codes, quotes, mood):
    """只读信号日的四榜自动版；确认两份名单一致后才能称为榜外。"""
    try:
        archive = _original(day)
        current = user_picks._day_universe(day)
        if not archive or current is None:
            return dict.fromkeys(codes, '四榜原档不全，无法确认是否入榜')
        uni, auto = archive
        if uni['id'] != user_picks.universe_id(current):
            return dict.fromkeys(codes, '四榜名单版本不符，无法核对原预案')
        plans = user_picks._version(dict(market={}, plans=auto['plans']),
                                    [c for group in current.values() for c in group])['plans']
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return dict.fromkeys(codes, '四榜原档异常或版本不符，无法核对原预案')

    prior = user_picks._quotes(day, codes)
    result = {}
    for c in codes:
        groups = '、'.join(user_picks.TITLES[k] for k, group in current.items() if c in group)
        plan = plans.get(c)
        if not groups:
            result[c] = '未入四榜，不适用四榜自动预案'
        elif not plan or not plan.get('trigger') or not plan.get('price'):
            result[c] = f'{groups} · 无完整自动预案，触发条件待核'
        else:
            trigger = plan['trigger']
            label = {'board':'触板', 'ma5':'站上 5 日线', 'dip':'回落至', 'open':'开盘'}[trigger]
            conditions = [f"{label} {plan['price']:.2f} 元"]
            if plan.get('mood'):
                conditions.append('情绪' + user_picks.MOOD_FLOOR[plan['mood']])
            if plan.get('giveup'):
                conditions.append(user_picks.PLAN_GIVEUP[plan['giveup']])
            q = quotes.get(c)
            state = user_picks._check_plan(plan, prior.get(c), q, mood)
            extreme = ''
            if q and trigger in ('dip', 'board', 'ma5'):
                extreme = f"全天最低 {q['low']:.2f} 元，" if trigger == 'dip' else f"全天最高 {q['high']:.2f} 元，"
            result[c] = f"{groups} · {'，'.join(conditions)}。{extreme}{state}"
    return result


def execution(day, target, codes):
    """仅供本机已结算指令逐股复核，榜外同样核对各时段。"""
    from . import evidence, minute

    quotes = user_picks._quotes(target, codes)
    snapshots = _snapshots(target, codes)
    minutes = _minutes(target, codes)
    if day:
        summary = evidence._summary(target) or {}
        mood = summary.get('mood') if summary.get('previous_day') in (None, day) else None
        boards = _four_lists(day, codes, quotes, mood)
    expected = sum(hm < '12:00' for hm in minute.SLOTS)
    result = {}
    for c, row in snapshots.items():
        quote = quotes.get(c)
        auction, midday = row.get('auction'), row.get('midday')
        opening = '竞价缺档或无效，无法对照开盘'
        if auction:
            opening = f"竞价 {auction['price']:.2f} 元（{auction['pct']:+.2f}%）"
            if quote and auction['price'] != quote['open']:
                opening += '，与日线开盘不符'
        noon = f"午间 {midday['pct']:+.2f}%" if midday else '午间缺档或无效，无法核对午间涨幅'
        parts, valid = [], []
        for key, label, total in [('am', '上午', expected), ('pm', '下午', len(minute.SLOTS) - expected)]:
            sample = minutes.get(c, {}).get(key)
            if not sample:
                parts.append(label + '无有效档')
            elif sample.get('conflict') or quote and sample['pre'] != quote['preclose']:
                parts.append(label + '档案冲突，待核')
            else:
                valid.append(sample)
                parts.append(f"{label} {sample['n']}/{total} 档")
        if valid:
            parts.append(f"采样 {sum(s['n'] for s in valid)} 档，{min(s['low'] for s in valid):.2f}–{max(s['high'] for s in valid):.2f} 元")
        result[c] = dict(board=f'{day[5:]} {boards[c]}' if day else '信号日待核，无法匹配四榜',
                         snapshots=f'{opening}。{noon}。', minutes=' · '.join(parts),
                         close=f"收盘 {quote['close']:.2f} 元" if quote else '收盘缺档或无效，无法核对全天行情')
    return result


def batch(day, *, history=False, receipts=()):
    original = _original(day)
    if not original:
        return None
    uni, auto = original
    target = exchange_calendar.next_session(date.fromisoformat(day))
    if not target:
        return dict(day=day, issue='下一交易日待核')
    cut = datetime.combine(target, time(9, 15), user_picks.BJ)
    target = str(target)
    codes = {c for group in uni['lists'].values() for c in group}
    prior = user_picks._quotes(day, codes)
    rows = _snapshots(target, codes)
    result = dict(day=day, target=target, id=uni['id'], rows=rows, auto=auto)
    if history:
        from . import evidence
        locks = [r for r in receipts if r['day'] == day and datetime.fromisoformat(r['locked_at']) < cut]
        if locks:
            lock = sorted(locks, key=lambda r: r['locked_at'])[-1]
            if lock['universe']['id'] == uni['id']:
                result['lock'] = dict(at=lock['locked_at'], codes=lock['picks'], plans=lock.get('plans', {}),
                                      comparison=lock.get('comparison'), note=lock.get('note', ''))
            else:
                result['warning'] = '锁定名单版本不同，个人版待核'
        summary = evidence._summary(target) or {}
        if summary.get('previous_day') in (day, None):
            result['mood'] = summary.get('mood')
        quotes = user_picks._quotes(target, codes)
        minutes = _minutes(target, codes)
    current = user_picks._day_universe(day)
    if current is None or uni['id'] != user_picks.universe_id(current):
        return dict(day=day, issue='当晚名单版本不符')
    with (paths.day_dir(day) / 'picks.csv').open(encoding='utf-8-sig', newline='') as f:
        for item in csv.DictReader(f):
            c = item['code']
            if c in rows:
                rows[c]['name'] = item['name']
    for code, row in rows.items():
        if code in prior:
            pre = prior[code]['close']
            row.update(pre=pre, prevLow=prior[code]['low'], up=board.limit_up(pre))
        if history:
            row.update(minutes.get(code, {}))
            if code in quotes:
                row['close'] = quotes[code]
    return result


def recent(days, generated):
    receipts = user_picks.receipts()
    batches = []
    for day in reversed(days[-10:]):
        target = exchange_calendar.next_session(date.fromisoformat(day))
        if target and (target > generated.date() or target == generated.date() and generated.hour < 15):
            continue
        try:
            item = batch(day, history=True, receipts=receipts)
        except (OSError, ValueError, KeyError, TypeError, csv.Error):
            item = dict(day=day, issue='原计划或行情档无法读取')
        if item:
            batches.append(item)
    return batches
