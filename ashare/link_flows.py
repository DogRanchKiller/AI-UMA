"""分源资金研究。只读收盘档和 P0 原件，网络入口只在显式请求时取公开首页。"""
from datetime import date, datetime, timedelta, timezone
import gzip
from html.parser import HTMLParser
import json
import math
from pathlib import Path
import re
import zlib

import requests

from . import board, exchange_calendar, paths, sources


BJ = timezone(timedelta(hours=8))
THS = {'stock': 'ggzjl', 'industry': 'hyzjl', 'concept': 'gnzjl'}
QQ = 'https://proxy.finance.qq.com/cgi/cgi-bin/rank/hs/getBoardRankList'
ARCHIVE = {'东财': 'eastmoney', sources.SINA_SOURCE: 'sina'}
UNITS = {'元': 1, '万': 10000, '万元': 10000, '亿': 100000000, '亿元': 100000000}


def _number(value, scale=1):
    if isinstance(value, bool):
        return None
    try:
        result = float(value) * scale
    except (ValueError, TypeError, OverflowError):
        return None
    return round(result, 2) if math.isfinite(result) else None


def _batch(rows, *, day=None, scope='stock', **meta):
    return dict(day=day, scope=scope, unit='CNY', live_eligible=False,
                count=len(rows), rows=rows, **meta)


def _archive(day):
    folder = paths.DATA / 'daily' / day
    frame = sources.saved_table(folder / 'market.csv', require_date=True)
    if frame is None or frame.empty or not {'name', 'amount', 'close'} <= set(frame):
        return None, {}, {}, '缺收盘档或日期、代码、字段异常'
    if (folder / 'rebuild_snapshot.pending').exists():
        return None, {}, {}, '快照待重算'
    try:
        kind = sources.source_kind(sources.saved_source(folder, frame))
    except (OSError, ValueError):
        kind = ''
    key = ARCHIVE.get(kind)
    frame['net_main'] = sources.flow_values(frame, kind)
    raw, rows, invalid = {}, {}, 0
    for r in frame.itertuples():
        net, amount, close = _number(r.net_main), _number(r.amount), _number(r.close)
        if net is not None:
            raw[r.code] = net
        if not isinstance(r.name, str) or not board.tradable_name(r.name):
            continue
        if (net is None or not amount or amount < abs(net) or not close or close <= 0):
            invalid += 1
            continue
        rows[r.code] = dict(name=r.name, close=close, amount_yuan=amount, net_yuan=net)
    issue = '无已确认的资金来源' if not key else (f'{invalid} 只缺值或金额异常' if invalid else '')
    return key, rows, raw, issue


def _rank(rows, industry=False):
    # P0 精简列依次为价格、量、成交额（万）、净额（万）、状态、名称、五日净额。
    clean, raw, invalid = {}, {}, 0
    for code, row in rows.items():
        if not industry and not board.is_main(code):
            continue
        if not isinstance(row, list) or len(row) < 6:
            invalid += 1
            continue
        price, volume, turnover, value, state, name = row[:6]
        if state == 'S':
            continue
        net, amount = _number(value, 10000), _number(turnover, 10000)
        if net is not None:
            raw[code] = net
        if not isinstance(name, str) or not name or (not industry and not board.tradable_name(name)):
            continue
        close = _number(price)
        # 榜单成交额取整至万，净额保留两位小数。
        if (not close or close <= 0 or (_number(volume) or 0) <= 0 or net is None
                or amount is None or amount <= 0 or abs(net) > amount + 5050):
            invalid += 1
            continue
        clean[code] = dict(name=name, close=close, amount_yuan=amount, net_yuan=net)
    return clean, raw, invalid


def _stamp(part):
    if not isinstance(part, dict) or part.get('status') != 200:
        raise ValueError('样本缺失或响应失败')
    stamp = datetime.fromisoformat(str(part.get('start')))
    if stamp.tzinfo is None or stamp > datetime.now(BJ):
        raise ValueError('采集时点不明或在未来')
    return stamp.astimezone(BJ)


