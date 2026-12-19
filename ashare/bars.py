"""本地日线库：主板个股不复权 OHLC、昨收、成交量（手）、成交额（元）、后复权因子 adj。

- 起步：从 data/raw/baostock_raw_v1 取最近一段（seed）。
- 每天收盘：把当天快照并进来（upsert）。
- 缺了某些交易日（电脑没开）：fetch_days 补。只补几只时先东财日线、失败再 BaoStock；
  整天缺（超过 EM_MAX 只）直接用 BaoStock，不逐只连发几千个东财请求。

复权因子沿用 BaoStock 的后复权口径：除权日 adj 乘以「前一日收盘 / 当日昨收」，
其余日子不变。复权价 = 不复权价 × adj，只用于均线、新高这类跨日比较；
涨停判断一律用不复权价和交易所昨收。
"""
from __future__ import annotations

import os
import socket
from contextlib import contextmanager
from datetime import date, timedelta
from time import monotonic

import numpy as np
import pandas as pd

from . import board, exchange_calendar, paths
from .net import repair_deadline

COLS = ['date', 'code', 'open', 'high', 'low', 'close', 'preclose', 'volume', 'amount', 'adj']
PRICE = ['open', 'high', 'low', 'close']
EM_MAX = 50   # 一次要补的超过这么多只就不请求东财，全用 BaoStock


def load(path=None) -> pd.DataFrame:
    path = path or paths.BARS
    if not os.path.exists(path):
        return pd.DataFrame(columns=COLS)
    return pd.read_csv(path, dtype={'date': str, 'code': str}, float_precision='round_trip')


def save(df: pd.DataFrame, path=None) -> None:
    path = paths.BARS if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    # 17 位有效数字配合 round_trip，保住除权因子，避免精确触线的止损在读盘后翻转。
    df[COLS].sort_values(['code', 'date']).to_csv(tmp, index=False, compression='gzip', float_format='%.17g')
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
        d = d[d['date'] >= start]  # 首个成交日没有参考昨收，仍计入上市交易天数
        if len(d):
            parts.append(d.assign(code=code))
    return pd.concat(parts, ignore_index=True)[COLS] if parts else pd.DataFrame(columns=COLS)


def _recompute_adj(g: pd.DataFrame, gaps=()) -> np.ndarray:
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
        if any(g['date'].iat[i-1] < d < g['date'].iat[i] for d in gaps):
            adj[i] = np.nan
            continue
        ratio = close[i - 1] / pre[i] if pre[i] > 0 else 1.0
        adj[i] = adj[i - 1] * (ratio if abs(ratio - 1) > 1e-4 else 1.0)
    return adj


def upsert(df: pd.DataFrame, new: pd.DataFrame, *, calendar=(), traded=None) -> pd.DataFrame:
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
    sessions = set(map(str, calendar))
    # 指数日线也会漏中间交易日。用交易所日历补齐核对区间，个股停牌仍看成交证据。
    if sessions:
        begin = date.fromisoformat(min(sessions))
        end = date.fromisoformat(max(max(sessions), new.date.max()))
        sessions.update(map(str, exchange_calendar.confirmed_sessions(begin, end)))
    market_gaps = sessions - set(out['date'])
    # 不用 groupby.apply：只有一只股票时 pandas 会把返回的 Series 摊成一行，赋值全变 NaN
    for code, idx in out.groupby('code').indices.items():
        if code in first_new.index:
            group = out.iloc[idx]
            start = group.date.searchsorted(first_new[code])
            # 恢复到插入位置的前一行；更早的未核实因子不能因为换了日历窗口而恢复。
            anchor = max(0,start-1)
            if start and pd.isna(adj[idx[anchor]]):
                continue
            gaps = market_gaps | ((traded or {}).get(code, set()) - set(group.date))
            adj[idx[anchor:]] = _recompute_adj(group.iloc[anchor:], gaps)
    out['adj'] = adj
    return out


def from_snapshot(snap: pd.DataFrame, day: date, *, log=None) -> pd.DataFrame:
    """收盘快照转日线；坏行留在原始快照，不能覆盖已有日线，也可据此在后面补缺。"""
    from .sources import check_prices

    if 'trade_date' in snap:
        snap = snap[snap.trade_date.astype(str) == str(day)]
    bad = []
    for row in snap.itertuples():
        name = getattr(row, 'name', '')
        ipo = isinstance(name, str) and name.startswith('N') and len(name) > 1 and not name[1].isascii()
        try:
            check_prices(row.open, row.high, row.low, row.close, row.preclose, ipo=ipo)
            if not np.isfinite(row.volume) or row.volume <= 0:
                raise ValueError('成交量无效')
        except (TypeError, ValueError):
            bad.append(row.Index)
    if bad:
        if log:
            codes = '、'.join(snap.loc[bad, 'code'].head(5))
            log(f'{day} 快照 {len(bad)} 行价格或成交量无效（{codes}），未用于日线')
        snap = snap.drop(index=bad)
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


