"""盘后另取 BaoStock 原始股数、估值、五分钟线和公司资料，供交叉核对。"""
import hashlib
import json
import math
from decimal import Decimal, ROUND_HALF_UP
from datetime import date, datetime, timedelta

from . import bars, board, exchange_calendar, minute, paths

DAILY = 'date,code,open,high,low,close,preclose,volume,amount,turn,peTTM,pbMRQ,psTTM,pcfNcfTTM,tradestatus,adjustflag'
FIVE = 'date,time,code,open,high,low,close,volume,amount,adjustflag'
ENDS = [t.replace(':', '') for t in minute.SLOTS if t not in ('09:30', '13:00') and t.endswith(('0', '5'))]


def _disclosures(day, names):
    folder = paths.DATA / 'research/model-lab/sources/cninfo'
    index = folder / 'index.json'
    result = {}
    if not index.is_file():
        return result
    source = json.loads(index.read_bytes())
    if source['url'] != 'https://www.cninfo.com.cn/new/information/getPrbookInfo':
        return result
    for file, meta in sorted(source['files'].items(), reverse=True):
        period = file.removesuffix('.json')
        if not str(date.fromisoformat(day) - timedelta(days=185)) <= period < day:
            continue
        raw = (folder / file).read_bytes()
        if hashlib.sha256(raw).hexdigest() != meta['sha256']:
            continue
        feed = json.loads(raw)
        if feed['hasNextPage'] is not False or not len(feed['prbookinfos']) == feed['totalRows'] == meta['rows']:
            continue
        by_code = {}
        for record in feed['prbookinfos']:
            by_code.setdefault(record['seccode'], []).append(record)
        for code, name in names.items():
            matches = by_code.get(code[2:], [])
            if code in result or len(matches) != 1:
                continue
            row = matches[0]
            published = row.get('f006d_0102') or ''
            if (board.clean_name(row['secname']) == board.clean_name(name) and row['f001d_0102'] == period
                    and period < published < day):
                result[code] = (period, published)
    return result


