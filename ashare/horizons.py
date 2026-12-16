"""发现页独立的跨周期量价。每个窗口止于研究日，跨来源的复权只在内存里对齐。"""
from __future__ import annotations

import base64
import gzip
import io
from datetime import date, timedelta

import numpy as np
import pandas as pd

from . import exchange_calendar, paths, patterns

PERIODS = (20, 60, 120, 250)
EPS = 1e-8
FIELDS = ['open', 'high', 'low', 'close', 'volume', 'adj', 'preclose']


def _older(codes, start, end):
    """只读本机原始日线。批量解析日期范围内的行，避免为三千只股票分别创建 DataFrame。"""
    root = paths.DATA / 'raw' / 'baostock_raw_v1'
    if not root.is_dir():
        return pd.DataFrame()
    lo, hi = start.encode(), end.encode()
    buf = io.BytesIO()
    cols = ['date', 'open', 'close', 'high', 'low', 'volume', 'amount', 'adj_factor', 'code']
    for code in codes:
        path = root / (code + '.csv')
        if not path.is_file():
            continue
        with path.open('rb') as f:
            header = f.readline().decode('utf-8-sig').strip().split(',')
            if header[:len(cols)] != cols:
                continue
            suffix = b',' + code.encode() + b'\n'
            for line in f:
                if lo <= line[:10] <= hi:
                    buf.write(line.rsplit(b',', len(header) - 8)[0] + suffix)
    if not buf.tell():
        return pd.DataFrame()
    buf.seek(0)
    return pd.read_csv(buf, names=cols, usecols=[c for c in cols if c != 'amount'],
                       float_precision='round_trip').rename(columns={'adj_factor': 'adj'})


def _extend(b, older, calendar, first):
    """近期段优先。用首个重叠日的同股同价校准旧段；无重叠时用接缝昨收。"""
    if older.empty:
        return b, None, set()
    older = older.loc[older.volume.gt(0) & older.date.le(first)]
    old = older[older.date < first].copy()
    if old.empty:
        return b, None, set()
    calendar.update(old.date.unique())
    prior = max(d for d in calendar if d < first)
    a = old.loc[old.date == prior].set_index('code')
    z = b.loc[b.date == first].set_index('code')
    overlap = older.loc[older.date == first].set_index('code')
    overlap = overlap[~overlap.index.duplicated(keep=False)].reindex(z.index)
    a = a[~a.index.duplicated(keep=False)].reindex(z.index)
    # 接缝日除权时保留原始因子精度，不把按分取整的昨收当成精确除权比例。
    scale = z.adj / overlap.adj.where(overlap.close.eq(z.close))
    bridge = z.adj * z.preclose / (a.adj * a.close)
    scale = scale.where(overlap.close.notna(), bridge)
    valid = np.isfinite(scale) & scale.gt(0) & z.preclose.gt(0) & (
        (a.adj * a.close * scale / z.adj - z.preclose).abs() <= .00500001)
    old['adj'] *= old.code.map(scale.where(valid))
    return pd.concat([old, b], ignore_index=True), first, set(scale.index[valid])


def _relative(values, industries):
    """同业中位数剔除自身。按行业排序一次，跳过当前名次取中间一或两项。"""
    valid = np.isfinite(values) & (industries != '')
    idx = np.flatnonzero(valid)
    idx = idx[np.lexsort((values[idx], industries[idx]))]
    _, counts = np.unique(industries[idx], return_counts=True)
    size = np.repeat(counts, counts)
    start = np.repeat(counts.cumsum() - counts, counts)
    pos = np.arange(len(idx))
    use = size > 1
    left, right = start + (size - 2) // 2, start + (size - 1) // 2
    left, right = left + (pos <= left), right + (pos <= right)
    peer = np.full(len(values), np.nan)
    peer[idx[use]] = values[idx[use]] - (values[idx[left[use]]] + values[idx[right[use]]]) / 2
    n = np.zeros(len(values), int)
    n[idx] = size - 1
    return peer, n


def _candles(grid, codes):
    """按股压缩，浏览器按需解一只。开高低收存实际分、量存百分之一手，因子只记变化。"""
    o, h, low, c, vol, adj, _ = grid
    valid = np.isfinite(adj) & (h >= np.maximum(o, c)) & (low <= np.minimum(o, c))
    raw = np.rint(np.where(valid, grid[:5], 0) * 100).astype('<i8')
    # 将相近价格的差转成连续的低字节，再按字节平面压缩，避免高位的零打散序列。
    raw[:3] -= raw[3]
    raw[3] = np.diff(raw[3], axis=0, prepend=0)
    price = raw[:4].astype('<i4')
    volume = raw[4].astype('<i8')
    result = {}
    for j, code in enumerate(codes):
        a = adj[:, j]
        turns = np.flatnonzero(np.isfinite(a) & (a != np.r_[np.nan, a[:-1]]))
        prices = price[:, :, j].copy().view('u1').reshape(4, len(a), 4).transpose(0, 2, 1)
        volumes = volume[:, j].copy().view('u1').reshape(len(a), 8).T
        payload = prices.tobytes() + volumes.tobytes()
        result[code] = [base64.b64encode(gzip.compress(payload, compresslevel=3, mtime=0)).decode('ascii'),
                        [[int(i), float(a[i])] for i in turns]]
    return result


