"""竞价与开盘回放。run 只读，collect_five 单独按需取一批腾讯五档。

file 可用 UTF-8 CSV/JSON 行数组，每行带 code、day，或 JSON 对象
{day, code, name, auction: [...], books: [...], ticks: [...]}。各数组直接放
go-stock TdxCallAuctionData、pytdx get_security_quotes、TdxTransactionData。
前日逐笔带各自 day。A 股 vol 默认按 go-stock tdx_orderflow 的手数处理，
按股导出请标 unit=股。matched/unmatched 保留原单位，不推算成交额或撤单。
参考 ArvinLovegood/go-stock@7c731d8 backend/data/tdx/tdx_{auction,orderflow}.go。
"""
import csv
from collections import Counter, defaultdict
from itertools import chain
from datetime import date, datetime, time, timedelta
import json
from math import isfinite
from pathlib import Path

from . import board, paths


def _code(raw):
    value = str(raw).strip().lower()
    if '.' in value:
        num, market = value.split('.', 1)
        value = ('sh' if market == 'ss' else market) + num
    if value.isdigit() and len(value) == 6:
        value = ('sh' if value.startswith('6') else 'sz') + value
    if not value.isascii() or not board.is_main(value):
        raise ValueError('代码不在主板范围')
    return value


def _num(value, low=0):
    n = float(value)
    if isinstance(value, bool) or not isfinite(n) or not low <= n <= 1e18:
        raise ValueError('数值无效')
    return n


def _qty(value):
    n = _num(value)
    if not n.is_integer():
        raise ValueError('数量不是整数')
    return int(n)


def _pct(price, base):
    return round((price / base - 1) * 100, 4)


def _clock(row, *, book=False):
    value = row.get('time') or row['servertime']
    if value[1:2] == ':':  # pytdx 的小时可以是单个数字
        value = '0' + value
    t = time.fromisoformat(value)
    if t.tzinfo or not (time(9, 15) <= t <= time(11, 30) or time(13) <= t <= time(15)
                        or book and t > time(15)):
        raise ValueError('时间不在交易时段')
    return t.isoformat()


def _book(row, stamp):
    result = dict(time=stamp, source='腾讯' if row.get('source') == '腾讯' else '导入',
                  after_close=stamp > '15:00:00')
    for side in ('bid', 'ask'):
        levels = []
        for i in range(1, 6):
            price = _num(row[f'{side}{i}'])
            lots = _qty(row[f'{side}_vol{i}'])
            if bool(price) != bool(lots):
                raise ValueError('盘口价量不一致')
            levels.append([price, lots])
        result[side] = levels
        result[side + '_lots'] = sum(v for _, v in levels)
    b, a = result['bid_lots'], result['ask_lots']
    result['imbalance'] = round((b - a) / (b + a), 6) if b + a else None
    bid, ask = result['bid'][0][0], result['ask'][0][0]
    result['spread'] = round(ask - bid, 4) if bid and ask else None
    return result


def collect_five(day, codes, *, slot=None):
    """按请求日期核对快照日期，返回可直接导入的行。无历史查询或轮询。"""
    from .sources import qq_lines

    target = date.fromisoformat(day).strftime('%Y%m%d')
    wanted = sorted({_code(c) for c in codes})
    if not 1 <= len(wanted) <= 60:
        raise ValueError('一次限 1 至 60 只')
    lines = qq_lines(wanted)
    if slot:
        from . import link_router, link_store
        received = datetime.now(link_store.BJ)
    seen = Counter(c for c, _ in lines)
    rows = []
    for code, v in lines:
        if (code not in wanted or seen[code] != 1 or len(v) < 50 or v[2] != code[2:]
                or not board.tradable_name(v[1]) or v[40] == 'S' or len(v[30]) != 14
                or v[30][:8] != target):
            continue
        row = dict(day=day, code=code, name=v[1], time=v[30][8:], source='腾讯')
        for side, start in [('bid', 9), ('ask', 19)]:
            for n in range(5):
                row[f'{side}{n+1}'], row[f'{side}_vol{n+1}'] = v[start+2*n:start+2*n+2]
        try:
            stamp = _clock(row, book=True)
            if slot:
                row['lag_seconds'] = link_router.quote_lag(day, stamp, received, slot)
                row['received_at'] = received.isoformat()
            _book(row, stamp)
        except (ValueError, TypeError):
            continue
        rows.append(row)
    return rows


