"""本机明日页的只读核对。按复盘日还原四榜，不使用跟踪结果或后一天的快照。"""
from __future__ import annotations

import gzip
import json
import math
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation

import pandas as pd

from . import bars, board, exchange_calendar, paths, recommend, sources, trend


def _ft(day, at, codes):
    file = paths.DATA / 'research' / 'flow_257' / 'ftshare' / f'{day}-{at}.json.gz'
    if not file.is_file():
        return {}, '缺档'
    try:
        with gzip.open(file, 'rt', encoding='utf-8') as stream:
            data = json.load(stream)
        query = data['query']
        stamp = datetime.strptime(day + at, '%Y-%m-%d%H%M').replace(tzinfo=timezone(timedelta(hours=8)))
        if (query['date'] != day.replace('-', '') or query['time'] != at
                or data['ts_nanos'] != int(stamp.timestamp()) * 10**9):
            return {}, '时点不符'
        rows = data['rows']
        if not isinstance(rows, dict) or not data['total']:
            return {}, '无有效记录'
    except (OSError, EOFError, KeyError, TypeError, ValueError):
        return {}, '档案待核'
    values = {}
    for code in codes:
        row = rows.get(f'{code[2:]}.{code[:2].upper()}')
        if not isinstance(row, list) or len(row) != 3:
            continue
        try:
            net, extra, large = (Decimal(str(x)) for x in row)
            if all(x.is_finite() for x in (net, extra, large)) and abs(net - extra - large) <= Decimal('.01'):
                values[code] = float(net)
        except (ValueError, TypeError, InvalidOperation):
            continue
    return values, ''


def _summary(day):
    try:
        s = json.loads((paths.day_dir(day) / 'summary.json').read_text(encoding='utf-8'))
        if isinstance(s, dict) and s.get('day', day) == day:
            return s
    except (OSError, ValueError):
        pass
    return None


def _chain(day, summary, source, values):
    """连续性只数有值的相邻同源日，不把新浪累计成东财三日项。"""
    chain = [values]
    while len(chain) < 3 and source and summary:
        prior = summary.get('previous_day')
        if not isinstance(prior, str) or prior >= day:
            break
        try:
            previous = date.fromisoformat(prior)
            if not exchange_calendar.is_session(previous) or str(exchange_calendar.next_session(previous)) != day:
                break
        except ValueError:
            break
        summary = _summary(prior)
        if summary is None:
            break
        label, amounts = recommend._flow_snapshot(prior, summary)
        if sources.FLOW_NAMES.get(sources.source_kind(label)) != source:
            break
        chain.append(amounts)
        day = prior
    return chain


def _direction(v):
    return '入' if v > 0 else '出' if v < 0 else '零'