def _p0(data, days, batches, gaps):
    day = days[-1]
    close = datetime.fromisoformat(day + 'T15:00:00+08:00')
    series = {}
    flow = data.get('flow')
    try:
        start = _stamp(flow)
        if start < close or not isinstance(flow.get('rows'), list):
            raise ValueError('未覆盖收盘')
        # P0 的 flow 专为浦发采样，today 无日期，不拿来补缺。
        for d in days:
            matches = [r for r in flow['rows'] if isinstance(r, dict) and r.get('date') == d]
            if len(matches) != 1:
                continue
            net = _number(matches[0].get('mainNetIn'))
            price = _number(matches[0].get('price'))
            if net is not None and price and price > 0:
                series[d] = {'sh600000': dict(name='浦发银行', net_yuan=net, close=price)}
        if day not in series:
            raise ValueError('该日无唯一有效的浦发资金')
        batches['tencent_daily'] = _batch(series[day], day=day, collected_at=start.isoformat(),
                                          field='mainNetIn', original_unit='元')
    except ValueError as exc:
        gaps['tencent_daily'] = str(exc)

    # 只允许同批盘后报价作日期旁证。报价时间不能借给榜单，次日开盘后也不回填。
    quotes = data.get('quotes')
    next_day = exchange_calendar.next_session(close.date())
    try:
        received = _stamp(quotes)
        if not next_day or not isinstance(quotes.get('rows'), dict) or not quotes['rows']:
            raise ValueError('缺同批报价或交易日历')
        cutoff = datetime.combine(next_day, datetime.min.time(), BJ) + timedelta(hours=9, minutes=15)
        for row in quotes['rows'].values():
            t = datetime.strptime(str(row[0]), '%Y%m%d%H%M%S').replace(tzinfo=BJ)
            if t.date() != close.date() or not close <= t <= received < cutoff:
                raise ValueError('同批报价日期或收盘时点不符')
    except (ValueError, TypeError, KeyError, IndexError):
        gaps['tencent_rank'] = gaps['tencent_industry'] = '缺同日收盘报价旁证'
        return series, {}

    raw = {}
    for name, key in [('rank', 'tencent_rank'), ('industry', 'tencent_industry')]:
        part = data.get(name)
        try:
            stamp = _stamp(part)
            if not close <= stamp < cutoff or not isinstance(part.get('rows'), dict):
                raise ValueError('榜单时段或格式不符')
            if not part['rows'] or part.get('total') != len(part['rows']):
                raise ValueError('榜单数量与总数不符')
            rows, reported, invalid = _rank(part['rows'], name == 'industry')
            unit_checked = False
            if name == 'rank':
                if day in series and 'sh600000' in reported:
                    anchor = series[day]['sh600000']
                    price = _number(part['rows']['sh600000'][0])
                    # zljlr 精确到 0.01 万元，四舍五入相差至多 50 元。
                    if price != anchor['close'] or abs(reported['sh600000'] - anchor['net_yuan']) > 50:
                        raise ValueError('浦发同源收盘价或万元与元换算不符')
                    unit_checked = True
                raw = reported
            batches[key] = _batch(rows, scope='stock' if name == 'rank' else 'industry',
                                  reference_day=day, collected_at=stamp.isoformat(), total=part['total'],
                                  field='zljlr', original_unit='万元', invalid=invalid, unit_checked=unit_checked)
            gaps[key] = '无逐行时标，仅供历史对照' + (f'，{invalid} 行异常' if invalid else '')
        except ValueError as exc:
            gaps[key] = str(exc)
    return series, raw


def _directions(left, right):
    same = opposite = zero = 0
    for code in left.keys() & right.keys():
        a, b = left[code], right[code]
        if not a or not b:
            zero += 1
        elif (a > 0) == (b > 0):
            same += 1
        else:
            opposite += 1
    return dict(pairs=same + opposite + zero, same=same, opposite=opposite, zero=zero,
                opposite_rate=opposite / (same + opposite) if same + opposite else None)


def _compare(local, other):
    matched = {}
    common = local.keys() & other.keys()
    for code in common:
        a, b = local[code], other[code]
        if a['close'] != b['close'] or abs(b['net_yuan']) > a['amount_yuan']:
            continue
        if 'amount_yuan' in b and abs(a['amount_yuan'] - b['amount_yuan']) > 5000:
            continue
        matched[code] = b['net_yuan']
    return dict(_directions({code: local[code]['net_yuan'] for code in matched}, matched),
                rejected=len(common) - len(matched))


