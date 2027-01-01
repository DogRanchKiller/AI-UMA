"""按北京时间复读公开原件。收盘、扩展市场和分钟盘口各有口径，不互相授予研究资格。"""
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta
import csv
import io
import json
import re
import sqlite3

from . import board, decision_feed, evo_store, exchange_calendar, investment, minute, overseas, paths
from . import link_history as history, link_router, link_store, research_context as context, research_market


def _fact(source, published, received, value, quality='原档'):
    return dict(source=source, published=published, received=received, quality=quality, value=value)


def _world(folder, day, cutoff, world, gaps, *, macro_only=False):
    index = json.loads((folder/'index.json').read_bytes())
    if index['day'] != folder.parent.name or (not macro_only and index['day'] != str(day)):
        raise ValueError('市场背景错日')
    end = min(cutoff, datetime.combine(day, datetime.max.time(), minute.BJ))

    def original(name, url):
        meta = index['sources'][name]
        at = history._instant(meta['captured'])
        if meta['source'] != url or at > cutoff or str(at.date()) < index['day']:
            raise ValueError('来源或时点待核')
        return history._raw(folder/name, meta['sha256']), at

    if macro_only:
        _macro(original, day, end, world, gaps, True)
        return
    for symbol in (*overseas._US, 'KOSPI', '.N225', 'hkHSI'):
        try:
            name = symbol + '.csv'
            _, at = original(name, 'overseas/'+name)
            session = overseas._weekday_before(day) if symbol in overseas._US else day
            bars = overseas._load(folder/name, symbol, min(end, at))
            close = bars[session][1]
            prior = bars[overseas._weekday_before(session)][1]
            source = 'Naver' if symbol in ('KOSPI', '.N225') else '腾讯'
            world[symbol] = _fact(source, None, at.isoformat(), dict(day=str(session), close=close,
                                   pct=round((close/prior-1)*100, 4)), '收盘延迟窗口已过')
        except history.BAD:
            gaps[symbol+'缺档或过期'] += 1
    try:
        raw, at = original('shibor.json', context._SHIBOR)
        text = context._rate(raw, min(end, at))
        stamp = datetime.strptime(json.loads(raw)['data']['showDateCN'], '%Y-%m-%d %H:%M')
        world['Shibor'] = _fact('中国货币网', stamp.replace(tzinfo=minute.BJ).isoformat(), at.isoformat(), text)
    except history.BAD:
        gaps['Shibor待核'] += 1
    _macro(original, day, end, world, gaps, False)


def _macro(original, day, end, world, gaps, prior):
    reports = {}
    for filename, suffix in [('releases.html', ''), ('releases-2.html', 'index_1.html')]:
        try:
            raw, listing_at = original(filename, context._NBS+suffix)
            for key, item in context._reports(raw, day).items():
                reports.setdefault(key, (item, listing_at))
        except history.BAD:
            continue
    for key in context._TOPICS:
        if key in world:
            continue
        try:
            item, listing_at = reports[key]
            raw, at = original(item[0].split('/')[-1], context._NBS+item[0])
            text = context._report(raw, key, item, min(end, at))
            stamp = re.search(r'<meta name="PubDate" content="([^"]+)"', raw.decode('utf8'))[1]
            published = datetime.strptime(stamp, '%Y/%m/%d %H:%M').replace(tzinfo=minute.BJ)
            world[key] = _fact('国家统计局', published.isoformat(), max(at, listing_at).isoformat(), text,
                               '此前已收月报，未核最新修订' if prior else '原档')
            gaps.pop(key+'待核', None)
        except history.BAD:
            if not prior:
                gaps[key+'待核'] += 1