def _records(path):
    if path.suffix.lower() == '.csv':
        with path.open(encoding='utf-8-sig', newline='') as f:
            yield from csv.DictReader(f)
        return
    data = json.loads(path.read_bytes())
    if isinstance(data, list):
        yield from data
    else:
        meta = {k: data[k] for k in ('code', 'day', 'name', 'unit') if k in data}
        for key in ('auction', 'books', 'ticks'):
            for row in data.get(key, []):
                # 历史逐笔可显式指定不同于文件默认日的日期，保留行内所有字段以核对冲突。
                if row.get('tradeDate') or row.get('trade_date'):
                    yield {**meta, 'day': None, **row}
                else:
                    yield {**meta, **row}


def _parse(row, d, day):
    if d > day:
        raise ValueError('未来日期')
    if row.get('bid1') not in (None, '') and d == day:
        return 'books', _book(row, _clock(row, book=True))
    if row.get('close') and row.get('amount') and not row.get('open') and d == day:
        return 'final', dict(price=_num(row['close'], 0.01), pct=_num(row['pct'], -100),
                             amount=_num(row['amount'], 0.01), source='导入竞价日档')
    stamp = _clock(row)
    if row.get('matched') not in (None, '') and d == day and stamp <= '09:25:00':
        sign = {'买盘': 1, '卖盘': -1, '1': 1, '-1': -1}[str(row['flag'])]
        return 'auction', dict(time=stamp, price=_num(row['price'], 0.01), matched=_qty(row['matched']),
                               signed_unmatched=sign * _qty(row['unmatched']))
    if not '09:30' <= stamp < '14:57':
        raise ValueError('不在连续竞价时段')
    price = _num(row['price'], 0.01)
    shares = _qty(row['vol']) * {'手': 100, '股': 1}[row.get('unit') or '手']
    direction = row.get('buyOrSell', row.get('buyorsell', row.get('action')))
    side = {'0': 'buy', '1': 'sell', '2': 'neutral', 'BUY': 'buy', 'SELL': 'sell', 'NEUTRAL': 'neutral'}[str(direction)]
    if not shares:
        raise ValueError('无成交量')
    return 'ticks', (stamp, price, shares, side)


def _flow(ticks, history):
    days = sorted(history)[-20:]
    count = sum(history[d][1] for d in days)
    amount = sum(history[d][0] for d in days)
    threshold = max(10000, 2 * amount / count) if count else 500000
    minutes = {}
    for stamp, price, shares, side in sorted(ticks, key=lambda t: t[0]):
        m = minutes.setdefault(stamp[:5], dict(ticks=0, amount=0, buy=0, sell=0, neutral=0,
                                              big_buy=0, big_sell=0, big_buy_amount=0, big_sell_amount=0))
        value = round(price * shares, 2)
        m['ticks'] += 1
        m['amount'] = round(m['amount'] + value, 2)
        m['low'] = min(m.get('low', price), price)
        m['high'] = max(m.get('high', price), price)
        m[side] += shares
        if side != 'neutral' and value >= threshold:
            m['big_' + side] += 1
            k = 'big_' + side + '_amount'
            m[k] = round(m[k] + value, 2)
    cumulative = 0
    for m in minutes.values():
        m['delta'] = m['buy'] - m['sell']
        cumulative += m['delta']
        m['cum_delta'] = cumulative
    return dict(threshold=threshold, history_days=days, history_ticks=count, fallback=not count,
                volume_unit='股', amount_unit='元', minutes=minutes, ticks=len(ticks), delta=cumulative,
                big_net=round(sum(m['big_buy_amount'] - m['big_sell_amount'] for m in minutes.values()), 2))