def fetch_days(codes: list[str], beg: date, end: date, log=print, *, deadline=float('inf'), completed=None) -> pd.DataFrame:
    """逐只补 [beg, end] 的日线：不超过 EM_MAX 只时先东财，连续失败后整批改用 BaoStock；超过就全用 BaoStock。"""
    from . import sources

    parts, em_failures = [], 0
    todo = list(codes)
    for code in list(todo) if len(todo) <= EM_MAX else []:
        if em_failures >= 5 or monotonic() >= deadline:
            break
        token = repair_deadline.set(deadline)
        try:
            parts.append(sources.kline(code, beg, end).assign(code=code))
            todo.remove(code)
            if completed is not None:
                completed.add(code)
            em_failures = 0
        except Exception:
            em_failures += 1
        finally:
            repair_deadline.reset(token)
    if todo and monotonic() < deadline:
        log(f'  东财日线不可用，改用 BaoStock 补 {len(todo)} 只（每只约 0.7 秒）' if len(codes) <= EM_MAX else
            f'  要补 {len(todo)} 只，直接用 BaoStock（每只约 0.7 秒），不逐只请求东财')
        try:
            parts.append(_baostock_days(todo, beg, end, log, deadline=deadline, completed=completed))
        except OSError as exc:
            log(f'BaoStock 补日线暂停：{exc}')
    parts = [p for p in parts if len(p)]
    return pd.concat(parts, ignore_index=True) if parts else pd.DataFrame(columns=COLS[:-1])


@contextmanager
def bs_session():
    import baostock as bs

    timeout = socket.getdefaulttimeout()
    socket.setdefaulttimeout(10)
    try:
        login = bs.login()
        if login.error_code != '0':
            raise OSError(f'BaoStock 登录失败：{login.error_code}')
        try:
            yield bs
        finally:
            bs.logout()
    finally:
        socket.setdefaulttimeout(timeout)


def ipo_date(code):
    with bs_session() as bs:
        return _ipo_date(bs, code)


def _ipo_date(bs, code):
    rs = bs.query_stock_basic(code=f'{code[:2]}.{code[2:]}')
    if rs.error_code == '0' and rs.next():
        return date.fromisoformat(rs.get_row_data()[rs.fields.index('ipoDate')])


def short_history(b, info, start, deadline, log):
    parts = []
    checked = 0
    lengths = b.groupby('code').date.agg(['min','count'])
    names = info.set_index('code').name
    for code, row in lengths[lengths['count'] < 30].iterrows():
        name = names.get(code)
        first = date.fromisoformat(row['min'])
        if not isinstance(name,str) or not board.tradable_name(name) or first <= start:
            continue
        if monotonic() >= deadline or checked >= 5:
            break
        checked += 1
        try:
            ipo = ipo_date(code)
            if ipo and ipo < first:
                parts.append(_baostock_days([code],max(start,ipo),first-timedelta(days=1),log,deadline=deadline))
        except (OSError,ValueError) as exc:
            log(f'{code} 补首条以前日线失败：{exc}')
            break
    return pd.concat(parts,ignore_index=True) if parts else pd.DataFrame(columns=COLS[:-1])


def _baostock_days(codes, beg: date, end: date, log, *, deadline=float('inf'), completed=None) -> pd.DataFrame:
    from .sources import check_prices
    fields = 'code,date,open,high,low,close,preclose,volume,amount,tradestatus'
    rows = []
    done = set()
    with bs_session() as bs:
        for i, code in enumerate(codes):
            if monotonic() >= deadline:
                break
            batch, by_day = [], {}
            try:
                rs = bs.query_history_k_data_plus(f'{code[:2]}.{code[2:]}', fields, start_date=str(beg),
                                                  end_date=str(end), frequency='d', adjustflag='3')
                while rs.error_code == '0' and rs.next():
                    raw = rs.get_row_data()
                    if (len(raw) != 10 or raw[0] != f'{code[:2]}.{code[2:]}'
                            or not beg <= date.fromisoformat(raw[1]) <= end or raw[-1] not in ('0', '1')):
                        raise ValueError('行格式、代码或日期错误')
                    # 同一天回了两行：一样的只看一行；不一样的（包括一行停牌一行有成交）这只整只不收，
                    # 不然复权因子会被当成多过了一天
                    if raw[1] in by_day:
                        if by_day[raw[1]] != raw:
                            raise ValueError(f'{raw[1]} 回了两行不同的数据')
                        continue
                    by_day[raw[1]] = raw
                    if raw[-1] == '0':
                        continue
                    volume = float(raw[7])
                    if not np.isfinite(volume) or volume < 0:
                        raise ValueError('成交量无效')
                    if volume == 0:
                        continue
                    prev = float(raw[6] or 'nan')
                    ipo = (np.isnan(prev) or prev == 0) and _ipo_date(bs, code) == date.fromisoformat(raw[1])
                    check_prices(*map(float, raw[2:6]), prev, ipo=ipo)
                    batch.append([code, *raw[1:-1]])
            except (TypeError, ValueError) as exc:
                log(f'BaoStock {code}：{exc}，下次再补')
                continue
            except OSError as exc:
                log(f'BaoStock {code} 断线：{exc}')
                break
            if rs.error_code != '0':
                log(f'BaoStock {code} 取数失败：{rs.error_code}')
                break
            rows.extend(batch)
            done.add(code)
            if i and i % 300 == 0:
                log(f'  BaoStock {i}/{len(codes)}')
    df = pd.DataFrame(rows, columns=['code', 'date', 'open', 'high', 'low', 'close', 'preclose', 'volume', 'amount'])
    for col in ('open', 'high', 'low', 'close', 'preclose', 'volume', 'amount'):
        df[col] = pd.to_numeric(df[col], errors='coerce')
    df['volume'] = df['volume'] / 100  # 股 → 手
    if completed is not None:
        completed.update(done)
    return df
