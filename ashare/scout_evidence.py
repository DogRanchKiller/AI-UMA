"""选股日可见的公告和行业证据，后续新增单列。只供本机回看。"""
from collections import defaultdict
import csv
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
import re
from statistics import median

from . import board, company, decision_feed, paths, study_news
from .scout_archive import BAD, BJ


# data/research/factor-study/quality/README.md 记录的已核来源快照。
_QUALITY_SHA = '8fe1114db542365282e09440158b08edbf98bfba8e059cfd8628cffe018443cd'
_RISK = ('风险待核', '版本待核', '传闻待核', '条款待核')


def _peers(universe, stocks):
    sectors = defaultdict(list)
    for code, row in universe.items():
        if row['industry']:
            sectors[row['industry']].append(code)
    for code, item in stocks.items():
        row = universe[code]
        peers = [universe[c] for c in sectors[row['industry']] if c != code]
        if not peers:
            item['peers'] = '缺同行样本，行业对照待核。'
            continue
        middle = median(p['pct'] for p in peers)
        flow = [p['net'] for p in peers if p['net'] is not None]
        source = '当日归属' if row['current_industry'] else '沿用历史归属'
        item['peers'] = (f"{row['industry']}（{source}）另有 {len(peers)} 只，"
                         f"上涨 {sum(p['pct'] > 0 for p in peers)} 只，涨跌幅中位数 {middle:+.2f}%。"
                         f"本股相差 {row['pct']-middle:+.2f} 个百分点。"
                         + (f'同行资金可核 {len(flow)} 只，其中净流入 {sum(v > 0 for v in flow)} 只。'
                            if flow else '同行资金待核。'))


def _financials(end, universe, stocks, gaps):
    """财务快照只配同股、同报告期的巨潮实际披露日。无日内披露时刻，排除当天。"""
    folder = paths.DATA / 'research/factor-study'
    quality = folder / 'quality/visible.csv.gz'
    index = paths.DATA / 'research/model-lab/sources/cninfo/index.json'
    try:
        stamp = max(datetime.fromtimestamp(p.stat().st_mtime, BJ) for p in (quality, index))
        if stamp > end:
            return
        source = json.loads(index.read_bytes())
        if (source['url'] != 'https://www.cninfo.com.cn/new/information/getPrbookInfo'
                or sha256(quality.read_bytes()).hexdigest() != _QUALITY_SHA):
            raise ValueError
        history = company._archive(folder, str(end.date() - timedelta(days=1)), stocks)['rows']
    except FileNotFoundError:
        return
    except (*BAD, csv.Error, EOFError):
        gaps.append('BaoStock 财务快照或巨潮索引未通过核验。')
        return

    periods = defaultdict(dict)
    for code, rows in history.items():
        period = max(r[0] for r in rows)
        latest = [r for r in rows if r[0] == period]
        if (end.date() - date.fromisoformat(period)).days > 185:  # 沿用 D1 的近期财报口径
            stocks[code]['need'].append(f'{period} 财报已过期，补核最新披露。')
        elif len(latest) != 1:
            stocks[code]['need'].append(f'{period} 同期财报重复，核对版本。')
        else:
            periods[period][code] = latest[0]

    for period, rows in periods.items():
        file = index.with_name(period + '.json')
        try:
            if datetime.fromtimestamp(file.stat().st_mtime, BJ) > end:
                continue
            raw = file.read_bytes()
            meta = source['files'][file.name]
            feed = json.loads(raw)
            releases = feed['prbookinfos']
            if (sha256(raw).hexdigest() != meta['sha256'] or feed['hasNextPage'] is not False
                    or not len(releases) == feed['totalRows'] == meta['rows']):
                raise ValueError
            by_number = defaultdict(list)
            for release in releases:
                by_number[release['seccode']].append(release)
        except BAD:
            gaps.append(f'{period} 巨潮实际披露档缺失或校验不符。')
            continue
        for code, (_, published, net, roe, *_) in rows.items():
            matches = by_number[code[2:]]
            item = stocks[code]
            name = board.clean_name(universe[code].get('name', ''))
            if (not board.is_main(code) or not board.tradable_name(name) or len(matches) != 1
                    or board.clean_name(matches[0].get('secname', '')) != name
                    or matches[0].get('f001d_0102') != period or matches[0].get('f006d_0102') != published):
                item['need'].append(f'{period} 巨潮简称、报告期或实际披露日缺失或冲突，核对原件。')
                continue
            values = []
            if net is not None:
                values.append(f'净利润 {net/10000:,.2f} 万元')
            if roe is not None:
                values.append(f'平均净资产收益率 {roe:.2%}')
            if values:
                item['supplement'].append(f'巨潮实际披露日 {published} · BaoStock 截至 {period} 年内累计'
                                          + '、'.join(values) + '。历史快照可能重述，净利润与归母口径有别。')


