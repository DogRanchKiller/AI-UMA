"""行情来源。优先东方财富，备用腾讯行情和新浪个股资金；返回 pandas 表，列名统一。

- snapshot()：主板全部个股的当前报价、成交、主力净额、行业（ulist 按代码段枚举，约 16 次请求）。
  收盘后就是当天日线；11:30 后是上午数据；9:25 后是集合竞价结果。
- pool(kind, day)：涨停池 / 炸板池 / 跌停池 / 昨日涨停池，可查约一个月内的历史日期。
- index_dates(n)：上证指数最近 n 个交易日，用作交易日历。
- kline(code, beg, end)：单只个股不复权日线，用来补齐本地缺的日子。
"""
from __future__ import annotations

import hashlib
import math
import re
import time
from contextvars import ContextVar
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import requests
from requests import HTTPError

from . import board, exchange_calendar
from .net import RETRIES, TIMEOUT, get_json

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


def _ulist(secids: list[str]) -> list[dict]:
    j = get_json(ULIST, {'fltt': 2, 'invt': 2, 'secids': ','.join(secids), 'fields': ','.join(SNAP_FIELDS)})
    if not isinstance(j, dict) or j.get('rc') != 0 or not isinstance(j.get('data'), dict):
        raise ValueError('东财快照接口报错或缺 data')
    rows = j['data'].get('diff')
    if not isinstance(rows, list) or any(not isinstance(r, dict) or not r.get('f12') or
                                         r.get('f13') not in (0, 1, '0', '1') or
                                         not {'f2', 'f5', 'f297'} <= r.keys() for r in rows):
        raise ValueError('东财快照 diff 格式不对')
    return rows


def _name(name) -> str:
    # 东财名称为 null 时 str() 会得到 'None'，被当成普通股名；留空，按名称未知排除
    return board.clean_name(name) if isinstance(name, str) else ''


def snapshot(secids: list[str] | None = None) -> pd.DataFrame:
    """主板个股快照。停牌、退市（无报价）的行去掉。trade_date 是行情所属交易日。
    一批一批顺序取，批与批之间由 net.get_json 隔开（东财两个请求至少隔 1 秒）。

    单批出错保留其他批；接口熔断后 get_json 会直接拒绝，不再发请求。"""
    secids = secids or board.all_secids()
    rows, first_exc = [], None
    for i in range(0, len(secids), BATCH):
        try:
            rows.extend(_ulist(secids[i:i + BATCH]))
        except TimeoutError as exc:
            first_exc = first_exc or exc
            break
        except (requests.RequestException, ValueError) as exc:
            first_exc = first_exc or exc
    if not rows and first_exc is not None:
        raise first_exc
    df = pd.DataFrame(rows, columns=list(SNAP_FIELDS)).rename(columns=SNAP_FIELDS)
    if df.empty:
        return pd.DataFrame(columns=['code', *SNAP_FIELDS.values()])
    for col in NUMERIC:
        df[col] = pd.to_numeric(df[col], errors='coerce')
    df['net_main'] = df['net_main'].replace([float('inf'), -float('inf')], float('nan'))
    df['code'] = [board.to_code(n, m) for n, m in zip(df['num'], df['market'])]
    df['name'] = df['name'].map(_name)
    df['industry'] = df['industry'].replace('-', '')
    df['trade_date'] = pd.to_datetime(df['trade_date'].astype(str), format='%Y%m%d', errors='coerce').dt.date
    # f297 只有交易日。保留两列供同批腾讯补行按东财列名对齐。
    df['quote_source'] = '东财'
    df['available_at'] = ''
    df = df[df['code'].map(board.is_main) & (df['close'] > 0) & (df['volume'] > 0)]
    out = df.drop(columns=['num', 'market']).drop_duplicates().drop_duplicates(['code', 'trade_date'], keep=False).reset_index(drop=True)
    if first_exc is not None:
        out.attrs['partial'] = True
    return out


QQ = 'https://qt.gtimg.cn/q='
snapshot_request = ContextVar('snapshot_request', default=(None, None))  # 定时快照的报价区间和最晚可用时刻
QQ_SOURCE = '腾讯（无主力资金、无行业）'
SINA_SOURCE = '腾讯行情 + 新浪资金（口径和东财不同）'
EM_SINA_SOURCE = '东财行情 + 新浪资金（口径和东财不同）'
MIXED_SINA_SOURCE = '东财及腾讯行情 + 新浪资金（口径和东财不同）'
SOURCE_PENDING = '资金来源待确认'
FLOW_NAMES = {'东财': '东财', SINA_SOURCE: '新浪'}
SINA_FLOW = ('https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/'
             'MoneyFlow.ssl_bkzj_ssggzj')


