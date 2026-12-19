"""事后逐股补证。页面离线读原件，命令行按需补取，不修改封存或排名。"""
import hashlib
import json
import math
import time
from datetime import date, datetime, timedelta
from itertools import islice

from . import board, brief_changes, minute, net, paths, scout, scout_evidence

MINUTE_URL = 'https://web.ifzq.gtimg.cn/appstock/app/minute/query?code='
HISTORY_URL = 'https://web.ifzq.gtimg.cn/appstock/app/day/query?code='


def _query_receipts(root):
    log = root / 'receipts.jsonl'
    if log.exists():
        records = [json.loads(line) for line in log.read_text('utf8').splitlines()]
    else:
        records = []
        for name in ['query_receipts', 'check_zero_receipts', 'priority_zero_receipt']:
            file = root / (name+'.json')
            if file.is_file():
                data = json.loads(file.read_bytes())
                records.extend(data if isinstance(data, list) else [dict(data, file='priority_zero.json')])
    return {r['file']:r for r in records if r.get('http') == 200 and r.get('sha256') and r.get('query')}


def _confirmed_empty(root, receipts, package, stock, batch):
    pair = stock['secCode']+','+stock['orgId']
    check = stock['zeroRecheck']
    if not check or check in batch['files']:
        return False
    second = next((b['files'] for b in package['batches'].values() if check in b['files']), [check])
    for files in (batch['files'], second):
        if not files:
            return False
        seen = set()
        for i, name in enumerate(files, 1):
            receipt = receipts[name]
            query = receipt['query']
            if (not name.endswith('.json') or '/' in name or '\\' in name
                    or receipt['url'] != 'https://www.cninfo.com.cn/new/hisAnnouncement/query'
                    or query['pageNum'] != i or pair not in query['stock'].split(';')
                    or query['seDate'] != package['start']+'~'+package['day']):
                return False
            raw = (root / name).read_bytes()
            if hashlib.sha256(raw).hexdigest() != receipt['sha256']:
                return False
            page = json.loads(raw)
            if page['hasMore'] != (i < len(files)):
                return False
            for doc in page['announcements'] or []:
                if doc['secCode'] == stock['secCode'] or doc['announcementId'] in seen:
                    return False
                seen.add(doc['announcementId'])
        if len(seen) != page['totalAnnouncement']:
            return False
    return True


