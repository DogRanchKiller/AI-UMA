"""每日简报：收盘观察条件、下一交易日竞价和前三个交易日的事后记录。"""
import csv
import hashlib
import json
import math
import re
from datetime import date, datetime, timedelta

import pandas as pd

from . import board, brief_changes, exchange_calendar, flow_audit, market_read, paths, sources, value_review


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
        return {}, False, []
    try:
        report = json.loads(tail.partition('</script>')[0])
    except ValueError:
        return {}, False, []
    if (not isinstance(report, dict) or report.get('day') != day or report.get('fallback')
            or not isinstance(report.get('stocks'), dict)):
        return {}, False, []
    stocks = {c: q for c, q in report['stocks'].items() if board.is_main(c) and isinstance(q, dict)
              and isinstance(q.get('name'), str) and board.tradable_name(q['name'])
              and _number(q.get('close')) and q['close'] > 0}
    return stocks, bool(report.get('industryFallback')), report.get('bookDates', report.get('days', []))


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


def screens(day, q):
    """个股档案与简报使用相同的判断；None 表示条件缺数。"""
    ma20, ma60, peer = (q.get(k) for k in ('ma20', 'ma60', 'peer20'))
    trend = None
    if q.get('industry') and all(map(_number, (ma20, ma60, peer))) and min(ma20, ma60) > 0:
        trend = q['close'] > ma20 > ma60 and peer > 0
    e = q.get('earnings') or {}
    pe = (q.get('valuation') or {}).get('pe')
    report = (not e.get('stale') and _number(e.get('profit')) and _number(e.get('yoy'))
              and '' < _day(e.get('period')) <= _day(e.get('published')) <= day)
    value = min(e['profit'], e['yoy'], pe) > 0 if report and _number(pe) else None
    return trend, value, report, _number(pe)


def build(day, lists, summary, page, *, complete=True):
    if not _day(day):
        return None
    following = exchange_calendar.next_session(date.fromisoformat(day))
    target = following.isoformat() if following else ''
    stocks, fallback, dates = _stocks(day, page)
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
        trend, value, report, has_pe = screens(day, q)
        cover['trend'] += int(trend is not None)
        cover['reports'] += int(report)
        cover['pe'] += int(has_pe)
        cover['both'] += int(value is not None)
        if trend:
            add('trend', code, q, dict(ma20=q['ma20'], ma60=q['ma60'], peer=q['peer20']))
        if value:
            e, v = q['earnings'], q['valuation']
            add('value', code, q, dict(profit=e['profit'], yoy=e['yoy'], period=e['period'], published=e['published'],
                                       label=e.get('label'), pe=v['pe'], source=v.get('peSource')))
    grouped = {k: [dict(industry=name, rows=list(rows.values())) for name, rows in
                   sorted(g.items(), key=lambda item: -len(item[1]))] for k, g in groups.items()}
    current = value_review.snapshot(day, stocks, [c for group in groups['value'].values() for c in group])
    batch = dict(day=day, target=target, groups=grouped, cover=cover, fallback=fallback, bookDates=dates,
                 valueReview=value_review.review(current), up=summary.get('up'), down=summary.get('down'),
                 industries=industries, names={c: q['name'] for c, q in stocks.items()},
                 poolMissing=summary.get('zt') is None, auction=_auction(target, selected), risks=risks)
    # 旧存档可能只留下摘要和个股页；有涨停却没有名单时，不能据此推断上日成员全部退出。
    if not lists and summary.get('zt'):
        complete = False
    batch['changes'] = brief_changes.build(batch, stocks, lists, summary, complete)
    return batch


def seal_value(batch, page, write, today):
    if not batch or batch['day'] != today.isoformat() or not batch['cover']['total']:
        return
    stocks, _, _ = _stocks(batch['day'], page)
    if len(stocks) != batch['cover']['total']:
        raise ValueError('个股资料与价值简报覆盖不符')
    selected = [r['code'] for g in batch['groups']['value'] for r in g['rows']]
    value_review.save(value_review.snapshot(batch['day'], stocks, selected), write)


