"""主板日 K 回看。按研究日折价，盘中越界与收盘确认分开，跟踪原平台。"""
from __future__ import annotations

import json
from collections import Counter
from datetime import date, timedelta

import numpy as np
import pandas as pd

from . import bars, board, company, exchange_calendar, paths
from .horizons import EPS


def _shape(o, h, l, c):
    span = h[-1] - l[-1]
    body = c[-1] - o[-1]
    upper = h[-1] - max(o[-1], c[-1])
    lower = min(o[-1], c[-1]) - l[-1]
    shape = ['十字线' if abs(body) <= .1 * span else '阳线' if body > 0 else '阴线']
    if span == 0:
        shape = ['一字线']
    elif upper >= .5 * span and upper >= 2 * abs(body):
        shape.append('长上影')
    elif lower >= .5 * span and lower >= 2 * abs(body):
        shape.append('长下影')
    if len(c) == 1:
        return '、'.join(shape)
    if l[-1] > h[-2] * (1 + EPS):
        shape.append('向上跳空')
    elif h[-1] < l[-2] * (1 - EPS):
        shape.append('向下跳空')
    elif body * (c[-2] - o[-2]) < 0 and abs(body) > abs(c[-2] - o[-2]) and (
            min(o[-1], c[-1]) <= min(o[-2], c[-2]) and max(o[-1], c[-1]) >= max(o[-2], c[-2])):
        shape.append('实体吞没')
    elif h[-1] < h[-2] and l[-1] > l[-2]:
        shape.append('内包线')
    return '、'.join(shape)


def _follow(days, h, l, c, raw_close, adj):
    """锁住越界时的平台，保留首次失效日和当时成交口径的收盘价。"""
    for i in range(len(c) - 2, max(19, len(c) - 7), -1):
        top, bottom = h[i-20:i].max(), l[i-20:i].min()
        if c[i] > top * (1 + EPS):
            key, event = top, '突破'
            lost = c[i+1:] < key * (1 - EPS)
            state = '回踩守住' if l[-1] <= key * (1 + EPS) else '仍在上方'
        elif c[i] < bottom * (1 - EPS):
            key, event = bottom, '跌破'
            lost = c[i+1:] > key * (1 + EPS)
            state = '反抽未收复' if h[-1] >= key * (1 - EPS) else '仍在下方'
        else:
            continue
        if lost.any():
            j = i + 1 + lost.argmax()
            action = '收复原前低' if event == '跌破' else '跌回原前高下方'
            state = f'{days[j]} 收盘失效（原价 {raw_close[j]:.2f}，同尺度 {c[j]:.4f}，{action}）'
            if event == '跌破' and c[-1] < key * (1 - EPS):
                state += '，本日再次收在原前低下方'
        origin = key * adj[-1] / adj[i]
        return (f'。{days[i]} {event} {key:.4f}，{state}。确认日原收 {raw_close[i]:.2f}，'
                f'当时技术位 {origin:.4f}，按研究日折算 {key:.4f}')
    return ''