def notices(day, names, rows):
    folder = paths.DATA / 'research-evidence' / day / 'notice'
    index = folder / 'index.json'
    if not index.exists():
        return
    start = str(date.fromisoformat(day) - timedelta(days=6))
    package = json.loads(index.read_bytes())
    if package['day'] != day or package['start'] != start or package['source'] != 'CNINFO':
        return
    facts = {}
    extra = {}
    receipts = _query_receipts(folder / 'raw')
    try:
        raw = (folder / 'extra.json').read_bytes()
        signature = (folder / 'extra.sha256').read_text('ascii').strip()
        detail = json.loads(raw)
        if (hashlib.sha256(raw).hexdigest() == signature and detail['day'] == day
                and isinstance(detail['announcements'], dict)):
            extra = detail['announcements']
    except (OSError, KeyError, ValueError, TypeError):
        pass
    for file in ('priority.json', 'day.json'):
        if not (folder / file).is_file():
            continue
        raw = (folder / file).read_bytes()
        if hashlib.sha256(raw).hexdigest() != package['evidenceFiles'][file]:
            continue
        detail = json.loads(raw)
        if detail['day'] != day:
            continue
        for code, stock in detail.get('stocks', {}).items():
            for f in stock['facts']:
                facts[code, f['id']] = f
        for key, f in detail.get('announcements', {}).items():
            facts[f['code'], key] = f
    for code, row in rows.items():
        try:
            stock = package['stocks'][code]
            batch = package['batches'][stock['batch']]
            ids = stock['ids']
            if (stock['name'] != names[code] or stock['secCode'] != code[2:] or not stock['uniqueNormalizedName']
                    or code not in batch['stock'] or batch['total'] != batch['received'] or len(set(ids)) != len(ids)
                    or stock['windowStatus'] != ('found' if ids else 'no_records')
                    or (not ids and not _confirmed_empty(folder / 'raw', receipts, package, stock, batch))):
                continue
            docs = []
            for key in ids:
                doc = package['announcements'][key]
                link = f"https://static.cninfo.com.cn/finalpage/{doc['day']}/{key}.PDF"
                if (not key.isdigit() or doc['code'] != code or doc['orgId'] != stock['orgId']
                        or not start <= doc['day'] <= day or doc['url'] != link):
                    raise ValueError('公告归属或日期待核')
                pdf = folder / 'raw' / (key + '.PDF')
                if not doc.get('pdf') or not pdf.is_file() or hashlib.sha256(pdf.read_bytes()).hexdigest() != doc['pdf']['sha256']:
                    source = doc['raw']
                    if source not in batch['files'] or not source.endswith('.json') or '/' in source or '\\' in source:
                        raise ValueError('公告查询原件待核')
                    raw = (folder / 'raw' / source).read_bytes()
                    if hashlib.sha256(raw).hexdigest() != package.get('rawHashes', {}).get(source):
                        raise ValueError('公告查询摘要不符')
                    original = json.loads(raw)['announcements'][doc['index']]
                    if (original['secCode'] != code[2:] or original['orgId'] != stock['orgId']
                            or original['announcementId'] != key or original['announcementTitle'] != doc['title']
                            or 'https://static.cninfo.com.cn/'+original['adjunctUrl'] != link):
                        raise ValueError('公告标题待核')
                    docs.append(dict(title=doc['title'], day=doc['day'], url=link, note='仅核标题，原件待补。', level='title'))
                    continue
                evidence = facts.get((code, key))
                addition = extra.get(key)
                if (addition and addition['code'] == code and addition['sha256'] == doc['pdf']['sha256']
                        and addition['level'] in ('checked', 'extract') and addition['pages']
                        and all(type(p) is int and 0 < p <= doc['pdf'].get('pages', p) for p in addition['pages'])):
                    evidence = addition
                excerpt = doc.get('deviationExcerpt')
                note = '正文待核'
                level = 'pending'
                if evidence:
                    pages = '、'.join(map(str, evidence['pages']))
                    level = evidence.get('level', 'cover' if doc['bodyStatus'] == 'cover_only' else 'checked')
                    prefix = {'extract':'原文摘录，待复核 · ', 'cover':'仅核封面 · '}.get(level, '')
                    note = f"{prefix}第 {pages} 页 · {evidence['fact']}"
                elif excerpt:
                    level = 'extract'
                    note = f"仅核异动段落 · 第 {excerpt['page']} 页 · {excerpt['text']}"
                docs.append(dict(title=doc['title'], day=doc['day'], url=link, note=note, level=level))
            row['notices'] = docs
        except (OSError, KeyError, TypeError, ValueError, AttributeError, IndexError):
            continue


def companies(day, snap, rows):
    """重建日也按当时可见行业比较全部同行，并单独复核已披露财务资料。"""
    frame = snap[snap.name.map(board.tradable_name)].set_index('code')
    frame['current_industry'] = ~frame.industry.fillna('').isin(['', '-']) if 'industry' in frame else False
    gaps = []
    sectors = scout._industries(frame, islice(brief_changes._prior_days(day), 60), gaps)
    universe = {q.Index: dict(name=q.name, industry=sectors[q.Index], pct=q.pct,
                               current_industry=bool(q.current_industry), net=q.net_main if math.isfinite(q.net_main) else None)
                for q in frame.itertuples()}
    stocks = {code: dict(need=[], supplement=[]) for code in rows if code in universe}
    scout_evidence._peers(universe, stocks)
    scout_evidence._financials(datetime.fromisoformat(day+'T23:59:59+08:00'), universe, stocks, gaps)
    for code, item in stocks.items():
        rows[code]['peers'] = item['peers']
        rows[code]['financial'] = item['supplement']
        rows[code]['need'] = item['need']


