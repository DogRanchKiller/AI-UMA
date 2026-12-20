"""快照逐股核验。行情以股、元保存；不从其他快照复制行业或资金。"""
from collections import Counter
from datetime import date, datetime, timedelta
import json
import math
import os

from . import board, exchange_calendar, link_store, paths, sources


WINDOWS = {'auction': ('09:25:00', '09:30:00'), 'midday': ('11:30:00', '13:00:00'),
           'close': ('15:00:00', '24:00:00')}


def slot_at(clock):
    stamp = clock.strftime('%H:%M:%S')
    for slot, (start, stop) in WINDOWS.items():
        if start <= stamp < stop:
            return slot
    if '09:30:00' <= stamp < '11:30:00' or '13:00:00' <= stamp < '15:00:00':
        return 'intraday'
    raise ValueError('尚未到集合竞价结果时段')


def previous(day):
    d = date.fromisoformat(day) - timedelta(days=1)
    while exchange_calendar.is_session(d) is False:
        d -= timedelta(days=1)
    return str(d) if exchange_calendar.is_session(d) else None


def universe(day, codes, online):
    if codes:
        if not all(board.is_main(c) for c in codes):
            raise ValueError('个股行情范围请使用 sh600000、sz000001 格式的主板代码')
        return sorted(set(codes)), '指定代码'
    if online:
        from .daily import load_info
        info = load_info()
        if len(info):
            return sorted({c for c in info.code if board.is_main(c)}), '本机股票资料表，含可能停牌项'
    observed = set()
    for d in (previous(day), day):
        if d:
            frame = sources.saved_table(paths.day_dir(d)/'market.csv', require_date=True)
            if frame is not None and len(frame):
                observed.update(frame.code)
    supplement = paths.DATA/'supplement-close'/f'{day}-sources'/'provenance.json'
    if not online and supplement.is_file():
        from .recovered_recap import snapshot
        try:
            observed.update(snapshot(day)[0].code)
        except (OSError, KeyError, ValueError):
            pass  # 交给采集步骤记录原件核验失败，仍可核对正式档。
    if observed:
        return sorted(observed), '前一交易日与当日成交样本并集，缺口含可能停牌项'
    raise ValueError('缺少对照范围，请指定代码')


def quote_lag(day, stamp, cutoff, slot):
    if not isinstance(stamp, str) or len(stamp) != 8:
        raise ValueError('缺报价秒数')
    at = datetime.strptime(day+' '+stamp, '%Y-%m-%d %H:%M:%S')
    if slot_at(at) != slot:
        raise ValueError('时段不符')
    if cutoff is None:
        return None
    if str(cutoff.date()) != day or slot_at(cutoff) != slot:
        raise ValueError('接收时已跨档')
    lag = int((cutoff.replace(tzinfo=None, microsecond=0)-at).total_seconds())
    if lag < 0 or slot == 'intraday' and lag > 60:
        raise ValueError('未来或过期报价')
    return lag


def _quote(row, day, cutoff, slot):
    if str(row.get('trade_date')) not in (day, day.replace('-', '')):
        raise ValueError('日期不符')
    stamp = row.get('quote_time')
    lag = quote_lag(day, stamp, cutoff, slot) if cutoff or stamp else None
    if cutoff and row.get('received_at'):
        received = datetime.fromisoformat(row['received_at'])
        lag = quote_lag(day, stamp, received, slot)
    name = board.clean_name(row.get('name') or '')
    if not name or name == '-':
        raise ValueError('名称缺失')
    close, amount, hands = (float(row[k]) for k in ('close', 'amount', 'volume'))
    if hands == 0 and amount == 0:
        raise ValueError('无成交，停牌待核')
    if not all(math.isfinite(x) and x > 0 for x in (close, amount, hands)):
        raise ValueError('价量额无效')
    shares = round(hands*100)
    if shares < 1 or abs(shares-hands*100) > .001:
        raise ValueError('股数单位异常')
    values = dict(code=row['code'], name=name, close=close, shares=shares, amount=amount,
                  quote_time=stamp, lag_seconds=lag)
    if cutoff and row.get('received_at'):
        values['received_at'] = row['received_at']
    low = high = close
    if slot != 'auction':
        opening, high, low, prev = (float(row[k]) for k in ('open','high','low','preclose'))
        sources.check_prices(opening, high, low, close, prev, ipo=name.startswith('N'))
        values.update(open=opening, high=high, low=low, preclose=prev if prev > 0 else None)
    # 部分来源成交手数舍去零股，按一手及价格最小单位容差核对数量级。
    if not (low-.01)*max(1, shares-99) <= amount <= (high+.01)*(shares+99):
        raise ValueError('成交额与价格、股数不符')
    return values