def _phases(points):
    phases = {}
    for key, start, end in [('before_0920', '09:15', '09:20'), ('after_0920', '09:20', '09:25')]:
        part = [p for p in points if start <= p['time'] < end]
        if part:
            first, last = part[0], part[-1]
            phases[key] = dict(count=len(part), first=first['time'], last=last['time'],
                               last_price=last['price'], signed_unmatched=last['signed_unmatched'],
                               change_pct=_pct(last['price'], first['price']) if len(part) > 1 else None,
                               matched_change=last['matched']-first['matched'] if len(part) > 1 else None)
    if len(phases) == 2:
        a, b = phases.values()
        phases['price_change_pct'] = _pct(b['last_price'], a['last_price'])
        phases['unmatched_change'] = b['signed_unmatched'] - a['signed_unmatched']
    return phases


def _outcomes(day, stocks, issues):
    market = paths.day_dir(day) / 'market.csv'
    if market.is_file():
        for row in _records(market):
            code = row.get('code')
            if code not in stocks:
                continue
            try:
                if row['trade_date'] != day or not board.tradable_name(row['name']):
                    raise ValueError
                opening, close = (_num(row[k], 0.01) for k in ('open', 'close'))
                stocks[code]['performance'].update(open=opening, close=close, open_to_close_pct=_pct(close, opening))
            except (ValueError, TypeError, KeyError):
                issues['日行情无效'] += 1
    for hm in ('0930', '0935', '0945'):
        slot = paths.DATA / 'minute' / day / 'slots' / f'{hm}.json'
        if not slot.is_file():
            continue
        minute = hm[:2] + ':' + hm[2:]
        try:
            raw = json.loads(slot.read_bytes())
            if raw['day'] != day or raw['minute'] != minute or raw['source'] != '腾讯':
                raise ValueError
            rows = raw['rows'].items()
        except (KeyError, ValueError, AttributeError, TypeError):
            issues['分钟档无效'] += 1
            continue
        for code, row in rows:
            if code not in stocks:
                continue
            try:
                stamp = datetime.strptime(row['quote_at'], '%Y%m%d%H%M%S')
                received = datetime.fromisoformat(row['collected_at'])
                if (stamp.strftime('%Y-%m-%d%H%M') != day + hm or row['issues'] != [] or row.get('error')
                        or received.utcoffset() != timedelta(hours=8) or received.replace(tzinfo=None) < stamp
                        or received.strftime('%Y-%m-%d%H%M') != day + hm):
                    raise ValueError
                price = _num(row['price'], 0.01)
            except (KeyError, ValueError, TypeError):
                issues['分钟报价无效'] += 1
                continue
            item = stocks[code]
            perf = item['performance']
            base = perf.get('open') or item.get('final', {}).get('price')
            perf[minute] = dict(quote_at=row['quote_at'], price=price, base=base,
                                change_pct=_pct(price, base) if base else None)