def _close_view(summary, picks, industries):
    if not summary or 'zt' in (summary.get('pool_missing') or []):
        return None, {}
    folder = paths.day_dir(summary['day'])
    pool = sources.saved_table(folder/'zt.csv')
    if (pool is None or len(pool) != summary.get('zt') or
            (pool.empty and not (folder/'zt.empty').is_file())):
        return None, {}
    sealed = set(pool.code)
    members = None
    if picks is not None and {r['code'] for r in picks if r['list'] in ('first', 'ladder')} == sealed:
        members = {}
        for r in picks:
            members.setdefault(r['code'], dict(name=r['name'], lists=[]))['lists'].append(r['list'])

    market = market_read._market(summary, pd.Series(industries, dtype=str))
    if (market is None or len(market) != summary.get('flow_total') or not sealed <= set(market.index)
            or market.industry.fillna('').isin(['', '-']).any()):
        return members, {}
    fields = ['pct', 'volume', 'close', 'amount']
    quotes = market.reindex(columns=fields).apply(pd.to_numeric, errors='coerce').replace([math.inf, -math.inf], math.nan)
    if not (quotes.pct.notna() & quotes.volume.gt(0) & quotes.close.gt(0)).all():
        return members, {}
    quotes['amount'] = quotes.amount.where(quotes.amount.gt(0))
    quotes['outside'] = ~quotes.index.isin(sealed)
    quotes['up'] = quotes.outside & quotes.pct.gt(0)
    baseline = quotes.pct.mean()
    sectors = {}
    for name, group in quotes.groupby(market.industry):
        amount = group.amount.sum(min_count=len(group))
        sectors[name] = dict(total=len(group), outside=int(group.outside.sum()), up=int(group.up.sum()),
                             amount=round(float(amount)/1e8, 2) if pd.notna(amount) else None,
                             relative=round(float(group.pct.mean() - baseline), 2))
    return members, sectors


def compare(summary, prior, picks, earlier, industries):
    # 只认相邻交易日。前日按其原档行业，不能用今日补充分类回填历史。
    previous = _day(prior.get('day')) if prior else ''
    if (not previous or previous != summary.get('previous_day')
            or exchange_calendar.is_session(date.fromisoformat(previous)) is not True
            or str(exchange_calendar.next_session(date.fromisoformat(previous))) != summary['day']):
        prior, previous = None, ''
    old, before = _close_view(prior, earlier, {})
    new, after = _close_view(summary, picks, industries)
    changes = None
    if old is not None and new is not None:
        changes = dict(added=[], kept=[], exited=[])
        for code in dict.fromkeys([*new, *old]):
            kind = 'added' if code not in old else 'exited' if code not in new else 'kept'
            changes[kind].append(dict(code=code, name=(new.get(code) or old[code])['name'],
                                      before=old[code]['lists'] if code in old else [],
                                      after=new[code]['lists'] if code in new else []))
    sectors = {}
    for name, row in after.items():
        prev = before.get(name)
        stage = '待核'
        if prev and min(prev['outside'], row['outside']) >= 5 and None not in (prev['amount'], row['amount']):
            moves = [row['up'] * prev['outside'] - prev['up'] * row['outside'],
                     row['amount'] - prev['amount'], row['relative'] - prev['relative']]
            stage = ('同步增强' if min(moves) > 0 else '同步走弱' if max(moves) < 0 else
                     '持平' if not any(moves) else '分化')
        sectors[name] = dict(before=prev, after=row, stage=stage)
    return dict(previous=previous, changes=changes, sectors=sectors)


