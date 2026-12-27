"""普通轮巡首次触发的延迟报价。仅复用原批次空位，独立存档和离线复算。"""
import argparse
import json
import math
import re
from collections import Counter, defaultdict
from pathlib import Path

from . import board, radar

DELAYS = (5, 10, 15)
_TIME = re.compile(r'[0-9]{2}:[0-5][0-9]:[0-5][0-9]')


def targets(folder, fixed, *, minute=None, previous=None):
    """雷达按时间追加事件。盘中只取目标档，不能用末次状态筛选或排序。"""
    data = json.loads((folder/'radar.json').read_bytes())
    if data['day'] != folder.name or data.get('reconstructed'):
        raise ValueError('延迟采样需要同日原始雷达')
    through = data['through']
    fixed = set(fixed)
    due = defaultdict(list)
    for code, stock in data['stocks'].items():
        if not stock.get('outside') or code in fixed or not board.is_main(code):
            continue
        for event in stock['events']:
            at, received = event.get('at', ''), event.get('received', '')
            if not event.get('on') or not _TIME.fullmatch(at) or not _TIME.fullmatch(received):
                continue
            hm = at[:5]
            if (hm > through or (minute and hm >= minute) or received[:5] != hm or received < at
                    or not ('09:30' <= hm <= '11:30' or '13:00' <= hm <= '15:00')):
                continue
            on = [j for j in event['on'] if type(j) is int and 0 <= j < len(radar.KINDS) and j != radar.TIMING_ALIAS]
            price = event.get('price')
            if not on or not isinstance(price, (float, int)) or not math.isfinite(price) or price <= 0:
                continue
            start = int(hm[:2])*60 + int(hm[3:])
            for delay in DELAYS:
                hour, mins = divmod(start + delay, 60)
                target = f'{hour:02d}:{mins:02d}'
                if minute is None or target in (minute, previous):
                    due[target].append(dict(code=code, at=at, received=received, price=price, on=on,
                                            delay=delay, minute=target))
            break
    return through, due


def allocate(items, fixed, rotating, batch):
    """已轮到的免费复用。其余按长延迟、早收到、代码顺序分配原尾批。"""
    slots = (-len(fixed)) % batch
    spare = (-len(rotating)) % batch
    rotating = set(rotating)
    extra = {'fixed': [], 'rotation': []}
    # 原档全部分配完才轮到补采。同股的三个目标相隔五分钟，两个队列不会重码。
    for item in sorted(items, key=lambda x: ('target_minute' in x, -x['delay'], x['received'], x['code'])):
        code = item['code']
        if code in rotating:
            route = 'reuse'
        elif len(extra['fixed']) < slots:
            route = 'fixed'
        elif len(extra['rotation']) < spare:
            route = 'rotation'
        else:
            route = 'overflow'
        item['route'] = route
        if route in extra:
            extra[route].append(code)
    return extra


def _observe(day, item, quote, reason=''):
    # 盘口缺失与报价本身无效分列。保留腾讯原始秒数，不能据此推定成交。
    issue = reason or radar._issue(quote, day, item['minute'], None)
    book = ''
    if not issue:
        if quote.get('ask') is None:
            book = '缺卖一价'
        elif quote.get('ask_volume') is None:
            book = '缺卖一量'
        elif quote['ask'] <= 0 or quote['ask_volume'] <= 0:
            book = '无正卖一价量'
        elif quote.get('limit_up') and quote['ask'] > quote['limit_up']:
            book = '卖一超涨停价'
        elapsed = item['delay']*60 + int(quote['quote_at'][-2:]) - int(item['received'][-2:])
        item = dict(item, elapsed_seconds=elapsed + (60 if 'target_minute' in item else 0))
    return dict(item, quote=quote, exact=not issue, has_ask=not issue and not book,
                status=issue or book or '有卖一价量')


def save(folder, hm, through, items, quotes):
    slot = dict(day=folder.name, minute=hm, through=through, source='腾讯', rows={})
    for item in items:
        key = 'supplement' if 'target_minute' in item else 'rows'
        slot.setdefault(key, {})[item['code']] = _observe(
            folder.name, item, quotes.get(item['code']), '容量不足' if item['route'] == 'overflow' else '')
    radar._save(slot, folder/'followup'/(hm.replace(':', '')+'.json'))


def _read_items(folder, hm, items):
    """按复算的名单和路径取原件。自然轮巡始终以雷达原件为准。"""
    try:
        slot = json.loads((folder/'followup'/(hm.replace(':', '')+'.json')).read_bytes())
        if (not isinstance(slot, dict) or slot.get('day') != folder.name or slot.get('minute') != hm
                or slot.get('source') != '腾讯' or not isinstance(slot.get('rows'), dict)):
            slot = {}
    except (OSError, ValueError):
        slot = {}
    original = {}
    if any(x['route'] == 'reuse' for x in items):
        original = radar._rows(folder, 'radar', hm) or {}
    rows = []
    for item in items:
        code = item['code']
        reason = ''
        quote = None
        if item['route'] == 'reuse':
            quote = original.get(code)
        elif item['route'] == 'overflow':
            reason = '容量不足'
        else:
            saved = slot.get('supplement' if 'target_minute' in item else 'rows', {})
            sample = saved.get(code) if isinstance(saved, dict) else None
            if not isinstance(sample, dict) or any(sample.get(k) != v for k, v in item.items()):
                reason = '采样记录不符' if sample else '缺采样档'
            else:
                quote = sample.get('quote')
        rows.append(_observe(folder.name, item, quote, reason))
    return rows


