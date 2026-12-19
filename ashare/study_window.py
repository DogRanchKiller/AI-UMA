"""按本机雷达留档重放分钟提醒。版本取自条件变化，接收分钟仅作模拟查看起点。"""
import json
from collections import Counter, defaultdict
from datetime import date

from . import board, minute, paths, radar


DELAYS = (5, 10, 15)
SLOTS = minute.SLOTS
NOON = SLOTS.index('11:30')
CLOSE = SLOTS.index('15:00')


def _quotes(folder, stocks, end):
    prices = defaultdict(dict)
    for outside, sub in ((False, 'slots'), (True, 'radar')):
        codes = {c for c, s in stocks.items() if s.get('outside') is outside}
        if not codes:
            continue
        last = {}
        for i, hm in enumerate(SLOTS[:end + 1]):
            rows = radar._rows(folder, sub, hm) or {}
            for code in codes.intersection(rows):
                q = rows[code]
                if not radar._issue(q, folder.name, hm, last.get(code)):
                    prices[code][i] = q['price']
                    last[code] = q
    return prices


def _versions(events, end):
    # 每股每条件分开归并。相同档的冲突以撤销优先，重放次数和到达顺序不改变结果。
    changes = defaultdict(dict)
    breaks = set()
    for event in events:
        hm = event.get('at', '')[:5]
        if hm not in SLOTS or hm > SLOTS[end]:
            continue
        i = SLOTS.index(hm)
        if event.get('label') == '缺数中断' or event.get('received', hm)[:5] != hm:
            breaks.add(i)
        for priority, key in enumerate(('on', 'lost', 'off')):
            for k in event.get(key, []):
                if k != radar.TIMING_ALIAS and k in range(len(radar.KINDS)):
                    changes[k][i] = max(priority, changes[k].get(i, 0))
    for k, points in changes.items():
        for i in breaks:
            points[i] = max(1, points.get(i, 0))
        yield k, sorted(points.items())


def _history(points, prices, outside, end):
    """同一条件重新出现另起版本。午休清空条件，与 radar.replay 一致。"""
    versions = []
    for n, (start, change) in enumerate(points):
        if change:
            continue
        boundary = NOON if start <= NOON else CLOSE
        stop, reason = boundary, '过期待核（午休）' if boundary == NOON else '过期待核（收盘）'
        if n + 1 < len(points):
            at, state = points[n + 1]
            if at <= stop:
                stop, reason = at, ('新版替代', '资料中断待核', '条件撤销')[state]
        if stop > end:
            stop, reason = end + 1, '档案截止，后续待核'
        # 固定档应逐分钟可核。轮巡只核实际轮到的分钟，不能前填价格。
        missing = next((i for i in range(start, stop) if (not outside or i == start) and i not in prices), None)
        if missing is not None and reason != '条件撤销':
            stop, reason = missing, '缺报价待核'
        versions.append((start, stop, reason, missing))
    return versions


def build(day: str) -> dict:
    folder = paths.DATA / 'minute' / date.fromisoformat(day).isoformat()
    sources = [f'{day} 本机分钟雷达 radar.json 条件变化', '腾讯分钟原档 slots / radar，按报价和接收时间核对']
    result = dict(summary='历史回放待核，缺有效分钟信号档。', rows=[], gaps=[], sources=sources)
    try:
        data = json.loads((folder / 'radar.json').read_bytes())
    except (OSError, ValueError):
        data = None
    if (not isinstance(data, dict) or data.get('day') != day or data.get('through') not in SLOTS
            or not isinstance(data.get('stocks'), dict) or data.get('reconstructed')):
        result['gaps'].append('当日原始雷达缺失、日期不符或仅有事后重建，不能确认发生过的版本。')
        return result

    through = data['through']
    end = SLOTS.index(through)
    stocks = {c: s for c, s in data['stocks'].items() if board.is_main(c) and isinstance(s, dict)
              and board.tradable_name(s.get('name') or '') and s.get('events')}
    quotes = _quotes(folder, stocks, end)
    counts = {d: Counter() for d in DELAYS}
    rows = result['rows']
    for code, stock in stocks.items():
        prices = quotes[code]
        for k, points in _versions(stock['events'], end):
            versions = _history(points, prices, stock['outside'], end)
            if not versions:
                continue
            latest = versions[-1]
            status = f'档内最新 V{len(versions)} · {SLOTS[min(end, latest[1])]} {latest[2]}'
            for v, (start, stop, reason, missing) in enumerate(versions, 1):
                price = f'{prices[start]:.2f} 元' if start in prices else '原价待核'
                timing = (f'{SLOTS[stop]} {reason}，距该时点 {stop-start} 分钟' if stop <= end
                          else f'{through} {reason}，剩余时间待核')
                windows = []
                available = 0
                for delay in DELAYS:
                    target = start + delay
                    if target >= stop:
                        state = reason
                    elif target not in prices or missing is not None and target >= missing:
                        state = '缺报价待核'
                    else:
                        state = '有报价'
                        available += 1
                    counts[delay][state] += 1
                    text = f'{SLOTS[target]} {prices[target]:.2f} 元' if state == '有报价' else state
                    windows.append(f'+{delay} 分钟 {text}')
                rows.append(dict(code=code, title=f'{stock["name"]} · {radar.KINDS[k]} · {status}',
                                 detail=f'历史 V{v} · {SLOTS[start]} {price}，{timing}。' + '，'.join(windows) + '。',
                                 available=available, start=SLOTS[start]))

    rows.sort(key=lambda r: (-r['available'], r['code'], r['title'], -SLOTS.index(r['start'])))
    totals = ' / '.join(str(counts[d]['有报价']) for d in DELAYS)
    result['summary'] = (f'历史回放至 {through}，共 {len(rows)} 个条件版本。延迟 5 / 10 / 15 分钟仍有同版报价 '
                         f'{totals} 个，按可核窗口数排列。仅供回看，现时状态待核。')
    result['gaps'].append('以程序接收分钟模拟查看，按同一交易时段的分钟档比较。实际查看、计划有效期和成交未知。'
                          '午休和收盘停止沿用旧版，失效时点按事后观察标注。')
    if end < CLOSE:
        result['gaps'].append(f'当日只到 {through}，此后资料待核。')
    if any(c['缺报价待核'] for c in counts.values()):
        missing = ' / '.join(str(counts[d]['缺报价待核']) for d in DELAYS)
        result['gaps'].append(f'5 / 10 / 15 分钟缺报价待核 {missing} 个，含未轮到、缺档或异常报价。')
    result['counts'] = {str(d): dict(c) for d, c in counts.items()}
    return result
