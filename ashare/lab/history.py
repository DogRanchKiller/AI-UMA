"""只读本机不复权日线，按股票接续后复权因子。"""
from __future__ import annotations

import json

import numpy as np
import pandas as pd

from .. import bars, board, exchange_calendar


def _seed(root, end):
    parts = []
    fields = {*bars.COLS, 'adj_factor', 'isST'}
    for file in sorted(root.glob('*.csv')):
        if not board.is_main(file.stem):
            continue
        part = pd.read_csv(file, encoding='utf-8-sig', float_precision='round_trip',
                           usecols=fields.__contains__)
        if 'code' in part:
            part = part[part.code.eq(file.stem)]
        else:
            part['code'] = file.stem
        parts.append(part)
    if not parts:
        return pd.DataFrame(columns=bars.COLS)
    old = pd.concat(parts, ignore_index=True).rename(columns={'adj_factor': 'adj'})
    # 增量库可能是历史截面，不能把原始文件更晚的行情带进来。
    return old.loc[old.date.between('2019-01-01', end)]


def _valid(b):
    if b.empty:
        return b
    valid = ~b.duplicated(['date', 'code'], keep=False)
    for col in (*bars.PRICE, 'volume', 'adj'):
        valid &= np.isfinite(b[col]) & b[col].gt(0)
    valid &= (b.high.ge(b.open) & b.high.ge(b.close) & b.low.le(b.open) & b.low.le(b.close))
    return b.loc[valid].sort_values(['code', 'date'], ignore_index=True)


def _join(old, new, calendar, stats):
    # 起步库不同股票的末日并不相同，不能按全库最大日一刀切。
    prev = old.groupby('code', sort=False)[['close', 'adj']].shift()
    old['preclose'] = (prev.close * prev.adj / old.adj).round(2)
    if new.empty:
        return old, {}
    last = old.drop_duplicates('code', keep='last').set_index('code')
    boundary = new.code.map(last.date)
    overlap = new.loc[new.date.eq(boundary)].set_index('code')
    tail = new.loc[boundary.isna() | new.date.gt(boundary)].copy()
    first = tail.drop_duplicates('code').set_index('code')
    first = first.loc[first.index.intersection(last.index)]
    anchor = last.loc[first.index]
    match = overlap.reindex(first.index)
    # 优先用同价重叠日校准；没有重叠时才用首个成交日的除权昨收。
    ratio = anchor.adj / match.adj
    bridge = anchor.close * anchor.adj / (first.preclose * first.adj)
    ratio = ratio.where(match.adj.notna(), bridge)
    check = anchor.close * anchor.adj / (first.adj * ratio)
    # 无重叠又隔着缺档时，昨收变化可能是漏采行情，不能一概当除权。
    dates = pd.Index(calendar)
    adjacent = dates.get_indexer(first.date) == dates.get_indexer(anchor.date) + 1
    trusted = match.close.eq(anchor.close) | (match.close.isna() & (adjacent | first.preclose.eq(anchor.close)))
    ok = (trusted & first.preclose.gt(0)
          & np.isfinite(ratio) & (check - first.preclose).abs().le(.00500001))
    tail['adj'] *= tail.code.map(ratio[ok]).fillna(1.)
    stats.update(seams=int(ok.sum()), bridges=int((ok & match.adj.isna()).sum()),
                 broken_seams=int((~ok).sum()), tail_rows=len(tail),
                 new_codes=int(tail.loc[~tail.code.isin(last.index), 'code'].nunique()))
    joined = pd.concat([old, tail], ignore_index=True).sort_values(['code', 'date'], ignore_index=True)
    return joined, first.loc[~ok, 'date'].to_dict()


def load(data, *, through=None):
    new = bars.load(data / 'bars.csv.gz')
    if through:
        new = new[new.date <= through]
    main = [c for c in new.code.dropna().unique() if board.is_main(c)]
    new = new[new.code.isin(main) & new.date.notna()]
    root = data / 'raw' / 'baostock_raw_v1'
    old = _seed(root, new.date.max() if len(new) else through or '9999-12-31')
    dates = set(new.date.unique()) | set(old.date.unique())
    if not dates:
        raise ValueError('没有可用的主板日线')
    # 旧年份没有本地休市表，用上证指数补出个股整日缺档，不凭工作日猜节假日。
    index = root / 'sh000001.csv'
    if len(old) and index.is_file():
        days = pd.read_csv(index, usecols=['date']).date
        dates.update(days[days.between(min(dates), max(dates))])
    calendar = [str(d.date()) for d in pd.date_range(min(dates), max(dates))
                if str(d.date()) in dates or exchange_calendar.is_session(d.date())]
    old, new = _valid(old), _valid(new)
    stats = dict(seed_rows=len(old), seed_codes=old.code.nunique(), tail_rows=len(new),
                 seams=0, bridges=0, broken_seams=0, new_codes=new.code.nunique())
    if old.empty:
        return new, calendar, stats, {}
    stats.update(seed_start=old.date.min(), seed_end=old.date.max())
    frame, breaks = _join(old, new, calendar, stats)
    return frame, calendar, stats, breaks


def st_flags(data, frame=None):
    """只取逐日身份。未传日线时只读研究回补，供分批入样时与逐行标记合并。"""
    flags = []
    if frame is not None and 'isST' in frame:
        flags.append(frame.loc[frame.isST.notna(), ['date', 'code', 'isST']])
    root = data / 'research' / 'd1-3m-20261211' / 'bao'
    rows = []
    for file in root.glob('*.json'):
        try:
            records = json.loads(file.read_text(encoding='utf-8-sig'))
        except (OSError, ValueError):
            continue
        code = file.stem
        if isinstance(records, list) and board.is_main(code):
            rows.extend((r['date'], code, r['isST']) for r in records if isinstance(r, dict)
                        and r.get('code') == code[:2] + '.' + code[2:] and isinstance(r.get('date'), str)
                        and r.get('isST') in ('0', '1'))
    flags.append(pd.DataFrame(rows, columns=['date', 'code', 'isST']))
    flags = pd.concat(flags, ignore_index=True)
    flags['isST'] = pd.to_numeric(flags.isST, errors='coerce')
    return flags[flags.isST.isin([0, 1])].groupby(['date', 'code']).isST.max()