def source_kind(label):
    """将存档标签还原为资金口径；腾讯纯行情单列，不能当成资金。"""
    base, sep, note = label.partition('（腾讯补 ')
    if sep and not re.fullmatch(r'[1-9]\d* 只(?:，这些没有资金和行业)?）', note):
        return ''
    if base in (SINA_SOURCE, EM_SINA_SOURCE, MIXED_SINA_SOURCE):
        return SINA_SOURCE
    return base if base in ('东财', QQ_SOURCE) else ''


def saved_table(path, *, require_date=False, log=None):
    """按整批使用的交易日存档：旧摘录可无日期，有日期则每行都要对上。空池凭据由调用方核实。"""
    if not path.is_file():
        return None
    try:
        from io import BytesIO
        raw = path.read_bytes()
        if path.name == 'midday.csv' and path.with_suffix('.sha256').is_file():
            stamp = path.with_suffix('.sha256').read_text(encoding='utf-8').strip()
            if stamp != f'{path.parent.name} {hashlib.sha256(raw).hexdigest()}':
                raise ValueError('午间日期或文件校验不符')
        frame = pd.read_csv(BytesIO(raw), dtype={'code': str}, encoding='utf-8-sig')
        if path.name == 'market.csv':
            frame.attrs['market_sha256'] = hashlib.sha256(raw).hexdigest()
        if 'code' not in frame or not frame.code.is_unique or not frame.code.fillna('').map(board.is_main).all():
            raise ValueError('代码无效或重复')
        if require_date or 'trade_date' in frame:
            if 'trade_date' not in frame or not frame.trade_date.fillna('').eq(path.parent.name).all():
                raise ValueError('快照日期不符')
    except (OSError, ValueError) as exc:
        if log:
            log(f'{path.parent.name} {path.name} 无法使用：{exc}')
        return None
    return frame


def saved_source(directory, snap, *, midday=False):
    path = directory / ('midday_source.txt' if midday else 'source.txt')
    has_flow = snap is not None and 'net_main' in snap and snap.net_main.notna().any()
    if path.is_file():
        label = path.read_text(encoding='utf-8').strip()
        kind = source_kind(label)
        if not kind or (kind == QQ_SOURCE and has_flow):
            return SOURCE_PENDING
        return label
    # 12-07 起午间、收盘都可能用新浪，不能从净额非空倒推口径。
    if directory.name < '2026-12-07' and (midday or has_flow):
        return '东财'
    return SOURCE_PENDING


def flow_values(frame, source):
    if source not in FLOW_NAMES or 'net_main' not in frame:
        return pd.Series(float('nan'), index=frame.index)
    return pd.to_numeric(frame['net_main'], errors='coerce').replace([math.inf, -math.inf], float('nan'))


def invalid_amounts(close: pd.DataFrame, mid: pd.DataFrame) -> dict[str, str]:
    """按代码核对两次累计成交额。旧档整列缺失时跳过，单只缺值不能当零。"""
    if 'amount' not in close or 'amount' not in mid:
        return {}
    end, first = close['amount'].align(mid['amount'], join='inner')
    end = pd.to_numeric(end, errors='coerce').astype(float)
    first = pd.to_numeric(first, errors='coerce').astype(float)
    issues = {}
    for code, total, morning in zip(end.index, end, first):
        if not math.isfinite(total) or not math.isfinite(morning):
            issues[code] = '成交额缺失或非有限值'
        elif total < 0 or morning < 0:
            issues[code] = '成交额为负'
        elif total < morning:
            issues[code] = '成交额倒退'
    return issues