def _closed_periods(days, i, price, market):
    """用交易日历定位两次收盘，缺交易日时不以相邻报价顶替。"""
    today = date.fromisoformat(days[i])
    following = exchange_calendar.next_session(today)
    ends = {'week': today.weekday() == 4, 'month': (today + timedelta(days=1)).month != today.month}
    if following:
        ends = dict(week=today.isocalendar()[:2] != following.isocalendar()[:2], month=today.month != following.month)
    market['periodEnd'] = ends
    market['closed'] = {}
    result = {}
    for period, done in ends.items():
        result[period] = np.full(price.shape[1], np.nan)
        end = i
        if not done:
            start = today - timedelta(days=today.weekday()) if period == 'week' else today.replace(day=1)
            while end >= 0 and days[end] >= str(start):
                end -= 1
        if end < 0:
            continue
        last = date.fromisoformat(days[end])
        start = last - timedelta(days=last.weekday()) if period == 'week' else last.replace(day=1)
        base = end - 1
        while base >= 0 and days[base] >= str(start):
            base -= 1
        if base < 0:
            continue
        # 同时核对整市缺档和个股停牌，未完成部分的个股缺口不影响上期。
        window = days[base:i+1]
        if any(str(exchange_calendar.next_session(date.fromisoformat(a))) != b for a, b in zip(window, window[1:])):
            continue
        market['closed'][period] = days[end]
        block = price[base:end+1]
        ret = (block[-1] / block[0] - 1) * 100
        result[period] = np.where(np.isfinite(block).all(axis=0), np.where(abs(ret) <= EPS * 100, 0, ret), np.nan)
    return result


