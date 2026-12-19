"""盘后补证。沪深交易所按日批量留原件，离线复核后才给四榜加文字。"""
import hashlib
import json
import re
import time
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from html import unescape
from io import BytesIO
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

import requests

from . import board, paths


REFERERS = {
    'sh-margin': 'https://www.sse.com.cn/market/othersdata/margin/detail/',
    'sz-margin': 'https://www.szse.cn/disclosure/margin/margin/index.html',
    'sh-public': 'https://www.sse.com.cn/disclosure/diclosure/public/',
    'sz-public': 'https://www.szse.cn/disclosure/deal/public/index.html',
    'sh-block': 'https://www.sse.com.cn/disclosure/diclosure/block/deal/dzjyxx/',
    'sz-block': 'https://www.szse.cn/disclosure/deal/block/equity/index.html',
}
SQL = {'sh-public': 'JYGKXX_ZL', 'sh-block': 'COMMON_SSE_XXPL_JYXXPL_DZJYXX_L_1'}
CATALOG = {'sz-margin': '1837_xxpl', 'sz-public': '1842_xxpl_after', 'sz-block': '1932_dzjyzqjy_after'}
REASONS = {'11': '日涨幅偏离', '12': '日跌幅偏离', '13': '日振幅', '14': '日换手率',
           '1': '异常期间累计涨幅偏离', '2': '异常期间累计跌幅偏离'}
BAD = (OSError, KeyError, AttributeError, IndexError, ValueError, TypeError, InvalidOperation, ET.ParseError, BadZipFile)


def _url(day, source, page):
    if source.startswith('sz'):
        base = 'https://www.szse.cn/api/report/ShowReport'
        base += '?SHOWTYPE=xlsx' if page == 'xlsx' else '/data?SHOWTYPE=JSON'
        base += '&CATALOGID=' + CATALOG[source]
        if source == 'sz-margin':
            return base + f'&txtDate={day}&tab2PAGENO=1&TABKEY=tab2'
        return base + f'&txtStart={day}&txtEnd={day}&tab1PAGENO={page}'
    base = 'https://query.sse.com.cn/'
    paging = f'&pageHelp.pageNo={page}&pageHelp.beginPage={page}&pageHelp.cacheSize=1'
    if source == 'sh-margin':
        return (base + 'marketdata/tradedata/queryMargin.do?isPagination=true&tabType=mxtype'
                + '&detailsDate=' + day.replace('-', '') + f'&pageHelp.pageSize={5000 if page == 1 else 2000}' + paging)
    endpoint = 'commonSoaQuery' if source == 'sh-public' else 'commonQuery'
    period = f'tradeDateStart={day}&tradeDateEnd={day}' if source == 'sh-public' else f'startDate={day}&endDate={day}'
    return base + endpoint + '.do?isPagination=true&pageHelp.pageSize=200' + paging + f'&pageHelp.endPage={page}&sqlId={SQL[source]}&{period}'


def _folder(day):
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError('日期应为 YYYY-MM-DD')
    return paths.DATA / 'research-evidence' / day / 'exchange'


def _raw(folder, day, source, page, fetch):
    file = source + ('.xlsx' if page == 'xlsx' else f'{page}.json')
    target, receipt = folder / file, folder / (file + '.meta')
    url = _url(day, source, page)
    if fetch and not receipt.exists():
        raw = fetch(url, REFERERS[source])
        meta = dict(file=file, url=url, status=200, received=datetime.now().astimezone().isoformat(),
                    sha256=hashlib.sha256(raw).hexdigest())
        # 未发布的空表另存，允许下次执行补齐。
        if page != 'xlsx' and source.startswith('sz') and not json.loads(raw)[0]['data']:
            target = folder / (file + '.empty')
            receipt = folder / (file + '.empty.meta')
        target.write_bytes(raw)
        receipt.write_text(json.dumps(meta), encoding='utf8')
    meta = json.loads(receipt.read_bytes())
    raw = target.read_bytes()
    stamp = datetime.fromisoformat(meta['received'])
    if (meta['file'] != file or meta['url'] != url or meta['status'] != 200
            or stamp.tzinfo is None or stamp < datetime.fromisoformat(day + 'T15:00:00+08:00')
            or meta['sha256'] != hashlib.sha256(raw).hexdigest()):
        raise ValueError('交易所原件与回执不符')
    return raw


def _sz_margin(raw, sample, total):
    # 下载表没有日期。与注明交易日的 JSON 首页核对逐行代码、融资余额和全表行数。
    with ZipFile(BytesIO(raw)) as z:
        sheet = ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
    cells = [[c.findtext('{*}is/{*}t') for c in row] for row in sheet.find('{*}sheetData')]
    if cells[0][:6] != ['证券代码', '证券简称', '融资买入额(元)', '融资余额(元)', '融券卖出量(股/份)', '融券余量(股/份)']:
        raise ValueError('深市两融单位待核')
    rows = [dict(stockCode=r[0], securityAbbr=r[1], rzmre=r[2], rzye=r[3], rqyl=r[5]) for r in cells[1:]]
    if len(sample) != min(20, total) or len(rows) != total:
        raise ValueError('深市两融明细不完整')
    for r, check in zip(rows, sample):
        # JSON 的亿元数截到两位小数，下载表是元。
        balance = _number(r['rzye']) // 10**6 / 100
        if r['stockCode'] != check['zqdm'] or balance != _number(check['jrrzye']):
            raise ValueError('深市两融原表与当日首页不符')
    return rows