def _uncertain(at, feed, seal):
    # batch_time 会把未记录的秒补成 00，需看原始时间的精度。
    return (seal is not None and at == seal.replace(second=0, microsecond=0)
            and not re.match(r'^\d{4}-\d{2}-\d{2}.\d{2}:?\d{2}:?\d{2}', feed['updated']))


def _history(before, end, since, universe, stocks, seen, seal):
    """近日留档与独立补查包只补标题线索，不参与原公告覆盖和风险判断。"""
    batches = [(at, feed) for at, _, feed in before if since <= feed['day'] < str(end.date())]
    for path in (paths.DATA / 'decision/trials').glob('????-??-??.json'):
        if not since <= path.stem < str(end.date()):
            continue
        try:
            date.fromisoformat(path.stem)
            codes = set(json.loads(path.read_bytes())['codes'])
            feed = decision_feed.trial_feed(path.stem, codes)
            if not feed:
                continue
            at = decision_feed.batch_time(feed['updated'])
            if at and path.stem <= str(at.date()) and at <= end:
                if _uncertain(at, feed, seal):
                    for code in stocks.keys() & codes:
                        stocks[code]['need'].append('历史公告补查与封存同一分钟，留档时点待核。')
                    continue
                batches.append((at, feed))
        except BAD:
            continue
    identities = {}
    titles = defaultdict(dict)
    by_link = defaultdict(set)
    for at, feed in sorted(batches, key=lambda b: b[0]):
        day = feed['day']
        start = str(date.fromisoformat(day) - timedelta(days=6))
        if feed.get('start') != start or not isinstance(feed['news'], dict):
            continue
        if day not in identities:
            names = defaultdict(list)
            try:
                with (paths.DATA / 'daily' / day / 'market.csv').open(encoding='utf-8-sig', newline='') as f:
                    for row in csv.DictReader(f):
                        if row['trade_date'] == day and row['code'] in stocks:
                            names[row['code']].append(board.clean_name(row['name']))
            except (*BAD, csv.Error):
                names.clear()
            identities[day] = names
        for code, group in feed['news'].items():
            if code not in stocks or not board.is_main(code) or not isinstance(group, dict):
                continue
            source = group.get('source')
            name = board.clean_name(universe[code].get('name', ''))
            if (group.get('code', code) != code or source not in ('巨潮', '东财')
                    or not isinstance(group.get('rows'), list)):
                continue
            if not board.tradable_name(name) or identities[day][code] != [name]:
                if group['rows']:
                    stocks[code]['need'].append(f'{day} 公告对应的证券简称或收盘档待核。')
                continue
            for row in group['rows']:
                try:
                    published = date.fromisoformat(row['day']).isoformat()
                    title = row['title'].strip()
                except BAD:
                    continue
                link = study_news._link(source, code, published, row.get('url'))
                if not start <= published <= day or not title or row.get('code', code) != code or not link:
                    continue
                key = published, ''.join(title.split())
                by_link[code, link].add(key)
                if key not in seen[code]:
                    titles[code].setdefault(key, (source, at, link, title))
    for code, docs in titles.items():
        item = stocks[code]
        choices = []
        for (published, name), (source, at, link, title) in docs.items():
            if len(by_link[code, link]) > 1:
                item['need'].append('同一历史公告原件对应多份标题或日期，核对版本。')
                continue
            age = '已超近七日' if published < since else '历史补查'
            urgent = study_news._review(name)[0] in _RISK
            choices.append((urgent, f'{published} {source}《{title}》（{at:%Y-%m-%d} 留档，{age}）。'
                                    '仅见标题，原文和后续更正待核。'))
        item['supplement'].extend(text for _, text in sorted(choices, reverse=True)[:2])
        if choices:
            item['need'].append(f'历史补充共 {len(choices)} 条，优先核对风险、修订及后续进展。')