def invalid_splits(close, mid):
    """仅对同口径资金使用。沿用累计成交额相等时仅核对快照差值的约定。"""
    issues = invalid_amounts(close, mid)
    if not {'amount','net_main'} <= set(close) & set(mid):
        return issues
    end, first = close.align(mid, join='inner', axis=0)
    amount = pd.to_numeric(end.amount, errors='coerce')
    am_amount = pd.to_numeric(first.amount, errors='coerce')
    net = pd.to_numeric(end.net_main, errors='coerce')
    am = pd.to_numeric(first.net_main, errors='coerce')
    turnover = (amount - am_amount).round(2)
    for c in end.index[turnover.gt(0) & (am.abs().gt(am_amount) | net.abs().gt(amount))]:
        issues.setdefault(c, '累计净额绝对值超过成交额')
    for c in end.index[turnover.gt(0) & (net-am).abs().round(2).gt(turnover)]:
        issues.setdefault(c, '午后净额绝对值超过午后成交额')
    return issues


def parse_sina_flow(rows: list[dict]) -> pd.DataFrame:
    """解析新浪当期资金原始行。netamount 单位元，与东财 f62 口径不同。"""
    fields = {'symbol': 'code', 'trade': 'flow_close', 'amount': 'flow_amount', 'netamount': 'net_main'}
    if not isinstance(rows, list) or any(not isinstance(r, dict) or not fields.keys() <= r.keys() for r in rows):
        raise ValueError('新浪资金应为含 symbol、trade、amount、netamount 的行列表')
    frame = pd.DataFrame(rows, columns=list(fields)).rename(columns=fields)
    for col in ('flow_close', 'flow_amount', 'net_main'):
        frame[col] = pd.to_numeric(frame[col], errors='coerce')
    return _unique_flow(frame)


def _unique_flow(frame):
    # 分页边界也可能重复。保留冲突代码的空记录，下一页再出现也不能恢复成任一方向。
    frame = frame.drop_duplicates().copy()
    frame.loc[frame.code.duplicated(keep=False), ['flow_close', 'flow_amount', 'net_main']] = math.nan
    return frame.drop_duplicates('code').reset_index(drop=True)


def sina_flow() -> pd.DataFrame:
    """按代码顺序取全市场；只用 requests 默认请求头，不沿用东财会话。"""
    pages = []
    params = dict(num=1000, sort='symbol', asc=1, bankuai='', shichang='hs_a')
    with requests.Session() as session:
        session.trust_env = False
        for page in range(1, 13):
            if page > 1:
                time.sleep(1)
            for attempt in range(RETRIES):
                try:
                    response = session.get(SINA_FLOW, params={**params, 'page': page}, timeout=TIMEOUT)
                    response.raise_for_status()
                    rows = response.json() if response.content.strip() else None
                    if rows is None or rows == '' or rows == []:
                        rows = []
                    frame = parse_sina_flow(rows)
                    break
                except (requests.RequestException, ValueError):
                    if attempt + 1 == RETRIES:
                        raise
                    time.sleep(1)
            pages.append(frame)
            if len(rows) < params['num']:
                return _unique_flow(pd.concat(pages, ignore_index=True))
    raise ValueError('新浪资金取满 12 页仍未结束')


def index_quotes(day: date) -> list[dict] | None:
    """只接受同一天三个指数的完整行情，一次请求，不补历史。"""
    from .net import _session

    names = {'sh000001': '上证', 'sz399001': '深证成指', 'sz399006': '创业板指'}
    quotes = {}
    try:
        response = _session(False).get(QQ + ','.join(names), timeout=TIMEOUT)
        response.raise_for_status()
        for line in response.content.decode('gbk').split(';'):
            key, _, payload = line.strip().partition('="')
            code = key.removeprefix('v_')
            if code not in names:
                continue
            v = payload.removesuffix('"').split('~')
            if len(v) <= 32 or v[2] != code[2:] or code in quotes:
                raise ValueError(f'{code} 行情不完整、代码不符或重复')
            if len(v[30]) != 14 or not v[30].isdigit() or v[30][:8] != day.strftime('%Y%m%d'):
                raise ValueError(f'{code} 行情时间与 {day} 不符')
            close, preclose, change, pct = (float(v[i]) for i in (3, 4, 31, 32))
            if not all(map(math.isfinite, (close, preclose, change, pct))) or close <= 0 or preclose <= 0:
                raise ValueError(f'{code} 行情数值无效')
            quotes[code] = dict(code=code, name=names[code], close=close, pct=pct)
        if missing := names.keys() - quotes.keys():
            raise ValueError('缺 ' + '、'.join(sorted(missing)))
    except (requests.RequestException, ValueError) as exc:
        from .daily import log
        log(f'{day} 腾讯指数没取到：{exc}')
        return None
    return [quotes[code] for code in names]