def _measure(grid, i, codes, m, prior, days, seam, verified):
    o, high, low, close, volume, adj, _ = grid[:, :i + 1]
    price = close * adj
    high = np.where(high >= np.maximum(o, close), high * adj, np.nan)
    low = np.where(low <= np.minimum(o, close), low * adj, np.nan)
    scale, last = adj[-1], price[-1]
    blank = np.full(len(codes), np.nan)
    rows = m['rows']
    live = np.array([code in rows for code in codes])
    ind = np.array([rows[c][1] if c in rows else '' for c in codes])
    pct = np.array([rows[c][2] if c in rows else np.nan for c in codes], float)
    peer, count = _relative(pct, ind)
    metrics = dict(peer1=peer, n1=count, market1=pct - np.nanmedian(pct))
    metrics.update(_closed_periods(days, i, price, m))
    metrics['r5'] = np.where(np.isfinite(price[-6:]).all(axis=0), (last / price[-6] - 1) * 100, np.nan) if i >= 5 else blank
    # 筛选只看截至当日的有效日线；回调必须在昨天已经发生。
    metrics['seasoned'] = np.isfinite(price).sum(axis=0) >= patterns.MIN_BARS
    if i >= 5:
        five = price[-6:]
        metrics['up5'] = np.where(np.isfinite(metrics['r5']),
                                  (five[1:] > five[:-1] * (1 + EPS)).sum(axis=0), np.nan)
        metrics['range5'] = (five.max(axis=0) / five.min(axis=0) - 1) * 100
        metrics['dip'] = (five[-2] / five[:-2].max(axis=0) - 1) * 100
    else:
        metrics.update(up5=blank, range5=blank, dip=blank)
    # 不把全市场缺档、未知日历或休市日拼成连续窗口。
    m['sessions'] = 0
    for j in range(i, max(i - 24, 0), -1):
        if str(exchange_calendar.next_session(date.fromisoformat(days[j - 1]))) != days[j]:
            break
        m['sessions'] += 1
    breadth = dict(up=int((pct > 0).sum()), mid=float(np.nanmedian(pct)), windows=[])
    outside = np.array([c not in m['lists'] for c in codes])
    for n in PERIODS:
        ma = price[-n:].mean(axis=0) if i >= n - 1 else blank
        before = price[-n-5:-5].mean(axis=0) if i >= n + 4 else blank
        prev = price[-n-1:-1] if i >= n else blank[None, :]
        top, bottom = prev.max(axis=0), prev.min(axis=0)
        valid = live & np.isfinite(top) & np.isfinite(last)
        ret = np.where(valid, (last / prev[0] - 1) * 100, np.nan)
        peer, count = _relative(ret, ind)
        mid = float(np.median(ret[valid])) if valid.any() else None
        higher = valid & (last > top * (1 + EPS))
        lower = valid & (last < bottom * (1 - EPS))
        metrics.update({f'r{n}': ret, f'peer{n}': peer, f'n{n}': count,
                        f'market{n}': ret - mid if mid is not None else blank,
                        f'ma{n}': ma / scale, f'slope{n}': (ma / before - 1) * 100,
                        f'top{n}': top / scale, f'new{n}': np.where(valid, higher, np.nan)})
        breadth['windows'].append(dict(days=n, n=int(valid.sum()), above=int((valid & (last > ma * (1 + EPS))).sum()),
                                       high=int(higher.sum()), low=int(lower.sum()), mid=mid,
                                       out=int((higher & outside).sum()) if m['complete'] else None))
        if n == 60:
            above = valid & (close[-1] > metrics['ma20'] * (1 + EPS))
            fall = above & (metrics['r20'] < -100 * EPS)
            rise = above & (metrics['r20'] > 100 * EPS)
            split = above & (last < ma * (1 - EPS))
            breadth.update(n=int(valid.sum()), above20=int(above.sum()), above60=breadth['windows'][-1]['above'],
                           fall20=int(fall.sum()), rise20=int(rise.sum()), split=int(split.sum()),
                           high60=int(higher.sum()), low60=int(lower.sum()), out60=breadth['windows'][-1]['out'],
                           both=int(((metrics['r20'] > 100 * EPS) & (ret > 100 * EPS)).sum()))
            metrics.update(fall=np.where(valid, fall, np.nan), split=np.where(valid, split, np.nan))
    h20 = high[-21:-1].max(axis=0) if i >= 20 else blank
    l20 = low[-21:-1].min(axis=0) if i >= 20 else blank
    atr = (np.maximum(high[-14:], price[-15:-1]) - np.minimum(low[-14:], price[-15:-1])).mean(axis=0) if i >= 14 else blank
    vx = blank
    if i >= 5:
        jumps = patterns.volume_break(pd.DataFrame(adj[-5:] / adj[-6:-1] - 1)).any(axis=0).to_numpy()
        vx = np.where(jumps | ~np.isfinite(adj[-6:]).all(axis=0), np.nan, volume[-1] / volume[-6:-1].mean(axis=0))
    metrics.update(high20=h20 / scale, low20=l20 / scale, atr=atr / scale, vx=vx,
                   cross=np.where(np.isfinite(h20 / scale), last > h20 * (1 + EPS), np.nan),
                   gentle=np.where(np.isfinite(vx + metrics['new60']), (metrics['new60'] == 1) & (vx < 2), np.nan))
    # 昨天收盘突破此前 20 日收盘平台，今天盘中回踩、收盘仍守住；修复取相反方向。
    ceiling = price[-22:-2].max(axis=0) if i >= 21 else blank
    floor = price[-22:-2].min(axis=0) if i >= 21 else blank
    yesterday = price[-2] if i else blank
    metrics['retest'] = np.where(np.isfinite(ceiling + yesterday + low[-1]),
        (yesterday > ceiling * (1 + EPS)) & (low[-1] <= ceiling * (1 + EPS)) & (last >= ceiling * (1 - EPS)), np.nan)
    metrics['repair'] = np.where(np.isfinite(floor + yesterday + last),
        (yesterday < floor * (1 - EPS)) & (last >= floor * (1 - EPS)), np.nan)
    before = prior.get('peer20', blank)
    metrics['stronger'] = np.where(np.isfinite(before + metrics['peer20']) & (prior.get('ind', '') == ind),
                                  (before <= 100 * EPS) & (metrics['peer20'] > 100 * EPS), np.nan)
    metrics['above'] = np.where(np.isfinite(metrics['r20']), close[-1] > metrics['ma20'] * (1 + EPS), np.nan)
    complete = np.isfinite(price[-251:])
    metrics['short'] = (i < 250) | ~complete[0]
    metrics['gap'] = (~complete & (np.cumsum(complete, axis=0) > 0)).any(axis=0)
    metrics['seam'] = [int(code in verified) if seam and days[i] >= seam else -1 for code in codes]
    return metrics, breadth, dict(ind=ind, peer20=metrics['peer20'])


