"""Tushare 市场元数据。官方字段定义见 document/2 的 26、25、262、214 页。"""
from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta

import pandas as pd

from . import datasource as ds
from .config import Config

log = logging.getLogger(__name__)
_PAGE = 5000  # 不超过 stock_basic / bak_basic 的 6000 / 7000 行上限


def _pages(feed, api, fields, **params):
    offset = 0
    while True:
        frame = feed.query(api, fields=fields, limit=_PAGE, offset=offset, **params)
        if len(frame) > _PAGE:
            raise ValueError(f'{api} 分页长度无效')
        yield from frame.loc[:, list(fields)].itertuples(index=False, name=None)
        if len(frame) < _PAGE:
            return
        offset += len(frame)


def _code(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9]{6}\.(SH|SZ|BJ)', value):
        raise ValueError('Tushare 证券代码无效')
    return value[7:].lower() + '.' + value[:6]


def _date(value):
    if not isinstance(value, str) or not re.fullmatch('[0-9]{8}', value):
        raise ValueError('Tushare 日期无效')
    return date.fromisoformat(f'{value[:4]}-{value[4:6]}-{value[6:]}')


def _blank(value):
    return pd.api.types.is_scalar(value) and (pd.isna(value) or value == '')


def _name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('目标日股票名称为空')
    return value


def load_roster(feed, day: date, *, today: date) -> dict[str, str]:
    """stock_basic 为现况。历史名须取当日 bak_basic 并核对挂牌名单。"""
    if day > today or (day < today and day.year < 2016):
        raise ValueError('超出可核实的名册日期')
    members = {}
    seen = set()
    fields = ('ts_code', 'name', 'list_status', 'list_date', 'delist_date')
    statuses = ('L', 'P', 'D') if day < today else ('L', 'P')
    for exchange, prefix in [('SSE', 'sh.'), ('SZSE', 'sz.')]:
        before = len(members)
        for status in statuses:
            count = 0
            for ts, name, state, listed, delisted in _pages(feed, 'stock_basic', fields,
                                                          exchange=exchange, list_status=status):
                code = _code(ts)
                if state != status or not code.startswith(prefix) or code in seen:
                    raise ValueError('股票基础列表重复或与查询条件不符')
                seen.add(code)
                if not code.startswith(ds._STOCK_PREFIX):
                    continue
                count += 1
                first = _date(listed)
                if status == 'D':
                    last = _date(delisted)
                    if last < first or last == day:
                        raise ValueError('退市边界无法核实名册')
                    if last < day:
                        continue
                elif not _blank(delisted):
                    raise ValueError('上市状态与退市日期冲突')
                if first <= day:
                    members[code] = _name(name) if day == today else None
            if status == 'L' and not count:
                raise ValueError('交易所上市股票列表为空')
        if len(members) == before:
            raise ValueError('目标日交易所挂牌名单为空')
    if day == today:
        return members

    historical = {}
    basic_codes = seen
    seen = set()
    for ts, stamp, name in _pages(feed, 'bak_basic', ('ts_code', 'trade_date', 'name'),
                                  trade_date=day.strftime('%Y%m%d')):
        code = _code(ts)
        if _date(stamp) != day or code in seen:
            raise ValueError('历史名册日期错误或重复')
        seen.add(code)
        if code.startswith(ds._STOCK_PREFIX) and code not in basic_codes:
            raise ValueError('历史名册证券无挂牌记录')
        if code in members:
            historical[code] = _name(name)
    if historical.keys() != members.keys():
        raise ValueError('历史名册未覆盖目标日挂牌股票')
    return historical


def confirmed_halts(feed, day: date) -> frozenset[str]:
    """suspend_d 按连续日期覆盖，日内停牌有 timing。查询包含同日复牌记录。"""
    fields = ('ts_code', 'trade_date', 'suspend_type', 'suspend_timing')
    rows = feed.query('suspend_d', fields=fields, trade_date=day.strftime('%Y%m%d'))
    if len(rows) >= 5000:  # 达官方单次上限，可能漏掉同日复牌/临停记录
        raise ValueError('停复牌清单可能截断')
    seen, full = set(), set()
    for ts, stamp, state, timing in rows.loc[:, list(fields)].itertuples(index=False, name=None):
        code = _code(ts)
        if _date(stamp) != day or state not in ('S', 'R'):
            raise ValueError('停复牌日期或类型无效')
        if code.startswith(ds._STOCK_PREFIX):
            if code not in seen and state == 'S' and _blank(timing):
                full.add(code)
            else:
                full.discard(code)
            seen.add(code)
    return frozenset(ds.to_tencent(code) for code in full)


def resolve_calendar(feed, cfg: Config, *, now: datetime | None = None) -> ds.MarketCalendar:
    clock = now if now is not None else datetime.now(ds.SHANGHAI)
    start, end = ds.calendar_bounds(cfg, now=clock)
    cursor, opened = start, []
    fields = ('exchange', 'cal_date', 'is_open')
    while cursor <= end:
        last = min(cursor + timedelta(days=365), end)
        expected = pd.date_range(cursor, last)
        rows = feed.query('trade_cal', fields=fields, exchange='SSE', start_date=cursor.strftime('%Y%m%d'),
                          end_date=last.strftime('%Y%m%d'))
        flags = {}
        for exchange, stamp, flag in rows.loc[:, list(fields)].itertuples(index=False, name=None):
            day = _date(stamp)
            if exchange != 'SSE' or day in flags or str(flag) not in ('0', '1'):
                raise ValueError('交易日历标志、交易所或唯一性无效')
            flags[day] = str(flag) == '1'
        if set(flags) != set(expected.date):
            raise ValueError('交易日历缺少自然日或超出查询范围')
        opened.extend(stamp for stamp in expected if flags[stamp.date()])
        cursor = last + timedelta(days=1)
    cal = ds.MarketCalendar(pd.DatetimeIndex(opened), covered_from=start,
                            query_halts=lambda day: confirmed_halts(feed, day))
    if cal.target < date.fromisoformat(cfg.start_date):
        raise ValueError('请求起点晚于最近已收盘交易日')
    today = clock.astimezone(ds.SHANGHAI).date() if clock.tzinfo is not None else clock.date()
    try:
        cal.stocks = load_roster(feed, cal.target, today=today)
    except Exception as exc:
        log.warning('Tushare 目标日名册无法核实，仅可刷新已知本地名单：%s', exc)
    return cal