class _QuoteLines(list):
    """保留本次 HTTP 时钟供采集核对，和行情行的报价时刻分开。"""

    def __init__(self, response):
        super().__init__()
        self.server_date = getattr(response, 'headers', {}).get('Date')


def qq_lines(codes: list[str]) -> list[tuple[str, list[str]]]:
    """一次腾讯合批，保留原始秒数、重复行和截断行，交给各用途按自己的时窗核验。"""
    from .net import _session

    response = _session(False).get(QQ + ','.join(codes), timeout=10)
    if response.status_code != 200:
        raise HTTPError(f'腾讯行情 HTTP {response.status_code}', response=response)
    lines = _QuoteLines(response)
    for line in response.text.split(';'):
        key, sep, payload = line.strip().partition('="')
        if sep and key.startswith('v_'):
            lines.append((key.strip()[2:], payload.split('~')))
    if not lines:
        raise ValueError('腾讯回包没有行情行')
    return lines


def _qq(codes: list[str], window: tuple[str, str] | None = None, *, timed=False) -> list[dict]:
    """window：('092500', '093000') 这样的时分秒区间，只要报价时刻落在里面的行（竞价用：9:25 前是虚拟价，9:30 后混进连续竞价）。"""
    lines = qq_lines(codes)
    _, as_of = snapshot_request.get()
    bj = timezone(timedelta(hours=8))
    received = datetime.now(bj)
    cutoff = as_of or received
    latest = (cutoff.astimezone(bj) if cutoff.tzinfo else cutoff).strftime('%Y%m%d%H%M%S')
    rows, wanted = [], set(codes)
    for code, v in lines:
        if len(v) < 50 or not v[2]:
            # 有代码却不到 50 个字段是回包截断，整批重取；没报价（停牌、退市）的照旧跳过
            if len(v) >= 3 and v[2]:
                raise ValueError(f'腾讯回包 {code} 一行不完整')
            continue
        # 同码行留到数值和日期解析后再比，不能先拿第一条掩盖冲突。
        stamp = v[30]
        if code not in wanted or v[2] != code[2:] or len(stamp) != 14 or not stamp.isdigit():
            continue
        if not _hhmm(stamp[8:]) or (window and (stamp > latest or not window[0] <= stamp[8:] < window[1])):
            continue
        amount = v[35].split('/')
        rows.append({'code': code, 'name': v[1], 'close': v[3], 'preclose': v[4],
                     'open': v[5], 'volume': v[6], 'high': v[33], 'low': v[34], 'pct': v[32],
                     'amount': amount[2] if len(amount) == 3 else None, 'turnover': v[38], 'vol_ratio': v[49],
                     'trade_date': stamp[:8]})
        if timed:
            if stamp[8:] >= '150000':
                rows[-1].update(pe=v[39], pb=v[46])
            rows[-1]['quote_time'] = f'{stamp[8:10]}:{stamp[10:12]}:{stamp[12:]}'
            rows[-1]['collected_at'] = received.isoformat()
    return rows


def snapshot_qq(codes: list[str], window: tuple[str, str] | None = None) -> pd.DataFrame:
    """备用快照：腾讯行情。没有主力净额和行业，只在东财不可用时用。window 见 _qq。"""
    window = window or snapshot_request.get()[0]
    batches = [codes[i:i + 60] for i in range(0, len(codes), 60)]
    rows, first_exc = [], None
    for part in batches:
        for attempt in range(3):
            try:
                rows += _qq(part, window or ('000000', '240000'), timed=True)
                break
            except (requests.RequestException, ValueError) as exc:
                if attempt < 2:
                    time.sleep(1)
                elif not window:
                    raise
                else:
                    # 定时快照留住前后成功的批次，行情覆盖门槛由 take_snapshot 按用途检查。
                    first_exc = first_exc or exc
    if rows and window == ('113000', '130000'):
        # 午间部分批次有返回但缺行。仅补询缺少的代码，仍按原快照时刻筛选。
        received = {row['code'] for row in rows}
        missing = [c for c in codes if c not in received]
        for i in range(0, len(missing), 60):
            try:
                rows.extend(_qq(missing[i:i+60], window, timed=True))
            except (requests.RequestException, ValueError) as exc:
                first_exc = first_exc or exc
                break
    if not rows and first_exc is not None:
        raise first_exc
    if not rows:
        return pd.DataFrame(columns=['code', 'name', *NUMERIC, 'industry', 'trade_date'])
    df = pd.DataFrame(rows)
    for col in (*NUMERIC, 'pe', 'pb'):
        if col in df:
            df[col] = pd.to_numeric(df[col], errors='coerce')
    df['net_main'] = float('nan')
    df['industry'] = ''
    df['name'] = df['name'].map(board.clean_name)
    df['trade_date'] = pd.to_datetime(df['trade_date'], format='%Y%m%d', errors='coerce').dt.date
    # v[30] 只证明该行行情的报价时刻，不能给同批补入的资金或其他资料定时。
    stamp = df.trade_date.astype(str) + 'T' + df.pop('quote_time') + '+08:00'
    df['quote_source'] = '腾讯'
    df['available_at'] = stamp.where(df.trade_date.notna(), '')
    df = df[df['code'].map(board.is_main) & (df['close'] > 0) & (df['volume'] > 0)]
    out = df.drop_duplicates().drop_duplicates(['code', 'trade_date'], keep=False).reset_index(drop=True)
    if first_exc is not None:
        out.attrs['partial'] = True
    return out


