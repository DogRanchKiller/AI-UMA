"""按市场交易日对齐的本机样本；所有收益和涨幅均以百分数表示。"""
from __future__ import annotations

import mmap
import os
import shutil
import sys
import tempfile

import numpy as np
import pandas as pd

from .. import bars, board, paths, patterns, sources
from . import history


HORIZONS = (1, 3, 5, 20, 60)
_BATCH_STOCKS = 128
_MMAP_MIN_BYTES = 64 * 1024**2


def _identity(daily, dates, stocks):
    shape = len(dates), len(stocks)
    eligible = np.ones(shape, dtype=bool)
    known = np.zeros(shape, dtype=bool)
    flags = history.st_flags(daily.parent)
    if len(flags):
        i = dates.get_indexer(flags.index.get_level_values('date'))
        j = stocks.get_indexer(flags.index.get_level_values('code'))
        hit = (i >= 0) & (j >= 0)
        known[i[hit], j[hit]] = True
        eligible[i[hit], j[hit]] = flags.to_numpy()[hit] == 0
    snapshots = {}
    for i, day in enumerate(dates):
        file = daily / day / 'market.csv'
        if not file.is_file():
            continue  # 无当日名称的旧截面仅作探索，不使用现名回填。
        snap = sources.saved_table(file, require_date=True)
        if snap is None or not {'name', 'close'} <= set(snap):
            eligible[i] = False
            continue
        snap = snap.set_index('code').reindex(stocks)
        known[i] |= snap.name.notna().to_numpy()
        eligible[i] &= snap.name.fillna('').map(board.tradable_name).to_numpy()
        snapshots[i] = pd.to_numeric(snap.close, errors='coerce').to_numpy()
    return eligible, known, snapshots


def _selection(batches, dates, stocks, daily, breaks, coverage):
    # 第一遍只确定连续性和入样位置。整段交易日始终在同一批内，不截断滚动窗口。
    eligible, known, snapshots = _identity(daily, dates, stocks)
    continuous = np.zeros(eligible.shape, dtype=bool)
    mismatch = np.zeros_like(continuous)
    for cols, part, idx in batches():
        if 'isST' in part:
            flags = pd.to_numeric(part.isST, errors='coerce')
            # 任一来源报 ST 即排除（同日重复记录也取最大值）。
            for flag in (0, 1):
                hit = flags.eq(flag).fillna(False).to_numpy() & (idx[0] >= 0)
                pos = idx[0][hit], idx[1][hit]
                known[:, cols][pos] = True
                if flag:
                    eligible[:, cols][pos] = False
        prices = np.full(continuous[:, cols].shape, np.nan)
        prices[idx] = part.close
        for i, snap in snapshots.items():
            mismatch[i, cols] = ~np.isclose(prices[i], snap[cols], rtol=0, atol=.0001)
        prices[idx] *= part.adj.to_numpy()
        prices[mismatch[:, cols]] = np.nan
        continuous[:, cols] = pd.DataFrame(prices).rolling(61).count().eq(61).to_numpy()
    seam = np.full(len(stocks), len(dates))
    for code, day in (breaks or {}).items():
        i, j = dates.get_loc(day), stocks.get_loc(code)
        seam[j] = i
        continuous[i:i + 60, j] = False
    if coverage is not None:
        coverage.update(identity_rows=int((known & continuous & eligible).sum()),
                        excluded_rows=int((continuous & ~eligible).sum()))
    continuous &= eligible
    return continuous, eligible, known, mismatch, seam, [dates[i] for i in snapshots]


def _result_columns(values, size, root):
    """大样本的浮点列共用一个无名临时文件，由最后一个数组视图持有。"""
    floats = [name for name, col in values.items() if col.dtype == np.float64]
    length = size * len(floats) * np.dtype(np.float64).itemsize
    mapped = {}
    if (length >= _MMAP_MIN_BYTES and sys.platform == 'linux' and root == paths.DATA
            and paths.enabled('formal') and hasattr(os, 'posix_fallocate')):
        try:
            # 使用数据盘而非可能位于内存的 /tmp。先实际留足空间，避免稀疏文件写满时 SIGBUS。
            if shutil.disk_usage(root).free >= length + 1024**3:
                with tempfile.TemporaryFile(dir=root) as file:
                    os.posix_fallocate(file.fileno(), 0, length)
                    buffer = mmap.mmap(file.fileno(), length, access=mmap.ACCESS_WRITE)
                block = np.ndarray((len(floats), size), dtype=np.float64, buffer=buffer)
                mapped = dict(zip(floats, block))
        except OSError:
            pass  # 文件系统不支持预分配或空间不足时仍用原精度内存列。
    return {name: mapped[name] if name in mapped else np.empty(size, dtype=col.dtype)
            for name, col in values.items()}


