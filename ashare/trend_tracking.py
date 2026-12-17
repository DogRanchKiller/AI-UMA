"""逐日回放观察日锁定的平台。盘中只报快照所见，收盘单独核对。"""
from __future__ import annotations

import csv
import math
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from . import exchange_calendar, minute, radar, sources
from .horizons import EPS


def _positive(value):
    try:
        x = float(value)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) and x > 0 else None


def _bars(data, codes, start, end):
    path = data / 'bars.csv.gz'
    result = defaultdict(dict)
    if not path.is_file():
        return result
    fields = {'code', 'date', 'close', 'low', 'high', 'volume', 'adj'}
    with pd.read_csv(path, usecols=lambda col: col in fields, chunksize=50000, float_precision='round_trip') as parts:
        for part in parts:
            selected = part[part.date.between(start, end) & part.code.isin(codes)]
            for row in selected.to_dict('records'):
                result[row['date']][row['code']] = row
    return result


def _snapshot(path, codes):
    frame = sources.saved_table(path, require_date=path.name == 'market.csv')
    if frame is None:
        return {}
    return frame[frame.code.isin(codes)].set_index('code').to_dict('index')


def _minutes(folder, codes):
    """固定名单盘后有核对明细，盘中只有原始档。轮巡始终另存。"""
    quotes = defaultdict(dict)
    suspended = set()
    detail = folder / 'detail.csv'
    if detail.is_file():
        with detail.open(encoding='utf-8-sig', newline='') as f:
            for r in csv.DictReader(f):
                code, hm = r.get('code'), r.get('minute')
                if code not in codes or r.get('day') != folder.name or hm not in minute.SLOTS:
                    continue
                if r.get('issues') == '停牌':
                    suspended.add(code)
                price = _positive(r.get('price'))
                if price and not r.get('issues') and not r.get('error'):
                    quotes[code][hm] = price, _positive(r.get('preclose'))
    for sub in ('slots', 'radar'):
        if (sub == 'slots' and detail.is_file()) or not (folder / sub).is_dir():
            continue
        last = {}
        for hm in minute.SLOTS:
            rows = radar._rows(folder, sub, hm) or {}
            for code in codes.intersection(rows):
                q = rows[code]
                issue = radar._issue(q, folder.name, hm, last.get(code))
                if issue == '停牌':
                    suspended.add(code)
                if not issue:
                    last[code] = q
                    quotes[code][hm] = q['price'], _positive(q.get('preclose'))
    return quotes, suspended


def _auction(row):
    """竞价摘录只存涨幅和成交价。只在分位昨收有唯一解时用它换算。"""
    if not row:
        return '缺档', None, None
    price = _positive(row.get('close'))
    if not price or ('amount' in row and not _positive(row['amount'])):
        return '无有效报价', None, None
    text = f'09:25–09:30 {price:.2f}'
    pre = _positive(row.get('preclose'))
    pct = pd.to_numeric(row.get('pct'), errors='coerce')
    if math.isfinite(pct) and pct > -100:
        text += f'（{pct:+.2f}%）'
        if not pre:
            center = round(price * 100 / (1 + pct / 100))
            candidates = [n / 100 for n in range(center-1, center+2) if n > 0
                          and abs((price * 100 / n - 1) * 100 - pct) <= .005 + EPS]
            if len(candidates) == 1:
                pre = candidates[0]
    return text, price, pre


def _daily(bar, market, previous):
    """仅相邻交易日可按交易所昨收接续复权，断档后等日线因子重新定位。"""
    row = bar or market
    close = _positive(row.get('close'))
    if not close or ('volume' in row and not _positive(row['volume'])):
        return None, None, None, '收盘缺档'
    if bar and market and _positive(market.get('close')) != close:
        return None, None, None, '收盘与快照不符'
    low, high = _positive(row.get('low')), _positive(row.get('high'))
    if (low and low > close) or (high and high < close):
        return None, None, None, '日线价格异常'
    adj = _positive(row.get('adj'))
    pre = _positive(market.get('preclose'))
    if not bar and previous and pre:
        adj = previous / pre
    return close, low, adj, '' if adj else '复权因子缺档'