def _hhmm(v) -> str:
    try:
        stamp = float(v)
    except (TypeError, ValueError):
        return ''
    if not stamp.is_integer() or not 0 < stamp < 240000:
        return ''
    hour, rest = divmod(int(stamp), 10000)
    minute, second = divmod(rest, 100)
    return f'{hour:02d}:{minute:02d}' if minute < 60 and second < 60 else ''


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
    """名单不可用；queryable 表示回包仍能证明接口有当天的数据。"""

    def __init__(self, message, *, queryable=False):
        super().__init__(message)
        self.queryable = queryable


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
    queryable = False
    for i in range(POOL_TRIES):
        if i:
            time.sleep(POOL_WAIT)
        j = get_json(POOL + endpoint, {'ut': POOL_UT, 'dpt': 'wz.ztzt', 'Pageindex': 0, 'pagesize': 10000,
                                       'sort': sort, 'date': day.strftime('%Y%m%d')})
        if j.get('rc') != 0 or 'data' not in j:
            raise PoolError(f'{kind} 池 {day} 未成功，rc={j.get("rc")}')
        data = j['data']
        if not isinstance(data, dict) or not isinstance(data.get('tc'), int) or not isinstance(data.get('pool'), list):
            raise PoolError(f'{kind} 池 {day} 缺少总数或名单')
        rows = data['pool']
        latest = datetime.strptime(str(data['qdate']), '%Y%m%d').date() if data.get('qdate') else None
        unique = len({board.to_code(r['c'], r['m']) for r in rows})
        if len(rows) == unique == data['tc']:
            break
        if rows and latest and day <= latest:
            queryable = True
    else:
        raise PoolError(f"{kind} 池 {day} 回包不完整（自报 {data['tc']} 只，只有 {unique} 只不重复），"
                        f'重取 {POOL_TRIES} 次都一样', queryable=queryable)
    got = min(day, latest) if latest and rows else None
    fields = POOL_COMMON | extra
    out = pd.DataFrame([{'code': board.to_code(r['c'], r['m']), **{v: r.get(k) for k, v in fields.items()}}
                        for r in rows], columns=['code', *fields.values()])
    if not out.empty:
        out['name'] = out['name'].map(_name)
        for col in ('close', 'pct', 'amount', 'float_mv', 'turnover', 'boards', 'breaks', 'seal_fund',
                    'amplitude', 'days', 'y_boards'):
            if col in out:
                out[col] = pd.to_numeric(out[col], errors='coerce')
        for col in ('boards', 'y_boards', 'breaks'):
            if col in out:
                values = out[col]
                out[col] = values.where(values.ge(0 if col == 'breaks' else 1) & values.mod(1).eq(0))
        out['close'] = out['close'] / 1000
        for col in ('first_seal', 'last_seal', 'y_first_seal'):
            if col in out:
                out[col] = out[col].map(_hhmm)
        out = out[out['code'].map(board.is_main)].reset_index(drop=True)
    out.attrs['empty_pool'] = data['tc'] == 0 and latest is not None and day <= latest
    return got, out


