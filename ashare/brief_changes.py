"""收盘简报的跨日对照。行业轨迹只用各日留存的分类，不用最新成分回填。"""
from collections import defaultdict
from datetime import date, timedelta
import hashlib
import json
import math
from statistics import median

from . import board, exchange_calendar, flow_audit, paths, track


def _read(path, day):
    try:
        doc = json.loads(path.read_bytes())
    except (OSError, ValueError):
        return {}
    return doc if isinstance(doc, dict) and doc.get('day') == day else {}


def _prior_days(day):
    d = date.fromisoformat(day)
    while True:
        d -= timedelta(days=1)
        session = exchange_calendar.is_session(d)
        if session is None:
            return
        if session:
            yield str(d)


def _members(groups):
    by_code = defaultdict(list)
    for key in ('short', 'pull', 'trend', 'value'):
        for code in groups[key]:
            by_code[code].append(key)
    return dict(by_code)


def _previous(day, keys):
    archive = _read(paths.DATA/'brief'/f'{day}.json', day)
    groups = archive.get('groups')
    if not isinstance(groups, dict) or groups.keys() != keys or archive.get('incomplete'):
        return None
    for codes in groups.values():
        if (not isinstance(codes, list) or any(not isinstance(c, str) or not board.is_main(c) for c in codes)
                or len(set(codes)) != len(codes)):
            return None
    return _members(groups)


def sectors(rows, industries, fallback):
    amounts, names, moves = defaultdict(float), defaultdict(list), defaultdict(list)
    leaders = {}
    supplemented = False
    for r in rows.itertuples():
        code = r.Index
        name = getattr(r, 'industry', '')
        if not isinstance(name, str) or not name.strip():
            name = industries.get(code)
            supplemented = True
        if not name:
            return {}
        names[name].append(code)
        if not r.amount > 0:
            continue
        amounts[name] += r.amount
        leaders[name] = max(leaders.get(name, (0, '')), (r.amount, code))
        if r.volume > 0 and math.isfinite(r.pct):
            moves[name].append((r.amount, code, r.pct))
    total = sum(amounts.values())
    result = {}
    for rank, name in enumerate(sorted(amounts, key=lambda k: (-amounts[k], k)), 1):
        peers = sorted(moves[name], reverse=True)
        if not peers:
            continue
        top, code = leaders[name]
        rest = [v for _, c, v in peers if c != code]
        result[name] = dict(rank=rank, share=100*amounts[name]/total, n=len(peers),
                            up=sum(v > 0 for _, _, v in peers), mid=median(x[2] for x in peers),
                            top=code, weight=100*top/amounts[name], rest=median(rest) if rest else None,
                            members=hashlib.sha256(''.join(sorted(names[name])).encode()).hexdigest()[:16])
    return dict(source='备用分类' if supplemented or fallback else '行情原档', rows=result)


def trajectory(day, current):
    if not current or not current['rows']:
        return None
    rows = current['rows']
    series = {k: dict(**v, history=[v['rank']], previous=None, changed=False) for k, v in rows.items()}
    dates = [day]
    for prev in _prior_days(day):
        old = _read(paths.DATA/'brief'/'industry'/f'{prev}.json', prev)
        if not old.get('source') or not isinstance(old.get('rows'), dict) or not old['rows']:
            break
        for k, row in series.items():
            prior = old['rows'].get(k)
            if len(row['history']) != len(dates) or not isinstance(prior, dict):
                continue
            if (old['source'] != current['source'] or prior.get('members') != row['members']):
                row['changed'] = True
                continue
            if type(prior.get('rank')) is not int or type(prior.get('share')) not in (int, float):
                continue
            if len(dates) == 1:
                row['previous'] = prior['share']
            row['history'].append(prior['rank'])
        dates.append(prev)
        if len(dates) == 20:
            break
    rising = [k for k, v in series.items() if v['n'] >= 10 and v['previous'] is not None and v['share'] > v['previous']]
    narrow = [k for k in rising if series[k]['up'] * 2 < series[k]['n']]
    return dict(source=current['source'], dates=dates, rows=series, rising=rising, narrow=narrow,
                comparable=sum(v['previous'] is not None and v['n'] >= 10 for v in series.values()))