def _panel(frame, calendar, track, daily, *, breaks=None, coverage=None):
    dates, stocks = pd.Index(calendar), pd.Index(sorted(frame.code.unique()))
    # history.load 已按股票排列，直接切片；外部传入乱序日线时只排序行号。
    stock_ids = stocks.get_indexer(frame.code)
    order = None if pd.Index(stock_ids).is_monotonic_increasing else stock_ids.argsort(kind='stable')
    edges = np.arange(0, len(stocks), _BATCH_STOCKS)
    bounds = np.searchsorted(stock_ids, edges, sorter=order).tolist() + [len(frame)]

    def batches():
        for k, start in enumerate(edges):
            cols = slice(start, start + _BATCH_STOCKS)
            rows = slice(bounds[k], bounds[k + 1])
            if order is not None:
                rows = order[rows]
            part = frame.iloc[rows]
            idx = dates.get_indexer(part.date), stock_ids[rows] - start
            yield cols, part, idx

    continuous, eligible, known, mismatch, seam, verified = _selection(
        batches, dates, stocks, daily, breaks, coverage)
    listed = np.zeros(eligible.shape, dtype=bool)
    i, j = dates.get_indexer(track.date), stocks.get_indexer(track.code)
    hit = (i >= 0) & (j >= 0)
    listed[i[hit], j[hit]] = True
    # 每日分配一段连续行号，按代码递增写入，不保留分表也不再拼接、排序。
    counts = continuous.sum(axis=1)
    offsets = counts.cumsum() - counts
    size = int(counts.sum())
    date_values = np.asarray(calendar, dtype=object)
    code_values = stocks.to_numpy(dtype=object)
    data = {'date': np.repeat(date_values, counts), 'code': np.empty(size, dtype=object)}
    for cols, part, idx in batches():
        selected = continuous[:, cols].nonzero()
        days, columns = selected
        count = continuous[:, cols].sum(axis=1)
        dest = np.arange(len(days)) + np.repeat(offsets - (count.cumsum() - count), count)
        offsets += count
        data['code'][dest] = code_values[cols][columns]
        values = _features(part, idx, selected, eligible[:, cols], known[:, cols], listed[:, cols],
                           mismatch[:, cols], seam[cols], date_values)
        if cols.start == 0:
            data.update(_result_columns(values, size, daily.parent))
        for name, column in values.items():
            data[name][dest] = column
        del values
    # 逐列推断字符串（全空的结果日仍为 object），避免同时留两份日期列。
    for name, column in data.items():
        if column.dtype == object:
            data[name] = pd.Series(column, copy=False)
    return pd.DataFrame(data, copy=False), verified


