"""行情来源。全部是东方财富的公开网页接口，返回 pandas 表，列名统一。

- snapshot()：主板全部个股的当前报价、成交、主力净额、行业（ulist 按代码段枚举，约 16 次请求）。
  收盘后就是当天日线；11:30 后是上午数据；9:25 后是集合竞价结果。
- pool(kind, day)：涨停池 / 炸板池 / 跌停池 / 昨日涨停池，可查约一个月内的历史日期。
- index_dates(n)：上证指数最近 n 个交易日，用作交易日历。
- kline(code, beg, end)：单只个股不复权日线，用来补齐本地缺的日子。
"""
from __future__ import annotations

import time
from datetime import date, datetime

import pandas as pd
from requests import HTTPError

from . import board
from .net import get_json

ULIST = 'https://push2.eastmoney.com/api/qt/ulist.np/get'
POOL = 'https://push2ex.eastmoney.com/'
KLINE = 'https://push2his.eastmoney.com/api/qt/stock/kline/get'
POOL_UT = '7eea3edcaed734bea9cbfc24409ed989'

SNAP_FIELDS = {
    'f12': 'num', 'f13': 'market', 'f14': 'name', 'f2': 'close', 'f3': 'pct', 'f17': 'open',
    'f15': 'high', 'f16': 'low', 'f18': 'preclose', 'f5': 'volume', 'f6': 'amount',
    'f8': 'turnover', 'f10': 'vol_ratio', 'f62': 'net_main', 'f100': 'industry', 'f297': 'trade_date',
}
NUMERIC = ('close', 'pct', 'open', 'high', 'low', 'preclose', 'volume', 'amount', 'turnover', 'vol_ratio', 'net_main')
BATCH = 500
PAUSE = 0.3


def _ulist(secids: list[str]) -> list[dict]:
    j = get_json(ULIST, {'fltt': 2, 'invt': 2, 'secids': ','.join(secids), 'fields': ','.join(SNAP_FIELDS)})
    return (j.get('data') or {}).get('diff') or []


def snapshot(secids: list[str] | None = None) -> pd.DataFrame:
    """主板个股快照。停牌、退市（无报价）的行去掉。trade_date 是行情所属交易日。"""
    secids = secids or board.all_secids()
    rows = []
    for i in range(0, len(secids), BATCH):
        if i:
            time.sleep(PAUSE)  # 东财对短时间连发的请求会断开连接，一批一批慢慢取
        rows += _ulist(secids[i:i + BATCH])
    df = pd.DataFrame(rows).rename(columns=SNAP_FIELDS)
    if df.empty:
        return pd.DataFrame(columns=['code', *SNAP_FIELDS.values()])
    for col in NUMERIC:
        df[col] = pd.to_numeric(df[col], errors='coerce')
    df['code'] = [board.to_code(n, m) for n, m in zip(df['num'], df['market'])]
    df['name'] = df['name'].map(board.clean_name)
    df['industry'] = df['industry'].replace('-', '')
    df['trade_date'] = pd.to_datetime(df['trade_date'].astype(str), format='%Y%m%d', errors='coerce').dt.date
    df = df[df['code'].map(board.is_main) & (df['close'] > 0) & (df['volume'] > 0)]
    return df.drop(columns=['num', 'market']).drop_duplicates('code').reset_index(drop=True)


QQ = 'https://qt.gtimg.cn/q='


def _qq(codes: list[str]) -> list[dict]:
    from .net import _session

    response = _session(False).get(QQ + ','.join(codes), timeout=10)
    if response.status_code != 200:
        raise HTTPError(f'腾讯行情 HTTP {response.status_code}', response=response)
    lines = [line.strip() for line in response.text.split(';') if line.lstrip().startswith('v_') and '="' in line]
    if not lines:
        raise ValueError('腾讯回包没有行情行')
    rows = []
    for line in lines:
        v = line.split('="', 1)[1].split('~')
        if len(v) < 50 or not v[2]:
            continue
        amount = v[35].split('/')
        rows.append({'code': line.split('="')[0].strip()[2:], 'name': v[1], 'close': v[3], 'preclose': v[4],
                     'open': v[5], 'volume': v[6], 'high': v[33], 'low': v[34], 'pct': v[32],
                     'amount': amount[2] if len(amount) == 3 else None, 'turnover': v[38], 'vol_ratio': v[49],
                     'trade_date': v[30][:8]})
    return rows


def snapshot_qq(codes: list[str]) -> pd.DataFrame:
    """备用快照：腾讯行情。没有主力净额和行业，只在东财不可用时用。"""
    batches = [codes[i:i + 60] for i in range(0, len(codes), 60)]
    rows = []
    for part in batches:
        for attempt in range(3):
            try:
                rows += _qq(part)
                break
            except Exception:
                if attempt == 2:
                    raise
                time.sleep(1)
    if not rows:
        return pd.DataFrame(columns=['code', 'name', *NUMERIC, 'industry', 'trade_date'])
    df = pd.DataFrame(rows)
    for col in NUMERIC:
        if col in df:
            df[col] = pd.to_numeric(df[col], errors='coerce')
    df['net_main'] = float('nan')
    df['industry'] = ''
    df['name'] = df['name'].map(board.clean_name)
    df['trade_date'] = pd.to_datetime(df['trade_date'], format='%Y%m%d', errors='coerce').dt.date
    df = df[df['code'].map(board.is_main) & (df['close'] > 0) & (df['volume'] > 0)]
    return df.drop_duplicates('code').reset_index(drop=True)


def _hhmm(v) -> str:
    v = int(v or 0)
    return f'{v // 10000:02d}:{v // 100 % 100:02d}' if v else ''