def _imports(day, cutoff, manifest, world, gaps):
    packs = {}
    root = paths.DATA/'raw/tdx-day'
    files = [manifest] if manifest else sorted(root.glob('????-??-??.receipt.json'))
    if not manifest:
        files = [p for p in files if p.name[:10] <= day][-10:]
        window = paths.DATA/'research-evidence'/day/'window.json'
        if window.is_file():
            files.append(window)
    for path in files:
        try:
            for item, raw, at in history._materials(path, False, day, day, cutoff, gaps):
                try:
                    d = item['day']
                    if d > day:
                        continue
                    if item['kind'] == 'daypack':
                        if (at < history._instant(d+'T15:00:00+08:00') or
                                not exchange_calendar.is_session(date.fromisoformat(d))):
                            raise ValueError('日包采集时间不符')
                        if d in packs and at <= history._instant(packs[d]['received']):
                            continue
                        rows = history._daypack(raw, d, research=True)
                        packs[d] = dict(source='通达信', published=None, received=at.isoformat(),
                                        sha256=item['sha256'], rows={c: list(v) for c,v in rows.items()
                                        if not c.startswith(('sh5','sz15'))})
                    elif item['kind'] == 'sina' and d == day:
                        for key, q in history._sina(raw, at).items():
                            if q['time'][:10] < day:
                                gaps[key+'过期'] += 1
                                continue
                            world[key] = _fact(q['source'], q['time'], at.isoformat(),
                                               dict(name=q['name'], price=q['quote'], unit=q['unit']), '时点快照')
                except history.BAD:
                    gaps['导入原件待核'] += 1
        except history.BAD:
            gaps['导入清单待核'] += 1
    return packs


def _minute(day, cutoff, stocks, gaps):
    folder = paths.DATA/'minute'/day
    hm = min(cutoff.strftime('%H:%M'), '15:00') if str(cutoff.date()) == day else '15:00'
    if hm not in minute.SLOTS:
        return None
    evidence = {}
    rows, issue = minute._slot(folder, hm, evidence=evidence)
    if issue:
        gaps['分钟'+issue] += 1
        return None
    for code, q in rows.items():
        try:
            quoted = datetime.strptime(q['quote_at'], '%Y%m%d%H%M%S').replace(tzinfo=minute.BJ)
            received = history._instant(q['collected_at'])
            if (quoted.strftime('%Y-%m-%d %H:%M') != day+' '+hm or not quoted <= received <= cutoff
                    or received.minute != quoted.minute or received.hour != quoted.hour or q.get('issues')
                    or q.get('suspended') or q.get('conflict') or q.get('stale') or history._number(q['price']) <= 0):
                raise ValueError('分钟报价待核')
            value = {k: history._number(q[k]) if q.get(k) is not None else None
                     for k in ('price','volume','amount','bid','bid_volume','ask','ask_volume')}
            historical = cutoff-quoted > timedelta(minutes=1)
            stocks.setdefault(code, {})['minute'] = _fact('腾讯', quoted.isoformat(), received.isoformat(), value,
                                                          '历史分钟' if historical else '当分钟')
        except history.BAD:
            gaps['分钟过期或异常'] += 1
    return dict(evidence, minute=hm, requested=len(rows))


def closing_feed(day, start, cutoff):
    # D1 已封预案时 refresh 只写 supplements，保留 D1 的原档和时点。
    feed = decision_feed.read(day, previous_funds=False)
    stamp = feed.get('collected_at')
    if stamp and start <= history._instant(stamp) <= cutoff:
        return feed
    folder = paths.DATA/'decision/supplements'/day
    for path in sorted(folder.glob('*.json'), reverse=True):
        if not f'{start:%Y%m%dT%H%M%S%f}' <= path.stem <= f'{cutoff:%Y%m%dT%H%M%S%f}':
            continue
        batch = json.loads(path.read_bytes())
        if (batch.get('day') == day and batch.get('updated') and batch.get('collected_at')
                and start <= history._instant(batch['collected_at']) <= cutoff
                and all(isinstance(batch.get(k), dict) for k in ('reports','quotes','news','funds'))):
            return batch
    raise ValueError('末次决策补数时点待核')