def build(scan, universe, today):
    day = scan['day']
    end = datetime.combine(date.fromisoformat(day), time.max, BJ)
    seal = None
    if scan['mode'] == 'seal':
        seal = end = datetime.fromisoformat(scan['at']).astimezone(BJ)
    gaps = []
    batches = study_news._batches(today, gaps)
    certain, pending = [], set()
    for at, folder, feed in batches:
        if _uncertain(at, feed, seal):
            pending.update(feed['news'])
            gaps.append(f"{folder}/{feed['day']}.json 与封存同一分钟，公告留档时点待核。")
        else:
            certain.append((at, folder, feed))
    before = [batch for batch in certain if batch[0] <= end]
    records, covered, incomplete, _, _ = study_news._documents(day, before)
    stocks = {code: dict(covered=code in covered, incomplete=code in incomplete,
                         events=[], later=[], risk=False, supplement=[], need=[])
              for code, row in universe.items() if row['groups']}
    _peers(universe, stocks)
    # 分开关联修订稿，避免后来才知道的变更改写选股时的标题判断。
    since = str(end.date() - timedelta(days=6))
    seen = defaultdict(set)
    for row in records:
        if row['code'] not in stocks or row['published'] < since:
            continue
        item = stocks[row['code']]
        seen[row['code']].add((row['published'], ''.join(row['title'].split())))
        item['risk'] |= row['category'] in _RISK
        item['events'].append(_summary(row))
    available = min(end, datetime.combine(today, time.max, BJ), datetime.now(BJ))
    _financials(available, universe, stocks, gaps)
    _history(before, available, since, universe, stocks, seen, seal)
    for code, item in stocks.items():
        need = item['need']
        if code in pending:
            need.append('公告与封存同一分钟，留档时点待核，未计入事前查询。')
        if not item['covered']:
            need.append(f'{day} 当日缺公告查询记录，补查近七日公告及更正。')
        elif item['incomplete']:
            need.append(f'{day} 当日公告查询不完整，补核缺页、日期和来源。')
        if item['events']:
            need.append('核对公告原文、最新版本和经营影响。')
        firm = scan.get('companies', {}).get(code)
        if not firm or firm.get('issue'):
            need.append(f'{day} 当日 D1 企业资料待核，补查最新归母、扣非、经营现金流和估值。')
            if firm and firm.get('issue'):
                need.append(firm['issue'])
        else:
            need.extend('当日 D1 待补核：' + text for text in firm.get('missing', []))
        item['need'] = list(dict.fromkeys(need))
    cutoff = end.strftime('%Y-%m-%d %H:%M')
    if len(before) != len(certain):
        updated, *_ = study_news._documents(str(today), certain)
        for row in updated:
            if row['code'] in stocks and row['seen_at'] > end and row['published'] >= since:
                stocks[row['code']]['later'].append(_summary(row))
    last = batches[-1][0].strftime('%Y-%m-%d %H:%M') if batches else ''
    return dict(stocks=stocks, cutoff=cutoff, last=last, gaps=gaps,
                covered=sum(s['covered'] for s in stocks.values()),
                incomplete=sum(s['covered'] and s['incomplete'] for s in stocks.values()),
                risks=sum(s['risk'] for s in stocks.values()),
                later=sum(bool(s['later']) for s in stocks.values()))


def _summary(row):
    return dict(title=row['title'], detail=row['detail'] + row.get('trail', ''),
                source=row['source'], url=row.get('url', ''))