THS_POOLS = {'zt': 'limit_up_pool', 'zb': 'open_limit_pool', 'dt': 'lower_limit_pool'}


def _ths_pool_rows(endpoint, params):
    from . import themes

    rows, page, total = [], 1, None
    while True:
        data = themes._get(endpoint, {**params, 'page': page})
        if str(data['date']) != params['date']:
            raise PoolError(f'{endpoint} 回包日期 {data["date"]} 不符')
        paging, batch = data['page'], data['info']
        claimed = paging['total']
        if type(claimed) is not int or not 0 <= claimed <= 10000 or total not in (None, claimed):
            raise PoolError(f'{endpoint} 总数不合理或翻页时改变：{claimed}')
        total = claimed
        count = (total + themes.PAGE - 1) // themes.PAGE
        if (paging['count'] != count or paging['page'] not in ((0, 1) if not total else (page,))
                or not isinstance(batch, list) or len(batch) != min(themes.PAGE, total - len(rows))):
            raise PoolError(f'{endpoint} 第 {page} 页不完整')
        rows.extend(batch)
        if page >= count:
            break
        page += 1
        time.sleep(themes.PAUSE)
    codes = [str(r['code']).zfill(6) for r in rows]
    if (len(rows) != total or len(set(codes)) != total or
            any(len(c) != 6 or not c.isdecimal() for c in codes)):
        raise PoolError(f'{endpoint} 代码重复或缺失，应有 {total} 只')
    return rows


def ths_pool(kind: str, day: date) -> pd.DataFrame:
    """取日期、分页和唯一码数均已核实的同花顺盘后池子。空表也有明确日期。"""
    from . import themes

    params = {'date': day.strftime('%Y%m%d'), 'filter': 'HS', 'limit': themes.PAGE, 'field': themes.FIELD}
    if kind == 'zt':
        params.update(order_field='330324', order_type='0')
    endpoint = THS_POOLS[kind]
    try:
        rows = _ths_pool_rows(endpoint, params)
        boards = {}
        if kind == 'zt':
            if not rows:
                raise PoolError('同花顺涨停池总数为 0')
            ladder = themes._get('continuous_limit_up', {'date': params['date'], 'filter': 'HS'})
            # 天梯不回显日期，只能按请求日和逐层只数核对；坏回包不能当成全是首板。
            if not isinstance(ladder, list):
                raise PoolError('同花顺连板天梯缺失')
            pool_codes = {themes._code(r['code'], r['market_id']) for r in rows}
            for level in ladder:
                stocks = level['code_list']
                if not isinstance(stocks, list) or len(stocks) != level['number']:
                    raise PoolError('同花顺连板天梯不完整')
                for stock in stocks:
                    code = themes._code(stock['code'], stock['market_id'])
                    # 天梯会混入非主板（12-04 实包有 688489），只核对本池负责的范围。
                    if board.is_main(code) and code not in pool_codes:
                        raise PoolError(f'同花顺连板天梯的 {code} 不在涨停池')
                    n = int(stock['continue_num'])
                    if n < 2 or n != level['height'] or code in boards:
                        raise PoolError('同花顺连板天梯的层数或代码不符')
                    boards[code] = n
        items = []
        for r in rows:
            code = themes._code(r['code'], r['market_id'])
            name = board.clean_name(r['name'] or '')
            if not board.is_main(code) or not board.tradable_name(name):
                continue
            item = dict(code=code, name=name, close=r.get('latest'), pct=r.get('change_rate'),
                        turnover=r.get('turnover_rate'), float_mv=r.get('currency_value'))
            if kind in ('zt', 'zb'):
                # 没炸过板的 open_num 是 null：12-04 的 11 只、12-07 的 23 只和东财的 0 次逐只对上。
                breaks = 0 if 'open_num' in r and r['open_num'] is None else r.get('open_num')
                item.update(first_seal=themes._hm(r.get('first_limit_up_time')), breaks=breaks)
            if kind == 'zt':
                item.update(boards=boards.get(code, 1), last_seal=themes._hm(r.get('last_limit_up_time')),
                            seal_fund=r.get('order_amount'))
            # 跌停池的 order_amount 是涨停买方封单（一般是 0），不是跌停卖方封单。
            items.append(item)
    except (themes.ThemeError, AttributeError, KeyError, TypeError, ValueError, OverflowError) as exc:
        raise PoolError(f'同花顺 {endpoint} {day} 回包不可用：{exc}') from exc
    fields = POOL_COMMON | POOLS[kind][2]
    df = pd.DataFrame(items, columns=['code', *fields.values()])
    for col in df.columns.difference(['code', 'name', 'industry', 'first_seal', 'last_seal']):
        df[col] = pd.to_numeric(df[col], errors='coerce')
    return df