def _decisions(day, cutoff, stocks, gaps, feed):
    if feed is None:
        feed = decision_feed.read(day, previous_funds=False)
    if not feed.get('updated'):
        return
    # 旧档只记北京时间到分钟，保守等该分钟结束再用。
    stamp = history._instant(feed.get('collected_at') or feed['updated']+':59.999999+08:00')
    if feed.get('day') != day or stamp > cutoff or str(stamp.date()) != day or stamp.hour < 15:
        gaps['决策补数时点待核'] += 1
        return
    for code, report in feed['reports'].items():
        try:
            published = report['published']
            if (not report.get('source') or not date.fromisoformat(report['period']) < date.fromisoformat(published) <= stamp.date()
                    or any(report.get(k) for k in ('issues','stale','conflict'))
                    or report.get('available_at') and history._instant(report['available_at']) > stamp):
                raise ValueError('披露待核')
            values = {k: history._number(report[k]) for k in ('profit','revenue','ocf','debt','yoy','roe')
                      if report.get(k) is not None}
            if values:
                stocks.setdefault(code, {})['financial'] = _fact(report['source'], published, stamp.isoformat(),
                                                                  dict(period=report['period'], **values), '披露日，重述待核')
        except history.BAD:
            gaps['财务待核'] += 1
    for code, quote in feed['quotes'].items():
        try:
            value = {k: history._number(quote[k]) for k in ('pe','pb') if quote.get(k) is not None}
            if (value and not any(quote.get(k) for k in ('issues','conflict','stale'))
                    and (not quote.get('available_at') or history._instant(quote['available_at']) <= stamp)):
                row = stocks.setdefault(code, {})
                prev = row.get('valuation', {}).get('value', {})
                if any(prev[k] != value[k] for k in prev.keys() & value.keys()):
                    row.pop('valuation')
                    gaps['腾讯同日估值不一致'] += 1
                else:
                    row['valuation'] = _fact('腾讯', quote.get('available_at'), stamp.isoformat(), value)
        except history.BAD:
            gaps['估值待核'] += 1
    for code, news in feed['news'].items():
        try:
            if (any(news.get(k) for k in ('issues','conflict','stale')) or
                    news.get('available_at') and history._instant(news['available_at']) > stamp):
                raise ValueError('公告待核')
            titles = [dict(day=r['day'], title=r['title']) for r in news['rows']
                      if stamp.date()-timedelta(days=6) <= date.fromisoformat(r['day']) <= stamp.date() and r.get('title')
                      and (not r.get('available_at') or history._instant(r['available_at']) <= stamp)]
            if titles and news.get('source'):
                stocks.setdefault(code, {})['titles'] = _fact(news['source'], None, stamp.isoformat(), titles, '仅标题')
        except history.BAD:
            gaps['公告标题待核'] += 1


def _prior(day, cutoff, universe, stocks, world, gaps):
    """只补已披露的事实；不把旧价格、估值或旧查询当成当日覆盖。"""
    since = str(day-timedelta(days=6))
    for path in sorted((paths.DATA/'decision').glob('????-??-??.json'), reverse=True):
        if not str(day-timedelta(days=30)) <= path.stem < str(day):
            continue
        feed = decision_feed.read(path.stem, previous_funds=False)
        previous = {}
        try:
            _decisions(path.stem, cutoff, previous, Counter(), dict(feed, quotes={}))
        except history.BAD:
            gaps['历史披露时点待核'] += 1
            continue
        for code in previous.keys() & universe.keys():
            row = stocks[code]
            report = previous[code].get('financial')
            if report and 'financial' not in row and report['value']['period'] >= str(day-timedelta(days=185)):
                row['financial'] = dict(report, quality='此前已收财报，最新披露及重述待核')
            titles = previous[code].get('titles')
            if titles and 'titles' not in row:
                recent = [r for r in titles['value'] if r['day'] >= since]
                if recent:
                    row['titles'] = dict(titles, value=recent, quality='此前已收标题，非当日公告核查')
    for folder in sorted((paths.DATA/'research-evidence').glob('????-??-??'), reverse=True):
        if not since <= folder.name < str(day):
            continue
        if (folder/'context/index.json').is_file() and not context._TOPICS.keys() <= world.keys():
            try:
                _world(folder/'context', day, cutoff, world, gaps, macro_only=True)
            except history.BAD:
                gaps['历史月报待核'] += 1
        _notices(folder, cutoff, stocks, gaps, prior=True)


def _notices(folder, cutoff, stocks, gaps, *, prior=False):
    docs = {}
    if (folder/'notice/index.json').is_file():
        try:
            history._documents(folder/'notice', cutoff, docs, published_day=folder.name if prior else None)
        except history.BAD:
            gaps['巨潮原件待核'] += 1
        for doc in docs.values():
            if prior and (doc['code'] not in stocks or doc['day'] != folder.name):
                continue
            value = {k:doc[k] for k in ('id','title','sha256')}
            notices = stocks.setdefault(doc['code'], {}).setdefault('notices', [])
            if not any(n['value']['id'] == doc['id'] for n in notices):
                notices.append(_fact('巨潮', doc['day'], doc['received'], value, '原件已核，正文待核'))


