"""主动选股延迟对照。只读固定名单和主板轮巡分钟档，盘口数量仅表示当时可见的上限。"""
import json
import math
from datetime import datetime, time, timedelta
from decimal import InvalidOperation

from . import board, exchange_calendar, paths, scout_eligibility as gate
from .scout_archive import BJ


def delayed(start: datetime, minutes: int, until: datetime) -> datetime | None:
    """按北京时间顺延交易分钟，保留秒数，截止时点本身已失效。"""
    if (start.utcoffset() is None or until.utcoffset() is None
            or type(minutes) is not int or minutes < 0):
        return None
    start, until = start.astimezone(BJ), until.astimezone(BJ)
    if start.date() != until.date() or not exchange_calendar.is_session(start.date()):
        return None
    try:
        end = gate._window(start)
        at = start + timedelta(minutes=minutes)
        if end.time() == time(11, 30) and at >= end:
            at += timedelta(minutes=90)
    except (ValueError, OverflowError):
        return None
    return at if at < until and at.time() < time(14, 57) else None


def _quote(row, at, end, now):
    name = row['name']
    if (not isinstance(name, str) or not board.tradable_name(name)
            or row['issues'] != [] or row.get('error')):
        return None
    stamp = row['quote_at']
    if len(stamp) != 14 or not stamp.isascii() or not stamp.isdigit():
        return None
    quoted = datetime.strptime(stamp, '%Y%m%d%H%M%S').replace(tzinfo=BJ)
    received = gate._time(row['collected_at'])
    if not (at <= quoted <= received <= now and received < end):
        return None

    for key in ('volume', 'amount', 'price', 'preclose', 'limit_up'):
        value = row[key]
        if type(value) not in (int, float) or not 0 < value < math.inf:
            return None
    price, pre, upper = row['price'], row['preclose'], row['limit_up']
    lower = board.limit_down(pre)
    if (round(pre, 2) != pre or upper != board.limit_up(pre)
            or round(price, 2) != price or not lower <= price <= upper):
        return None

    result = dict(name=name, preclose=round(pre * 100), price=round(price * 100),
                  status='limit' if price == upper else 'unknown', ask=None, shares=0)
    ask, lots = row.get('ask'), row.get('ask_volume')
    # 卖一缺字段不能当作明确的零挂单。最新价或卖一触及涨停均不计可买股数。
    if any(type(n) not in (int, float) or not 0 <= n < math.inf or round(n, 2) != n
           for n in (ask, lots)):
        return result
    if ask == lots == 0:
        if price != upper:
            result['status'] = 'no_ask'
    elif ask > 0 and lower <= ask <= upper:
        if price == upper or ask == upper:
            result.update(status='limit', ask=round(ask * 100))
        elif lots == 0:
            result['status'] = 'no_ask'
        else:
            result.update(status='ok', ask=round(ask * 100), shares=round(lots * 100))
    return result


def _read_minute(file, target, at, now):
    try:
        snap = json.loads(file.read_bytes(), object_pairs_hook=gate._unique)
        if (snap['day'] != target or snap['minute'] != at.strftime('%H:%M')
                or snap['source'] != '腾讯' or not isinstance(snap['rows'], dict)):
            return {}
    except gate.BAD:
        return {}

    end = at.replace(second=0, microsecond=0) + timedelta(minutes=1)
    result = {}
    for code, row in snap['rows'].items():
        if not code.isascii() or not board.is_main(code):
            continue
        try:
            quote = _quote(row, at, end, now)
        except (*gate.BAD, InvalidOperation):
            continue
        if quote is not None:
            result[code] = quote
    return result


def snapshot(target: str, at: datetime, now: datetime) -> dict:
    """仅取操作时点起至该分钟结束前、截至 now 已收到的报价，价格单位为分。"""
    if at.utcoffset() is None or now.utcoffset() is None:
        return {}
    at = at.astimezone(BJ)
    if target != at.date().isoformat() or at > now or not exchange_calendar.is_session(at.date()):
        return {}
    try:
        gate._window(at)
    except ValueError:
        return {}
    folder = paths.DATA / 'minute' / target
    file = f'{at:%H%M}.json'
    quotes = _read_minute(folder / 'slots' / file, target, at, now)
    for code, quote in _read_minute(folder / 'radar' / file, target, at, now).items():
        # 两份名单按设计互斥。重合时同值只计一次，冲突不择优。
        if code not in quotes:
            quotes[code] = dict(quote, rotating=True)
        elif quotes[code] != quote:
            del quotes[code]
    return quotes
