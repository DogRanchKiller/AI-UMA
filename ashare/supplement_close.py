"""本机盘前补充报价。build 只读，accept 接收本地腾讯回包，只有 refresh 取数。"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime, time, timedelta, timezone

from . import board, exchange_calendar as calendar, paths, sources


_BJ = timezone(timedelta(hours=8))


def _now():
    return datetime.now(_BJ)


def _target(day):
    try:
        base = date.fromisoformat(day)
    except (ValueError, TypeError):
        return None
    if str(base) == day and base.year in calendar.HOLIDAYS and calendar.is_session(base):
        return calendar.next_session(base)


def _eligible(stocks):
    for code, stock in stocks.items():
        if not isinstance(code, str) or not code.isascii() or not board.is_main(code):
            continue
        if not isinstance(stock, dict) or stock.get('code', code) != code:
            continue
        name, close = stock.get('name'), stock.get('close')
        if (isinstance(name, str) and name.strip() and board.tradable_name(name)
                and isinstance(close, (int, float)) and not isinstance(close, bool)
                and math.isfinite(close) and close > 0):
            yield code


def _digest(data):
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def build(day: str, stocks: dict) -> dict | None:
    """严格取完整档的下一交易日。昨收参考价变化只标记，不据此改写原收盘。"""
    target = _target(day)
    if not target or not stocks:
        return None
    path = paths.DATA / 'supplement-close' / f'{target}.json'
    try:
        data = json.loads(path.read_bytes())
        if (data.pop('sha256') != _digest(data) or data['url'] != sources.QQ
                or data['day'] != str(target) or data['base'] != day
                or datetime.fromisoformat(data['received']) > _now()):
            return None
        prices, changed = {}, []
        for code in sorted(_eligible(stocks)):
            if code not in data['quotes']:
                continue
            name, close, preclose, _ = data['quotes'][code]
            if stocks[code]['name'] != name:
                continue
            prices[code] = close
            if stocks[code]['close'] != preclose:
                changed.append(code)
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return None
    if prices:
        return dict(day=str(target), prices=prices, changed=changed, source='腾讯收盘行情（本机补取）')


def accept(day: str, stocks: dict, lines, *, received: datetime) -> int:
    """离线接收 sources.qq_lines 格式及带时区的真实取数时间。拒绝缺批、混日及重码。"""
    target = _target(day)
    if not target or received.utcoffset() is None or received > _now():
        raise ValueError('交易日或接收时间未核实')
    wanted = set(_eligible(stocks))
    seen, quotes = set(), {}
    for code, row in lines:
        if code not in wanted:
            continue
        if code in seen or len(row) < 50 or row[2] != code[2:]:
            raise ValueError('腾讯代码重复、不符或回包截断')
        seen.add(code)
        stamp = datetime.strptime(row[30], '%Y%m%d%H%M%S').replace(tzinfo=_BJ)
        if (len(row[30]) != 14 or stamp.date() != target or stamp.time() < time(15)
                or stamp > received):
            raise ValueError('报价不属于目标日收盘后')
        name = board.clean_name(row[1])
        if name != stocks[code]['name'] or row[6] == '0':
            continue
        close, preclose, opening, volume = map(float, row[3:7])
        sources.check_prices(opening, float(row[33]), float(row[34]), close, preclose)
        if not math.isfinite(volume) or volume <= 0:
            raise ValueError('成交量无效')
        quotes[code] = [name, close, preclose, row[30]]
    if not quotes or len(seen) < .95 * len(wanted):
        raise ValueError('补充报价覆盖不足')
    data = dict(base=day, day=str(target), url=sources.QQ, received=received.isoformat(),
                requested=len(wanted), quotes=quotes)
    data['sha256'] = _digest(data)
    path = paths.DATA / 'supplement-close' / f'{target}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
    tmp.replace(path)
    return len(quotes)


def refresh(day: str, stocks: dict) -> str:
    """供本机盘前刷新调用。当天竞价前仅补上一个交易日，每个目标日最多尝试一次。"""
    now = _now()
    target = _target(day)
    if not target or target >= now.date():
        return '没有待补的已核交易日'
    if build(day, stocks):
        return f'{target} 已有本机补充报价'
    following = calendar.next_session(target)
    if not following or now >= datetime.combine(following, time(9, 15), _BJ):
        return '已过下一交易日盘前或交易日待核'
    codes = sorted(_eligible(stocks))
    if not codes:
        return '没有可核对的主板股票'
    root = paths.DATA / 'supplement-close'
    try:
        root.mkdir(parents=True, exist_ok=True)
        # 失败也留时间，重复刷新海外指数时避免再次请求整个主板。
        with (root / f'{target}.attempt').open('x', encoding='utf-8') as f:
            f.write(now.isoformat())
        lines = []
        for i in range(0, len(codes), 60):
            lines.extend(sources.qq_lines(codes[i:i + 60]))
        count = accept(day, stocks, lines, received=_now())
    except FileExistsError:
        return f'{target} 已尝试补取，未重复请求'
    except (OSError, ValueError, TypeError) as exc:
        return f'{target} 补取失败（{type(exc).__name__}）'
    return f'{target} 腾讯补充报价 {count} 只'
