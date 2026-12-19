"""海外收盘与沪深 300 的历史对照。仅 refresh 联网，build 从本地小型指数日线读取。"""
from __future__ import annotations

import csv
import json
import math
from datetime import date, datetime, time, timedelta, timezone
from statistics import fmean
from xml.etree import ElementTree
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import requests

from . import exchange_calendar as calendar, paths


_BJ = timezone(timedelta(hours=8))
_KST_JST = timezone(timedelta(hours=9))
try:
    _NY = ZoneInfo('America/New_York')
except ZoneInfoNotFoundError:
    _NY = None
_CN = 'sh000300'
_US = ('us.INX', 'us.IXIC')
_US_URL = 'https://qt.gtimg.cn/q=' + ','.join(_US)
_US_SNAPSHOT = 'us-intraday.json'
_QUOTE_TTL = timedelta(minutes=15)
# 当地常规收盘后留出公开报价的延迟。提前收市日也等到常规时点。
_MARKETS = {
    'us.INX': ('美国标普 500', _NY, time(16, 30)),
    'us.IXIC': ('美国纳斯达克综合', _NY, time(16, 30)),
    'KOSPI': ('韩国 KOSPI', _KST_JST, time(16)),
    '.N225': ('日本日经 225', _KST_JST, time(16)),
    'hkHSI': ('香港恒生指数', _BJ, time(16, 40)),
    _CN: ('沪深 300', _BJ, time(15, 30)),
}


def _now() -> datetime:
    return datetime.now(_BJ)


def _zone(symbol, day):
    zone = _MARKETS[symbol][1]
    if zone is None:
        # 系统缺 IANA 时区库时，按美国 2007 年以来的规则判断当地收盘时的夏令时。
        march = date(day.year, 3, 8)
        nov = date(day.year, 11, 1)
        start = march + timedelta(days=6 - march.weekday())
        end = nov + timedelta(days=6 - nov.weekday())
        zone = timezone(timedelta(hours=-4 if start <= day < end else -5))
    return zone


def _ready(symbol, day):
    return datetime.combine(day, _MARKETS[symbol][2], _zone(symbol, day)).astimezone(_BJ)


def _fetch(symbol, now):
    if symbol == 'KOSPI':
        url = 'https://fchart.stock.naver.com/sise.nhn?symbol=KOSPI&timeframe=day&count=650&requestType=0'
    elif symbol == '.N225':
        url = ('https://api.stock.naver.com/chart/foreign/index/.N225/day'
               f'?startDateTime={now - timedelta(days=980):%Y%m%d}0000&endDateTime={now:%Y%m%d}2359')
    else:
        url = f'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,,,650,qfq'
    response = requests.get(url, timeout=(4, 8))
    response.raise_for_status()
    if symbol == 'KOSPI':
        chart = ElementTree.fromstring(response.content.decode('euc-kr').strip()).find('chartdata')
        if chart is None or chart.get('symbol') != symbol or chart.get('timeframe') != 'day':
            raise ValueError('韩国指数标识不符')
        for item in chart.findall('item'):
            day, op, _, _, close, _ = item.attrib['data'].split('|')
            yield day, op, close
    elif symbol == '.N225':
        for row in response.json():
            yield row['localDate'], row['openPrice'], row['closePrice']
    else:
        payload = response.json()
        if payload['code'] != 0:
            raise ValueError('腾讯指数响应异常')
        for row in payload['data'][symbol]['day']:
            yield row[:3]


def _bars(rows, symbol, cutoff):
    bars = {}
    for raw, op, close in rows:
        day = date.fromisoformat(raw)
        if day.weekday() >= 5 or _ready(symbol, day) > cutoff:
            continue
        prices = float(op), float(close)
        if day in bars or not all(math.isfinite(v) and v > 0 for v in prices):
            raise ValueError('指数日线重复或价格无效')
        bars[day] = prices
    return bars


def _load(path, symbol, cutoff):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return _bars(((r['date'], r['open'], r['close']) for r in csv.DictReader(stream)), symbol, cutoff)