def _pending(rows, hm):
    # 有效且足时就锁定，不根据卖一、价格或后续回包决定是否补采。
    return [dict(code=r['code'], at=r['at'], received=r['received'], price=r['price'], on=r['on'],
                 delay=r['delay'], target_minute=r['minute'], minute=hm)
            for r in rows if not r['exact'] or r['elapsed_seconds'] < r['delay']*60]


def schedule(folder, due, fixed, base, slots, i, batch):
    """盘中仅复核前一自然分钟的原目标，补采不再递延。"""
    hm = slots[i]
    items = list(due.get(hm, []))
    if hm not in ('09:30', '13:00') and (prior := due.get(slots[i-1])):
        allocate(prior, fixed, radar.rotation(base, i-1), batch)
        items.extend(_pending(_read_items(folder, slots[i-1], prior), hm))
    return items, allocate(items, fixed, radar.rotation(base, i), batch)


def _window_row(row, reason=''):
    start = row['delay']*60
    elapsed = row.get('elapsed_seconds')
    usable = row['exact'] and start <= elapsed < start+60
    if row['exact'] and not usable:
        reason = reason or ('未满目标秒数' if elapsed < start else '已超出足时窗口')
    return dict(row, target_minute=row.get('target_minute', row['minute']), elapsed_seconds=elapsed,
                usable=usable, has_ask=usable and row['has_ask'], status=reason or row['status'])


def replay(folder):
    """只读指定交易日目录。旧档可复算容量，仅实存的原轮巡或延迟报价计入覆盖。"""
    from .minute import BATCH, SLOTS

    folder = Path(folder)
    plan = json.loads((folder/'plan.json').read_bytes())
    base = json.loads((folder/'radar-base.json').read_bytes())
    if plan['day'] != folder.name or base['day'] != folder.name:
        raise ValueError('延迟采样计划日期不符')
    fixed = plan['codes']
    through, due = targets(folder, fixed)
    rows, selected = [], {}
    pending = defaultdict(list)
    for hm, items in sorted(due.items()):
        if hm not in SLOTS or hm > through:
            reason = ('午休' if hm < '13:00' else '闭市') if hm not in SLOTS else '未到档'
            rows.extend(_observe(folder.name, dict(x, route='skip'), None, reason) for x in items)
            continue
        i = SLOTS.index(hm)
        allocate(items, fixed, radar.rotation(base, i), BATCH)
        observed = _read_items(folder, hm, items)
        rows.extend(observed)
        if hm not in ('11:30', '15:00') and hm < through:
            pending[SLOTS[i+1]].extend(_pending(observed, SLOTS[i+1]))
    for hm, items in pending.items():
        if not items:
            continue
        allocate(due.get(hm, []) + items, fixed, radar.rotation(base, SLOTS.index(hm)), BATCH)
        for r in _read_items(folder, hm, items):
            selected[r['code'], r['delay']] = _window_row(r)
    full_rows = []
    for r in rows:
        window = selected.get((r['code'], r['delay']))
        if window is None:
            reason = ''
            if r['route'] != 'skip' and (not r['exact'] or r['elapsed_seconds'] < r['delay']*60):
                reason = {'11:30': '午休', '15:00': '闭市'}.get(r['minute'], '补采未到档')
                reason = ('原档未满目标秒数' if r['exact'] else r['status']) + '，' + reason
            window = _window_row(r, reason)
        full_rows.append(window)
    summary = {}
    exact_sets, strict_sets, window_sets = [], [], []
    full_summary = {}
    for delay in DELAYS:
        group = [r for r in rows if r['delay'] == delay]
        valid = [r for r in group if r['exact']]
        exact_sets.append({r['code'] for r in valid})
        strict_sets.append({r['code'] for r in valid if r['elapsed_seconds'] >= delay*60 and r['has_ask']})
        window = [r for r in full_rows if r['delay'] == delay]
        window_sets.append({r['code'] for r in window if r['has_ask']})
        full_summary[str(delay)] = dict(usable=sum(r['usable'] for r in window), has_ask=len(window_sets[-1]),
                                        supplement_routes=dict(Counter(r['route'] for r in window
                                                                       if r['target_minute'] != r['minute'])),
                                        statuses=dict(Counter(r['status'] for r in window)))
        summary[str(delay)] = dict(total=len(group), due=sum(r['route'] != 'skip' for r in group),
                                   exact=len(valid), has_ask=sum(r['has_ask'] for r in valid),
                                   short_delay=sum(r['elapsed_seconds'] < delay*60 for r in valid),
                                   routes=dict(Counter(r['route'] for r in group)),
                                   statuses=dict(Counter(r['status'] for r in group)))
    intersections = {}
    for key, sets in [('exact', exact_sets), ('full_delay_with_ask', strict_sets),
                      ('full_delay_window_with_ask', window_sets)]:
        codes = sorted(set.intersection(*sets))
        intersections[key] = dict(count=len(codes), codes=codes)
    return dict(day=folder.name, through=through, scope='榜外轮巡', start_basis='雷达触发报价接收时间',
                notified_at=None, notification_status='送达未采集', comparison_scope='仅同日同股三档交集',
                summary=summary, intersections=intersections, rows=rows,
                full_delay_rows=full_rows, full_delay_summary=full_summary)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder', type=Path, help='含 plan.json、radar-base.json 和 radar.json 的日期目录')
    parser.add_argument('--summary', action='store_true', help='只输出分档汇总')
    args = parser.parse_args()
    result = replay(args.folder)
    if args.summary:
        del result['rows']
        del result['full_delay_rows']
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