def _day_flows(day, market, summary, current, codes, *, end_visible=True, decision=False):
    folder = paths.day_dir(day)
    source = sources.FLOW_NAMES.get(sources.source_kind(current[0]), '')
    chain = _chain(day, summary, source, current[1])
    mid = sources.saved_table(folder / 'midday.csv')
    mid_source, am, am_amount, reason = '', {}, {}, ''
    invalid = {}
    if mid is None:
        reason = '午间档待核' if (folder / 'midday.csv').exists() else '缺午间档'
    else:
        kind = sources.source_kind(sources.saved_source(folder, mid, midday=True))
        mid_source = sources.FLOW_NAMES.get(kind, '')
        if not source or not mid_source:
            reason = '资金来源待核'
        elif mid_source != source:
            reason = f'午间{mid_source}、收盘{source}异源，不相减'
        else:
            # 回放的 market 是原名单，分拆要核对当日收盘快照的累计成交额。
            close = market if decision else sources.saved_table(folder / 'market.csv', require_date=True)
            if close is None:
                reason = '收盘档待核'
            else:
                mid = mid.set_index('code')
                invalid = sources.invalid_splits(close if decision else close.set_index('code'), mid)
                mid = mid.drop(index=list(invalid))
                am = sources.flow_values(mid, kind).dropna().to_dict()
                if decision and 'amount' in mid:
                    am_amount = mid.amount.to_dict()
    ft_am, am_status = _ft(day, '1130', codes)
    ft, end_status = _ft(day, '1530', codes) if end_visible else ({}, '尚未到时')
    result = {}
    for code in codes:
        net, morning = current[1].get(code), am.get(code)
        pm = None if net is None or morning is None else round(net - morning, 2)
        other, other_am = ft.get(code), ft_am.get(code)
        other_pm = None if other is None or other_am is None else round(other - other_am, 2)
        continuity = []
        for frame in chain:
            if code not in frame:
                break
            continuity.append(frame[code])
        issue = reason or invalid.get(code) or ('缺收盘净额' if net is None else '缺午间净额' if morning is None else '')
        text = issue or f'同源：上午{_direction(morning)}、下午{_direction(pm)}'
        if net == 0:
            text += '；收盘净额为零'
        if source:
            text += f'；近三日{source}连续有值 {len(continuity)} 天'
        if source == '东财' and len(continuity) == 3:
            text += ('，合计为正' if sum(continuity) > 0 else '，合计非正') + ('、每天为正' if min(continuity) > 0 else '、未逐日为正')
        if other is None:
            text += '；FTShare 日终' + (end_status or '缺该股')
        elif net is not None:
            text += '；FTShare 日终' + ('异号' if net * other < 0 else '有零值' if net * other == 0 else '同向')
            amount = recommend._f(market.at[code, 'amount']) if 'amount' in market else None
            if amount and amount > 0 and (net / amount >= recommend.CFG['net_ratio']) != (other / amount >= recommend.CFG['net_ratio']):
                text += '，5% 判定改变'
        if other_am is None and other is not None:
            text += '；FTShare 午间' + (am_status or '缺该股')
        if pm is not None and other_pm is not None:
            if morning * other_am < 0 or pm * other_pm < 0:
                text += '；上下午方向有分歧'
            elif morning * other_am * pm * other_pm == 0:
                text += '；分段有零值，不判方向'
        result[code] = dict(source=source or '待核', net=net, am=morning, pm=pm, issue=issue,
                            ft=other, ft_am=other_am, ft_pm=other_pm, days=len(continuity), summary=text)
        if decision and 'amount' in market:
            result[code]['amount'] = recommend._f(market.at[code, 'amount'])
            result[code]['amAmount'] = recommend._f(am_amount.get(code))
            if {'turnover', 'volume', 'close'} <= set(market):
                turn, volume, close = (recommend._f(market.at[code, k]) for k in ('turnover', 'volume', 'close'))
                if turn and 0 < turn <= 100 and volume and volume > 0 and close and close > 0:
                    result[code]['floatEstimate'] = close * volume * 10000 / turn
    return result


def flows(day: str) -> dict:
    """决策页按复盘日查询：net 为本机当日净额（元）；FTShare 只作同日对照，缺值为 None。"""
    day = date.fromisoformat(str(day)).isoformat()
    summary = _summary(day)
    market = sources.saved_table(paths.day_dir(day) / 'market.csv', require_date=True)
    if market is None or summary is None:
        return {}
    if 'name' in market:
        market = market[market.name.fillna('').map(board.tradable_name)]
    if 'volume' in market:
        market = market[pd.to_numeric(market.volume, errors='coerce').gt(0)]
    result = _day_flows(day, market.set_index('code'), summary, recommend._flow_snapshot(day, summary),
                        market.code.tolist(), decision=True)
    if 'zt' not in (summary.get('pool_missing') or []):
        pool = sources.saved_table(paths.day_dir(day) / 'zt.csv')
        if pool is not None and 'float_mv' in pool and len(pool) == summary.get('zt'):
            for row in pool.itertuples():
                value = recommend._f(row.float_mv)
                if row.code in result and value and value > 0:
                    result[row.code]['floatValue'] = value
    return result


def _averages(history, items):
    """走势卡用最近有效日线；检查当天收盘和舍入后的均线能否与该卡对上。"""
    by_code = {it['code']: it for it in items}
    result = {}
    for code, g in history.sort_values('date').groupby('code'):
        it = by_code.get(code)
        if not it or not it['card'] or len(g) < 10 or g.date.duplicated().any():
            continue
        last = g.iloc[-1]
        if last.volume <= 0 or not math.isclose(last.close, it['close'], abs_tol=.0001):
            continue
        # 与 trend.cards 的 60 根可见线 + 19 根预热一致，避免半分边界的滚动尾差。
        c = (g.close * g.adj).tail(79)
        means = [(c.rolling(n).mean() / last.adj).iloc[-1] for n in (5, 10, 20)]
        if any(recommend._last(it['card'].get(k)) != recommend._f(v.round(2))
               for k, v in zip(('ma5', 'ma10', 'ma20'), means)):
            continue
        a, b, d = map(recommend._f, means)
        if a is None or b is None:
            continue
        old = next((x['ok'] for x in it['checks'] if x['k'] == '均线多头'), None)
        precise = it['close'] > a > b
        ordered = None if d is None else trend.order(a, b, d).item() == '多头'
        result[code] = dict(ma=(a, b, d), old=old, precise=precise, order=ordered,
                            factor=None if d is None else precise and b > d)
    return result