def run(day, *, file=None, books=()):
    """按证券代码返回竞价证据与事后行情。导入时只关联文件涉及的当日证券。"""
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError('日期应为 YYYY-MM-DD')
    daily = paths.day_dir(day) / 'auction.csv'
    issues = Counter()
    finals, stocks, excluded = {}, {}, set()
    history = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    ticks = defaultdict(list)
    if daily.is_file():
        for r in _records(daily):
            try:
                code = _code(r['code'])
                if not board.tradable_name(r['name']):
                    excluded.add(code)
                    issues['名称过滤'] += 1
                    continue
                finals[code] = dict(name=r['name'], price=_num(r['close'], 0.01), pct=_num(r['pct'], -100),
                                    amount=_num(r['amount'], 0.01), source='auction.csv')
            except (ValueError, TypeError, KeyError):
                issues['竞价日档无效'] += 1
    if file is None and not books:
        stocks = {c: dict(name=f['name'], performance={}) for c, f in finals.items()}
    else:
        for row in chain(_records(Path(file)) if file else (), books):
            try:
                code = _code(row['code'])
                name = row.get('name') or finals.get(code, {}).get('name')
                if code in excluded or name is not None and (not isinstance(name, str) or not board.tradable_name(name)):
                    raise ValueError
                d, = {date.fromisoformat(row[k]).isoformat() for k in ('day','trade_date','tradeDate') if row.get(k)}
                kind, value = _parse(row, d, day)
                if kind == 'ticks' and d < day:
                    _, price, shares, _ = value
                    history[code][d][0] += round(price * shares, 2)
                    history[code][d][1] += 1
                    continue
            except (KeyError, TypeError, ValueError, OverflowError):
                issues['导入行无效或非目标时段'] += 1
                continue
            item = stocks.setdefault(code, dict(name=name, performance={}))
            if kind == 'final':
                item['final'] = value
            elif kind == 'ticks':
                ticks[code].append(value)
            else:
                item.setdefault(kind, []).append(value)

    for code, item in stocks.items():
        if code in finals:
            item.setdefault('final', finals[code])
        if code in ticks:
            item['flow'] = _flow(ticks[code], history[code])
        for k in ('auction', 'books'):
            if k in item:
                item[k].sort(key=lambda p: p['time'])
        if 'auction' in item:
            item['phases'] = _phases(item['auction'])
            last = item['auction'][-1]
            if last['time'] == '09:25:00' and last['matched']:
                item.setdefault('final', dict(price=last['price'], source='09:25 撮合'))
    _outcomes(day, stocks, issues)
    for item in stocks.values():
        perf = item['performance']
        if 'final' in item and 'open' in perf:
            perf['auction_to_open_pct'] = _pct(perf['open'], item['final']['price'])
        base = perf.get('open') or item.get('final', {}).get('price')
        if base and 'flow' in item:
            # 通达信逐笔常只有分钟精度，同分钟的首末先后不可靠。
            perf['tick_ranges'] = {hm: dict(low_pct=_pct(m['low'], base), high_pct=_pct(m['high'], base))
                                   for hm, m in item['flow']['minutes'].items() if hm <= '09:45'}
        if base and 'phases' in item:
            for key in ('before_0920', 'after_0920'):
                if key in item['phases']:
                    perf[key + '_to_open_pct'] = _pct(base, item['phases'][key]['last_price'])
        if base:
            perf['base_source'] = 'market.csv' if 'open' in perf else item['final']['source']
    coverage = {key: sum(key in s for s in stocks.values()) for key in ('final', 'auction', 'books', 'flow')}
    coverage.update({key: sum(key in s['performance'] for s in stocks.values())
                     for key in ('auction_to_open_pct', '09:30', '09:35', '09:45')})
    return dict(day=day, source=('导入' if file is not None else 'auction.csv') + (' + 腾讯五档' if books else ''), count=len(stocks),
                coverage=coverage, issues=dict(issues), stocks=stocks,
                gaps=[title for key, title in [('final', '撮合结果'), ('auction', '竞价明细'), ('books', '五档'),
                                               ('flow', '逐笔'), ('auction_to_open_pct', '开盘核对')] if not coverage[key]],
                note='09:20 前可撤单，此后不可撤单。未匹配量按买正卖负保留原单位，变化不能直接认定撤单。'
                     '五档按手，逐笔仅汇总连续竞价，动态阈值取此前至多20个有样本日均笔额两倍，最低1万元，无样本用50万元。'
                     '开盘后档位取对应分钟实时报价，优先相对当日开盘价，缺开盘时相对竞价结果。')