def _flow(audit, lists, stocks):
    same = audit.close.ok and audit.noon.ok and audit.close.source == audit.noon.source
    labels = {}
    covered = out = into = 0
    for r in lists:
        code = r['code']
        q = stocks.get(code, {})
        # 个股页已按同源、成交额和净额校验分段。再核对名单，避免错批次。
        if not same or q.get('splitIssue') or any(
                q.get(k) is None or r.get('net_'+k) is None or round(r['net_'+k], 2) != round(q[k], 2)
                for k in ('am', 'pm')):
            continue
        label = track.flow_label(q['am'], q['pm'])
        labels[code] = label
        covered += 1
        out += label == '上午进下午出'
        into += label == '上午出下午进'
    return dict(labels=labels, covered=covered, missing=len(lists)-covered, out=out, into=into,
                source=audit.close.source if same else '', issue='' if same else audit.reason)


def build(batch, stocks, lists, summary, complete):
    day = batch['day']
    groups = {k: [r['code'] for g in items for r in g['rows']] for k, items in batch['groups'].items()}
    current = _members(groups)
    prior = next(_prior_days(day), None)
    ready = bool(complete and stocks and not batch['poolMissing'] and not summary.get('partial_snapshot')
                 and len(stocks) == summary.get('flow_total', len(stocks)))
    old = _previous(prior, groups.keys()) if ready and prior else None
    audit = flow_audit.inspect(day, len(stocks))
    rows = audit.close.rows
    industry = None
    if audit.close.quotes_ok and {'volume', 'amount', 'pct'} <= set(rows) and set(rows.index) == stocks.keys():
        industry = trajectory(day, sectors(rows, batch['industries'], batch['fallback']))
    flow = _flow(audit, lists, stocks)
    codes = current.keys() | (old or {}).keys()
    evidence, flags = {}, {}
    for code, q in stocks.items():
        change = q.get('change') or []
        news = q.get('events') or {}
        e = q.get('earnings') or {}
        tags = []
        if any(r['day'] == day for r in news.get('rows', [])):
            tags.append('当日公告')
        if e.get('published') == day:
            tags.append('当日财报')
        if code in batch['risks']:
            tags.append('收盘破前低')
        if len(change) >= 14 and change[11] is not None and change[13] is not None and change[11] < 0 <= change[13]:
            tags.append('跌破5日线')
        if (q.get('vx') or 0) >= 1.5 and q.get('pct') is not None and q['pct'] <= 0:
            tags.append('放量未涨')
        if tags:
            flags[code] = tags
        if code not in codes:
            continue
        if e.get('stale') or not e.get('published') or e['published'] > day:
            e = {}
        evidence[code] = dict(name=q['name'], vx=q.get('vx'), r5=q.get('r5'), peer=q.get('peer20'),
                              close=q['close'], ma20=q.get('ma20'), ma60=q.get('ma60'), high=q.get('high20'),
                              r60=q.get('r60'), low=change[5] if len(change) > 5 else None,
                              net=(q.get('nets') or [None])[-1], period=e.get('period'), profit=e.get('profit'),
                              label=e.get('label'), cash=e.get('ocf'), news=len(news.get('rows', [])) if news else None,
                              checked=bool(news.get('complete')))
    return dict(previous=prior if old is not None else None, ready=ready, before=old or {}, current=current,
                flags=flags, evidence=evidence, industry=industry, flow=flow)


def save_industry(day, industry, write):
    if industry:
        rows = {k: {f: r[f] for f in ('members', 'share', 'rank')} for k, r in industry['rows'].items()}
        write(json.dumps(dict(day=day, source=industry['source'], rows=rows), ensure_ascii=False, allow_nan=False),
              paths.DATA/'brief'/'industry'/f'{day}.json')