def _disagrees(row, bar):
    value = row.get('quote', {}).get('value', {})
    # 行情成交量为手，原始日线为股；腾讯取整到手、元。
    return any(k in value and abs(value[k]*scale - bar[i]) > tol for i, (k, scale, tol) in enumerate(
        [(k, 1, 1e-6) for k in history.OHLC] + [('volume', 100, 50), ('amount', 1, .5)]))


def _supplements(folder, cutoff, stocks, bars, gaps):
    day = folder.name
    _notices(folder, cutoff, stocks, gaps)
    receipts = folder/'market/receipts.jsonl'
    if not receipts.is_file():
        return
    for line in receipts.read_bytes().splitlines():
        try:
            meta = json.loads(line)
            c = meta['code']
            if not board.is_main(c):
                raise ValueError('证券代码不符')
            record = json.loads(history._raw(receipts.parent/(c+'.json'), meta['sha256']))
            if history._instant(record['received']) > cutoff:
                gaps['after_cutoff'] += 1
                continue
            if record['code'] != c or record['day'] != day:
                raise ValueError('独立日线归属不符')
            series = {}
            history._bao(record, cutoff, series, [], {})
            last = record['daily'][-1]
            other = series[day][c]
            row = stocks.setdefault(c, {})
            if c in bars and any(abs(a-b) > tol for a,b,tol in zip(bars[c], other, (1e-6,)*4+(0,.5))):
                row['conflict'] = '通达信与 BaoStock 日线不一致'
                continue
            quote = dict(zip(history.OHLC, other[:4]), preclose=float(last['preclose']), volume=other[4]/100, amount=other[5])
            checked = research_market._check(day, c, quote, record)
            if _disagrees(row, other):
                row['conflict'] = '收盘与 BaoStock 量价额不一致'
                continue
            if c in bars:
                row['paired'] = '通达信与 BaoStock 量价额一致'
            elif 'quote' in row and row['quote']['source'] != 'BaoStock' and 'amount' in row['quote']['value']:
                row['paired'] = '收盘与 BaoStock 量价额一致'
            row['independent'] = _fact('BaoStock', None, record['received'], dict(close=other[3], **checked), '独立日线')
        except history.BAD:
            gaps['独立日线待核'] += 1


def _compare_close(day, cutoff, stocks, bars):
    """只读已发布的隔离试采，逐股核对，不用隔离值填补正式报价。"""
    file = paths.DATA/'market-links/links.sqlite'
    if not file.is_file():
        return None
    with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        rows = db.execute("SELECT digest,published FROM reports WHERE day=? AND mode='live' AND slot='close' ORDER BY id DESC", (day,))
        for key, published in rows:
            if history._instant(published) > cutoff:
                continue
            report = link_store.read(db, key)
            if ((report['day'], report['slot'], report['mode']) != (day, 'close', 'live') or
                    history._instant(report['completed']) > history._instant(published)):
                continue
            sources = {}
            for name, digest in report['evidence'].items():
                if name.startswith(('quote/tencent/', 'quote/sina/')):
                    quotes = link_store.get(db, digest)
                    verified, _ = link_router.check(quotes, report['snapshot']['quotes'], day, history._instant(published), 'close')
                    sources[name.split('/')[1]] = verified
            if not {'tencent','sina'} <= sources.keys():
                continue
            paired = sources['tencent'].keys() & sources['sina'].keys()
            conflicts, rounding, external, checked = 0, 0, 0, 0
            for c in sorted(paired):
                a, b = sources['tencent'][c], sources['sina'][c]
                if any(not q.get('received_at') or history._instant(q['received_at']) > history._instant(report['completed'])
                       for q in (a,b)):
                    continue
                checked += 1
                values = [tuple(q[k] for k in (*history.OHLC,'shares','amount')) for q in (a,b)]
                if c in bars:
                    external += 1
                    values.append(bars[c])
                row = stocks.setdefault(c, {})
                if (any(max(col)-min(col) > tol for col,tol in zip(zip(*values), (1e-6,)*4+(50,.5)))
                        or any(_disagrees(row, v) for v in values)):
                    row['conflict'] = '跨源日线量价差异超出容差'
                    conflicts += 1
                else:
                    rounding += int(values[0] != values[1])
                    row['paired'] = '腾讯与新浪收盘量价额一致（含取整容差）'
                    # 仅留交叉核验凭据，不能替补正式行情。与主快照同源的不算独立证据。
                    provider = row.get('quote', {}).get('source')
                    if provider and 'independent' not in row:
                        source, ref = ('腾讯', a) if provider == '新浪' else ('新浪', b)
                        row['independent'] = _fact(source, day+'T'+ref['quote_time']+'+08:00', ref['received_at'],
                            {k:ref[k] for k in ('close','shares','amount')}, '隔离收盘对照，仅核验')
            return dict(version=key, published=published, sources=['腾讯','新浪'], paired=checked,
                        rounding=rounding, tdx=external, conflicts=conflicts, expected=report['snapshot']['expected'])