def funds(summary, lists):
    """四榜按代码去重。分段先核两档，跨日只读相邻且同口径的收盘。"""
    days = flow_audit.history(summary['day'], summary.get('flow_total') or 0, limit=3)
    if not days or days[0].day != summary['day']:
        return None
    today = days[0]
    close, noon = today.close, today.noon
    if close.issue:
        return dict(issue=close.issue)
    codes = {r['code']: r['name'] for r in lists}
    previous, stop = [], ''
    for d in days[1:]:
        if d.close.issue or d.close.source != close.source:
            stop = d.day[5:] + ' ' + (d.close.issue or f'{d.close.source}，与本次异源')
            break
        previous.append(d.close.rows.net_main.dropna().to_dict())
    invalid = sources.invalid_splits(close.rows, noon.rows) if today.split else {}
    rows = []
    for code, name in codes.items():
        total = close.rows.net_main.get(code)
        if pd.isna(total):
            rows.append(dict(code=code, name=name, issue='全天净额待核'))
            continue
        row = dict(code=code, name=name, total=float(total), prior=[])
        rows.append(row)
        for net in previous:
            if code not in net:
                break
            row['prior'].append(net[code])
        if not today.split:
            row['issue'] = today.reason or '缺同源分段'
        elif code in invalid:
            row['issue'] = invalid[code]
        elif pd.isna(noon.rows.net_main.get(code)):
            row['issue'] = '午间净额待核'
        elif close.rows.at[code, 'amount'] <= noon.rows.at[code, 'amount']:
            row['issue'] = '午后成交额未增加'
        else:
            am = float(noon.rows.at[code, 'net_main'])
            row.update(am=am, pm=round(total - am, 2))
    return dict(source=close.source, rows=rows, stop=stop, previous=[d.day for d in days[1:1+len(previous)]])


def replay(previous, day, earlier):
    """仅昨晚四榜公开版。封板变化必须是同一时段、相邻两档的有效盘口。"""
    from . import minute_review, plan_review
    batch = plan_review.batch(previous, history=True)
    if not batch or batch.get('target') != day:
        return None
    # batch 以代码集合读取快照，回放沿用当晚四榜顺序，重出时不跳行。
    rows = {r['code']: batch['rows'][r['code']] for r in earlier}
    result = dict(day=previous, target=day, id=batch['id'], rows=rows, plans=batch['auto']['plans'],
                  mood=batch.get('mood'))
    path = paths.DATA / 'minute' / day / 'detail.csv'
    if not path.is_file():
        return result
    last, events = {}, {}
    with path.open(encoding='utf-8-sig', newline='') as stream:
        for r in csv.DictReader(stream):
            code, hm = r['code'], r['minute']
            if code not in rows:
                continue
            part = rows[code].get('am' if hm < '12:00' else 'pm')
            before = last.pop(code, None)
            if (not part or part.get('conflict') or part['pre'] != rows[code].get('pre') or r['day'] != day
                    or r['issues'] or r['error'] or r['quote_at'][:12] != day.replace('-', '') + hm.replace(':', '')
                    or not ('09:30' <= hm <= '11:30' or '13:00' <= hm < '14:57')):
                continue
            try:
                q = {k: float(r[k]) for k in ('price', 'limit_up', 'ask', 'ask_volume')}
                at = datetime.strptime(r['quote_at'], '%Y%m%d%H%M%S')
            except (ValueError, TypeError):
                continue
            if not all(map(math.isfinite, q.values())) or q['price'] <= 0 or q['limit_up'] != rows[code].get('up'):
                continue
            sealed = minute_review._sealed(q)
            if sealed is None:
                continue
            last[code] = at, sealed
            linked = (before and not r['interval_issue'] and 0 < (at-before[0]).total_seconds() <= 90 and
                      at.replace(second=0) - before[0].replace(second=0) == timedelta(minutes=1))
            if linked and before[1] != sealed:
                events.setdefault(code, []).append(hm + (' 封板' if sealed else ' 炸板'))
            elif not linked and sealed:
                events.setdefault(code, []).append(hm + ' 采样时封板')
    for code, items in events.items():
        rows[code]['book'] = items
    return result


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()).hexdigest()