def _features(frame, idx, selected, eligible, known, listed, mismatch, seam, date_values):
    def wide(values, fill=np.nan):
        grid = np.full(eligible.shape, fill)
        grid[idx] = values
        return pd.DataFrame(grid)

    scale = wide(frame.adj).mask(mismatch)
    raw = wide(frame.close)
    close = raw * scale
    high, low = wide(frame.high) * scale, wide(frame.low) * scale
    volume = wide(frame.volume)
    days, columns = selected
    data = {'close': raw.to_numpy()[selected], 'identity_known': known[selected]}
    for n in (1, 5, 20, 60):
        data[f'r{n}'] = ((close / close.shift(n) - 1) * 100).to_numpy()[selected]
        if n > 1:
            data[f'ma{n}'] = (close.rolling(n).mean() / scale).to_numpy()[selected]
    split = patterns.volume_break(scale.pct_change(fill_method=None)).rolling(5).max().eq(1)
    data['vx'] = (volume / volume.shift().rolling(5).mean()).mask(split).to_numpy()[selected]
    data['high20'] = (high.shift().rolling(20).max() / scale).to_numpy()[selected]
    data['low20'] = (low.shift().rolling(20).min() / scale).to_numpy()[selected]
    prev = close.shift()
    tr = np.maximum(high, prev) - np.minimum(low, prev)
    data['atr'] = (tr.rolling(14).mean() / scale).to_numpy()[selected]
    upper = patterns.upper_limit(frame.preclose)
    data['is_limit'] = wide(patterns.closed_at_limit(frame, upper), False).to_numpy()[selected]
    data['listed'] = listed[selected]

    calendar = date_values
    opening = wide(frame.open) * scale
    data['next_eligible'] = (days + 1 < len(calendar)) & (eligible & scale.notna().to_numpy())[
        np.minimum(days + 1, len(calendar)-1), columns]
    entry = opening.where(wide(frame.open < upper, False) & eligible).shift(-1).to_numpy()[selected]
    sell = opening.where(wide(frame.open > patterns._limit(frame.preclose, .9), False))
    # 计划卖出当天无成交则顺延，收益和实际可知日期必须来自同一个开盘。
    filled = sell.bfill(limit=3).to_numpy()
    actual = pd.DataFrame(np.where(sell.notna(), np.arange(len(calendar))[:, None], np.nan)).bfill(limit=3).to_numpy()
    for h in HORIZONS:
        target = days + 1 + h
        in_range = (target < len(calendar)) & np.isfinite(entry)
        ix = target[in_range], columns[in_range]
        valid = np.flatnonzero(in_range)[np.isfinite(filled[ix])]
        if (seam < len(calendar)).any():
            # 接缝校验失败，不能用另一基准的价格给旧信号结算，顺延卖出也一样。
            cut = seam[columns[valid]]
            valid = valid[(days[valid] >= cut) | (actual[target[valid], columns[valid]] < cut)]
        sale = target[valid], columns[valid]
        ret, end = np.full(len(days), np.nan), np.full(len(days), None, dtype=object)
        ret[valid] = (filled[sale] / entry[valid] - 1 - patterns.COST) * 100
        end[valid] = date_values[actual[sale].astype(int)]
        data[f'y{h}'], data[f'end{h}'] = ret, end
    return data


def load(data=None, *, through=None):
    data = paths.DATA if data is None else data
    b, calendar, coverage, breaks = history.load(data, through=through)
    file = data / 'track.csv'
    track = (pd.read_csv(file, encoding='utf-8-sig', dtype={'code': str, 'date': str}) if file.is_file()
             else pd.DataFrame(columns=['date', 'code', 'list']))
    track = track[track.date <= calendar[-1]].reset_index(drop=True)
    panel, verified = _panel(b, calendar, track, data / 'daily', breaks=breaks, coverage=coverage)
    if panel.empty or not panel.date.eq(calendar[-1]).any():
        raise ValueError('最新交易日无连续 61 日的有效主板样本，请核对日线和同日快照')
    lines = []
    if coverage['seed_rows']:
        lines.append(f"起步日线 {coverage['seed_start']} 至 {coverage['seed_end']}，"
                     f"{coverage['seed_codes']:,} 只主板股；另接本机 {coverage['tail_rows']:,} 条日线，"
                     f"其中 {coverage['new_codes']} 只仅见于增量库。{coverage['seams']:,} 只已对齐后复权因子，"
                     f"{coverage['broken_seams']} 只未通过校验，未通过的跨缝特征和收益不计。")
    else:
        lines.append('未读到有效起步日线，仅使用本机增量库。')
    lines.extend([f"{len(verified)} 个交易日有同日名称快照；合并逐日 ST 标记后，"
                  f"{coverage['identity_rows']:,} 个入样股票日可核身份，"
                  f"其余 {len(panel) - coverage['identity_rows']:,} 个未用现名倒填，可能混入历史 ST。",
                  '起步库缺已退市股，有幸存者偏差。停牌或缺档不补平，连续 61 日重新计数；历史涨跌停制度差异会影响成交估算。'])
    coverage['lines'] = lines
    return dict(day=calendar[-1], data=data, out=data / 'research' / 'model-lab', bars=b[bars.COLS],
                calendar=calendar, track=track, panel=panel, verified=verified, coverage=coverage, breaks=breaks)