def _snapshot(scan, cutoff, stocks, gaps):
    day = scan['day']
    classification = scan.get('classification', {})
    # 部分缺行业时，仅给缺档股附上独立分类原件，不混入收盘源的同行计算。
    supplemental = {}
    stocks_seen = scan.get('universe', {})
    missing = {c for c,q in stocks_seen.items() if not q.get('current_industry')}
    if (not classification and 0 < len(missing) < len(stocks_seen)
            and (paths.DATA/'research-evidence'/day/'industry.json').is_file()):
        from . import scout
        try:
            meta, labels = scout._industry_archive(day,cutoff,scan.get('market_sha256'))
            supplemental = {c:_fact(meta['source'],meta['updated'][c],meta['received'],labels[c])
                            for c in missing & labels.keys()}
        except history.BAD:
            gaps['当日行业补采原件或时点待核'] += 1
    received = {}
    market = {}
    for name in ('market','midday'):
        try:
            folder = paths.day_dir(day)
            meta = json.loads((folder/(name+'.receipt.json')).read_bytes())
            at = history._instant(meta['received'])
            if (str(at.date()) != day or at > cutoff or at < history._instant(day+('T15:00:00' if name=='market' else 'T11:30:00')+'+08:00')
                    or meta['source'] != scan['quote_source']
                    or name == 'market' and meta['sha256'] != scan.get('market_sha256')):
                raise ValueError('快照回执不符')
            raw = history._raw(folder/(name+'.csv'), meta['sha256'])
            if name == 'market':
                market = {r['code']: r for r in csv.DictReader(io.StringIO(raw.decode('utf-8-sig')))}
            received[name] = at
        except history.BAD:
            gaps[name+'落档回执待核'] += 1
    for code, q in scan.get('universe', {}).items():
        row = stocks.setdefault(code, {})
        if any(q.get(k) for k in ('conflict','issues','stale')):
            row['conflict'] = '快照异常'
            continue
        stamp = investment._instant(q.get('available_at'))
        if stamp:
            stamp = stamp.astimezone(minute.BJ)
        if (stamp and stamp.hour >= 15 and str(stamp.date()) == day and q.get('collected_at') and q.get('quote_source')
                and investment._evidence_visible(dict(q,visible=q['available_at']),day,cutoff)):
            try:
                value = {k:history._number(q[k]) for k in ('close','pct','volume') if q.get(k) is not None}
                if value['close'] <= 0 or value.get('volume', 1) <= 0:
                    raise ValueError('价格或成交量无效')
                row['quote'] = _fact(q['quote_source'], q['available_at'], q['collected_at'], value)
                if code in market:
                    raw = market[code]
                    if (raw['trade_date'] != day or float(raw['close']) != value['close']
                            or float(raw['volume']) != value['volume']):
                        row['conflict'] = '初筛与收盘原件不一致'
                        continue
                    amount = history._number(raw['amount'])
                    if amount <= 0:
                        raise ValueError('成交额待核')
                    value['amount'] = amount
                    value.update({k:history._number(raw[k]) for k in ('open','high','low') if raw.get(k)})
                    if raw.get('quote_source') == '腾讯':
                        ratios = {k:history._number(raw[k]) for k in ('pe','pb') if raw.get(k) and float(raw[k]) != 0}
                        if ratios:
                            row['valuation'] = _fact('腾讯', q['available_at'], q['collected_at'], ratios, '收盘快照')
            except history.BAD:
                gaps['收盘字段待核'] += 1
        if code in supplemental:
            row['industry'] = supplemental[code]
        elif q.get('industry') and not q.get('current_industry'):
            gaps['行业过期'] += 1
        if q.get('current_industry') and q.get('industry'):
            at = investment._instant(classification.get('received')) if classification else received.get('market')
            if at and at <= cutoff and (not classification or (classification.get('as_of') == day and
                    classification.get('updated', {}).get(code, '待核') <= day)):
                row['industry'] = _fact(classification.get('source') or scan['quote_source'],
                                        classification.get('updated',{}).get(code), at.isoformat(), q['industry'])
        if 'market' in received and scan.get('flow_source') and q.get('net') is not None:
            value = dict(net=q['net'], pm=q.get('pm') if 'midday' in received else None)
            quality = '落档可见，发布时间待核'
            if scan['flow_source'] == '新浪':
                quality += '；新浪个股净额，非东财主力口径，尾盘竞价覆盖待核'
            row['flow'] = _fact(scan['flow_source'], None, max(received.values()).isoformat(), value, quality)
    for item in scan.get('research',{}).get('candidates',[]):
        for e in item.get('sources',[]):
            if e['kind'] != '全天净额':
                continue
            row = stocks.setdefault(item['code'], {})
            timed = e.get('visible') or 'collected_at' in e
            if (any(e.get(k) for k in ('conflict','issues','stale'))
                    or timed and not investment._evidence_visible(e, day, cutoff)):
                row.pop('flow', None)
                gaps['资金冲突或时点待核'] += 1
            elif e.get('visible') and e.get('source') and e.get('fact') is not None:
                if ('flow' in row and (row['flow']['source'] != e['source'] or row['flow']['value']['net'] != e['fact'])):
                    row.pop('flow')
                    gaps['资金冲突或时点待核'] += 1
                    continue
                row['flow'] = _fact(e['source'], e['visible'], e.get('collected_at'),
                                    dict(net=e['fact'], pm=row.get('flow',{}).get('value',{}).get('pm')))