_DATA_ERRORS = (OSError, ValueError, KeyError, TypeError, IndexError, csv.Error, ElementTree.ParseError)


def _us_session(now):
    local = now.astimezone(_zone('us.INX', now.date()))
    if local.weekday() < 5 and time(9, 30) <= local.time() < time(16):
        return local.date()
    return None


def _checked_quotes(snapshot, now, day):
    captured = datetime.fromisoformat(snapshot['captured'])
    if snapshot['source'] != _US_URL or captured > now or _us_session(now) != day:
        raise ValueError('美股盘中来源或交易日不符')
    previous = _weekday_before(day)
    quotes = {}
    for symbol in _US:
        quote = snapshot['quotes'][symbol]
        stamp = datetime.fromisoformat(quote['time'])
        price, prev = float(quote['price']), float(quote['previous'])
        if (stamp.tzinfo is None or stamp.utcoffset() != _zone(symbol, day).utcoffset(stamp)
                or _us_session(stamp) != day or stamp > captured or now - stamp > _QUOTE_TTL):
            raise ValueError('美股盘中报价时间无效')
        bars = _load(paths.DATA / 'overseas' / f'{symbol}.csv', symbol, now)
        if (not math.isfinite(price) or price <= 0 or prev <= 0 or max(bars, default=None) != previous
                or not math.isclose(prev, bars[previous][1], abs_tol=0.005)):
            raise ValueError('美股盘中价格或昨收不符')
        quotes[symbol] = stamp, price, prev
    return quotes


def _refresh_us(root, day):
    response = requests.get(_US_URL, timeout=(4, 8))
    response.raise_for_status()
    now = _now()
    quotes = {}
    for line in response.content.decode('gbk').splitlines():
        key, raw = line.split('="', 1)
        symbol = key.removeprefix('v_')
        fields = raw.removesuffix('";').split('~')
        if not key.startswith('v_') or symbol not in _US or symbol in quotes or fields[2] != symbol[2:]:
            raise ValueError('腾讯美股指数标识不符')
        stamp = datetime.strptime(fields[30], '%Y-%m-%d %H:%M:%S').replace(tzinfo=_zone(symbol, day))
        quotes[symbol] = {'time': stamp.isoformat(), 'price': float(fields[3]), 'previous': float(fields[4])}
    snapshot = {'source': _US_URL, 'captured': now.isoformat(), 'quotes': quotes}
    checked = _checked_quotes(snapshot, now, day)
    path = root / _US_SNAPSHOT
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(snapshot, indent=2), encoding='utf-8')
    tmp.replace(path)
    return '、'.join(f'{_MARKETS[s][0]} {price:,.2f}（美东 {stamp:%Y-%m-%d %H:%M:%S}）'
                    for s, (stamp, price, _) in checked.items())


def refresh() -> dict[str, str]:
    """各指数独立更新，失败保留旧档。返回每项的更新状态。"""
    root = paths.DATA / 'overseas'
    root.mkdir(parents=True, exist_ok=True)
    result = {}
    for symbol, (name, _, _) in _MARKETS.items():
        path = root / f'{symbol}.csv'
        now = _now()
        try:
            bars = _bars(_fetch(symbol, now), symbol, now)
            if len(bars) < 2:
                raise ValueError('未取得连续行情')
            if path.is_file():
                try:
                    old = _load(path, symbol, now)
                except _DATA_ERRORS:
                    old = {}
                if old and max(old) > max(bars):
                    raise ValueError('行情日期回退')
                bars = old | bars
            tmp = path.with_suffix('.tmp')
            with tmp.open('w', encoding='utf-8', newline='') as stream:
                writer = csv.writer(stream)
                writer.writerow(('date', 'open', 'close'))
                writer.writerows((day, *bars[day]) for day in sorted(bars))
            tmp.replace(path)
            result[name] = f'{len(bars)} 日，截至当地 {max(bars)}'
        except _DATA_ERRORS as exc:
            result[name] = f'更新失败（{type(exc).__name__}），请核对缓存日期'
    day = _us_session(_now())
    if day:
        try:
            result['美股盘中'] = _refresh_us(root, day)
        except _DATA_ERRORS as exc:
            result['美股盘中'] = f'更新失败（{type(exc).__name__}），请核对快照时间'
    return result


