"""按市场交易日对齐的本机样本；所有收益和涨幅均以百分数表示。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .. import bars, board, paths, patterns, sources
from . import history


HORIZONS = (1, 3, 5, 20, 60)


def _panel(frame, calendar, track, daily, *, breaks=None, coverage=None):
    codes = sorted(frame.code.unique())
    dates, stocks = pd.Index(calendar), pd.Index(codes)
    idx = dates.get_indexer(frame.date), stocks.get_indexer(frame.code)

    def wide(values, fill=np.nan):
        grid = np.full((len(calendar), len(codes)), fill)
        grid[idx] = values
        return pd.DataFrame(grid)

    scale = wide(frame.adj)
    raw = wide(frame.close)
    eligible = np.ones(scale.shape, dtype=bool)
    known = np.zeros(scale.shape, dtype=bool)
    flags = history.st_flags(daily.parent, frame)
    if len(flags):
        i = dates.get_indexer(flags.index.get_level_values('date'))
        j = stocks.get_indexer(flags.index.get_level_values('code'))
        hit = (i >= 0) & (j >= 0)
        known[i[hit], j[hit]] = True
        eligible[i[hit], j[hit]] = flags.to_numpy()[hit] == 0
    verified = []
    for i, day in enumerate(calendar):
        file = daily / day / 'market.csv'
        if not file.is_file():
            continue  # 无当日名称的旧截面仅作探索，不使用现名回填。
        snap = sources.saved_table(file, require_date=True)
        if snap is None or not {'name', 'close'} <= set(snap):
            eligible[i] = False
            continue
        snap = snap.set_index('code').reindex(codes)
        known[i] |= snap.name.notna().to_numpy()
        eligible[i] &= snap.name.fillna('').map(board.tradable_name).to_numpy()
        match = np.isclose(raw.iloc[i], pd.to_numeric(snap.close, errors='coerce'), rtol=0, atol=.0001)
        scale.iloc[i, ~match] = np.nan
        verified.append(day)

    close = raw * scale
    high, low = wide(frame.high) * scale, wide(frame.low) * scale
    volume = wide(frame.volume)
    continuous = close.rolling(61).count().eq(61).to_numpy(copy=True)
    seam = np.full(len(codes), len(calendar))
    for code, day in (breaks or {}).items():
        i, j = dates.get_loc(day), stocks.get_loc(code)
        seam[j] = i
        continuous[i:i + 60, j] = False
    selected = (continuous & eligible).nonzero()
    if coverage is not None:
        coverage.update(identity_rows=int(known[selected].sum()), excluded_rows=int((continuous & ~eligible).sum()))
    days, columns = selected
    date_values = np.array(calendar, dtype=object)
    data = {'date': date_values[days], 'code': np.array(codes, dtype=object)[columns],
            'close': raw.to_numpy()[selected], 'identity_known': known[selected]}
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
    listed = np.zeros(scale.shape, dtype=bool)
    i, j = dates.get_indexer(track.date), stocks.get_indexer(track.code)
    hit = (i >= 0) & (j >= 0)
    listed[i[hit], j[hit]] = True
    data['listed'] = listed[selected]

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
        if breaks:
            # 接缝校验失败，不能用另一基准的价格给旧信号结算，顺延卖出也一样。
            cut = seam[columns[valid]]
            valid = valid[(days[valid] >= cut) | (actual[target[valid], columns[valid]] < cut)]
        sale = target[valid], columns[valid]
        ret, end = np.full(len(days), np.nan), np.full(len(days), None, dtype=object)
        ret[valid] = (filled[sale] / entry[valid] - 1 - patterns.COST) * 100
        end[valid] = date_values[actual[sale].astype(int)]
        data[f'y{h}'], data[f'end{h}'] = ret, end
    return pd.DataFrame(data), verified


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
