"""个股档案只读公开复盘。明日候选的原档和复算仅供本机页。"""
from collections import defaultdict
from datetime import date, datetime, time
import json
from statistics import median

import pandas as pd

from . import bars, brief, discover, evidence, exchange_calendar, horizons, market_read, paths, plan_review, user_picks


def shortlist(day):
    try:
        rec = json.loads((paths.DATA / 'recs' / f'{day}.json').read_text('utf8'))
        target = exchange_calendar.next_session(date.fromisoformat(day))
        made = datetime.fromisoformat(rec['made'])
        if (not target or rec['day'] != day or rec['target'] != str(target) or rec['forward'] is not True
                or made.date().isoformat() > day
                or not datetime.fromisoformat(day + ' 15:00') <= made < datetime.combine(target, time(9, 15))
                or rec['count']['top'] != len(rec['items'])):
            return None
        now = evidence.replay(day, bars.load(paths.DATA / 'bars.csv.gz'),
                              end_visible=made >= datetime.fromisoformat(day + ' 15:30'))
        if not now or not evidence.matches_record(now, rec):
            return None
        rows = {}
        for rank, item in enumerate(now['items'], 1):
            rows[item['code']] = dict(rank=rank, passed=item['pass_n'], risk=item['risk_n'], ratio=item['net_ratio'],
                                      missing=[c['k'] for c in item['checks'] if c['ok'] is None],
                                      failed=[f"{c['k']} {c['v']}（要求 {c['why']}）" for c in item['checks'] if c['ok'] is False])
        return dict(made=rec['made'], top=now['top'], rows=rows)
    except (OSError, EOFError, KeyError, TypeError, ValueError, AttributeError):
        return None


def _plans(day, through, lists):
    target = exchange_calendar.next_session(date.fromisoformat(day))
    if not target:
        return {}
    try:
        if str(target) <= through:
            batch = plan_review.batch(day, history=True)
            if not batch or batch.get('issue'):
                return {}
            auto = batch['auto']
        else:
            # 当晚只取原版，不能读已经落盘的次日竞价、收盘或分时。
            original = plan_review._original(day)
            if not original or original[0]['id'] != user_picks.universe_id(user_picks._day_universe(day)):
                return {}
            auto = original[1]
            batch = {}
        plans = user_picks._version(dict(market={}, plans=auto['plans']), list(lists))['plans']
        result = {}
        for code, plan in plans.items():
            item = dict(target=str(target), plan=plan, reason=auto.get('reasons', {}).get(code))
            if batch:
                row = batch['rows'][code]
                item['quote'] = {k: row[k] for k in ('pre', 'prevLow', 'up', 'auction', 'am', 'pm', 'close') if k in row}
                item['mood'] = batch.get('mood')
            result[code] = item
        return result
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return {}


def _due(desk, stocks, originals):
    """只看今天恰好走满周期的首版；不拿今日成分或末版倒推当初名单。"""
    dates = desk['bookDates']
    sessions = 0
    for i in range(len(dates)-1, 0, -1):
        if str(exchange_calendar.next_session(date.fromisoformat(dates[i-1]))) != dates[i]:
            break
        sessions += 1
    result = []
    for n in horizons.PERIODS:
        row = dict(days=n)
        result.append(row)
        if sessions < n:
            row['issue'] = '交易日序列不足或有缺口'
            continue
        start = row['start'] = dates[-n-1]
        first = originals.get(start)
        if not first:
            row['issue'] = '缺可核原档'
            continue
        try:
            stamp = datetime.fromisoformat(first.get('recorded', ''))
            if not datetime.fromisoformat(start+'T15:00') <= stamp < datetime.fromisoformat(dates[-n]+'T09:15'):
                raise ValueError
        except ValueError:
            row['issue'] = '首版时点未核或不在事前窗口'
            continue
        try:
            summary = evidence._summary(start)
            frame = market_read._market(summary, pd.Series(dtype=str)) if summary and summary.get('day') == start else None
            if frame is None:
                raise ValueError
            base = frame.loc[frame.volume.gt(0) & frame.close.gt(0) & frame.pct.notna(), 'close'].to_dict()
            if not base or not set(first['groups']['trend'] + first['groups']['value']) <= base.keys():
                raise ValueError
        except (ValueError, OSError, KeyError, TypeError):
            row['issue'] = '起点主板快照与名单待核'
            continue
        moves = {c: stocks[c]['r'+str(n)] for c, price in base.items() if c in stocks
                 and desk['stocks'][c]['rawCents'][-n-1] == round(price * 100) and stocks[c]['r'+str(n)] is not None}
        row['recorded'] = first['recorded']
        for key, codes in [('market', base), ('trend', first['groups']['trend']), ('value', first['groups']['value'])]:
            values = [moves[c] for c in codes if c in moves]
            row[key] = dict(total=len(codes), n=len(values), mid=median(values) if values else None)
    return result


def timeline(day, desk, market, stocks):
    dates = desk['bookDates']
    # 发现页只载入最近 20 个截面。沿交易日历向前找现存名单，不能以窗口边界冒充首次。
    folders = {p.name for p in paths.DAILY.glob('????-??-??') if p.name <= day and brief._day(p.name) == p.name}
    start = min(folders, default=day)
    session = date.fromisoformat(start)
    while session and str(session) < day:
        session = exchange_calendar.next_session(session)
        if session and str(session) <= day:
            folders.add(str(session))
    days = sorted({d for d in dates if start <= d <= day} | folders)
    rows, first = defaultdict(list), defaultdict(dict)
    gaps, briefs, originals = [], [], {}
    for d in days:
        if d < day:
            path = paths.DATA / 'brief' / f'{d}.json'
            if path.is_file():
                try:
                    archive = brief.load(path)
                    saved = next((v for v in [archive, *reversed(archive.get('previous', []))]
                                  if v.get('recorded', d)[:10] <= day), None)
                    if not saved:
                        raise ValueError('简报归档晚于研究日')
                    briefs.append(d)
                    original = archive['previous'][0] if archive.get('previous') else archive
                    originals[d] = dict(recorded=original.get('recorded', ''), groups=original['groups'])
                    for group in ('trend', 'value'):
                        for code in saved['groups'][group]:
                            if code in stocks:
                                first[code].setdefault(group, d)
                except (OSError, ValueError, TypeError, KeyError, AttributeError):
                    pass  # 未核实的日期不计入简报覆盖。
        try:
            folder = paths.day_dir(d)
            marker = folder / 'published.txt'
            state = marker.read_text('utf8').strip() if marker.is_file() else ''
            summary = evidence._summary(d)
            if (not summary or summary.get('day') != d or state not in ('', '等盘中页', '已发布')
                    or not (folder / 'picks.csv').is_file()):
                gaps.append(d)
                continue
            frame = market[d] if d in market else discover._archive(d, summary)
            if not frame['complete']:
                gaps.append(d)
            plans = _plans(d, day, frame['lists']) if state else {}
            for code, label in frame['lists'].items():
                if code in stocks:
                    ladder = frame.get('ladder', {}).get(code)
                    if ladder and ladder[1] > 1:
                        label = label.replace('连板', f'{ladder[1]} 连板')
                    rows[code].append(dict(day=d, label=label, published=state == '已发布', **plans.get(code, {})))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            gaps.append(d)
    return dict(start=start, days=len(days), gaps=gaps, rows=rows, briefs=len(briefs), first=first,
                due=_due(desk, stocks, originals))