def _rights(days, raw, low, close, cash):
    """原始价、参考昨收与折算技术位分列。由因子只能核对价格尺度。"""
    _, _, raw_low, raw_close, _, adj, pre = raw
    notes = []
    for i in np.flatnonzero(adj[1:] != adj[:-1]) + 1:
        if i < len(days) - 25:
            continue
        amount = cash.get(days[i])
        dividend = '每股分红待核' if amount is None else f'税前每股派息 {amount:g} 元'
        if amount is not None:
            dividend += ('，扣息后与参考昨收相符' if abs(raw_close[i-1] - amount - pre[i]) <= .005001
                         else '，仅扣息无法对齐，其他权益待核')
        notes.append(f'{days[i]} 复权因子变动，{days[i-1]} 原收 {raw_close[i-1]:.2f} '
                     f'× {adj[i-1]/adj[i]:.8f} 折至当日 {close[i-1]*adj[-1]/adj[i]:.4f}，'
                     f'参考昨收 {pre[i]:.2f}，当日原收 {raw_close[i]:.2f}（{raw_close[i]/pre[i]-1:+.2%}），{dividend}')
        if i < 20:
            notes.append('变动前连续日线不足20日，旧平台待核')
            continue
        # 新低会滚入次日的窗口。因此另跟踪变动日前的平台，不能据此改写常规20日统计。
        k = i - 20 + low[i-20:i].argmin()
        key = low[k]
        status = '变动日收盘守住'
        if close[i] < key * (1 - EPS):
            status = '变动日同尺度收盘仍跌破'
        elif raw_close[i] < key * adj[-1] / adj[i-1]:
            status = '低于旧价，变动日同尺度收盘守住'
        lost = np.flatnonzero(close[i:] < key * (1 - EPS))
        if len(lost):
            j = i + lost[0]
            if j > i:
                status += f'，{days[j]} 原收 {raw_close[j]:.2f}（同尺度 {close[j]:.4f}）首次跌破'
            recovered = np.flatnonzero(close[j+1:] > key * (1 + EPS))
            if len(recovered):
                t = j + 1 + recovered[0]
                status += f'，{days[t]} 同尺度收盘 {close[t]:.4f} 首次收复'
        notes.append(f'变动前20日技术前低取 {days[k]} 原价 {raw_low[k]:.2f}，按研究日折算 {key:.4f}，{status}')
    if notes:
        notes.append('登记及送转股数、实际到账待核。旧计划留档，委托价和个人实际成交价待回报核对')
    return notes


def _structure(h, l, c, volume, adj):
    high, low, close = h[-21:-1], l[-21:-1], c[-21:-1]
    top, bottom = high.max(), low.min()
    up = c[-1] > top * (1 + EPS)
    down = c[-1] < bottom * (1 - EPS)
    if up:
        state = '收盘突破'
    elif down:
        state = '收盘跌破'
    else:
        events = []
        if h[-1] > top * (1 + EPS):
            events.append('盘中越前高，收盘未突破')
        if l[-1] < bottom * (1 - EPS):
            events.append('盘中破前低，收盘收回')
        state = '、'.join(events) or '收盘在区间内'

    # 与发现页的简单平均真实波幅同口径，取昨日值，今日波动不能反过来扩大今天的区域。
    tr = np.maximum(high[-14:], close[-15:-1]) - np.minimum(low[-14:], close[-15:-1])
    width = min(tr.mean() / 4, (top - bottom) / 4)
    comparable = np.all(adj[-21:-1] == adj[-2])
    zones = []
    levels = [(bottom, '前低'), (top, '前高')] if top > bottom else [(top, '前高低重合')]
    for key, role in levels:
        if abs(c[-1] - key) <= key * EPS:
            role += '临界'
        else:
            role += '支撑' if c[-1] > key else '压力'
        a, b = key - width, key + width
        hits = ((high >= a) & (low <= b)).sum()
        evidence = f'触及{hits}日'
        if comparable:
            v = volume[-21:-1]
            evidence += f'，区内收盘量占{v[(close >= a) & (close <= b)].sum() / v.sum():.0%}'
        else:
            evidence += '，跨复权量待核'
        zones.append(f'{role} {key:.4f}（{a:.4f}–{b:.4f}，{evidence}）')
    position = ''
    if up or down:
        position = '后续收盘跌回前高下方则失效' if up else '后续收盘收回前低上方则失效'
    elif top > bottom:
        position = f'收盘位于前20日区间的{(c[-1]-bottom)/(top-bottom):.0%}'
        if c[-1] > close.max() * (1 + EPS):
            position += f'，已越最高收盘价 {close.max():.4f}'
    return state, '。'.join(filter(None, [position, *zones]))