def _continuity(days, history):
    """同源连续三个交易日逐日看方向，不合计不同日或不同口径的金额。"""
    covered = [d for d in days if history.get(d)]
    rising, falling, count = [], [], 0
    if len(covered) == 3:
        for code in sorted(set.intersection(*(set(history[d]) for d in days))):
            values = [history[d][code]['net_yuan'] for d in days]
            count += 1
            if min(values) > 0:
                rising.append(code)
            elif max(values) < 0:
                falling.append(code)
    return dict(days=days, covered=covered, comparable=count, inflow=rising, outflow=falling)


class _Table(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = self.cell = None

    def handle_starttag(self, tag, attrs):
        if tag == 'tr':
            self.row = []
        elif tag in ('td', 'th') and self.row is not None:
            self.cell = []

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)

    def handle_endtag(self, tag):
        if tag in ('td', 'th') and self.cell is not None:
            self.row.append(''.join(''.join(self.cell).split()))
            self.cell = None
        elif tag == 'tr' and self.row is not None:
            if self.row:
                self.rows.append(self.row)
            self.cell = self.row = None
        elif tag == 'table':
            self.rows.append([])


def _yuan(text, header_unit):
    m = re.fullmatch(r'([+-]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)(亿|万|亿元|万元|元)?', text)
    if not m:
        return None
    unit = m[2] or header_unit
    if unit not in UNITS or (header_unit not in (None, '元') and UNITS[unit] != UNITS[header_unit]):
        return None
    return _number(m[1].replace(',', ''), UNITS[unit])


def parse_ths(html: str, kind: str) -> dict:
    """只按表头识别即时净额。行业、概念值是网站分组口径，不回填个股。"""
    labels = {'stock': ('股票简称', '股票名称'), 'industry': ('行业', '行业名称'),
              'concept': ('概念', '概念名称', '行业')}[kind]
    parser = _Table()
    parser.feed(html)
    parser.close()
    rows, invalid, columns = {}, 0, None
    for row in parser.rows:
        if not row:
            columns = None
            continue
        name = next((n for n in labels if n in row), None)
        if name:
            columns = None
            for i, label in enumerate(row):
                match = re.fullmatch(r'净额(?:[(（](元|万|亿|万元|亿元)[）)])?', label)
                if match and (kind != 'stock' or '股票代码' in row):
                    columns = (row.index(name), i, match[1], row.index('股票代码') if kind == 'stock' else None)
            continue
        if columns is None:
            continue
        n, i, unit, c = columns
        if len(row) <= max(n, i, c or 0) or not row[n]:
            invalid += 1
            continue
        key = row[n]
        if c is not None:
            key = ('sh' if row[c].startswith('6') else 'sz') + row[c]
            if not board.is_main(key) or not board.tradable_name(row[n]):
                continue
        value = _yuan(row[i], unit)
        if value is None:
            invalid += 1
            continue
        if key in rows:
            raise ValueError('同花顺净额表重复')
        rows[key] = dict(name=row[n], net_yuan=value)
    if not rows:
        raise ValueError('无有效净额，检查表头、单位或访问状态')
    return _batch(rows, scope=kind, invalid=invalid, field='净额', partial=True)


def _get(url, **kwargs):
    response = requests.get(url, timeout=10, allow_redirects=False, **kwargs)
    if response.status_code != 200:
        raise requests.HTTPError(f'HTTP {response.status_code}', response=response)
    return response


def fetch_ths(kind: str) -> dict:
    page = _get(f'https://data.10jqka.com.cn/funds/{THS[kind]}/').content
    try:
        text = page.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = page.decode('gb18030')
    return dict(parse_ths(text, kind), collected_at=datetime.now(BJ).isoformat())


def fetch_tencent() -> dict:
    """公开榜单没有逐行时标，只取首页作观察样本。"""
    params = dict(board_code='aStock', sort_type='price', direct='down', offset=0, count=200)
    body = _get(QQ, params=params).json()
    data = body['data']
    if not isinstance(data['rank_list'], list) or body.get('code', 0) not in (0, '0'):
        raise ValueError('腾讯榜单响应异常')
    records = {}
    for r in data['rank_list']:
        code = r['code']
        if not isinstance(code, str) or code in records:
            raise ValueError('腾讯榜单代码无效或重复')
        records[code] = [r.get(k) for k in ('zxj', 'volume', 'turnover', 'zljlr', 'state', 'name')]
    total = int(data['total'])
    rows, _, invalid = _rank(records)
    if not rows or total < len(records):
        raise ValueError('腾讯榜单总数或净额异常')
    return _batch(rows, total=total, received=len(records), partial=len(records) < total,
                  field='zljlr', original_unit='万元', invalid=invalid, collected_at=datetime.now(BJ).isoformat())


