"""按披露日事后补取巨潮七个自然日公告。保留回包，不推断盘中可见时间。"""
import hashlib
import json
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

import requests

from . import board, paths

BJ = timezone(timedelta(hours=8))
DIRECTORY = 'https://www.cninfo.com.cn/new/data/szse_stock.json'
QUERY = 'https://www.cninfo.com.cn/new/hisAnnouncement/query'


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _save(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf8')
    tmp.replace(path)


class _Archive:
    def __init__(self, folder, session):
        self.root = folder / 'raw'
        self.root.mkdir(parents=True, exist_ok=True)
        self.session = session
        self.next_request = 0
        self.log = self.root / 'receipts.jsonl'
        self.receipts = {}
        if self.log.exists():
            for line in self.log.read_text(encoding='utf8').splitlines():
                record = json.loads(line)
                if record.get('sha256'):
                    self.receipts[record['file']] = record

    def fetch(self, file, url, query=None, reuse=None):
        target = self.root / file
        if target.exists() and file in self.receipts:
            receipt = self.receipts[file]
            raw = target.read_bytes()
            if (receipt['url'] != url or receipt['query'] != query or receipt['sha256'] != _sha(raw)):
                raise ValueError(f'{file} 与既存回执不符')
            return raw
        record = dict(file=file, url=url, query=query)
        try:
            if reuse:
                raw = reuse.read_bytes()
                record.update(reusedFrom=reuse.relative_to(paths.DATA).as_posix(), copied=datetime.now(BJ).isoformat())
            else:
                wait = self.next_request - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
                self.next_request = time.monotonic() + 1.2
                response = self.session.request('POST' if query else 'GET', url, data=query,
                                                timeout=12, allow_redirects=False)
                record.update(http=response.status_code, received=datetime.now(BJ).isoformat(),
                              serverDate=response.headers.get('Date'))
                if response.status_code != 200:
                    raise requests.HTTPError(f'巨潮 HTTP {response.status_code}', response=response)
                raw = response.content
            if file.endswith('.PDF'):
                if not raw.startswith(b'%PDF-') or b'%%EOF' not in raw[-1024:]:
                    raise ValueError('原件不是完整 PDF')
            else:
                json.loads(raw)
            target.write_bytes(raw)
            record['sha256'] = _sha(raw)
            self.receipts[file] = record
            return raw
        except (requests.RequestException, ValueError) as exc:
            record.update(error=type(exc).__name__, attempted=datetime.now(BJ).isoformat())
            raise
        finally:
            with self.log.open('a', encoding='utf8') as out:
                out.write(json.dumps(record, ensure_ascii=False) + '\n')


def _batch(archive, package, key, codes, check=False):
    stocks = package['stocks']
    wanted = {c[2:]: c for c in codes}
    pairs = ';'.join(f"{c[2:]},{stocks[c]['orgId']}" for c in codes)
    files, docs = [], {}
    total = None
    while True:
        page = len(files) + 1
        query = dict(pageNum=page, pageSize=30, column='szse' if check else 'sse', tabName='fulltext',
                     isHLtitle='false', stock=pairs, seDate=f"{package['start']}~{package['day']}")
        file = f'{key}-p{page:02}.json'
        data = json.loads(archive.fetch(file, QUERY, query))
        files.append(file)
        if total is None:
            total = data['totalAnnouncement']
        if total != data['totalAnnouncement'] or not 0 <= total <= 300:
            raise ValueError('巨潮公告总数异常')
        for i, row in enumerate(data['announcements']):
            code = wanted[row['secCode']]
            num = row['announcementId']
            day = str(datetime.fromtimestamp(row['announcementTime'] / 1000, BJ).date())
            path = f'finalpage/{day}/{num}.PDF'
            if (not num.isascii() or not num.isdigit() or num in docs or row['adjunctUrl'] != path
                    or not package['start'] <= day <= package['day'] or row['orgId'] != stocks[code]['orgId']
                    or board.clean_name(row['secName']) != board.clean_name(stocks[code]['name'])
                    or not row['announcementTitle'].strip()):
                raise ValueError(f'{file} 公告归属、重复或日期异常，编号 {num}')
            docs[num] = dict(code=code, secName=row['secName'], orgId=row['orgId'], day=day,
                             title=row['announcementTitle'], url='https://static.cninfo.com.cn/' + path,
                             raw=file, index=i, bodyStatus='missing_pdf', pdf=None)
        if not data['hasMore']:
            break
        if not data['announcements'] or len(docs) >= total:
            raise ValueError('公告分页异常')
    if len(docs) != total:
        raise ValueError('公告未取全')
    package['batches'][key] = dict(files=files, total=total, received=len(docs), stock=codes)
    return docs


def _catalog(archive, day, names):
    start = str(date.fromisoformat(day) - timedelta(days=6))
    index = archive.root.parent / 'index.json'
    if index.exists():
        package = json.loads(index.read_bytes())
        if (package['day'], package['start'], package['source']) != (day, start, 'CNINFO'):
            raise ValueError('已有公告索引日期或来源不符')
        for file, digest in package['rawHashes'].items():
            if archive.receipts[file]['sha256'] != digest or _sha((archive.root / file).read_bytes()) != digest:
                raise ValueError(f'{file} 与既存回执不符')
    else:
        package = dict(day=day, start=start, timezone='Asia/Shanghai', source='CNINFO',
                       scope='事后按披露日补查，未验证盘中可见性。', stocks={}, announcements={}, batches={})
    stocks, docs = package['stocks'], package['announcements']
    codes = []
    directory = defaultdict(list)
    for entry in json.loads(archive.fetch('szse_stock.json', DIRECTORY))['stockList']:
        directory[entry['code'], board.clean_name(entry['zwjc'])].append(entry)
    for code, name in names.items():
        if code in stocks:
            if board.clean_name(stocks[code]['name']) != board.clean_name(name):
                raise ValueError(f'{code} 与既存股票名不符')
            continue
        matches = directory[code[2:], board.clean_name(name)]
        if len(matches) != 1 or not matches[0]['orgId']:
            package.setdefault('unmatched', {})[code] = name
            continue
        package.get('unmatched', {}).pop(code, None)
        entry = matches[0]
        stocks[code] = dict(name=name, secCode=code[2:], orgId=entry['orgId'], cninfoName=entry['zwjc'],
                            uniqueNormalizedName=True, ids=[], dayIds=[], zeroRecheck=None, windowStatus='missing')
        codes.append(code)
    # 即使上次最后一批不足十只，也要保留当时的查询参数和回执。
    last = max((int(k[1:]) for k in package['batches'] if k.startswith('b')), default=0)
    last_check = max((int(k.removeprefix('check_zero_')) for k in package['batches']
                      if k.startswith('check_zero_')), default=0)
    for i in range(0, len(codes), 10):
        batch = codes[i:i+10]
        key = f'b{last+i//10+1:02}'
        found = _batch(archive, package, key, batch)
        for code in batch:
            stocks[code]['batch'] = key
        for num, doc in found.items():
            if num in docs:
                raise ValueError(f'跨批重复公告 {num}')
            docs[num] = doc
            stock = stocks[doc['code']]
            stock['ids'].append(num)
            stock['windowStatus'] = 'found'
            if doc['day'] == day:
                stock['dayIds'].append(num)
    # 每批空结果换栏目复查，带上一只已知有公告的对照股，避免空回包被当成无公告。
    zeros = [c for c in codes if not stocks[c]['ids']]
    control = min((c for c in stocks if stocks[c]['ids']), key=lambda c: len(stocks[c]['ids']), default=None)
    for i in range(0, len(zeros), 9):
        batch = zeros[i:i+9]
        key = f'check_zero_{last_check+i//9+1:02}'
        checked = _batch(archive, package, key, batch + ([control] if control else []), check=True)
        expected = set(stocks[control]['ids']) if control else set()
        if checked.keys() != expected or any(doc['code'] != control for doc in checked.values()):
            continue
        for code in batch:
            stocks[code].update(zeroRecheck=package['batches'][key]['files'][0], windowStatus='no_records')
    package['rawHashes'] = {f: r['sha256'] for f, r in archive.receipts.items() if f.endswith('.json')}
    return package


def _reuse(folder, docs):
    # 只复制日期、归属、链接和摘要都相符的原件。既有包保持只读。
    for index in folder.parent.parent.glob('????-??-??/notice/index.json'):
        if index.parent == folder:
            continue
        prior = json.loads(index.read_bytes())
        if prior.get('source') != 'CNINFO':
            continue
        for num, doc in prior['announcements'].items():
            if num not in docs or not doc.get('pdf'):
                continue
            if any(doc[k] != docs[num][k] for k in ('url', 'code', 'orgId', 'day')):
                continue
            source = index.parent / 'raw' / (num + '.PDF')
            if source.exists() and _sha(source.read_bytes()) == doc['pdf']['sha256']:
                yield num, source


def _attach(archive, docs, num, source=None):
    file = num + '.PDF'
    archive.fetch(file, docs[num]['url'], reuse=source)
    if docs[num].get('pdf'):
        if docs[num]['pdf']['sha256'] != archive.receipts[file]['sha256']:
            raise ValueError(f'{file} 与索引摘要不符')
        return
    docs[num].update(pdf=dict(file='raw/' + file, receipt='raw/receipts.jsonl',
                              sha256=archive.receipts[file]['sha256']), bodyStatus='unreviewed')


def _publish(folder, package):
    docs = package['announcements']
    stocks = package['stocks']
    count = len(stocks) + len(package.get('unmatched', {}))
    for s in stocks.values():
        s['missingPdfs'] = [key for key in s['ids'] if not docs[key]['pdf']]
        s['dayStatus'] = 'found' if s['dayIds'] else ('missing' if s['windowStatus'] == 'missing' else 'no_records')
    found = sum(bool(s['ids']) for s in stocks.values())
    zeros = sum(bool(s['zeroRecheck']) for s in stocks.values())
    pdfs = sum(bool(d['pdf']) for d in docs.values())
    package['summary'] = dict(stocks=count, found=found, zeroRechecked=zeros, missing=count-found-zeros,
                              announcements=len(docs), dayFound=sum(bool(s['dayIds']) for s in stocks.values()),
                              dayAnnouncements=sum(len(s['dayIds']) for s in stocks.values()),
                              pdfs=pdfs, missingPdfs=len(docs)-pdfs)
    _save(folder / 'index.json', package)


def collect(day, names):
    """按 names 顺序追加新代码，仅补传入股票的缺件，返回当日完整包汇总。"""
    if str(date.fromisoformat(day)) != day or not names or any(
            not board.is_main(c) or not board.tradable_name(n) for c, n in names.items()):
        raise ValueError('日期或沪深主板名单无效')
    folder = paths.DATA / 'research-evidence' / day / 'notice'
    if (folder / 'index.json').exists() and not (folder / 'raw/receipts.jsonl').exists():
        raise ValueError('已有独立公告包，保留原档')
    with requests.Session() as session:
        session.trust_env = False
        archive = _Archive(folder, session)
        package = _catalog(archive, day, names)
        evidence = package.setdefault('evidenceFiles', {})
        for file, empty in [('priority.json', {'stocks': {}}), ('day.json', {'announcements': {}})]:
            target = folder / file
            if file in evidence:
                if _sha(target.read_bytes()) != evidence[file]:
                    raise ValueError(f'{file} 与索引摘要不符')
                continue
            if not target.exists():
                _save(target, dict(day=day, **empty))
            evidence[file] = _sha(target.read_bytes())
        docs = package['announcements']
        order = [k for c in names if c in package['stocks'] for k in package['stocks'][c]['ids']]
        needed = {k: docs[k] for k in order if (k + '.PDF') not in archive.receipts
                  or not (archive.root / (k + '.PDF')).is_file()}
        reused = dict(_reuse(folder, needed)) if needed else {}
        missing = []
        for num in order:
            if num in needed and num not in reused:
                missing.append(num)
            else:
                _attach(archive, docs, num, reused.get(num))
        failures = 0
        # 先挂接本地原件，再按名单顺序低频下载。分批写入可供离线读取的目录。
        for i, num in enumerate(missing):
            if i % 20 == 0:
                _publish(folder, package)
            try:
                _attach(archive, docs, num)
            except (requests.RequestException, ValueError) as exc:
                failures += 1
                if failures >= 3 or (isinstance(exc, requests.HTTPError) and exc.response.status_code in (403, 429)):
                    break
                continue
            failures = 0
        _publish(folder, package)
    return package['summary']