def _fetch(bs, day, code, disclosure):
    symbol = code[:2] + '.' + code[2:]
    start = str(date.fromisoformat(day) - timedelta(days=95))
    def records(rs):
        if rs.error_code != '0':
            raise OSError(f'BaoStock {code} {rs.error_code}')
        rows = rs.get_data().to_dict('records')
        if rs.error_code != '0' or any(r['code'] != symbol for r in rows):
            raise ValueError(f'{code} 回包不完整或代码不符')
        return rows

    daily = records(bs.query_history_k_data_plus(symbol, DAILY, start_date=start, end_date=day,
                                                 frequency='d', adjustflag='3'))
    if not daily or daily[-1]['date'] != day:
        return None
    five = records(bs.query_history_k_data_plus(symbol, FIVE, start_date=day, end_date=day,
                                                frequency='5', adjustflag='3'))
    adjustments = records(bs.query_adjust_factor(symbol, start_date=day[:4]+'-01-01', end_date=day))
    dividends = records(bs.query_dividend_data(symbol, year=day[:4], yearType='operate'))
    reports = {}
    if disclosure:
        period, _ = disclosure
        for name in ('balance', 'cash_flow', 'growth', 'profit'):
            query = getattr(bs, 'query_'+name+'_data')
            reports[name] = records(query(code=symbol, year=int(period[:4]), quarter=int(period[5:7])//3))
    return dict(source='BaoStock', day=day, code=code, received=datetime.now(minute.BJ).isoformat(),
                daily=daily, five=five, adjustments=adjustments, dividends=dividends, reports=reports)


def collect(day, names):
    folder = paths.DATA / 'research-evidence' / day / 'market'
    folder.mkdir(parents=True, exist_ok=True)
    pending = [c for c in names if board.is_main(c) and not (folder / (c+'.json')).exists()]
    if not pending:
        return 0
    disclosures = _disclosures(day, names)
    count = 0
    failures = 0
    while pending:
        with bars.bs_session() as bs:
            for code in pending.copy():
                try:
                    record = _fetch(bs, day, code, disclosures.get(code))
                except OSError as exc:
                    failures += 1
                    if failures >= 2:
                        raise
                    print('重连后续取', code, exc)
                    break
                failures = 0
                pending.remove(code)
                if record is None:
                    continue
                raw = json.dumps(record, ensure_ascii=False, allow_nan=False).encode()
                with (folder / (code+'.json')).open('xb') as out:
                    out.write(raw)
                with (folder / 'receipts.jsonl').open('a', encoding='utf8') as out:
                    out.write(json.dumps(dict(code=code, sha256=hashlib.sha256(raw).hexdigest()))+'\n')
                count += 1
    return count


def _check(day, code, quote, record):
    symbol = code[:2] + '.' + code[2:]
    daily = record['daily']
    last = daily[-1]
    if (record['source'] != 'BaoStock' or record['day'] != day or record['code'] != code
            or not datetime.fromisoformat(day+'T15:00:00+08:00') <= datetime.fromisoformat(record['received']) <= datetime.now(minute.BJ)
            or last['date'] != day or last['tradestatus'] != '1'
            or [d['date'] for d in daily] != sorted({d['date'] for d in daily})
            or any(d['code'] != symbol or d['adjustflag'] != '3' for d in daily)):
        raise ValueError('日线日期、代码或复权口径不符')
    shares, amount = int(last['volume']), float(last['amount'])
    if (not all(float(last[k]) == quote[k] > 0 for k in ('open', 'high', 'low', 'close', 'preclose'))
            or shares <= 0 or not 0 < amount < math.inf
            or not abs(shares - quote['volume']*100) <= 50 or not abs(amount-quote['amount']) <= .5):
        raise ValueError('日线价格、成交股数或金额不符')
    result = dict(shares=shares, amount=amount)
    ratios = []
    for key, label in [('peTTM','滚动市盈率'), ('pbMRQ','市净率'), ('psTTM','滚动市销率')]:
        if last.get(key) and math.isfinite(v := float(last[key])):
            ratios.append(f'{label} {v:.2f} 倍' if v > 0 else f'{label}非正，暂不比较')
    if ratios:
        result['valuation'] = '，'.join(ratios)+'。'
    # 用各日昨收参考计算跨权益日的变动，和不复权报价分开。
    trades = [d for d in daily if d['tradestatus'] == '1']
    changes = []
    for n in (5, 20, 60):
        if (len(trades) >= n and all(exchange_calendar.is_session(date.fromisoformat(d['date'])) for d in trades[-n:])
                and all(0 < float(d[k]) < math.inf for d in trades[-n:] for k in ('close','preclose'))):
            change = math.prod(float(d['close'])/float(d['preclose']) for d in trades[-n:])-1
            changes.append(f'{n} 日 {change:+.2%}')
    if changes:
        result['trend'] = '按昨收参考逐日连乘，近 '+ '，'.join(changes)+'。仅计有交易的日期。'
    bars5 = record['five']
    if ([b['time'] for b in bars5] == [day.replace('-', '')+t+'00000' for t in ENDS]
            and all(b['code'] == symbol and b['date'] == day and b['adjustflag'] == '3'
                    and int(b['volume']) >= 0 and 0 <= float(b['amount']) < math.inf
                    and quote['low'] <= float(b['close']) <= quote['high'] for b in bars5)
            and sum(int(b['volume']) for b in bars5) == shares and float(bars5[-1]['close']) == quote['close']):
        total = round(sum(float(b['amount']) for b in bars5), 2)
        if abs(total-amount) <= .5:
            morning = round(sum(float(b['amount']) for b in bars5[:24]), 2)
            result['five'] = dict(total=total, morning=morning, afternoon=round(total-morning, 2),
                                  noon=float(bars5[23]['close']))
    return result


def _company(day, code, record, disclosure):
    symbol = code[:2]+'.'+code[2:]
    events = []
    for row in record['dividends']:
        ex = row['dividOperateDate']
        if (row['code'] == symbol and day[:4]+'-01-01' <= ex <= day and row['dividCashStock']
                and any(a['code'] == symbol and a['dividOperateDate'] == ex for a in record['adjustments'])):
            events.append(f"{ex} 除权除息，{row['dividCashStock']}。")
    result = dict(dividends=events)
    cash = [r for r in record['dividends'] if r['code'] == symbol and r['dividOperateDate'] == day
            and r['dividCashPsBeforeTax'] and not float(r['dividStocksPs'] or 0)
            and not float(r['dividReserveToStockPs'] or 0)]
    if (len(cash) == 1 and any(s.startswith(day) for s in events)
            and 0 < float(cash[0]['dividCashPsBeforeTax']) < math.inf):
        result['cash'] = cash[0]['dividCashPsBeforeTax']
    if not disclosure:
        return result
    period, published = disclosure
    lines = []
    for table, fields in [('growth', [('YOYNI','净利润同比'), ('YOYPNI','归母净利润同比')]),
                          ('balance', [('liabilityToAsset','资产负债率')]),
                          ('cash_flow', [('CFOToOR','经营现金流净额占营业收入')]),
                          ('profit', [('gpMargin','毛利率'), ('npMargin','净利率')])]:
        rows = record['reports'].get(table, [])
        if len(rows) != 1:
            continue
        row = rows[0]
        if (row['code'],row['statDate'],row['pubDate']) != (symbol,period,published):
            continue
        for key, label in fields:
            if row.get(key) and math.isfinite(v := float(row[key])):
                lines.append(f'{label} {v:.2%}')
    if lines:
        result['operating'] = f'截至 {period}，巨潮披露日 {published}。'+'，'.join(lines)+'。'
    return result


def attach(day, names, quotes, rows):
    folder = paths.DATA / 'research-evidence' / day / 'market'
    receipts = folder / 'receipts.jsonl'
    if not receipts.is_file():
        return
    errors = (OSError, KeyError, TypeError, ValueError, IndexError, AttributeError)
    try:
        disclosures = _disclosures(day, names)
    except errors:
        disclosures = {}
    for line in receipts.read_text('utf8').splitlines():
        try:
            receipt = json.loads(line)
            code = receipt['code']
            if code not in rows or not board.is_main(code) or board.clean_name(quotes[code]['name']) != board.clean_name(names[code]):
                continue
            raw = (folder / (code+'.json')).read_bytes()
            if hashlib.sha256(raw).hexdigest() != receipt['sha256']:
                raise ValueError('来源摘要不符')
            record = json.loads(raw)
            check = _check(day, code, quotes[code], record)
            check.update(_company(day, code, record, disclosures.get(code)))
            rows[code]['market'] = check
        except errors:
            continue


def follow(target, rows, names, supplement):
    """只在有独立补档的下一交易日显示报价对照，不进入策略成绩。"""
    from . import recovered_recap

    if not supplement or supplement['day'] != target:
        return
    quotes = recovered_recap.snapshot(target)[0].set_index('code').to_dict('index')
    changed = {c:{} for c,r in rows.items() if c in quotes and quotes[c]['preclose'] != r['close']}
    attach(target, {c:quotes[c]['name'] for c in changed}, quotes, changed)
    for code, row in rows.items():
        q = quotes.get(code)
        if not q or not (q['preclose'] > 0 and q['close'] > 0):
            continue
        price = supplement['prices'].get(code)
        if price is not None and price != q['close']:
            continue
        event = ''
        if code in changed:
            # 除息简称可能被截断。只在同日独立行情、派息与除息参考价全都相符时接续。
            if not (names[code] == q['name'] or (q['name'].startswith('XD') and len(q['name']) > 2
                                                and names[code].startswith(q['name'][2:]))):
                continue
            cash = changed[code].get('market', {}).get('cash')
            if not cash:
                continue
            expected = (Decimal(str(row['close'])) - Decimal(cash)).quantize(Decimal('.01'), rounding=ROUND_HALF_UP)
            if expected != Decimal(str(q['preclose'])):
                continue
            event = f"除息，每股税前派 {float(cash):g} 元，参考价 {q['preclose']:.2f} 元。"
        elif price is None or q['name'] != names[code]:
            continue
        row['after'] = dict(day=target, close=q['close'], opening=q['open'], event=event,
                            pct=round((q['close']/q['preclose']-1)*100, 2))