def _top(items):
    return [it['code'] for it in items if it['pass_n']][:recommend.CFG['top']]


def replay(day, history, *, end_visible=True):
    """固定当日名单与三日缺数，分别替换净额和均线精度；仅返回离线核对。"""
    folder, summary = paths.day_dir(day), _summary(day)
    if summary is None or not (folder / 'picks.csv').is_file():
        return None
    picks = pd.read_csv(folder / 'picks.csv', float_precision='round_trip')
    if picks.empty or ('date' in picks and not picks.date.eq(day).all()):
        return None
    lists = {k: g for k, g in picks.groupby('list')}
    hist = history.loc[history.date.le(day) & history.code.isin(picks.code)]
    cards = trend.cards(hist, picks.code, day)
    current = recommend._flow_snapshot(day, summary)
    net3 = recommend._net3(day, summary, current)
    items = recommend._ranked(lists, cards, current, net3)
    if not items:
        return None
    codes = [it['code'] for it in items]
    m = pd.DataFrame({'code': codes, 'amount': [it['amount'] for it in items]}).set_index('code')
    flow = _day_flows(day, m, summary, current, codes, end_visible=end_visible)
    top = _top(items)
    pairs, changed, sign, gate = 0, 0, 0, 0
    daily, daily_sign, daily_gate = 0, 0, 0
    for it in items:
        f = flow[it['code']]
        if it['net_main'] is None or f['source'] != '新浪' or not f['net'] or not f['ft']:
            continue
        if not it['amount'] or it['amount'] <= 0:
            continue
        opposite = f['net'] * f['ft'] < 0
        different = (f['ft'] / it['amount'] >= recommend.CFG['net_ratio']) != it['checks'][0]['ok']
        daily += 1
        daily_sign += int(opposite)
        daily_gate += int(different)
        if not all(f[k] for k in ('am', 'pm', 'ft_am', 'ft_pm')):
            continue
        pairs += 1
        changed += int(f['am'] * f['ft_am'] < 0 or f['pm'] * f['ft_pm'] < 0)
        sign += int(opposite)
        gate += int(different)
    common = None
    if daily == len(items):
        ft = {c: flow[c]['ft'] for c in codes}
        alt = {k: frame.assign(net_main=frame.code.map(ft)) for k, frame in lists.items()}
        other = _top(recommend._ranked(alt, cards, ('FTShare', ft), net3))
        common = len(set(top) & set(other))
    averages = _averages(hist, items)
    usable = [x for x in averages.values() if x['old'] is not None and x['order'] is not None]
    diff = [c for c, x in averages.items() if x['old'] is not None and x['order'] is not None and x['old'] != x['precise']]
    exact = cards.copy()
    for code in diff:
        a, b, _ = averages[code]['ma']
        exact[code] = dict(cards[code], ma5=[a], ma10=[b])
    exact_top = _top(recommend._ranked(lists, exact, current, net3)) if diff else top
    return dict(day=day, source=current[0] or '未记录', items=items, flow=flow, averages=averages, pairs=pairs, changed=changed, sign=sign,
                daily=daily, daily_sign=daily_sign, daily_gate=daily_gate,
                gate=gate, common=common, top=top, exact_top=exact_top, diff=diff, valid=len(usable),
                split=sum(len({x['old'], x['order'], x['factor']}) > 1 for x in usable))


def matches_record(now, rec):
    return (now['source'] == rec['source'] and len(now['items']) == rec['count']['all']
            and now['top'] == [x['code'] for x in rec['items']]
            and all(it[k] == original[k] for it, original in zip(now['items'], rec['items'])
                    for k in ('lists', 'checks', 'risks', 'close', 'net_main', 'amount')))


def audit(rec, generated):
    """对照只解释吻合原记录的批次。FTShare 15:30 档不能在 15:00 的记录里出现。"""
    day = rec['day']
    cutoff = min(generated, datetime.fromisoformat(rec['made']))
    if not rec['items'] or cutoff < datetime.fromisoformat(day + ' 15:00'):
        return []
    folders = sorted(p.parent.name for p in paths.DAILY.glob('????-??-??/market.csv') if p.parent.name <= day)
    if not folders or folders[-1] != day:
        return []
    try:
        history = bars.load()
    except (OSError, EOFError, ValueError):
        return []
    results = []
    for d in folders[-6:]:
        try:
            row = replay(d, history, end_visible=cutoff >= datetime.fromisoformat(d + ' 15:30'))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if row:
            results.append(row)
    if not results or results[-1]['day'] != day:
        return []
    if not matches_record(results[-1], rec):
        return []
    return results