def _records(folder, day, source, fetch=None):
    rows = []
    pages = total = None
    page = 1
    while True:
        data = json.loads(_raw(folder, day, source, page, fetch))
        if source.startswith('sh'):
            meta, batch = data['pageHelp'], data['result']
            if (data['actionErrors'] or data['fieldErrors'] or meta['pageNo'] != page or meta['data'] != batch
                    or (source == 'sh-margin' and data['detailsDate'] != day.replace('-', ''))
                    or (source in SQL and data['sqlId'] != SQL[source])):
                raise ValueError('上交所报表或分页不符')
            count, size = meta['pageCount'], meta['total']
        else:
            meta, batch = data[0]['metadata'], data[0]['data']
            if (meta['catalogid'] != CATALOG[source] or meta['pageno'] != page
                    or meta['tabkey'] != ('tab2' if source == 'sz-margin' else 'tab1')):
                raise ValueError('深交所报表或分页不符')
            count, size = meta['pagecount'], meta['recordcount']
            if source == 'sz-margin':
                if not batch or meta['subname'] != day:
                    return []
                return _sz_margin(_raw(folder, day, source, 'xlsx', fetch), batch, size)
            dates = {c['name']: c['defaultValue'] for c in meta['conditions']}
            if dates['txtStart'] != day or dates['txtEnd'] != day:
                raise ValueError('深交所查询日期不符')
        if page == 1:
            pages, total = count, size
        if (count, size) != (pages, total) or pages > 20:
            raise ValueError('交易所分页范围异常')
        rows.extend(batch)
        if page >= pages:
            break
        page += 1
    if len(rows) != total:
        raise ValueError('交易所报表不完整')
    return rows


def collect(day):
    """每次只补未留档页，返回各报表核验行数。空表和失败均为 None。"""
    folder = _folder(day)
    folder.mkdir(parents=True, exist_ok=True)
    counts = {}
    with requests.Session() as session:
        session.trust_env = False
        last = 0

        def fetch(url, referer):
            nonlocal last
            time.sleep(max(0, last + 3 - time.monotonic()))
            last = time.monotonic()
            response = session.get(url, headers={'Referer': referer}, timeout=20, allow_redirects=False)
            if response.status_code != 200:
                raise OSError(f'HTTP {response.status_code}')
            return response.content

        for source in REFERERS:
            try:
                counts[source] = len(_records(folder, day, source, fetch)) or None
            except BAD:
                counts[source] = None
    return counts


def _number(value):
    n = Decimal(str(value).replace(',', ''))
    if not n.is_finite() or n < 0:
        raise ValueError('金额或数量待核')
    return n


def _describe(source, group):
    r = group[0]
    if source.endswith('margin'):
        if len(group) != 1:
            return []
        buy, balance, short = (_number(r[k]) for k in ('rzmre', 'rzye', 'rqyl'))
        net = f"，净买入 {(buy - _number(r['rzche'])) / 10000:+,.2f} 万元" if source == 'sh-margin' else ''
        return [f'融资买入 {buy / 10000:,.2f} 万元{net}，融资余额 {balance / 10000:,.2f} 万元，融券余量 {short:,} 股']
    if source.endswith('block'):
        if source == 'sh-block':
            amount = sum(_number(v['tradeamount']) for v in group)
            return [f'大宗交易（成交价格申报）{len(group)} 笔，合计 {amount:,.2f} 万元']
        if len(group) == 1:
            return [f"大宗交易累计 {_number(r['cjje']):,.2f} 万元"]
        return []
    reasons = []
    for item in group:
        if source == 'sh-public':
            label = REASONS.get(item['refType'])
            value = item['secValue']
            if not label or not re.fullmatch(r'-?\d+(?:\.\d+)?', value):
                continue
            reason = f'{label} {value}%'
        else:
            reason = item['plyy'].strip()
            if not reason or '<' in reason:
                continue
        if reason not in reasons:
            reasons.append(reason)
    return ['龙虎榜 · ' + '、'.join(reasons)] if reasons else []


def attach(day, names, rows):
    """只读原件。不同表独立核验，缺表、日期或简称不符时不加结论。"""
    folder = _folder(day)
    compact = day.replace('-', '')
    unavailable = []
    for row in rows.values():
        row.pop('exchange', None)
    for source in REFERERS:
        try:
            records = _records(folder, day, source)
            if not records:
                unavailable.append(source)
                continue
            groups = {}
            for r in records:
                if source.endswith('margin'):
                    if source == 'sh-margin' and r['opDate'] != compact:
                        continue
                    num, name = r['stockCode'], r['securityAbbr']
                elif source == 'sh-public':
                    if r['tradeDate'] != compact or r['abnormalEnd'] != compact:
                        continue
                    num, name = r['secCode'], r['secAbbr']
                elif source == 'sh-block':
                    if r['tradedate'] != day:
                        continue
                    num, name = r['stockid'], r['abbrname']
                else:
                    if r['dqrq'] != day:
                        continue
                    num, name = r['zqdm'], r['zqjc']
                code = source[:2] + num
                if (code in rows and board.is_main(code) and names.get(code)
                        and board.clean_name(unescape(name)) == board.clean_name(names[code])):
                    groups.setdefault(code, []).append(r)
        except BAD:
            unavailable.append(source)
            continue
        for code, group in groups.items():
            try:
                texts = _describe(source, group)
            except BAD:
                continue
            if texts:
                rows[code].setdefault('exchange', []).extend(texts)
    if not folder.is_dir():
        return []
    labels = {'margin':'两融明细', 'public':'龙虎榜', 'block':'大宗交易'}
    return [('上交所' if key.startswith('sh') else '深交所') + labels[key.split('-')[1]] for key in unavailable]
