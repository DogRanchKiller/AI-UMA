"""本地日线库：主板个股不复权 OHLC、昨收、成交量（手）、成交额（元）、后复权因子 adj。

- 起步：从 data/raw/baostock_raw_v1 取最近一段（seed）。
- 每天收盘：把当天快照并进来（upsert）。
- 缺了某些交易日（电脑没开）：fill_gaps 逐只补，先东财日线、失败再 BaoStock。

复权因子沿用 BaoStock 的后复权口径：除权日 adj 乘以「前一日收盘 / 当日昨收」，
其余日子不变。复权价 = 不复权价 × adj，只用于均线、新高这类跨日比较；
涨停判断一律用不复权价和交易所昨收。
"""
from __future__ import annotations

import os
from datetime import date

import numpy as np
import pandas as pd

from . import board, paths

COLS = ['date', 'code', 'open', 'high', 'low', 'close', 'preclose', 'volume', 'amount', 'adj']
PRICE = ['open', 'high', 'low', 'close']


def load(path=None) -> pd.DataFrame:
    path = path or paths.BARS
    if not os.path.exists(path):
        return pd.DataFrame(columns=COLS)
    return pd.read_csv(path, dtype={'date': str, 'code': str})


def save(df: pd.DataFrame, path=None) -> None:
    path = paths.BARS if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    df[COLS].sort_values(['code', 'date']).to_csv(tmp, index=False, compression='gzip', float_format='%.8g')
    os.replace(tmp, path)


def seed(start: str, seed_dir=None) -> pd.DataFrame:
    """从 BaoStock 不复权文件取 start 之后的主板日线。"""
    seed_dir = seed_dir or paths.SEED
    parts = []
    for f in sorted(os.listdir(seed_dir)):
        code = f[:-4]
        if not f.endswith('.csv') or not board.is_main(code):
            continue
        d = pd.read_csv(os.path.join(seed_dir, f), encoding='utf-8-sig',
                        usecols=['date', 'open', 'close', 'high', 'low', 'volume', 'amount', 'adj_factor'])
        d = d[d['volume'] > 0].rename(columns={'adj_factor': 'adj'})
        # 交易所昨收 = 前一日收盘按除权比例折算
        d['preclose'] = (d['close'].shift() * d['adj'].shift() / d['adj']).round(2)
        d = d[d['date'] >= start].dropna(subset=['preclose'])
        if len(d):
            parts.append(d.assign(code=code))
    return pd.concat(parts, ignore_index=True)[COLS] if parts else pd.DataFrame(columns=COLS)


def _recompute_adj(g: pd.DataFrame) -> np.ndarray:
    """从第一个缺 adj 的行起，按「前收盘 / 昨收」链式重算该股票的 adj。"""
    adj = g['adj'].to_numpy(float).copy()
    missing = np.flatnonzero(np.isnan(adj))
    if not len(missing):
        return adj
    close, pre = g['close'].to_numpy(float), g['preclose'].to_numpy(float)
    start = missing[0]
    if start == 0:
        adj[0] = 1.0
        start = 1
    for i in range(start, len(adj)):
        ratio = close[i - 1] / pre[i] if pre[i] > 0 else 1.0
        adj[i] = adj[i - 1] * (ratio if abs(ratio - 1) > 1e-4 else 1.0)
    return adj


def upsert(df: pd.DataFrame, new: pd.DataFrame) -> pd.DataFrame:
    """并入新行（同一 code+date 以新行为准），并从最早的新日期起重算 adj。"""
    new = new[[c for c in COLS if c != 'adj']].copy()
    new['date'] = new['date'].astype(str)
    if new.empty:
        return df
    keys = set(zip(new['code'], new['date']))
    old = df[[k not in keys for k in zip(df['code'], df['date'])]] if len(df) else df
    out = pd.concat([old, new.assign(adj=np.nan)], ignore_index=True).sort_values(['code', 'date'])
    first_new = new.groupby('code')['date'].min()
    # 新日期之后的旧行也要重算，否则补进来的中间日会让后面的 adj 断链
    stale = out['code'].map(first_new).fillna('9999') <= out['date']
    out.loc[stale, 'adj'] = np.nan
    out = out.reset_index(drop=True)
    adj = out['adj'].to_numpy(float).copy()
    # 不用 groupby.apply：只有一只股票时 pandas 会把返回的 Series 摊成一行，赋值全变 NaN
    for code, idx in out.groupby('code').indices.items():
        if code in first_new.index:
            adj[idx] = _recompute_adj(out.iloc[idx])
    out['adj'] = adj
    return out