def run(day: str, *, online=False, probe: Path | None = None, recorder=None) -> dict:
    """返回分源原值、缺口、同股方向对照和同源三日持续性。全程不写盘。"""
    target = date.fromisoformat(day)
    if target.isoformat() != day:
        raise ValueError('日期须为 YYYY-MM-DD')
    batches, gaps, comparison, continuity = {}, {}, {}, {}
    result = dict(day=day, sources=batches, gaps=gaps, comparison=comparison, continuity=continuity,
                  live_eligible=False)
    if exchange_calendar.is_session(target) is not True:
        gaps['session'] = '休市或交易日历未覆盖'
        return result
    if datetime.now(BJ) >= datetime.fromisoformat(day + 'T15:00:00+08:00'):
        days = [str(d) for d in exchange_calendar.confirmed_sessions(target - timedelta(days=15), target)][-3:]
        history = {'eastmoney': {}, 'sina': {}}
        for d in days:
            key, rows, raw, issue = _archive(d)
            if key:
                history[key][d] = rows
            if issue:
                gaps[f'daily/{d}'] = issue
        if key:
            batches[key] = _batch(rows, day=day, field='net_main', original_unit='元')
        try:
            with gzip.open(probe or paths.DATA / 'review/p0-1217/pc-probe.json.gz') as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError('P0 格式异常')
        except (ValueError, OSError, EOFError, zlib.error) as exc:
            gaps['probe'] = f'P0 缺失或损坏（{type(exc).__name__}）'
        else:
            series, rank_raw = _p0(data, days, batches, gaps)
            history['tencent_daily'] = {}
            for d, values in series.items():
                local = history['eastmoney'].get(d) or history['sina'].get(d)
                if local and _compare(local, values)['rejected']:
                    gaps['tencent_daily/'+d] = '价格或金额不符，排除出连续性统计'
                    history['tencent_daily'][d] = {}
                else:
                    history['tencent_daily'][d] = values
            if key and rank_raw:
                # 复核原档分母，含 ST 和成交额异常值。仅保留统计，不进入可比明细。
                comparison['raw_rank'] = dict(_directions(raw, rank_raw), left=key, right='tencent_rank',
                                              scope='主板原档，含 ST 和异常金额，仅供核对')
            for other in ('tencent_rank', 'tencent_daily'):
                if key and other in batches:
                    comparison[other] = dict(_compare(rows, batches[other]['rows']), left=key, right=other)
        for source, values in history.items():
            if day in values:
                continuity[source] = _continuity(days, values)
        if not comparison:
            gaps['comparison'] = '缺同日不同来源的个股净额'
    else:
        gaps['daily'] = '尚未收盘'

    if online and target == datetime.now(BJ).date():
        for source in ('tencent_online', 'ths_stock', 'ths_industry', 'ths_concept'):
            try:
                fetch = fetch_tencent if source == 'tencent_online' else lambda: fetch_ths(source[4:])
                if recorder is None:
                    batch = fetch()
                else:
                    batch = recorder.call('flows/'+source, fetch, online=True, measure=lambda b: b['count'],
                                          assess=lambda b: ('observation', '首页无逐行时标'))
                    if not batch:
                        gaps[source] = recorder.events[-1]['reason']
                        continue
                batches[source] = batch
                gaps[source] = '公开首页无逐行时标，仅供观察，未参与日期对照'
            except requests.HTTPError as exc:
                gaps[source] = f'HTTP {exc.response.status_code}' if exc.response is not None else 'HTTPError'
            except (requests.RequestException, ValueError, KeyError, TypeError, OverflowError) as exc:
                gaps[source] = type(exc).__name__ if isinstance(exc, requests.RequestException) else str(exc)
    else:
        gaps['online'] = '历史日期不取即时榜单' if online else '未开启在线采集'
    return result
