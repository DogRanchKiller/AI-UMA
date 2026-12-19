"""逐股核对新浪带日期的历史资金，原有快照和统计口径不变。"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import time
import zlib
from datetime import date, datetime
from itertools import islice

from . import board, brief_changes, minute, net, paths, research_evidence, sources


BASE = 'https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.'
URL = BASE + 'ssl_qsfx_zjlrqs?daima='
TICKS = BASE + 'ssx_ggzj_fszs?page=1&num=250&sort=time&daima='
INVALID = (OSError, EOFError, ValueError, KeyError, TypeError, IndexError, AttributeError, zlib.error)


def _snapshot(day):
    """仅用带回执的原始报价对照。导出表会抹掉成交额不足的八只股票的净额。"""
    folder = paths.DATA / 'supplement-close' / f'{day}-sources' / 'flow' / 'raw'
    found = {}
    try:
        for rec in json.loads((folder / 'sina_receipt.json').read_bytes()):
            page = int(rec['page'])
            url = sources.SINA_FLOW + f'?num=1000&sort=symbol&asc=1&bankuai=&shichang=hs_a&page={page}'
            raw = (folder / f'sina_{page}.json').read_bytes()
            if (rec['http'] != 200 or rec['url'] != url or hashlib.sha256(raw).hexdigest() != rec['sha256']
                    or not datetime.fromisoformat(day+'T15:00:00+08:00') <= datetime.fromisoformat(rec['at']) <= datetime.now(minute.BJ)):
                continue
            for row in json.loads(raw):
                code = row['symbol']
                found[code] = row if code not in found else None
    except INVALID:
        return {}
    return found


def _saved(day, midday=False):
    folder = paths.day_dir(day)
    snap = sources.saved_table(folder / ('midday.csv' if midday else 'market.csv'), require_date=not midday)
    if (snap is None or not {'net_main', 'amount'} <= set(snap)
            or sources.source_kind(sources.saved_source(folder, snap, midday=midday)) != sources.SINA_SOURCE):
        return {}
    return {r.code: r for r in snap.itertuples() if 0 < r.amount < math.inf and abs(r.net_main) <= r.amount}


def _requests(day, quotes):
    snap, noon = _snapshot(day), _saved(day, midday=True)
    for code, quote in quotes.items():
        if not board.is_main(code):
            continue
        yield 'sina', code, URL, 'receipts'
        # 分时只补午间缺档或收盘成交额不足的股票。
        if code not in noon or (snap.get(code) and float(snap[code]['amount']) < .9 * quote['amount']):
            yield 'ticks', code, TICKS, 'ticks'


def collect(day, quotes, *, history=False):
    """盘后逐只采集，每次间隔 3 秒，已有原件不重取。"""
    import requests

    day = date.fromisoformat(day).isoformat()
    if datetime.now(minute.BJ) < datetime.fromisoformat(day + 'T15:00:00+08:00'):
        raise ValueError('尚未收盘')
    root = paths.DATA / 'research-evidence' / day / 'flow-check'
    root.mkdir(parents=True, exist_ok=True)
    fetched = 0
    for prefix, code, url, log in _requests(day, quotes):
        if history and prefix == 'ticks':
            continue
        target = root / f'{prefix}-{code}.json.gz'
        if target.exists() or target.with_suffix('').exists():
            continue
        if fetched:
            time.sleep(3)
        response = net._session(False).get(url + code, headers={'Referer': None},
                                           timeout=net.TIMEOUT, allow_redirects=False)
        if response.status_code != 200:
            raise requests.HTTPError(f'新浪历史资金 {code} HTTP {response.status_code}')
        raw = response.content
        data = json.loads(raw)
        records = data[1] if prefix == 'ticks' else data
        if not isinstance(records, list) or not records or not any(row['opendate'] == day for row in records):
            if prefix == 'ticks':
                print(code, '新浪分时未覆盖研究日')
                continue
            raise ValueError(f'新浪资金 {code} 未提供 {day} 数据')
        receipt = dict(url=url + code, received=datetime.now(minute.BJ).isoformat(), status=200,
                       file=target.name, sha256=hashlib.sha256(raw).hexdigest())
        with gzip.open(target, 'xb') as out:
            out.write(raw)
        with (root / f'{log}.jsonl').open('a', encoding='utf8') as out:
            out.write(json.dumps(receipt) + '\n')
        fetched += 1
    return fetched


def _originals(folder, day, log, prefix, url, codes):
    receipt = folder / (log + '.jsonl')
    if not receipt.is_file():
        return
    for line in receipt.read_text(encoding='utf-8-sig').splitlines():
        try:
            rec = json.loads(line)
            name = rec['file']
            code = name.removeprefix(prefix + '-').removesuffix('.gz').removesuffix('.json')
            if (code not in codes or not board.is_main(code) or rec['status'] != 200
                    or name not in (f'{prefix}-{code}.json', f'{prefix}-{code}.json.gz')
                    or rec['url'] != url + code
                    or not datetime.fromisoformat(day+'T15:00:00+08:00') <= datetime.fromisoformat(rec['received']) <= datetime.now(minute.BJ)):
                continue
            raw = (folder / name).read_bytes()
            if name.endswith('.gz'):
                raw = gzip.decompress(raw)
            if hashlib.sha256(raw).hexdigest() == rec['sha256']:
                yield code, raw
        except INVALID:
            continue


def _history(raw, days, code=None):
    result = {}
    for row in json.loads(raw):
        day = row['opendate']
        if day not in days:
            continue
        if code and row.get('symbol', code) != code:
            raise ValueError('历史资金股票不符')
        price, value = float(row['trade']), float(row['netamount'])
        if day in result or not (0 < price < math.inf and math.isfinite(value)):
            raise ValueError('日期重复或历史资金无效')
        result[day] = (price, value)
    return result


def _clock(day, raw, code=None):
    count, points = json.loads(raw)
    ticks = {r['ticktime']: r for r in points}
    if (int(count) != len(points) or len(points) != len(ticks)
            or any(r['opendate'] != day or (code and r.get('symbol', code) != code) for r in points)):
        raise ValueError('分时错日、缺项或重复')
    result = {}
    for t in ('11:30:00', '14:58:00', '14:59:00', '15:00:00'):
        if t not in ticks:
            continue
        r = ticks[t]
        price, value = float(r['trade']), float(r['netamount'])
        if not (0 < price < math.inf and abs(float(r['inamount']) - float(r['outamount']) - value) < .005):
            raise ValueError('分时价或净额无效')
        result[t] = (price, value)
    return result


def attach(day, quotes, rows):
    """离线附加带日期的逐股对照，保留原有 noon、flows 及其缺口。"""
    root = paths.DATA / 'research-evidence' / day / 'flow-check'
    if not root.is_dir():
        return
    for row in rows.values():
        for key in ('flowCheck', 'flowDates', 'noonReplay', 'tail', 'datedFlow', 'priceOnly1459'):
            row.pop(key, None)
    codes = rows.keys() & quotes.keys()
    prior = list(reversed(list(islice(brief_changes._prior_days(day), 2))))
    saved = {d: _saved(d) for d in prior + [day]}
    current, noon = _snapshot(day), _saved(day, midday=True)
    ticks = {}
    minutes = {c:rows[c]['minute'] for c in codes if 'minute' in rows[c]}
    for code, raw in _originals(root, day, 'ticks', 'ticks', TICKS, codes):
        try:
            ticks[code] = _clock(day, raw, code)
        except INVALID:
            continue
    # 四榜外资金缺口另存过当日分时。其余股票复用已核过日期的当日或五日分时。
    for code, raw in _originals(root, day, 'tencent', 'tencent', research_evidence.MINUTE_URL, codes - minutes.keys()):
        try:
            minutes[code] = research_evidence._minutes(day, code, quotes[code], raw, rows[code].get('market'))
        except INVALID:
            continue
    for code, raw in _originals(root, day, 'receipts', 'sina', URL, codes):
        notes = rows[code]['flowCheck'] = []
        try:
            history = _history(raw, prior + [day], code)
            price, value = history[day]
            quote = quotes[code]
            total = float(quote['amount'])
            snap = current.get(code)
            if not (0 < total < math.inf and abs(value) <= total):
                raise ValueError('净额超出当日成交额')
            if snap:
                amount = float(snap['amount'])
                if ((float(snap['trade']), float(snap['netamount'])) != (price, value)
                        or not (0 < amount < math.inf and abs(value) <= amount)):
                    raise ValueError('历史资金与原包不符')
            matches = [d[5:] for d in prior if d in history and code in saved[d]
                       and saved[d][code].net_main == history[d][1]]
            mismatch = [d[5:] for d in prior if d[5:] in matches
                        and getattr(saved[d][code], 'close', None) != history[d][0]]
            if snap or (code in saved[day] and saved[day][code].net_main == value):
                matches.append(day[5:])
            if not snap and price != quote['close']:
                mismatch.append(day[5:])
            rows[code]['flowDates'] = len(matches)
            if len(history) == 3 and day[5:] in matches:
                rows[code]['datedFlow'] = [history[d][1] for d in prior + [day]]
                if len(matches) < 3:
                    notes.append('另查新浪历史净额，' + '，'.join(
                        f'{d[5:]} {history[d][1]/1e4:+,.2f} 万元' for d in prior+[day]) + '。')
            if matches:
                notes.append('新浪带日期历史净额与原档一致（' + '、'.join(matches) + '）。')
            if len(matches) < len(prior) + 1:
                notes.append('部分交易日缺同源对照或净额不一致，三日数据待核。')
            if mismatch:
                notes.append('、'.join(mismatch) + ' 新浪资金所附价格与收盘价不一致，尾盘覆盖待核。')
            minute_data = minutes.get(code)
            clock = ticks.get(code)
            if clock and clock[max(clock)] != (price, value):
                notes.append('新浪分时末笔与历史资金不一致，午间和尾盘待核。')
                continue
            if code not in noon:
                if (clock and '11:30:00' in clock and minute_data and clock['11:30:00'][0] == minute_data['noon']
                        and abs(clock['11:30:00'][1]) <= minute_data['noonAmount']):
                    rows[code]['noonReplay'] = clock['11:30:00'][1]
                    notes.append(f"新浪补查 {day[5:]} 11:30 净额 {clock['11:30:00'][1]/1e4:+,.2f} 万元，价格与腾讯一致。")
                elif rows[code].get('noon') is None:
                    notes.append('午间资金待核。')
            if not snap:
                if minute_data and price != quote['close'] and price == minute_data['price1459']:
                    rows[code]['priceOnly1459'] = True
                    notes.append(f"新浪附价 {price:.2f} 元与腾讯 14:59 一致，收盘 {quote['close']:.2f} 元。缺新浪成交额原件，无法确认净额截止时间。")
                else:
                    notes.append('缺当日新浪成交额原件，尾盘覆盖待核。')
            elif price == quote['close'] and abs(amount - total) <= 1:
                rows[code]['tail'] = 'close'
                notes.append('新浪价格和成交额与收盘相符（差额不超过 1 元），尾盘净额未单独核实。')
            elif minute_data and price == minute_data['price1459'] and abs(amount - minute_data['amount1459']) < total - amount:
                rows[code]['tail'] = 'early'
                diff = abs(amount - minute_data['amount1459'])
                stamp = f'分时末条 {max(clock)[:5]} ' if clock else ''
                notes.append(f'新浪{stamp}净额 {value/1e4:+,.2f} 万元。价格与腾讯 14:59 一致，成交额相差 {diff:,.0f} 元，'
                             f'比收盘少 {(total-amount)/1e4:,.2f} 万元，不能当作全日净额。')
            else:
                notes.append('新浪价额与收盘未对齐，尾盘覆盖待核。')
        except INVALID:
            notes.append('新浪历史资金与当日原件未核对通过。')