def _minutes(day, code, quote, raw, market=None):
    data = json.loads(raw)
    series = data['data'][code]['data']
    if isinstance(series, list):
        series, = [s for s in series if s['date'] == day.replace('-', '')]
    if data['code'] != 0 or series['date'] != day.replace('-', ''):
        raise ValueError('分时日期不符')
    # 原包可能包含 15:06–15:30 的盘后成交，不能拿最后一行当收盘。
    rows = [s.split() for s in series['data'] if s.split()[0] <= '1500']
    if [r[0] for r in rows] != [t.replace(':','') for t in minute.SLOTS]:
        raise ValueError('分时时点不齐或重复')
    prices, amounts = [], []
    volume = amount = 0
    for _, p, v, a in rows:
        price, lots, total = float(p), int(v), float(a)
        if not (0 < price < math.inf and quote.get('low',0) <= price <= quote.get('high',math.inf)
                and volume <= lots and amount <= total < math.inf):
            raise ValueError('分时价或累计量额无效')
        prices.append(price)
        amounts.append(total)
        volume, amount = lots, total
    if prices[-1] != quote['close'] or amount <= 0:
        raise ValueError('分时与日线收盘或成交额待核')
    # 用独立五分钟线的股数和成交均价检验整手显示能否解释差额。
    five = (market or {}).get('five')
    matched = bool(five and abs(volume*100-market['shares']) <= 50 and
                   abs(amount-five['total']*volume*100/market['shares']) <= .005001)
    if volume != quote['volume'] and not matched:
        raise ValueError(f"分时成交 {volume:,} 手，盘后快照 {quote['volume']:,.0f} 手，成交量不一致。")
    # 仅描述采样值。分钟之间可能有开板，不从相同的分钟末价格推断封板时长。
    first = prices.index(prices[-1])
    return dict(points=len(rows), lots=volume, lotMatch=matched, volumeDiff=volume != quote['volume'],
                quoteLots=int(quote['volume']), first=minute.SLOTS[first], lower=sum(p < prices[-1] for p in prices[first+1:]),
                noon=prices[minute.SLOTS.index('11:30')], noonAmount=amounts[minute.SLOTS.index('11:30')],
                price1459=prices[-2], amount1459=amounts[-2], last=round(amount-amounts[-2], 2),
                delta=round(amount-quote['amount'], 2), opening=round(amounts[0], 2))


def attach_minutes(day, quotes, rows):
    root = paths.DATA / 'research-evidence' / day / 'minute'
    receipts = root / 'receipts.jsonl'
    if not receipts.is_file():
        return
    for line in receipts.read_text(encoding='utf-8-sig').splitlines():
        try:
            record = json.loads(line)
            code = record['file'].removeprefix('tencent-').removesuffix('.json')
            if code not in rows or record['file'] != f'tencent-{code}.json':
                continue
            stamp = datetime.fromisoformat(record['received'])
            if (record['status'] != 200 or record['url'] not in (MINUTE_URL+code, HISTORY_URL+code)
                    or stamp.tzinfo is None or not datetime.fromisoformat(day+'T15:00:00+08:00') <= stamp <= datetime.now(minute.BJ)):
                continue
            raw = (root / record['file']).read_bytes()
            if hashlib.sha256(raw).hexdigest() != record['sha256']:
                continue
            try:
                detail = _minutes(day, code, quotes[code], raw, rows[code].get('market'))
                rows[code]['minute'] = dict(**detail, received=record['received'])
                if detail['volumeDiff']:
                    shares = rows[code]['market']['shares']
                    rows[code]['minuteIssue'] = (f"分时 {detail['lots']:,} 手，盘后 {detail['quoteLots']:,} 手。"
                                                 f"BaoStock 为 {shares:,} 股，折合 {shares/100:,.2f} 手。")
            except ValueError as exc:
                rows[code]['minuteIssue'] = str(exc) if str(exc).startswith('分时成交 ') else '分时原件待核。'
        except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError):
            continue


