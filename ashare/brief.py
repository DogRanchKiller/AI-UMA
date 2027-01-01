"""每日简报：收盘观察条件、下一交易日竞价和前三个交易日的事后记录。"""
import hashlib
import json
import math
from datetime import date, timedelta

from . import board, brief_changes, exchange_calendar, paths, sources, value_review


def _number(x):
    return type(x) in (int, float) and math.isfinite(x)


def _day(text):
    try:
        return date.fromisoformat(text).isoformat() if isinstance(text, str) else ''
    except ValueError:
        return ''


def _stocks(day, page):
    _, marker, tail = page.partition('<script type="application/json" id="stock-data">')
    if not marker:
        return {}, False
    try:
        report = json.loads(tail.partition('</script>')[0])
    except ValueError:
        return {}, False
    if (not isinstance(report, dict) or report.get('day') != day or report.get('fallback')
            or not isinstance(report.get('stocks'), dict)):
        return {}, False
    stocks = {c: q for c, q in report['stocks'].items() if board.is_main(c) and isinstance(q, dict)
              and isinstance(q.get('name'), str) and board.tradable_name(q['name'])
              and _number(q.get('close')) and q['close'] > 0}
    return stocks, bool(report.get('industryFallback'))


def _auction(target, selected):
    folder = paths.day_dir(target)
    if not target or not (folder/'auction_picks.csv').is_file():
        return {}
    data = sources.saved_table(folder/'auction.csv')
    if data is None or not {'code', 'name', 'close', 'pct', 'amount'} <= set(data):
        return {}
    # 竞价原表没有昨收；除权或不同批次时，不拿旧价格作对照。
    return {r.code: r.pct for r in data.itertuples() if r.code in selected and isinstance(r.name, str) and board.tradable_name(r.name)
            and _number(r.amount) and r.amount > 0 and _number(r.close) and r.close > 0 and _number(r.pct)
            and abs((r.close / selected[r.code] - 1) * 100 - r.pct) <= .011}


def build(day, lists, summary, page, *, complete=True):
    if not _day(day):
        return None
    following = exchange_calendar.next_session(date.fromisoformat(day))
    target = following.isoformat() if following else ''
    stocks, fallback = _stocks(day, page)
    industries = {c: q['industry'] for c, q in stocks.items() if q.get('industry')}
    groups = {k: {} for k in ('short', 'pull', 'trend', 'value')}
    cover = dict(total=len(stocks), trend=0, reports=0, pe=0, both=0)
    selected = {}
    risks = {}

    def add(kind, code, row, basis):
        industry = row.get('industry') or industries.get(code) or '行业待核'
        members = groups[kind].setdefault(industry, {})
        if code in members:
            members[code]['basis'].append(basis)
        else:
            members[code] = dict(code=code, name=row['name'], close=row['close'], basis=[basis], detail=code in stocks)
        selected[code] = row['close']

    for row in lists:
        kind = 'short' if row['list'] in ('ladder', 'first') else 'pull'
        add(kind, row['code'], row, dict(list=row['list'], boards=row['boards']))
    for code, q in stocks.items():
        change = q.get('change') or []
        if len(change) >= 15 and change[14] and _number(change[5]) and q['close'] < change[5]:
            risks[code] = [q['name'], q['close'], change[5]]
        ma20, ma60, peer = (q.get(k) for k in ('ma20', 'ma60', 'peer20'))
        if code in industries and all(map(_number, (ma20, ma60, peer))) and min(ma20, ma60) > 0:
            cover['trend'] += 1
            if q['close'] > ma20 > ma60 and peer > 0:
                add('trend', code, q, dict(ma20=ma20, ma60=ma60, peer=peer))
        e, v = q.get('earnings') or {}, q.get('valuation') or {}
        pe = v.get('pe')
        report = (not e.get('stale') and _number(e.get('profit')) and _number(e.get('yoy'))
                  and '' < _day(e.get('period')) <= _day(e.get('published')) <= day)
        cover['reports'] += int(report)
        cover['pe'] += int(_number(pe))
        if report and _number(pe):
            cover['both'] += 1
            if min(e['profit'], e['yoy'], pe) > 0:
                add('value', code, q, dict(profit=e['profit'], yoy=e['yoy'], period=e['period'], published=e['published'],
                                           label=e.get('label'), pe=pe, source=v.get('peSource')))
    grouped = {k: [dict(industry=name, rows=list(rows.values())) for name, rows in
                   sorted(g.items(), key=lambda item: -len(item[1]))] for k, g in groups.items()}
    current = value_review.snapshot(day, stocks, [c for group in groups['value'].values() for c in group])
    batch = dict(day=day, target=target, groups=grouped, cover=cover, fallback=fallback,
                valueReview=value_review.review(current),
                up=summary.get('up'), down=summary.get('down'), industries=industries,
                poolMissing=summary.get('zt') is None, auction=_auction(target, selected), risks=risks)
    batch['changes'] = brief_changes.build(batch, stocks, lists, summary, complete)
    return batch


def seal_value(batch, page, write, today):
    if not batch or batch['day'] != today.isoformat() or not batch['cover']['total']:
        return
    stocks, _ = _stocks(batch['day'], page)
    if len(stocks) != batch['cover']['total']:
        raise ValueError('个股资料与价值简报覆盖不符')
    selected = [r['code'] for g in batch['groups']['value'] for r in g['rows']]
    value_review.save(value_review.snapshot(batch['day'], stocks, selected), write)


def record(batch, market, write, today):
    """只在当日收盘后留档；按实际交易日连续复合涨跌，缺档不跨日补位。"""
    if not batch or batch['day'] != today.isoformat() or market is None or not batch['cover']['total']:
        return
    folder = paths.DATA/'brief'
    groups = {k: [r['code'] for g in entries for r in g['rows']] for k, entries in batch['groups'].items()}
    ratios = {r.code: r.close/r.preclose for r in market.itertuples()
              if r.volume > 0 and 0 < r.close < math.inf and 0 < r.preclose < math.inf}
    prices = ratios
    moves = {}
    day = today
    for n in range(1, 4):
        day -= timedelta(days=1)
        while exchange_calendar.is_session(day) is False:
            day -= timedelta(days=1)
        path = folder/f'{day}.json'
        if not path.is_file():
            break
        earlier = json.loads(path.read_text(encoding='utf8'))
        if earlier['day'] != str(day):
            break
        # 扫描封存绑定简报的原始字节，跨进程重算不能受集合迭代顺序影响。
        for code in sorted(set().union(*earlier['groups'].values())):
            if code in prices:
                moves.setdefault(str(day), {})[code] = round(100 * (prices[code] - 1), 4)
        if n < 3:
            prices = {c: v * earlier['ratios'][c] for c, v in prices.items() if c in earlier['ratios']}
    changes = batch['changes']
    path = folder/f'{today}.json'
    current = dict(day=str(today), groups=groups, moves=moves, ratios=ratios, incomplete=not changes['ready'])
    if paths.unified() and path.is_file():
        raw = path.read_bytes()
        old = json.loads(raw)
        if old == current:
            return
        if old.get('day') != str(today):
            raise ValueError('原简报日期不符')
        prior = folder/'versions'/str(today)/(hashlib.sha256(raw).hexdigest()+'.json')
        if not prior.exists():
            write(raw.decode('utf8'), prior)
    write(json.dumps(current, allow_nan=False), path)
    brief_changes.save_industry(str(today), changes['industry'], write)