def _grid(day, codes):
    # 26 根基准窗口内最早的因子变动也需要向前查 20 日平台。整市缺档仍保留空位。
    cursor = date.fromisoformat(day)
    days = []
    while len(days) < 45:
        session = exchange_calendar.is_session(cursor)
        if session is None:
            break
        if session:
            days.append(str(cursor))
        cursor -= timedelta(days=1)
    days.reverse()
    frame = bars.load()
    fields = [*bars.PRICE, 'volume', 'adj', 'preclose']
    keys = ['code', 'date']
    x = frame.loc[frame.date.isin(days) & frame.code.isin(codes), keys + fields]
    x = x.drop_duplicates(keys, keep=False).set_index(keys).apply(pd.to_numeric, errors='coerce')
    grid = x.reindex(pd.MultiIndex.from_product([codes, days])).to_numpy(float).reshape(len(codes), len(days), -1)
    o, h, l, c, _, adj, pre = grid.transpose(2, 0, 1)
    valid = np.isfinite(grid[:, :, :6]).all(axis=2) & (grid[:, :, :6] > 0).all(axis=2)
    valid &= (h >= np.maximum(o, c)) & (l <= np.minimum(o, c))
    # 核对除权接缝，昨收按分取整。因子漏调时只保留断点后的连续部分。
    with np.errstate(divide='ignore', invalid='ignore'):
        expected = c[:, :-1] * adj[:, :-1] / adj[:, 1:]
    broken = (np.abs(expected - pre[:, 1:]) > .005001) | ~np.isfinite(pre[:, 1:]) | (pre[:, 1:] <= 0)
    unknown = np.isfinite(c) & (~np.isfinite(adj) | (adj <= 0))
    unknown[:, :-1] |= broken & valid[:, :-1] & valid[:, 1:]
    valid[:, :-1] &= ~broken
    return days, grid, valid, unknown