def _trace(day, anchor, previous, daily, auction, points, suspended, pending):
    close, low, adj, problem = daily
    bid, price, bid_pre = auction
    base = anchor['level'] * anchor['adj']
    # 竞价只引用当时的记录。盘中用快照昨收，不拿当晚开盘价补竞价。
    bid_level = base * bid_pre / previous if previous and bid_pre else None
    bid_below = price and bid_level and price < bid_level * (1-EPS)
    if price:
        bid += ' 平台待核' if not bid_level else ' 低于平台' if bid_below else ' 在平台或以上'
    pre = next((p for _, (_, p) in points if p), bid_pre)
    live_level = base * pre / previous if previous and pre else bid_level
    level = base / adj if adj else live_level
    threshold = (live_level or level) * (1-EPS) if level else None
    replay = bool(points and level and not live_level)
    first = back = ''
    if points:
        begin, end = points[0], points[-1]
        coverage = (f'首 {begin[0]} {begin[1][0]:.2f}，末 {end[0]} {end[1][0]:.2f}，'
                    f'{len(points)}/{len(minute.SLOTS)} 档')
        if len(points) < len(minute.SLOTS):
            coverage += '（部分覆盖）'
        if replay:
            coverage += '，按日线因子回放'
        for hm, (value, _) in points:
            if threshold is None:
                break
            if value < threshold:
                if not first:
                    first = f'首见 {hm} {value:.2f}'
            elif first and not back:
                back = f'首见 {hm} {value:.2f}'
        if bid_below and not first and threshold:
            back = f'竞价后首见 {begin[0]} {begin[1][0]:.2f}'
    else:
        coverage = '分钟缺档'

    if not close and suspended and not points and not price:
        state = '停牌'
    elif not close and pending:
        state = '待收盘'
        if not level:
            state += '，复权口径待核'
        elif points:
            state += '，末档低于平台' if end[1][0] < threshold else '，末档在平台或以上'
    elif problem:
        state = problem
    elif close < level * (1-EPS):
        state = '收盘失守'
    elif first or (low and low < level * (1-EPS)):
        state = '盘中跌破后收回'
    elif bid_below:
        state = '竞价低于平台，收盘收回'
    elif low:
        state = '未跌破'
    else:
        state = '收盘守住，最低价缺档'
    if adj and low and low < level * (1-EPS) and not first:
        first = f'日低 {low:.2f}，时刻未知'
    if (first or bid_below) and not back and adj and close >= level * (1-EPS):
        back = '收盘已收回，时刻未知'
    return [day, f'{level:.2f}' if level else '待核', bid, first or '—', back or '—',
            f'{close:.2f}' if close else '—', state, coverage]


def build(data: Path, asof: str, anchors: list[dict], *, pending=True) -> dict[str, dict]:
    """按观察日/代码返回次交易日至 asof（含）的八列记录。只读取本地存档。"""
    visible = {a['day'] + '/' + a['code']: a for a in anchors if a['day'] <= asof}
    result = {key: dict(summary='等待后续收盘', rows=[]) for key in visible}
    if not visible:
        return result
    start = min(a['day'] for a in visible.values())
    if start == asof:
        return result
    codes = {a['code'] for a in visible.values()}
    bars = _bars(data, codes, start, asof)
    previous = {}
    d = date.fromisoformat(start)
    while d.isoformat() <= asof:
        day = d.isoformat()
        session = exchange_calendar.is_session(d)
        d += timedelta(days=1)
        folder = data / 'daily' / day
        if session is False or (session is None and day not in bars and not folder.is_dir()):
            continue
        market = _snapshot(folder / 'market.csv', codes)
        today = bars[day]
        if day > start:
            bids = _snapshot(folder / 'auction.csv', codes)
            quotes, suspended = _minutes(data / 'minute' / day, codes)
        # 同一只股票的不同观察日各自接续。后一次观察不能替早期断档补因子。
        for key, a in visible.items():
            if a['day'] > day:
                continue
            c = a['code']
            prior = previous.get(key)
            daily = _daily(today.get(c, {}), market.get(c, {}), prior)
            close, _, adj, _ = daily
            if a['day'] == day:
                adj = a['adj']
            else:
                row = _trace(day, a, prior, daily, _auction(bids.get(c)), sorted(quotes[c].items()),
                             c in suspended, pending and day == asof and not market and not today)
                result[key]['rows'].append(row)
            previous[key] = close * adj if close and adj else None

    for item in result.values():
        rows = item['rows']
        if not rows:
            continue
        lost = next((r[0] for r in rows if r[6] == '收盘失守'), None)
        gap = any(r[6] in ('停牌', '收盘缺档', '复权因子缺档', '收盘与快照不符', '日线价格异常') for r in rows)
        status = f'已见收盘失守 {lost}' if lost else '期间有缺档或停牌' if gap else '已核收盘均守住'
        if rows[-1][6].startswith('待收盘') and len(rows) == 1:
            status = '等待后续收盘'
        item['summary'] = f'{status}。{rows[-1][0]} {rows[-1][6]}'
    return result