def _weekday_before(day):
    day -= timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def _domestic_bars(cutoff, gaps):
    bars = {}
    for path in (paths.DATA / 'overseas' / f'{_CN}.csv', paths.SEED / f'{_CN}.csv'):
        if path.is_file():
            try:
                bars.update(_load(path, _CN, cutoff))
            except _DATA_ERRORS:
                gaps.append(f'沪深 300 的 {path.parent.name} 日线不可用。')
    return {d: prices for d, prices in bars.items() if d.year in calendar.HOLIDAYS and calendar.is_session(d)}


def _domestic(bars, day, gaps):
    # 仅用已核交易日历内相邻的两日，缺前收时不能把多日变化记成单日涨跌。
    pairs = {}
    for prev, (_, base) in bars.items():
        if prev >= day:
            continue
        cur = calendar.next_session(prev)
        if cur in bars:
            op, close = bars[cur]
            pairs[cur] = (op / base - 1, close / base - 1)
    if not pairs:
        gaps.append(f'截至 {day} 未取得相邻交易日的沪深 300 开收盘对照。')
    elif max(pairs) < day:
        gaps.append(f'沪深 300 可配对历史只到 {max(pairs)}，收盘档为 {day}。')
    return pairs


def _group(label, pairs):
    if not pairs:
        return f'{label} 0 日'
    op, close = zip(*pairs)
    return f'{label} {len(pairs)} 日，均开 {fmean(op):+.2%}、均收 {fmean(close):+.2%}'


def _compare(bars, domestic, movement):
    up, down, matched = [], [], []
    for day, pair in domestic.items():
        # 这五个市场在 A 股当日开盘前最多只能看到前一工作日的当地收盘。
        last = _weekday_before(day)
        before = _weekday_before(last)
        if last not in bars or before not in bars:
            continue
        matched.append(pair)
        change = bars[last][1] - bars[before][1]
        if change > 0:
            up.append(pair)
        elif change < 0:
            down.append(pair)
    detail = '；'.join((_group('海外涨后', up), _group('跌后', down), _group('同样本基准', matched),
                       f'休市或缺档跳过 {len(domestic) - len(matched)} 日'))
    if movement is None:
        return detail, '当期收盘涨跌待核，暂不套用历史分组。'
    if movement == 'flat':
        return detail, '当期平盘，不归入历史涨跌组。'
    label, group = ('涨后', up) if movement == 'up' else ('跌后', down)
    if not group:
        return detail, f'历史{label}样本不足（0 日），无法比较沪深 300 开盘差。'
    diff = fmean(op for op, _ in group) - fmean(op for op, _ in matched)
    take = (f'历史{label} {len(group)} 日，沪深 300 平均开盘较基准（{len(matched)} 日）'
            f'{diff * 100:+.2f} 个百分点')
    return detail, take + ('，样本偏少。' if len(group) < 30 else '。')


def build(day: str) -> dict:
    """收盘档之后首个 A 股早盘可见的海外行情，不读取该早盘的 A 股结果。"""
    return _report(date.fromisoformat(day), advance=False)


def latest(day: str) -> dict:
    """仅供当前观察，允许用已收盘的沪深 300 独立日线推进观察日期。"""
    return _report(date.fromisoformat(day), advance=True)