POOLS = {
    # kind: (接口, 排序, {原字段: 列名})
    'zt': ('getTopicZTPool', 'fbt:asc', {'lbc': 'boards', 'fbt': 'first_seal', 'lbt': 'last_seal',
                                         'fund': 'seal_fund', 'zbc': 'breaks'}),
    'zb': ('getTopicZBPool', 'fbt:asc', {'fbt': 'first_seal', 'zbc': 'breaks', 'zf': 'amplitude'}),
    'dt': ('getTopicDTPool', 'fund:asc', {'fund': 'seal_fund', 'lbt': 'last_seal', 'days': 'days'}),
    'yzt': ('getYesterdayZTPool', 'zs:desc', {'ylbc': 'y_boards', 'yfbt': 'y_first_seal'}),
}
POOL_COMMON = {'n': 'name', 'p': 'close', 'zdp': 'pct', 'amount': 'amount', 'ltsz': 'float_mv',
               'hs': 'turnover', 'hybk': 'industry'}
POOL_TRIES = 5
POOL_WAIT = 1.0


class PoolError(Exception):
    """池子的回包和它自报的总数对不上，重取几次都一样。"""


def pool(kind: str, day: date) -> tuple[date | None, pd.DataFrame]:
    """返回 (这份数据所属的日期, 主板个股表)。说不清是哪天时日期为 None。

    接口返回的 qdate 永远是最近一个交易日，不是所查日期：
    - 所查日期在 qdate 之后（周末、当天还没开盘）：给的是 qdate 那天的数据；
    - 在 qdate 当天或之前：有数据就是所查日期的；周末、太久以前（约一个月外）是空表。
    空表分不清「那天真的没有」还是「查不到」，日期给 None，由调用方判断。

    接口时好时坏（查过去的日子更常见）：坏的回包行数照样等于自报的总数 tc，里面却有重复的票、
    漏掉的票，有的票还带着别的票的连板数和价格。只认不重复代码数等于 tc 的回包，
    重取 POOL_TRIES 次都不对就抛 PoolError。
    """
    endpoint, sort, extra = POOLS[kind]
    for i in range(POOL_TRIES):
        if i:
            time.sleep(POOL_WAIT)
        j = get_json(POOL + endpoint, {'ut': POOL_UT, 'dpt': 'wz.ztzt', 'Pageindex': 0, 'pagesize': 10000,
                                       'sort': sort, 'date': day.strftime('%Y%m%d')})
        data = j.get('data') or {}
        rows = data.get('pool') or []
        unique = len({(r['c'], r['m']) for r in rows})
        if data.get('tc') is None or len(rows) == unique == data['tc']:
            break
    else:
        raise PoolError(f"{kind} 池 {day} 回包不完整（自报 {data['tc']} 只，只有 {unique} 只不重复），"
                        f'重取 {POOL_TRIES} 次都一样')
    latest = datetime.strptime(str(data['qdate']), '%Y%m%d').date() if data.get('qdate') else None
    got = latest if latest and day >= latest else (day if rows else None)
    fields = POOL_COMMON | extra
    out = pd.DataFrame([{'code': board.to_code(r['c'], r['m']), **{v: r.get(k) for k, v in fields.items()}}
                        for r in rows], columns=['code', *fields.values()])
    if not out.empty:
        out['name'] = out['name'].map(board.clean_name)
        out['close'] = out['close'] / 1000
        for col in ('first_seal', 'last_seal', 'y_first_seal'):
            if col in out:
                out[col] = out[col].map(_hhmm)
        out = out[out['code'].map(board.is_main)].reset_index(drop=True)
    return got, out


def trade_days(beg: date, end: date) -> list[date]:
    """[beg, end] 内已开市的交易日。先用上证指数日线，失败再查 BaoStock 交易日历。"""
    try:
        j = get_json(KLINE, {'secid': '1.000001', 'klt': 101, 'fqt': 0, 'beg': beg.strftime('%Y%m%d'),
                             'end': end.strftime('%Y%m%d'), 'fields1': 'f1', 'fields2': 'f51'})
        days = [date.fromisoformat(k.split(',')[0]) for k in (j.get('data') or {}).get('klines') or []]
        if days:
            return days
    except Exception:
        pass
    import baostock as bs

    bs.login()
    try:
        rs = bs.query_trade_dates(start_date=str(beg), end_date=str(end))
        rows = []
        while rs.error_code == '0' and rs.next():
            rows.append(rs.get_row_data())
    finally:
        bs.logout()
    today = date.today()
    # 日历只说明是不是交易日；当天还没开盘时不算
    return [date.fromisoformat(d) for d, flag in rows if flag == '1' and date.fromisoformat(d) <= today]


def kline(code: str, beg: date, end: date) -> pd.DataFrame:
    """不复权日线：date, open, close, high, low, volume(手), amount(元), preclose。"""
    j = get_json(KLINE, {'secid': board.secid(code), 'klt': 101, 'fqt': 0,
                         'beg': beg.strftime('%Y%m%d'), 'end': end.strftime('%Y%m%d'),
                         'fields1': 'f1', 'fields2': 'f51,f52,f53,f54,f55,f56,f57,f60'})
    rows = [k.split(',') for k in (j.get('data') or {}).get('klines') or []]
    df = pd.DataFrame(rows, columns=['date', 'open', 'close', 'high', 'low', 'volume', 'amount', 'change'])
    if df.empty:
        return df.drop(columns='change').assign(preclose=[])
    df['date'] = pd.to_datetime(df['date']).dt.date
    for col in ('open', 'close', 'high', 'low', 'volume', 'amount', 'change'):
        df[col] = pd.to_numeric(df[col], errors='coerce')
    df['preclose'] = (df['close'] - df['change']).round(2)
    return df.drop(columns='change')