def build(scan, cutoff, *, manifest=None, feed=None):
    """按决策时点构造一版。manifest 采用 link_history 的原件清单格式。"""
    day = scan['day']
    when = date.fromisoformat(day)
    if cutoff.tzinfo is None or cutoff.astimezone(minute.BJ).date() < when:
        raise ValueError('决策时点须带时区且不早于研究日')
    cutoff = cutoff.astimezone(minute.BJ)
    stocks, world, gaps = {}, {}, Counter()
    universe = scan.get('universe', {})
    folder = paths.DATA/'research-evidence'/day
    packs = _imports(day, cutoff, manifest, world, gaps)
    bars = packs.get(day, {}).get('rows', {})
    slot = _minute(day, cutoff, stocks, gaps)
    for label, reader, args in [('快照',_snapshot,(scan,cutoff,stocks,gaps)),
                                ('决策补数',_decisions,(day,cutoff,stocks,gaps,feed)),
                                ('独立原件',_supplements,(folder,cutoff,stocks,bars,gaps)),
                                 ('市场背景',_world,(folder/'context',when,cutoff,world,gaps)),
                                 ('历史披露',_prior,(when,cutoff,universe,stocks,world,gaps))]:
        try:
            reader(*args)
        except history.BAD:
            gaps[label+'待核'] += 1
    try:
        comparison = _compare_close(day, cutoff, stocks, bars)
    except history.BAD + (sqlite3.Error,):
        comparison = None
    if comparison is None:
        gaps['跨源收盘对照待核'] += 1
    for c, row in stocks.items():
        if c in bars and _disagrees(row, bars[c]):
            row['conflict'] = '收盘与通达信量价额不一致'
        if row.get('conflict'):
            gaps['行情冲突'] += 1
            for key in ('quote','minute','independent','valuation','flow','paired'):
                row.pop(key, None)
            bars.pop(c, None)
    missing = sorted(set((*overseas._US, 'KOSPI','.N225','hkHSI','fx_susdcny','hf_GC','hf_CL','Shibor',*context._TOPICS))-world.keys())
    coverage = {key:sum(key in row for row in stocks.values()) for key in
                ('quote','minute','flow','industry','financial','valuation','titles','notices','independent','paired','conflict')}
    counts = Counter({k:0 for k in (*coverage, 'amount', 'pm', 'prior_financial', 'prior_titles')})
    for c in universe:
        row = stocks.get(c, {})
        counts.update(row.keys() & coverage.keys())
        counts['amount'] += 'amount' in row.get('quote', {}).get('value', {})
        counts['pm'] += row.get('flow', {}).get('value', {}).get('pm') is not None
        for key in ('financial', 'titles'):
            counts['prior_'+key] += key in row and row[key]['received'][:10] < day
    coverage['in_universe'] = dict(counts)
    coverage['rates'] = {k:round(n/len(universe),6) if universe else None for k,n in counts.items()}
    coverage.update(universe=len(universe), history_days=len(packs),
                    venues={m:dict(daily=sum(c.startswith(m) for c in bars),
                                   minute=sum(c.startswith(m) and 'minute' in r for c,r in stocks.items())) for m in ('sh','sz','bj')},
                    book={k:sum(r['minute']['value'][k] is not None for r in stocks.values() if 'minute' in r)
                          for k in ('bid','ask')})
    return dict(day=day, cutoff=cutoff.isoformat(), market_sha256=scan.get('market_sha256'),
                stocks=stocks, history=packs, slot=slot, world=world, missing=missing, comparison=comparison,
                coverage=coverage, gaps=dict(gaps))