def collect(day, quotes, rows=None, *, history=False):
    """盘后按研究名单顺序补取未留档分时。"""
    import requests

    root = paths.DATA / 'research-evidence' / day / 'minute'
    root.mkdir(parents=True, exist_ok=True)
    fetched = attempted = 0
    for code, quote in quotes.items():
        target = root / f'tencent-{code}.json'
        if not board.is_main(code) or target.exists():
            continue
        if attempted:
            time.sleep(3)
        attempted += 1
        url = (HISTORY_URL if history else MINUTE_URL) + code
        response = net._session(False).get(url, timeout=net.TIMEOUT, allow_redirects=False)
        if response.status_code != 200:
            raise requests.HTTPError(f'腾讯分时 HTTP {response.status_code}')
        raw = response.content
        if history and not any(item['date'] == day.replace('-', '') for item in json.loads(raw)['data'][code]['data']):
            raise ValueError('五日分时不含研究日')
        try:
            _minutes(day, code, quote, raw, (rows or {}).get(code, {}).get('market'))
        except (ValueError, KeyError, TypeError, IndexError):
            print(code, '分时日期、时点或量价待核')
            continue
        receipt = dict(url=url, received=datetime.now(minute.BJ).isoformat(), status=200,
                       file=target.name, sha256=hashlib.sha256(raw).hexdigest())
        with target.open('xb') as out:
            out.write(raw)
        with (root / 'receipts.jsonl').open('a', encoding='utf8') as out:
            out.write(json.dumps(receipt) + '\n')
        fetched += 1
    return fetched


def main():
    import argparse
    from . import (recovered_recap, research_context, research_exchange, research_flow,
                   research_market, research_notices, sources, web_research)

    parser = argparse.ArgumentParser(description='补取免费公开资料并重建本机研究页')
    parser.add_argument('--day', help='研究日，默认最近一次四榜')
    parser.add_argument('--offline', action='store_true', help='只回读存档并重建页面')
    args = parser.parse_args()
    if args.offline:
        web_research.write(refresh_home=False)
        return
    now = datetime.now(minute.BJ)
    days = web_research.build(now.date())
    available = [d for d, item in days.items() if (item.get('shortlist') or {}).get('observations')]
    if not available or (args.day and args.day not in available):
        raise SystemExit('未找到可核对的研究名单')
    day = args.day or max(available)
    if day == str(now.date()) and now.hour < 15:
        raise SystemExit('尚未收盘')
    ranking = days[day]['shortlist']
    frame = recovered_recap.snapshot(day)[0] if ranking['replay'] else sources.saved_table(
        paths.day_dir(day) / 'market.csv', require_date=True)
    quotes = frame.set_index('code').to_dict('index')
    item = days[day]
    names = {r['code']:r['name'] for r in ranking['rows'] + item['picks'] + item['reviews'] + item['scout']['candidates']
             if r['code'] in quotes and board.is_main(r['code']) and board.tradable_name(r['name'])
             and board.clean_name(r['name']) == board.clean_name(quotes[r['code']]['name'])}
    observed = dict(ranking['observations']['rows'])
    for code in observed:
        names.setdefault(code, quotes[code]['name'])
    selected = {c:quotes[c] for c in names}
    for code in selected:
        observed.setdefault(code, {})
    folder = paths.DATA / 'research-evidence' / day / 'notice'
    tasks = [('宏观', research_context.collect, (day,)), ('交易所', research_exchange.collect, (day,)),
             ('独立行情与财务', research_market.collect, (day, names))]
    if day in sorted(available)[-5:]:
        tasks.append(('分时', collect, (day, selected, observed)))
    tasks.append(('资金', research_flow.collect, (day, selected)))
    if not (folder / 'index.json').exists() or (folder / 'raw/receipts.jsonl').exists():
        tasks.append(('公告', research_notices.collect, (day, names)))
    failed = []
    for label, run, params in tasks:
        try:
            if run in (collect, research_flow.collect):
                if run is collect:
                    research_market.attach(day, names, selected, observed)
                result = run(*params, history=day != max(available))
            else:
                result = run(*params)
            print(day, label, result if not isinstance(result, list) else len(result))
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            print(day, label, '待补', type(exc).__name__)
            failed.append(label)
    web_research.write(refresh_home=False)
    if failed:
        raise SystemExit('已保存可用资料，仍待补取 '+'、'.join(failed))


if __name__ == '__main__':
    main()