class TradeDays(list):
    def __init__(self, days, covered_through):
        super().__init__(sorted(set(days)))
        self.covered_through = covered_through


def trade_days(beg: date, end: date) -> TradeDays:
    """已过日期先核交易所公告，当天及未知区间用指数日线和 BaoStock。"""
    days = list(exchange_calendar.confirmed_sessions(beg, min(end, date.today()-timedelta(days=1))))
    if beg <= end < date.today() and all(y in exchange_calendar.HOLIDAYS for y in range(beg.year,end.year+1)):
        return TradeDays(days, end)
    try:
        j = get_json(KLINE, {'secid': '1.000001', 'klt': 101, 'fqt': 0, 'beg': beg.strftime('%Y%m%d'),
                             'end': end.strftime('%Y%m%d'), 'fields1': 'f1', 'fields2': 'f51'})
        days.extend(date.fromisoformat(k.split(',')[0]) for k in (j.get('data') or {}).get('klines') or [])
        if days and max(days) >= end:
            return TradeDays(days, max(days))
    except Exception:
        pass
    from .bars import bs_session
    rows = []
    try:
        with bs_session() as bs:
            rs = bs.query_trade_dates(start_date=str(beg), end_date=str(end))
            while rs.error_code == '0' and rs.next():
                rows.append(rs.get_row_data())
    except (OSError, ValueError):
        pass
    today = date.today()
    # 日历只说明是不是交易日；当天还没开盘时不算
    days.extend(date.fromisoformat(d) for d, flag in rows if flag == '1' and date.fromisoformat(d) <= today)
    return TradeDays(days, max([*days, *(date.fromisoformat(d) for d, _ in rows)], default=None))


def kline(code: str, beg: date, end: date) -> pd.DataFrame:
    """不复权日线：date, open, close, high, low, volume(手), amount(元), preclose。"""
    j = get_json(KLINE, {'secid': board.secid(code), 'klt': 101, 'fqt': 0,
                         'beg': beg.strftime('%Y%m%d'), 'end': end.strftime('%Y%m%d'),
                         'fields1': 'f1', 'fields2': 'f51,f52,f53,f54,f55,f56,f57,f60'})
    data = j.get('data')
    if j.get('rc') != 0 or not isinstance(data, dict) or not isinstance(data.get('klines'), list):
        raise ValueError(f'{code} 东财日线回包缺少有效的 klines')
    if 'code' in data and str(data['code']) != code[2:]:
        raise ValueError(f'{code} 东财日线代码不符')
    rows = [k.split(',') for k in data['klines']]
    df = pd.DataFrame(rows, columns=['date', 'open', 'close', 'high', 'low', 'volume', 'amount', 'change'])
    if df.empty:
        return df.drop(columns='change').assign(preclose=[])
    df['date'] = pd.to_datetime(df['date']).dt.date
    if not df.date.between(beg, end).all() or df.date.duplicated().any():
        raise ValueError(f'{code} 东财日线日期越界或重复')
    for col in ('open', 'close', 'high', 'low', 'volume', 'amount', 'change'):
        df[col] = pd.to_numeric(df[col], errors='coerce')
    df['preclose'] = (df['close'] - df['change']).round(2)
    if not df.volume.map(lambda v: math.isfinite(v) and v >= 0).all():
        raise ValueError(f'{code} 日线成交量无效')
    df = df[df.volume > 0]
    for row in df.itertuples():
        check_prices(row.open, row.high, row.low, row.close, row.preclose)
    return df.drop(columns='change')


def check_prices(opening, high, low, close, preclose, *, ipo=False):
    if (not all(math.isfinite(v) and v > 0 for v in (opening, high, low, close))
            or not low <= min(opening, close) <= max(opening, close) <= high):
        raise ValueError('日线高低开收不符')
    if ipo and (math.isnan(preclose) or preclose == 0):
        return
    if not math.isfinite(preclose) or preclose <= 0:
        raise ValueError('日线昨收无效')