def _report(day, *, advance):
    now = _now()
    gaps, rows = [], []
    cutoff = now if advance else min(now, datetime.combine(day, time.max, _BJ))
    index = _domestic_bars(cutoff, gaps)
    index_day = max(index, default=None)
    asof = max(day, index_day) if advance and index_day else day
    domestic = _domestic(index, asof, gaps)
    target = calendar.next_session(asof) if calendar.is_session(asof) else None
    past = target and now >= datetime.combine(target, time(9, 30), _BJ)
    if not target:
        gaps.append(f'{asof} 收盘档或下个沪深交易日未经日历确认，暂不列早盘观察。')
    elif past:
        gaps.append(f'{target} 已开盘，以下为按当时收盘时点重建的历史观察。')
    cutoff = min(now, datetime.combine(target or asof, time(9, 30), _BJ))
    quotes = {}
    if advance and target and not past and _us_session(now) == _weekday_before(target):
        try:
            snapshot = json.loads((paths.DATA / 'overseas' / _US_SNAPSHOT).read_text('utf-8'))
            quotes = _checked_quotes(snapshot, now, _weekday_before(target))
        except _DATA_ERRORS:
            pass  # 无有效快照时仍列出待核原因和最近正式收盘。
    usable = 0
    if quotes:
        earliest = min(q[0] for q in quotes.values())
        session_end = earliest.replace(hour=16, minute=0, second=0, microsecond=0)
        expires = min(session_end, earliest + _QUOTE_TTL).astimezone(_BJ)
        gaps.append(f'美股盘中快照仅供北京时间 {expires:%m-%d %H:%M:%S} 前参考。静态页面不会自动更新。')
    for symbol, (name, _, _) in _MARKETS.items():
        if symbol == _CN:
            continue
        try:
            bars = _load(paths.DATA / 'overseas' / f'{symbol}.csv', symbol, cutoff)
        except _DATA_ERRORS:
            bars = {}
        title = name
        movement = None
        if target:
            last = _weekday_before(target)
            before = _weekday_before(last)
            ready = _ready(symbol, last)
            if last in bars and before in bars:
                change = bars[last][1] / bars[before][1] - 1
                movement = 'up' if change > 0 else 'down' if change < 0 else 'flat'
                title += f' · {last} {change:+.2%}'
                usable += 1
            else:
                if ready > cutoff:
                    why = f'{last} 收盘待确认，北京时间 {ready:%m-%d %H:%M} 后再核'
                else:
                    missing = last if last not in bars else before
                    why = f'{missing} 休市或日线缺档，暂停计算日涨跌'
                latest = f'最近可见 {max(bars)} 收 {bars[max(bars)][1]:,.2f}' if bars else '无可见日线'
                if symbol in quotes:
                    stamp, price, prev = quotes[symbol]
                    latest = (f'腾讯盘中快照（美东 {stamp:%Y-%m-%d %H:%M:%S}，'
                              f'北京 {stamp.astimezone(_BJ):%m-%d %H:%M:%S}）{price:,.2f}，'
                              f'较昨收 {prev:,.2f} {price / prev - 1:+.2%}，不计入收盘分组')
                gaps.append(f'{name} {why}，{latest}。')
                title += ' · 待核'
        detail, take = _compare(bars, domestic, movement)
        rows.append({'title': title, 'detail': detail, 'take': take, 'movement': movement})
    history = f'{min(domestic)} 至 {max(domestic)} 共 {len(domestic)} 日' if domestic else '暂无样本'
    summary = f'{target} A 股早盘前，{usable}/{len(rows)} 个海外指数有可比收盘。' if target else '下个 A 股早盘待核。'
    if past:
        summary = '历史回看，' + summary
    if advance:
        summary = f'个股档 {day}，沪深 300 指数档 {index_day or "待核"}。' + summary
    return {'asof': asof.isoformat(), 'summary': summary + '历史关联不代表因果。',
            'rows': rows, 'gaps': gaps, 'sources': [
        '腾讯证券（美股、恒生及沪深 300 补档）、Naver Finance（韩国、日本）、本地 BaoStock 日线 sh000300。',
        f'沪深 300 {history}。均开、均收均相对前一交易日收盘，基准含平盘，仅用各指数可配对日。',
        '日期按海外当地。按北京时间 09:30 前已收盘的最近一个工作日比较，跨周末，海外休市或缺档不顺延。'
        '沪深长假后只取最近一日涨跌。历史按常规收盘及报价延迟重建，无法确认当时实际发布时间。',
        '指数不代表个股，亚洲交易时段与 A 股有重叠，市场也可能受同一消息影响。',
    ]}


if __name__ == '__main__':
    for index, status in refresh().items():
        print(index, status)