def check(rows, wanted, day, cutoff, slot):
    accepted, rejected = {}, {}
    counts = Counter(r.get('code') for r in rows)
    for row in rows:
        code = row.get('code')
        if code not in wanted:
            continue
        if counts[code] != 1:
            rejected[code] = '重复代码'
            continue
        try:
            accepted[code] = _quote(row, day, cutoff, slot)
        except (KeyError, ValueError, TypeError, OverflowError) as exc:
            rejected[code] = str(exc)[:80]
    return accepted, rejected


def expire(snapshot, day, clock):
    for code, row in list(snapshot['quotes'].items()):
        try:
            row['current_lag_seconds'] = quote_lag(day, row['quote_time'], clock, 'intraday')
        except ValueError:
            snapshot['rejected'].setdefault(row['provider'], {})[code] = '汇总时超过有效时窗'
            del snapshot['quotes'][code]
            snapshot['missing'].append(code)
    snapshot['missing'].sort()
    snapshot['received'] = len(snapshot['quotes'])
    if snapshot['expected']:
        snapshot['coverage'] = round(snapshot['received']/snapshot['expected'], 6)


def route(recorder, codes, feeds, *, cutoff=None, slot='close', compare=False, prior=None, clock=None):
    wanted = set(codes)
    quotes = {c: r for c, r in (prior or {}).items() if c in wanted}
    gaps, conflicts, steps = {}, [], []
    for provider, fetch in feeds:
        need = wanted if compare else wanted-quotes.keys()
        if not need:
            break
        checked = {}
        def measure(rows):
            received = clock() if clock else cutoff
            if received and (str(received.date()) != recorder.day or slot_at(received) != slot):
                raise ValueError('接收时已跨档')
            good, bad = check(rows, need, recorder.day, received, slot)
            gaps[provider] = bad
            checked.update(good)
            return len(good)
        endpoint = 'quote/'+provider if cutoff else 'archive/'+provider
        raw = recorder.call(endpoint, lambda: fetch(sorted(need)), requested=len(need), measure=measure,
                            online=cutoff is not None, individual=True)
        if raw is None:
            checked.clear()
        event = recorder.events[-1]
        added = 0
        for code, row in checked.items():
            if code in quotes:
                old = quotes[code]
                changed = [k for k in ('close','open','high','low','preclose','shares','amount')
                           if old.get(k) != row.get(k)]
                if changed:
                    conflicts.append(dict(code=code, first=old['provider'], other=provider, fields=changed,
                                          first_digest=old['digest'], other_digest=event['digest'],
                                          same_time=bool(row['quote_time'] and row['quote_time']==old['quote_time'])))
            else:
                quotes[code] = dict(row, provider=provider, digest=event['digest'],
                                    collected=row.get('received_at', event['completed']))
                added += 1
        lags = [r['lag_seconds'] for r in checked.values() if r['lag_seconds'] is not None]
        steps.append(dict(provider=provider, added=added, missing=len(wanted-quotes.keys()),
                          outcome=event['outcome'], max_lag_seconds=max(lags,default=None)))
    missing = sorted(wanted-quotes.keys())
    result = dict(expected=len(wanted), received=len(quotes), missing=missing, quotes=quotes, steps=steps,
                  rejected=gaps, conflicts=conflicts, coverage=round(len(quotes)/len(wanted), 6) if wanted else None)
    if slot == 'intraday' and clock:
        expire(result, recorder.day, clock())
    return result


def records(frame):
    if 'trade_date' in frame:
        frame = frame.assign(trade_date=frame.trade_date.astype(str))
    return json.loads(frame.to_json(orient='records', date_format='iso', double_precision=12,
                                   default_handler=str))


def live_feeds(slot):
    from . import link_bars, link_quotes

    def tencent(codes):
        rows = []
        for i in range(0, len(codes), 60):
            if slot_at(datetime.now(link_store.BJ)) != slot:
                break
            try:
                batch = sources._qq(codes[i:i+60], timed=True)
                received = link_store.now()
                rows.extend(dict(row, received_at=received) for row in batch)
            except (OSError, ValueError):
                if not rows:
                    raise
                break
        return rows

    def tdx(codes):
        if not os.getenv('ASHARE_TDX_SNAPSHOT'):
            raise FileNotFoundError('通达信快照未配置')
        return records(link_bars.tdx(codes))

    feeds = [('tencent', tencent), ('tdx', tdx), ('sina', lambda codes: records(link_quotes.sina(codes, timed=True)))]
    # 东财现有快照只保留交易日，走正式日档核对，不能据此填入秒级采样。
    return feeds


def archived_feeds(day):
    folder = paths.day_dir(day)
    market = sources.saved_table(folder/'market.csv', require_date=True)
    feeds = []
    if market is not None:
        label = sources.saved_source(folder, market)
        feeds.append(('日档整批·'+label, lambda codes: records(market)))
    if (paths.DATA/'supplement-close'/f'{day}-sources'/'provenance.json').is_file():
        from .recovered_recap import snapshot
        feeds.append(('腾讯事后补取', lambda codes: records(snapshot(day)[0])))
    return feeds
