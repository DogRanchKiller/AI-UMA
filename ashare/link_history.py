"""按北京时间日终只读核验历史资料。没有回执的本机旧档只能作事后对照。

file 为 JSON 清单 {"files":[{"kind":"daypack","path":"20261216.zip",
"sha256":"...","received":"2026-12-17T00:47:24+08:00","day":"2026-12-16"}]}。
path 相对清单目录。可另给 revised_at。kind 还支持 gpcw、baostock、cninfo、pdf、
sse、szse、sina。pdf 需 id、code 和同批巨潮查询原文。源文件保持原格式。
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import math
import re
import struct
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zipfile import BadZipFile, ZipFile

import requests

from . import board, exchange_calendar, overseas, paths, research_notices

BJ = overseas._BJ
BAD = (OSError, ValueError, TypeError, IndexError, KeyError, AttributeError, OverflowError,
       csv.Error, BadZipFile, struct.error, EOFError, requests.RequestException)
OHLC = ('open', 'high', 'low', 'close')


def _instant(text):
    stamp = datetime.fromisoformat(text)
    if stamp.tzinfo is None:
        raise ValueError('采集或修订时间缺时区')
    return stamp.astimezone(BJ)


def _number(value):
    n = float(value)
    if isinstance(value, bool) or not math.isfinite(n):
        raise ValueError('非有限数值')
    return n


def _raw(path, digest):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError('原件摘要不符')
    return data


def _seen(path, cutoff):
    return path.is_file() and datetime.fromtimestamp(path.stat().st_mtime, BJ) <= cutoff


def _bar(values):
    op, high, low, close, volume, amount = map(_number, values)
    if (volume <= 0 or not volume.is_integer() or amount <= 0
            or not 0 < low <= min(op, close) <= max(op, close) <= high):
        raise ValueError('量价异常')
    return op, high, low, close, int(volume), amount


def _daypack(raw, day, *, previous=None, halted=None, research=False):
    """g4day 的 cod 与 md1 按行号配对，股数和成交额分别为 uint64、double。"""
    stamp = date.fromisoformat(day).strftime('%y%m%d')
    result = {}
    with ZipFile(io.BytesIO(raw)) as archive:
        markets = ['sh', 'sz']
        if research and any(n.startswith('bj' + stamp) for n in archive.namelist()):
            markets.append('bj')
        for market in markets:
            names = [market + stamp + ext for ext in ('.cod', '.md1')]
            if any(archive.namelist().count(n) != 1 for n in names):
                raise ValueError('日包交易所或日期不符')
            codes, quotes = map(archive.read, names)
            if not codes or len(codes) % 150 or len(quotes) != len(codes) // 150 * 512:
                raise ValueError('代码与行情行数不符')
            for i in range(len(codes) // 150):
                num = codes[i*150:i*150+6]
                if not num.isdigit():
                    continue
                code = market + num.decode()
                if not (board.is_main(code) or code.startswith(('sh5', 'sz15'))
                        or research and code.startswith(('sh688', 'sh689', 'sz300', 'sz301', 'bj920'))):
                    continue
                values = struct.unpack_from('<4d12xQ8xd', quotes, i*512+12)
                if previous is not None:
                    if code in previous:
                        raise ValueError('日包代码重复')
                    previous[code] = struct.unpack_from('<d', quotes, i*512+4)[0]
                    # 沪市无成交时收盘沿用昨收，深市日包该字段为零。
                    if (halted is not None and values[:3] == (0,0,0) and values[4:] == (0,0)
                            and math.isfinite(previous[code]) and previous[code] > 0
                            and (values[3] == previous[code] or (market == 'sz' and values[3] == 0))):
                        halted.add(code)
                if not values[4]:
                    continue
                if code in result:
                    raise ValueError('日包代码重复')
                result[code] = _bar(values)
    if not result:
        raise ValueError('日包无有量记录')
    return result


def _probes(cutoff, packs):
    root = paths.DATA / 'review/p0-1217'
    files = [root / f'{host}-probe.json.gz' for host in ('pc', 'hk')]
    if not all(p.is_file() for p in files):
        return
    pc, hk = [json.loads(gzip.decompress(p.read_bytes())) for p in files]
    for key, pack in pc.items():
        if not re.fullmatch('tdx[0-9]{8}', key):
            continue
        day = date.fromisoformat(key[3:]).isoformat()
        other = hk[key]
        if any(p['status'] != 200 or not 0 <= _number(p['seconds']) < 86400 for p in (pack, other)):
            raise ValueError('日包回执异常')
        end = max(_instant(p['start']) + timedelta(seconds=p['seconds'] + 1) for p in (pack, other))
        if end > cutoff or day > str(end.date()):
            continue
        if any(pack[k] != other[k] for k in ('sha', 'size', 'records', 'rows')):
            raise ValueError('两端日包不一致')
        rows = {c: _bar(v) for c, v in pack['rows'].items() if board.is_main(c) and v[4]}
        packs[day] = (pack['sha'], rows, 'pc+hk', end)


def _compare(day, rows, cutoff, bao):
    p = paths.DATA / 'daily' / day / 'market.csv'
    reference = {}
    if _seen(p, cutoff):
        with p.open(encoding='utf-8-sig', newline='') as stream:
            for r in csv.DictReader(stream):
                code = r['code']
                if r['trade_date'] != day or code in reference:
                    raise ValueError('对照日线日期或代码重复')
                if board.is_main(code) and _number(r['volume']) > 0:
                    reference[code] = _bar([*(r[k] for k in OHLC), _number(r['volume'])*100, r['amount']])
    shares = {c: v for c, v in rows.items() if board.is_main(c)}
    out = dict(main=len(shares), reference=len(reference) or None, comparisons={})
    for source, ref, tolerance in [('market', reference, 50), ('baostock', bao.get(day, {}), 0)]:
        paired = sorted(shares.keys() & ref.keys())
        counts = Counter()
        sample = []
        for c in paired:
            a, b = shares[c], ref[c]
            diff = [field for i, field in enumerate((*OHLC, 'shares', 'yuan'))
                    if abs(a[i]-b[i]) > (1e-6, 1e-6, 1e-6, 1e-6, tolerance, .5)[i]]
            counts.update(diff)
            if diff and len(sample) < 5:
                sample.append(dict(code=c, fields=diff, tdx=a, reference=b))
        out['comparisons'][source] = dict(paired=len(paired), differences=dict(counts), sample=sample,
                                          only_reference=len(ref.keys()-shares.keys()) if ref else None,
                                          only_tdx=len(shares.keys()-ref.keys()) if ref else None)
    return out


def _rights(cutoff, dividends):
    root = paths.DATA / 'research/factor-study/dividends'
    events, checks, meta = [root / n for n in ('events.csv.gz', 'baostock-check.csv', 'coverage.json')]
    if not all(_seen(p, cutoff) for p in (events, checks, meta)):
        return None
    coverage = json.loads(meta.read_bytes())
    raw = gzip.decompress(events.read_bytes())
    if hashlib.sha256(raw).hexdigest() != coverage['sha256_csv']:
        raise ValueError('权息档摘要异常')
    until = min(str(cutoff.date()), coverage['end'])
    cash = {}
    for r in csv.DictReader(io.StringIO(raw.decode('utf-8-sig'))):
        key = r['code'], r['ex_date']
        if key[1] <= until and board.is_main(key[0]):
            if key in cash:
                raise ValueError('权息重复')
            cash[key] = _number(r['cash'])
    with checks.open(encoding='utf-8-sig', newline='') as f:
        sample = list(csv.DictReader(f))
    checked, missing, differences, split = {}, [], [], []
    for r in sample + dividends:
        code, ex = r['code'].replace('.', ''), r['dividOperateDate']
        if not board.is_main(code) or not ex or ex > until or not r['dividCashPsBeforeTax']:
            continue
        value = _number(r['dividCashPsBeforeTax'])
        if value <= 0:
            continue
        if (code, ex) in checked and checked[code, ex] == value:
            continue
        checked[code, ex] = value
        if 'parts' in r:
            split.append([code, ex, r['parts']])
        if (code, ex) not in cash:
            missing.append([code, ex])
        elif abs(cash[code, ex]-value) > 1e-6:
            differences.append([code, ex, cash[code, ex], value])
    return dict(through=until, events=len(cash), checked=len(checked), missing=missing,
                differences=differences, split=split, unit='每股税前现金（元），按除息日核对')


def _bao(record, received, bars, dividends, reports):
    code, day = record['code'], record['day']
    symbol = code[:2] + '.' + code[2:]
    actual = _instant(record['received'])
    if (record['source'] != 'BaoStock' or not board.is_main(code) or actual > received
            or actual < _instant(day+'T15:00:00+08:00') or record['daily'][-1]['date'] != day):
        raise ValueError('BaoStock 归属或时点异常')
    previous = ''
    series = {}
    for r in record['daily']:
        if r['code'] != symbol or r['adjustflag'] != '3' or not previous < r['date'] <= day:
            raise ValueError('BaoStock 日期、证券或复权不符')
        previous = r['date']
        if r['tradestatus'] == '1':
            series[previous] = _bar([r[k] for k in (*OHLC, 'volume', 'amount')])
    # 同一份年档可有同日多笔派现。只在单一原件内合计，跨批次留给核对时去重。
    parts = {}
    for row in record.get('dividends', []):
        ex = row['dividOperateDate']
        if row['code'] == symbol and ex and ex <= day and row['dividCashPsBeforeTax']:
            parts.setdefault(ex, []).append(_number(row['dividCashPsBeforeTax']))
    for ex, amounts in parts.items():
        event = dict(code=symbol, dividOperateDate=ex, dividCashPsBeforeTax=sum(amounts))
        if len(amounts) > 1:
            event['parts'] = amounts
        dividends.append(event)
    for d, values in series.items():
        bars.setdefault(d, {})[code] = values
    for row in record.get('reports', {}).get('profit', []):
        if row['code'] == symbol and row['statDate'] < row['pubDate'] <= day:
            reports[code, row['statDate']] = row


def _disclosures(period, cutoff):
    root = paths.DATA / 'research/model-lab/sources/cninfo'
    path = root / (period + '.json')
    if not _seen(path, cutoff) or not _seen(root / 'index.json', cutoff):
        return {}
    index = json.loads((root / 'index.json').read_bytes())
    meta = index['files'][path.name]
    feed = json.loads(_raw(path, meta['sha256']))
    if (index['url'] != 'https://www.cninfo.com.cn/new/information/getPrbookInfo'
            or feed['hasNextPage'] is not False or len(feed['prbookinfos']) != feed['totalRows']
            or meta['rows'] != feed['totalRows']):
        raise ValueError('实际披露表不全')
    dates = {}
    for r in feed['prbookinfos']:
        pub = r.get('f006d_0102') or ''
        num = r['seccode']
        if r['f001d_0102'] == period and period < pub <= str(cutoff.date()):
            dates[num] = pub if num not in dates else None
    return dates


def _financial(raw, received, disclosures, decision):
    if raw.startswith(b'PK'):
        with ZipFile(io.BytesIO(raw)) as archive:
            name, = archive.namelist()
            raw = archive.read(name)
    version, period, count, _, width, _ = struct.unpack_from('<hIhIII', raw)
    period = date.fromisoformat(str(period)).isoformat()
    base = 20 + count*11
    if (version != 1 or width < 314*4 or width % 4 or count <= 0 or base + count*width != len(raw)
            or period >= str(received.date())):
        raise ValueError('财务文件格式或报告期不符')
    dates = disclosures.setdefault(period, {})
    if not dates:
        dates.update(_disclosures(period, received))
    counts = Counter(raw[20+11*i:26+11*i] for i in range(count))
    matched, compared, differences = 0, 0, []
    for i in range(count):
        num, _, start = struct.unpack_from('<6sBI', raw, 20+11*i)
        if start != base+i*width or not num.isdigit():
            raise ValueError('财务记录偏移或代码异常')
        if counts[num] > 1:
            continue
        num = num.decode()
        code = ('sh' if num.startswith('6') else 'sz') + num
        if not board.is_main(code):
            continue
        # 314 实际披露日 YYMMDD，74 营业收入，96 归母净利润。二进制原值为 float32。
        published = dates.get(num)
        if (not published or published > str(received.date())
                or struct.unpack_from('<f', raw, start+313*4)[0] != int(published[2:].replace('-', ''))):
            continue
        matched += 1
        ref = decision.get('reports', {}).get(code, {})
        if (ref.get('period'), ref.get('published')) != (period, published):
            continue
        for key, n in [('profit', 96), ('revenue', 74)]:
            if ref.get(key) is None:
                continue
            value = _number(struct.unpack_from('<f', raw, start+(n-1)*4)[0])
            original = _number(ref[key])
            compared += 1
            if not math.isclose(value, original, rel_tol=1.2e-7, abs_tol=.01):
                differences.append([code, key, value, original])
    return dict(period=period, rows=count, cninfo_matched=matched, fields_compared=compared,
                different=len(differences), sample=differences[:5], received=received.isoformat(),
                ambiguous=[n.decode() for n, size in counts.items() if size > 1])


def _documents(folder, cutoff, originals, *, published_day=None):
    package = json.loads((folder / 'index.json').read_bytes())
    if package['source'] != 'CNINFO' or package['day'] != folder.parent.name:
        raise ValueError('巨潮索引不符')
    receipts = {}
    for p in (folder / 'raw').glob('*receipt*.json*'):
        rows = ([json.loads(line) for line in p.read_bytes().splitlines()] if p.suffix == '.jsonl'
                else json.loads(p.read_bytes()))
        if isinstance(rows, list):
            for r in rows:
                if r.get('http') == 200 and r.get('received') and _instant(r['received']) <= cutoff:
                    receipts[r.get('file'), r.get('sha256')] = r
    for key, item in package['announcements'].items():
        if published_day and item['day'] != published_day:
            continue
        if not key.isdigit() or not item.get('pdf') or item['day'] > str(cutoff.date()):
            continue
        digest = item['pdf']['sha256']
        receipt = receipts.get((key+'.PDF', digest))
        if not receipt:
            continue
        name = item['raw']
        if not re.fullmatch(r'[\w-]+\.json', name):
            raise ValueError('查询文件名异常')
        query_raw = (folder/'raw'/name).read_bytes()
        if (name, hashlib.sha256(query_raw).hexdigest()) not in receipts:
            continue
        query = json.loads(query_raw)['announcements'][item['index']]
        if (item['orgId'] != query['orgId'] or item['title'] != query['announcementTitle']
                or receipt['url'] != item['url'] or item['url'] != 'https://static.cninfo.com.cn/'+query['adjunctUrl']):
            raise ValueError('巨潮查询与回执不符')
        raw = _raw(folder/'raw'/(key+'.PDF'), digest)
        _pdf(key, item['code'], query, raw, _instant(receipt['received']), originals)
        originals[key]['received'] = max(_instant(receipt['received']),
            _instant(receipts[name, hashlib.sha256(query_raw).hexdigest()]['received'])).isoformat()


def _pdf(key, code, query, raw, received, originals):
    published = datetime.fromtimestamp(query['announcementTime']/1000, BJ)
    if (not key.isdigit() or not board.is_main(code) or code[2:] != query['secCode']
            or key != query['announcementId'] or published > received
            or query['adjunctUrl'] != f'finalpage/{published.date()}/{key}.PDF'
            or not raw.startswith(b'%PDF-') or b'%%EOF' not in raw[-1024:]):
        raise ValueError('巨潮公告代码、日期或 PDF 不符')
    title = query['announcementTitle']
    originals[key] = dict(id=key, code=code, title=title, day=str(published.date()),
                          received=received.isoformat(), sha256=hashlib.sha256(raw).hexdigest(),
                          report=bool(re.search(r'\d{4}年(?:度|半年度|第?[一二三四]季度)报告(?:全文|[（(].*[）)])?$', title)))


def _etfs(raw, kind, received):
    payload = json.loads(raw)
    rows = payload['result'] if kind == 'sse' else payload[0]['data']
    if not rows:
        raise ValueError('交易所无记录')
    values = {}
    for row in rows:
        if kind == 'sse':
            code, d, field, n = 'sh'+row['SEC_CODE'], row['STAT_DATE'], 'shares_10k', row['TOT_VOL']
        elif 'nav_date' in row:
            code, d, field, n = 'sz'+row['fund_code'], row['nav_date'], 'nav', row['nav_per_share']
        elif 'jyrq' in row:
            code, d, field, n = 'sz'+row['zqdm'], row['jyrq'], 'close', row['ss']
        else:
            header = payload[0]['metadata']['cols']['dqgm']
            d = re.search(r'\d{4}-\d\d-\d\d', header).group()
            code = 'sz'+re.search(r'<u>(\d{6})</u>', row['sys_key'])[1]
            field, n = 'shares_10k', row['dqgm']
        key = (code, d, field)
        if date.fromisoformat(d) > received.date():
            continue
        value = _number(str(n).replace(',', ''))
        if not re.fullmatch(r'sh5\d{5}|sz1\d{5}', code) or key in values or value <= 0:
            raise ValueError('交易所字段异常')
        values[key] = value
    return values


def _etf_check(values, packs, decision):
    paired, differences, sample = 0, [], []
    for (code, d, field), value in sorted(values.items(), key=lambda r: r[0][1], reverse=True):
        refs = {}
        fund = decision.get('funds', {}).get(code, {}).get(d)
        if field != 'shares_10k' and fund:
            refs['decision'] = fund[0 if field == 'close' else 1]
        if field == 'close' and d in packs and code in packs[d][1]:
            refs['tdx'] = packs[d][1][code][3]
        for key, ref in refs.items():
            if ref is not None:
                paired += 1
                if abs(_number(ref)-value) > .000001:
                    differences.append([code, d, field, value, key, ref])
        if len(sample) < 6 or code in ('sh510300', 'sh510880'):
            sample.append([code, d, field, value])
    return dict(counts=dict(Counter(k[2] for k in values)), paired=paired, differences=differences, sample=sample)


def _sina(raw, received):
    rows = dict(re.findall(r'var hq_str_(\w+)="([^"]+)";', raw.decode('gbk')))
    result = {}
    for key, label, unit in [('fx_susdcny', '美元兑在岸人民币', '人民币/美元'),
                             ('hf_GC', '纽约黄金期货', '美元/盎司'), ('hf_CL', '纽约原油期货', '美元/桶')]:
        if key not in rows:
            continue
        parts = rows[key].split(',')
        if key == 'fx_susdcny':
            d, t, price = parts[-1], parts[0], parts[8]
        else:
            d, t, price = parts[12], parts[6], parts[0]
        stamp = _instant(d+'T'+t+'+08:00')
        if stamp <= received and _number(price) > 0:
            result[key] = dict(name=label, quote=_number(price), unit=unit, time=stamp.isoformat(),
                               received=received.isoformat(), source='新浪快照')
    if not result:
        raise ValueError('无有效新浪快照')
    return result


def _online(day, session):
    compact = session.replace('-', '')
    yield 'daypack', f'https://www.tdx.com.cn/products/data/data/g4day/{compact}.zip', ''
    yield 'sse', ('https://query.sse.com.cn/commonQuery.do?sqlId=COMMON_SSE_ZQPZ_ETFZL_XXPL_ETFGM_SEARCH_L'
                  '&isPagination=true&pageHelp.pageSize=3000&STAT_DATE='+compact), 'https://www.sse.com.cn/'
    for catalog in ('1815_fund_child', '1785_child'):
        yield 'szse', ('https://www.szse.cn/api/report/ShowReport/data?SHOWTYPE=JSON&CATALOGID='
                       + catalog + '&TABKEY=tab1&txtDm=159919'), 'https://www.szse.cn/'
    yield 'sina', 'https://hq.sinajs.cn/list=fx_susdcny,hf_GC,hf_CL', 'https://finance.sina.com.cn/'
    root = paths.DATA / 'research/model-lab/sources/cninfo'
    periods = sorted(p.stem for p in root.glob('????-??-??.json') if p.stem < day)
    if periods:
        yield 'gpcw', 'http://down.tdx.com.cn:8001/tdxfin/gpcw'+periods[-1].replace('-', '')+'.zip', ''


def _report_sample(period, cutoff, originals, evidence):
    published = _disclosures(period, cutoff)['000001']
    query = dict(pageNum=1, pageSize=30, column='szse', tabName='fulltext', isHLtitle='false',
                 stock='000001,gssz0000001', seDate=f'{published}~{published}')
    response = requests.post(research_notices.QUERY, data=query, timeout=(5, 12), allow_redirects=False)
    payload = response.json()
    if response.status_code != 200 or payload['hasMore'] or len(payload['announcements']) != payload['totalAnnouncement']:
        raise ValueError('巨潮查询不完整')
    report, = [r for r in payload['announcements'] if r['orgId'] == 'gssz0000001'
               and re.fullmatch(r'\d{4}年(?:度|半年度|第?[一二三四]季度)报告', r['announcementTitle'])]
    key = report['announcementId']
    url = f'https://static.cninfo.com.cn/finalpage/{published}/{key}.PDF'
    if not key.isdigit() or report['adjunctUrl'] != f'finalpage/{published}/{key}.PDF':
        raise ValueError('巨潮原件地址不符')
    pdf = requests.get(url, timeout=(5, 12), allow_redirects=False)
    received = overseas._now()
    if pdf.status_code != 200 or received > cutoff:
        raise ValueError('财报原件未取得')
    _pdf(key, 'sz000001', report, pdf.content, received, originals)
    evidence.append(dict(kind='cninfo', source=research_notices.QUERY, received=received.isoformat(),
                         sha256=hashlib.sha256(response.content).hexdigest()))


def _materials(file, online, day, session, cutoff, gaps):
    if file is not None:
        path = Path(file).resolve()
        entries = json.loads(path.read_bytes())['files']
        ordered = []
        for item in entries:
            try:
                stamp = _instant(item['received'])
                if item.get('revised_at'):
                    revised = _instant(item['revised_at'])
                    if revised > cutoff:
                        gaps['after_cutoff'] += 1
                        continue
                    if revised > stamp:
                        raise ValueError('修订后未重新采集')
                if stamp > cutoff:
                    gaps['after_cutoff'] += 1
                    continue
                ordered.append((stamp, item))
            except BAD:
                gaps['invalid_import'] += 1
        for stamp, item in sorted(ordered, key=lambda row: row[0]):
            try:
                source = (path.parent/item['path']).resolve()
                if not source.is_relative_to(path.parent):
                    raise ValueError('路径越界')
                yield item, _raw(source, item['sha256']), stamp
            except BAD:
                gaps['invalid_import'] += 1
    if online and day != str(overseas._now().date()):
        gaps['online_outside_day'] += 1
    elif online and session:
        for kind, url, referer in _online(day, session):
            try:
                response = requests.get(url, headers={'Referer': referer} if referer else {},
                                        timeout=(8, 15), allow_redirects=False)
                stamp = overseas._now()
                if response.status_code != 200 or str(stamp.date()) != day:
                    raise ValueError('请求失败或超时点')
                yield dict(kind=kind, day=session, url=url), response.content, stamp
            except BAD:
                gaps[kind+'_request'] += 1


def run(day, *, file=None, online=False):
    """返回可直接序列化的只读核验结果。online 仅对北京时间今天取公开源。"""
    target = date.fromisoformat(day)
    if str(target) != day:
        raise ValueError('日期须为 YYYY-MM-DD')
    end = datetime.combine(target, time.max, BJ)
    cutoff = min(end, overseas._now())
    sessions = list(exchange_calendar.confirmed_sessions(target-timedelta(days=14), target))
    session = str(sessions[-1]) if sessions else None
    gaps = Counter()
    packs, bao, reports, disclosures, originals = {}, {}, {}, {}, {}
    dividends, financial, evidence = [], [], []
    assets, etfs, queries, pdfs = {}, {}, {}, []
    decision = {}
    try:
        _probes(cutoff, packs)
    except BAD:
        gaps['daypack_probes'] += 1
    for p in sorted((paths.DATA/'decision').glob('????-??-??.json'), reverse=True):
        if p.stem <= day and _seen(p, cutoff):
            try:
                value = json.loads(p.read_bytes())
                if value['day'] == p.stem and value['updated'][:10] <= day:
                    decision = value
                    break
            except BAD:
                gaps['decision'] += 1
    for folder in sorted((paths.DATA/'research-evidence').glob('????-??-??')):
        if folder.name > day:
            continue
        market = folder/'market'
        receipt = market/'receipts.jsonl'
        if receipt.is_file():
            for line in receipt.read_bytes().splitlines():
                try:
                    meta = json.loads(line)
                    code = meta['code']
                    if not board.is_main(code):
                        continue
                    record = json.loads(_raw(market/(code+'.json'), meta['sha256']))
                    if record['code'] != code or record['day'] != folder.name:
                        raise ValueError('回执与证券不符')
                    if _instant(record['received']) <= cutoff:
                        _bao(record, cutoff, bao, dividends, reports)
                    else:
                        gaps['after_cutoff'] += 1
                except BAD:
                    gaps['baostock'] += 1
        if (folder/'notice/index.json').is_file():
            try:
                _documents(folder/'notice', cutoff, originals)
            except BAD:
                gaps['cninfo_pdf'] += 1
    for item, raw, stamp in _materials(file, online, day, session, cutoff, gaps):
        kind = item.get('kind')
        digest = hashlib.sha256(raw).hexdigest()
        try:
            if kind == 'daypack':
                d = item['day']
                if (_instant(d+'T15:00:00+08:00') > stamp or exchange_calendar.is_session(date.fromisoformat(d)) is False):
                    raise ValueError('日包时点异常')
                rows = _daypack(raw, d, research=True)
                if d in packs and packs[d][0] != digest:
                    gaps['daypack_revision'] += 1
                if d not in packs or stamp > packs[d][3]:
                    packs[d] = digest, rows, 'g4day', stamp
            elif kind == 'gpcw':
                financial.append(_financial(raw, stamp, disclosures, decision))
            elif kind == 'baostock':
                _bao(json.loads(raw), stamp, bao, dividends, reports)
            elif kind == 'cninfo':
                for row in json.loads(raw)['announcements']:
                    queries[row['announcementId']] = row
            elif kind == 'pdf':
                pdfs.append((item, raw, stamp))
            elif kind in ('sse', 'szse'):
                etfs.update(_etfs(raw, kind, stamp))
            elif kind == 'sina':
                assets.update(_sina(raw, stamp))
            else:
                raise ValueError('未知类型')
            evidence.append(dict(kind=kind, source=item.get('url') if 'path' not in item else 'import',
                                 received=stamp.isoformat(), sha256=digest))
        except BAD:
            gaps['invalid_'+str(kind)] += 1
    for item, raw, stamp in pdfs:
        try:
            key = item['id']
            _pdf(key, item['code'], queries[key], raw, stamp, originals)
        except BAD:
            gaps['invalid_pdf'] += 1
    if online and day == str(overseas._now().date()) and disclosures:
        try:
            _report_sample(max(disclosures), end, originals, evidence)
        except BAD:
            gaps['report_sample'] += 1
    for symbol in ('us.INX', 'us.IXIC', 'hkHSI', 'KOSPI', '.N225'):
        p = paths.DATA/'overseas'/(symbol+'.csv')
        now = overseas._now()
        limit = min(cutoff, now)
        history = {}
        source = 'overseas'
        try:
            if _seen(p, cutoff):
                history = overseas._load(p, symbol, limit)
        except BAD:
            gaps['overseas'] += 1
        expected = limit.date()
        if expected.weekday() >= 5 or overseas._ready(symbol, expected) > limit:
            expected = overseas._weekday_before(expected)
        if online and day == str(now.date()) and expected not in history:
            try:
                latest = overseas._bars(overseas._fetch(symbol, now), symbol, limit)
                if latest and (not history or max(latest) >= max(history)):
                    history = latest
                    source = 'Naver' if symbol in ('KOSPI', '.N225') else '腾讯'
            except overseas._DATA_ERRORS + (requests.RequestException,):
                gaps['overseas_request'] += 1
        if history:
            last = max(history)
            assets[symbol] = dict(day=str(last), close=history[last][1], unit='点',
                                  time=overseas._ready(symbol, last).isoformat(), source=source)
    history = {}
    for d, (digest, rows, source, stamp) in sorted(packs.items()):
        try:
            history[d] = dict(_compare(d, rows, cutoff, bao), source=source, sha256=digest, received=stamp.isoformat())
            if source == 'g4day':
                # 仅统计能核实的有量日线。旧包可能没有北交所文件。
                history[d]['research_traded'] = {
                    prefix: sum(c.startswith(prefix) for c in rows) or None
                    for prefix in ('sh60', 'sz00', 'sh68', 'sz30', 'bj920')}
        except BAD:
            gaps['daily_reference'] += 1
    for period in {key[1] for key in reports}:
        try:
            disclosures[period] = _disclosures(period, cutoff)
        except BAD:
            gaps['cninfo_dates'] += 1
    matched = sum(disclosures.get(period, {}).get(code[2:]) == row['pubDate']
                  for (code, period), row in reports.items())
    rights = None
    try:
        rights = _rights(cutoff, dividends)
    except BAD:
        gaps['rights'] += 1
    documents = list(originals.values())
    report_pdfs = [r for r in documents if r['report']]
    missing = [name for name, value in [('daypack', history.get(session)), ('baostock', bao), ('rights', rights),
               ('cninfo_pdf', originals), ('report_pdf', report_pdfs), ('gpcw', financial), ('etf', etfs),
               *((s, assets.get(s)) for s in ('us.INX', 'us.IXIC', 'hkHSI', 'KOSPI', '.N225', 'fx_susdcny', 'hf_GC', 'hf_CL'))]
               if not value]
    return dict(day=day, session=session, cutoff=(min(end, overseas._now()) if online else cutoff).isoformat(), daypacks=history,
                missing_sessions=[str(s) for s in sessions if str(s) not in history],
                baostock=dict(daily=sum(map(len, bao.values())), reports=len(reports), cninfo_matched=matched),
                rights=rights, cninfo=dict(pdf=len(documents), report_pdf=len(report_pdfs),
                                          sample=(report_pdfs or documents)[:5]),
                gpcw=financial, etf=_etf_check(etfs, packs, decision), assets=assets,
                evidence=evidence, missing=missing, gaps=dict(gaps),
                note='仅核对。日线不复权，股数对手容差50股，金额容差0.5元。旧档修改时间仅作排除，不能证明未重述。PDF核归属及摘要，正文待核。')