def load(path):
    """迁移和备份共用白名单。旧版只有四个字段，不补造首次生成时刻。"""
    data = json.loads(path.read_bytes())
    legacy = {'day', 'groups', 'moves', 'ratios'}
    fields = legacy | {'source', 'recorded'}
    error = ValueError(f'简报归档格式或摘要不符：{path.name}')
    if not isinstance(data, dict) or not _day(path.stem) or path.resolve() != path.absolute():
        raise error
    if set(data) != legacy:
        if (set(data) != fields | {'previous', 'sha256'} or not isinstance(data['previous'], list)
                or data['sha256'] != _digest({k: v for k, v in data.items() if k != 'sha256'})):
            raise error
    for row in [*data.get('previous', []), {k: data[k] for k in fields if k in data}]:
        if not isinstance(row, dict) or set(row) not in (legacy, fields) or row['day'] != path.stem:
            raise error
        if 'source' in row and (not re.fullmatch('[a-f0-9]{64}', str(row['source'])) or
                                not re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d', str(row['recorded']))):
            raise error
        groups, moves, ratios = row['groups'], row['moves'], row['ratios']
        if not isinstance(groups, dict) or set(groups) != {'short', 'pull', 'trend', 'value'}:
            raise error
        for codes in groups.values():
            if (not isinstance(codes, list) or not all(isinstance(c, str) and board.is_main(c) for c in codes)
                    or len(set(codes)) != len(codes)):
                raise error
        if (not isinstance(moves, dict) or not all('' < _day(d) == d < path.stem for d in moves)
                or not isinstance(ratios, dict) or not ratios):
            raise error
        for values in [ratios, *moves.values()]:
            if not isinstance(values, dict) or not all(board.is_main(c) and _number(v) for c, v in values.items()):
                raise error
        if min(ratios.values()) <= 0:
            raise error
    return data


def archives():
    for path in (paths.DATA/'brief').glob('????-??-??.json'):
        if _day(path.stem) == path.stem:
            load(path)
            yield path


def _snapshot(batch, market, today):
    """按实际交易日连续复合涨跌，缺档不跨日补位。"""
    folder = paths.DATA/'brief'
    groups = {k: [r['code'] for g in entries for r in g['rows']] for k, entries in batch['groups'].items()}
    ratios = {r.code: r.close/r.preclose for r in market.itertuples()
              if r.volume > 0 and 0 < r.close < math.inf and 0 < r.preclose < math.inf}
    if not ratios or market.code.duplicated().any() or ('trade_date' in market and not market.trade_date.astype(str).eq(str(today)).all()):
        raise ValueError('简报行情为空、重复或日期不符')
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
        earlier = load(path)
        for code in sorted(set().union(*earlier['groups'].values())):
            if code in prices:
                moves.setdefault(str(day), {})[code] = round(100 * (prices[code] - 1), 4)
        if n < 3:
            prices = {c: v * earlier['ratios'][c] for c, v in prices.items() if c in earlier['ratios']}
    # 竞价属于下一日，只给当晚的观察范围和依据做批次摘要。
    source = _digest({k: batch[k] for k in ('day', 'target', 'groups', 'cover', 'poolMissing', 'fallback', 'risks')})
    return dict(day=str(today), groups=groups, moves=moves, ratios=ratios, source=source)


def record(batch, market, write, today):
    if not batch or batch['day'] != today.isoformat() or market is None or not batch['cover']['total']:
        return
    path = paths.DATA/'brief'/f'{today}.json'
    current = _snapshot(batch, market, today)
    brief_changes.save_industry(str(today), batch.get('changes', {}).get('industry'), write)
    previous = []
    if path.exists():
        old = load(path)
        if all(old.get(k) == v for k, v in current.items()):
            return
        previous = old.pop('previous', [])
        old.pop('sha256', None)
        previous.append(old)
    current.update(recorded=datetime.now().isoformat(timespec='seconds'), previous=previous)
    current['sha256'] = _digest(current)
    write(json.dumps(current, allow_nan=False), path)


def check(day, batch, market):
    if not batch or batch['day'] != day or not batch['cover']['total'] or market is None:
        return False, '缺同日简报、个股原档或行情'
    path = paths.DATA/'brief'/f'{day}.json'
    if not path.is_file():
        return False, '缺当日简报归档'
    current = load(path)
    expected = _snapshot(batch, market, date.fromisoformat(day))
    if any(current.get(k) != v for k, v in expected.items()):
        return False, '归档与当日简报、行情或前序记录不符'
    count = len(set().union(*current['groups'].values()))
    return True, f"去重 {count} 只，留存 {len(current['previous']) + 1} 版，可核 {len(current['moves'])} 个前序交易日"