def build(day: str) -> dict:
    folder = paths.day_dir(day)
    rows, gaps, sources = [], [], []
    result = dict(summary=f'{day} 收盘未确认，日 K 待核', rows=rows, gaps=gaps, sources=sources)
    if exchange_calendar.is_session(date.fromisoformat(day)) is not True:
        gaps.append('非交易日或交易日历未覆盖')
        return result
    if not (folder / 'market.csv').is_file() or not (folder / 'summary.json').is_file():
        gaps.append(f'{day} 缺收盘快照或复盘摘要，竞价、午间数据不能确认日 K')
        return result
    try:
        summary = json.loads((folder / 'summary.json').read_text(encoding='utf-8'))
        if not isinstance(summary, dict) or summary.get('day') != day or summary.get('partial_snapshot') or (
                '快照只取到' in str(summary.get('source'))):
            gaps.append('复盘日期或收盘快照完整性未核实')
            return result
        snap = pd.read_csv(folder / 'market.csv', dtype=str, encoding='utf-8-sig')
        fields = [*bars.PRICE, 'volume']
        snap['preclose'] = pd.to_numeric(snap.get('preclose'), errors='coerce')
        snap = snap.loc[snap['code'].fillna('').map(board.is_main) & snap['name'].fillna('').map(board.tradable_name),
                        ['code', 'name', 'trade_date', 'preclose', *fields]].copy()
        snap[fields] = snap[fields].apply(pd.to_numeric, errors='coerce')
        usable = snap.trade_date.eq(day) & ~snap.code.duplicated(keep=False) & snap.volume.gt(0)
        if not usable.all():
            gaps.append(f'{(~usable).sum()} 行日期不符、代码重复或无有效成交量')
        snap = snap[usable].sort_values('code').set_index('code')
        if snap.empty:
            gaps.append('无同日有效主板收盘记录')
            return result
        sources.append(f'daily/{day}/market.csv、summary.json（当日主板收盘档）')
        days, grid, valid, unknown = _grid(day, snap.index)
    except (OSError, ValueError, KeyError, EOFError):
        gaps.append('收盘档或日线库无法解析，请核对文件与必需字段')
        return result
    sources.extend(['bars.csv.gz（截至研究日的前复权开高低收，原始手数）',
                    '行情原价为市场实际成交口径。技术位按研究日折算。个人委托价、实际成交价须核对委托及成交回报，日线无法确认。',
                    '此前20日高低点，区域半宽取昨日14日平均真实波幅的1/4，至多为区间宽的1/4。量占比按收盘价归集。',
                    '收盘越过关键价才确认，回看此前5日最近一次确认及首次失效。影线占全幅至少一半且不短于实体两倍。'])
    aligned = np.isclose(grid[:, -1, :5], snap[fields].to_numpy(float), atol=.0001, rtol=0).all(axis=1)
    if len(days) > 1:
        ref_conflict = ~np.isclose(grid[:, -1, 6], snap.preclose.to_numpy(float), atol=.0001, rtol=0)
        valid[ref_conflict, -2] = False
        unknown[ref_conflict, -2] = True
    cash = {}
    # 本机权息档 README 记载 12 月 14 日下载，未记具体时刻，次日起才作旁证。
    if day > '2026-12-14':
        try:
            archive = company._archive(paths.DATA / 'research/factor-study', day, set(snap.index), cash=True)
            cash = {code: dict(events) for code, events in archive['rows'].items()}
            sources.append(f'dividends/events.csv.gz（12月14日下载，税前现金至 {archive["end"]}，无记录为未知，实际到账待核）')
        except (OSError, ValueError, KeyError, EOFError):
            gaps.append('缺可核对的税前分红档，分红待核')
    counts, missing = Counter(), Counter()
    for j, (code, name) in enumerate(snap.name.items()):
        start = np.flatnonzero(~valid[j])
        start = int(start[-1] + 1) if len(start) else 0
        n = len(days) - start
        title = f'{name} {code}'
        if not n or not aligned[j]:
            reason = '当日日线缺失、重复或无效' if not n else '收盘快照与日线冲突'
            if unknown[j, -1]:
                reason = '当日复权因子待核，暂停技术位和跨日判断'
            missing[reason] += 1
            rows.append(dict(code=code, title=f'{title} · 待核', detail=reason))
            continue
        raw = grid[j, start:].T
        v, adj = raw[4:6]
        o, h, l, c = raw[:4] * adj / adj[-1]
        shape = _shape(o, h, l, c)
        detail = [f'市场原价 开{raw[0,-1]:.2f} 高{raw[1,-1]:.2f} 低{raw[2,-1]:.2f} 收{raw[3,-1]:.2f}']
        if start and unknown[j, start-1]:
            detail.append(f'{days[start-1]} 至 {days[start]} 因子或参考昨收待核，暂停跨该段的价格判断')
            missing['复权因子或参考昨收待核'] += 1
        if n > 1 and (np.diff(adj[-26:]) != 0).any():
            detail.extend(_rights(days[start:], raw, l, c, cash.get(code, {})))
        if n >= 7:
            detail.append(f'此前5日涨跌{c[-2]/c[-7]-1:+.2%}')
        if n >= 6 and np.all(adj[-6:] == adj[-1]):
            vx = v[-1] / v[-6:-1].mean()
            label = '放量' if vx >= 1.5 else '缩量' if vx <= .8 else '量能平稳'
            detail.append(f'{label}，前5日均量的{vx:.2f}倍')
        else:
            detail.append('前5日量缺档或跨复权，量能待核')
            missing['前5日量不可比'] += 1
        if n >= 21:
            state, levels = _structure(h, l, c, v, adj)
            detail.append(levels + _follow(days[start:], h, l, c, raw[3], adj))
            counts[state] += 1
        else:
            state = '平台待核'
        if n < 26:
            detail.append(f'连续可核{n}日，' + ('未满前20日' if n < 21 else f'仅可回看此前{n-21}日确认'))
            missing['缺档、复权接缝或历史不足26日'] += 1
        rows.append(dict(code=code, title=f'{title} · {shape} · {state}', detail='。'.join(detail)))
    gaps.extend(f'{k} {v} 只' for k, v in missing.items())
    result['summary'] = f'{day} 主板日 K 回看 {len(rows)} 只，'
    if counts:
        result['summary'] += (f'{sum(counts.values())} 只可核前20日区间，'
                              f'收盘突破 {counts["收盘突破"]} 只，跌破 {counts["收盘跌破"]} 只')
    else:
        result['summary'] += '前20日区间均待核'
    return result