def _overhead(grid, i, codes):
    """前 120 日按复权收盘归集成交量。遇量纲跳变或缺日截断，不推断真实筹码成本。"""
    _, _, _, close, volume, adj, _ = grid[:, max(0, i-120):i+1]
    comparable = np.isfinite(adj[:-1]) & np.isfinite(adj[1:])
    comparable &= ~patterns.volume_break(pd.DataFrame(adj[1:] / adj[:-1] - 1)).to_numpy()
    lengths = np.logical_and.accumulate(comparable[::-1], axis=0).sum(axis=0)
    result = {}
    for j, code in enumerate(codes):
        n = int(lengths[j])
        if n < 60:
            continue
        past = slice(-n-1, -1)
        prices = close[past, j] * adj[past, j] / adj[-1, j]
        vols = volume[past, j]
        above = prices > close[-1, j] * (1 + EPS)
        groups = np.floor((prices[above] / close[-1, j] - 1) / .02)
        wall = None
        total = vols.sum()
        for group in np.unique(groups):
            mask = groups == group
            weights = vols[above][mask]
            if weights.sum() >= total * .10:
                wall = round(float(np.average(prices[above][mask], weights=weights)), 2)
                break
        result[code] = dict(days=n, above=round(float(vols[above].sum()/total*100), 2), wall=wall)
    return result


def build(b, calendar, market, codes):
    codes = sorted(codes)
    dates = [d for d in sorted(market) if 'rows' in market[d]]
    last = dates[-1]
    calendar = {d for d in calendar if d <= last}
    b = b.loc[b.date.le(last) & b.code.isin(codes), ['date', 'code', *FIELDS]]
    b = b[~b.duplicated(['date', 'code'], keep=False)]
    seam, verified = None, set()
    if len([d for d in calendar if d <= dates[0]]) < 255 and not b.empty:
        first = b.date.min()
        start = str(date.fromisoformat(dates[0]) - timedelta(days=420))
        older = _older(codes, start, first)
        b, seam, verified = _extend(b, older, calendar, first)
    days = sorted(calendar)
    days = days[max(0, days.index(dates[0]) - 254):]
    b = b[b.date.isin(days) & ~b.duplicated(['date', 'code'], keep=False)].set_index(['date', 'code'])
    index = pd.MultiIndex.from_product([days, codes])
    grid = b[FIELDS].reindex(index).to_numpy(float, copy=True).reshape(len(days), len(codes), -1).transpose(2, 0, 1)
    grid[~np.isfinite(grid) | (grid <= 0)] = np.nan
    adj = grid[5]
    adj[~np.isfinite(grid[3]) | ~np.isfinite(grid[4])] = np.nan
    prior, prior_i = {}, -1
    for day in dates:
        i, m = days.index(day), market[day]
        expected = np.array([m['rows'][c][3] if c in m['rows'] else np.nan for c in codes])
        mismatch = np.isfinite(expected) & ~np.isclose(grid[3, i], expected, atol=.0001, rtol=0)
        adj[i, mismatch] = np.nan
        grid[3, i, mismatch] = np.nan
        metrics, breadth, prior = _measure(grid, i, codes, m, prior if prior_i == i - 1 else {}, days, seam, verified)
        prior_i = i
        m['width'] = breadth
        df = pd.DataFrame(metrics, index=codes).loc[list(m['rows'])]
        if day == last:
            keys = ['n', 'above20', 'above60', 'fall20', 'high60', 'low60', 'out60']
            desk = dict(day=day, breadth={k: breadth[k] for k in keys}, stocks={}, bookDates=days,
                        overhead=_overhead(grid, i, codes))
            # 日结需要未复权价；缺成交量视为无有效报价，不能用复权走势给真实持仓估值。
            raw = np.where(np.isfinite(grid[4]), grid[3], np.nan)
            raw = np.where(np.isfinite(raw), np.rint(raw * 100), 0).astype('int64')
            closes = dict(zip(codes, raw.T.tolist()))
            cols = ['r20', 'r60', 'r120', 'r250', 'peer20', 'market20', 'top60', 'high20', 'atr', 'ma20', 'ma60',
                    'new60', 'cross', 'vx', 'retest']
            selected = df[cols].rename(columns={'top60': 'high60'})
            for c, v in selected.astype(object).where(selected.notna(), None).to_dict('index').items():
                name, industry, pct, close = m['rows'][c][:4]
                desk['stocks'][c] = dict(name=name, industry=industry or None, close=close, pct=pct,
                                         rawCents=[p or None for p in closes[c]], **v)
        # 判断先于显示舍入。字段名只存一份，复用已有按代码排列的快照。
        view = df.round(6)
        for row, values in zip(m['rows'].values(), view.astype(object).where(view.notna(), None).values.tolist()):
            row.extend(values)
    return dict(desk=desk, horizons=list(metrics), candleDays=days, candles=_candles(grid, codes), seam=seam)