def from_snapshot(snap: pd.DataFrame, day: date) -> pd.DataFrame:
    return snap.assign(date=str(day))[[c for c in COLS if c != 'adj']]


def adjusted(df: pd.DataFrame) -> pd.DataFrame:
    """加上复权价列 o/h/l/c。"""
    out = df.copy()
    for col in PRICE:
        out[col[0]] = out[col] * out['adj']
    return out


def dates(df: pd.DataFrame) -> list[str]:
    return sorted(df['date'].unique()) if len(df) else []


def missing_days(df: pd.DataFrame, trade_days: list[date], since: str) -> list[date]:
    """trade_days 里 since 之后、本地几乎没有行情的日子（少于常见只数的一半）。"""
    counts = df['date'].value_counts() if len(df) else pd.Series(dtype=int)
    typical = counts.median() if len(counts) else 0
    return [d for d in trade_days if str(d) > since and counts.get(str(d), 0) < typical / 2]


def holes(df: pd.DataFrame, trade_days: list[date]) -> list[tuple[str, date, date]]:
    """个股中间漏掉的交易日：相邻两行之间隔着交易日，且后一行的昨收对不上前一行收盘。

    停牌也会隔开，但停牌复牌的昨收就是停牌前收盘，对得上，不算漏。
    除权日昨收也对不上，但它前面不隔交易日，同样不算。返回 (代码, 起, 止)。
    """
    if df.empty or not trade_days:
        return []
    days = sorted(str(d) for d in trade_days)
    pos = {d: i for i, d in enumerate(days)}
    d = df[df['date'] >= days[0]].sort_values(['code', 'date'])
    prev_date = d.groupby('code')['date'].shift()
    prev_close = d.groupby('code')['close'].shift()
    i_now = d['date'].map(pos)
    i_prev = prev_date.map(pos)
    gap = (i_now - i_prev > 1) & ((prev_close / d['preclose'] - 1).abs() > 1e-4)
    out = []
    for code, a, b in zip(d.loc[gap, 'code'], i_prev[gap], i_now[gap]):
        out.append((code, date.fromisoformat(days[int(a) + 1]), date.fromisoformat(days[int(b) - 1])))
    return out


def fetch_days(codes: list[str], beg: date, end: date, log=print) -> pd.DataFrame:
    """逐只补 [beg, end] 的日线：先东财，连续失败后整批改用 BaoStock。"""
    from . import sources

    parts, em_failures = [], 0
    todo = list(codes)
    for i, code in enumerate(list(todo)):
        if em_failures >= 5:
            break
        try:
            parts.append(sources.kline(code, beg, end).assign(code=code))
            todo.remove(code)
            em_failures = 0
        except Exception:
            em_failures += 1
        if i and i % 500 == 0:
            log(f'  东财日线 {i}/{len(codes)}')
    if todo:
        log(f'  东财日线不可用，改用 BaoStock 补 {len(todo)} 只（每只约 0.7 秒）')
        parts.append(_baostock_days(todo, beg, end, log))
    parts = [p for p in parts if len(p)]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=COLS[:-1])


def _baostock_days(codes, beg: date, end: date, log) -> pd.DataFrame:
    import baostock as bs

    fields = 'date,open,high,low,close,preclose,volume,amount,tradestatus'
    rows = []
    bs.login()
    try:
        for i, code in enumerate(codes):
            rs = bs.query_history_k_data_plus(f'{code[:2]}.{code[2:]}', fields, start_date=str(beg),
                                              end_date=str(end), frequency='d', adjustflag='3')
            while rs.error_code == '0' and rs.next():
                r = rs.get_row_data()
                if r[-1] == '1' and r[6] and float(r[6]) > 0:
                    rows.append([code, *r[:-1]])
            if i and i % 300 == 0:
                log(f'  BaoStock {i}/{len(codes)}')
    finally:
        bs.logout()
    df = pd.DataFrame(rows, columns=['code', 'date', 'open', 'high', 'low', 'close', 'preclose', 'volume', 'amount'])
    for col in ('open', 'high', 'low', 'close', 'preclose', 'volume', 'amount'):
        df[col] = pd.to_numeric(df[col], errors='coerce')
    df['volume'] = df['volume'] / 100  # 股 → 手
    return df