def bind(scan, cutoff, *, manifest=None, feed=None):
    """整包按内容寻址。初筛只存版本，补档后仍能复读原版。"""
    packet = build(scan, cutoff, manifest=manifest, feed=feed)
    packet['scan_digest'] = evo_store.digest({k:scan.get(k) for k in ('universe','research','flow_source','quote_source')})
    version = evo_store.digest(packet)
    path = paths.DATA/'finance-packets'/packet['day']/(version+'.json')
    if not path.exists():
        evo_store.seal(path, packet)
    return dict(scan, finance_version=version)


def read(scan, cutoff):
    version = scan['finance_version']
    if not re.fullmatch('[0-9a-f]{64}', version):
        raise ValueError('金融资料编号无效')
    file = paths.DATA/'finance-packets'/scan['day']/(version+'.json')
    packet = json.loads(file.read_bytes())
    if (packet['day'] != scan['day'] or packet['market_sha256'] != scan.get('market_sha256')
            or packet['scan_digest'] != evo_store.digest({k:scan.get(k) for k in ('universe','research','flow_source','quote_source')})
            or history._instant(packet['cutoff']) > cutoff or evo_store.digest(packet) != version):
        raise ValueError('金融资料与初筛版本或时点不符')
    return dict(packet, version=version)


def project(packet, codes):
    """模型只取指定股票及公共背景，整份原档留在本地。"""
    selected = set(codes)
    result = {k:packet[k] for k in ('version','day','cutoff','market_sha256','coverage','world','missing','comparison','gaps')}
    result['stocks'] = {c:row for c,row in packet['stocks'].items() if c in selected and row}
    result['history_columns'] = ['open','high','low','close','shares','yuan']
    result['history'] = {d:dict(source=p['source'], received=p['received'],
                                rows={c:v for c,v in p['rows'].items() if c in selected})
                         for d,p in packet['history'].items()}
    return result


def scan_at(root, day, cutoff):
    folder = root/'automation'/day
    for stamp in ('2045', '2015'):
        file = folder/f'{stamp}-scout-local.json'
        if file.is_file():
            scan = json.loads(file.read_bytes())
            if scan['day'] != day:
                raise ValueError('初筛日期不符')
            if history._instant(scan['at']) <= cutoff:
                return scan
    return {}


def for_picks(day, codes, cutoff):
    from . import scout
    scan = scan_at(paths.DATA, day, cutoff)
    if scan.get('finance_version'):
        history._raw(paths.day_dir(day)/'market.csv', scan['market_sha256'])
        return project(read(scan, cutoff), codes)
    scan = bind(scout.build(day), cutoff)
    return project(read(scan, cutoff), codes)
