"""离线影子仓位试算与持仓复核。接收已核对的快照，价格用分，数量用股。"""
from collections import Counter
from datetime import datetime, time, timedelta
from unicodedata import normalize

from . import board, exchange_calendar, trade_risk


def close_signals(quotes, codes, now):
    """只认紧邻的上个交易日。按复盘的日线定义，涨停续持，盘中保护价另判。"""
    from . import bars, evo_trials, paths, patterns, rules
    day = now.date() - timedelta(days=1)
    while exchange_calendar.is_session(day) is False:
        day -= timedelta(days=1)
    if exchange_calendar.is_session(day) is not True:
        return {}
    folder = paths.DAILY / str(day)
    archive = evo_trials._load(folder, None)
    codes = set(codes) & archive.quotes.keys() & quotes.keys()
    if not codes:
        return {}
    rows = {r['code']: r for r in evo_trials._rows(folder, 'market.csv') if r['code'] in codes}
    history = bars.load()
    history = history[history.code.isin(codes) & history.date.le(str(day))]
    flags = {}
    if not history.empty:
        f = rules.prepare(patterns.features(history))
        f['prior_low'] = f.groupby('code')['l'].shift()
        for code, group in f.groupby('code'):
            r = group.iloc[-1]
            if (r.date != str(day) or group.date.duplicated().any() or not r.adj > 0
                    or not all(abs(r[k] - float(rows[code][k])) < 1e-6
                               for k in ('open', 'high', 'low', 'close', 'preclose', 'volume'))):
                continue
            signals = [name for field, name in [('shadow','长上影'), ('stall','放量滞涨'), ('below5','破5日线')]
                       if r[field]]
            if r.l < r.prior_low * (1 - 1e-6):
                signals.append('破前低')
            flags[code] = signals
    result = {}
    for code in codes:
        bar, q = archive.quotes[code], quotes[code]
        if (q['prev'] != round(bar['close'] * 100) or bar['close'] == bar['up']
                or board.clean_name(q['name']) != board.clean_name(rows[code]['name'])):
            continue
        signals = flags.get(code, [])
        if bar['flow_pct'] is not None and bar['flow_pct'] < 0:
            signals.append('主力净流出')
        if signals:
            result[code] = dict(day=str(day), signals=signals)
    return result


def _session_end(now):
    if not isinstance(now, datetime) or now.utcoffset() != timedelta(hours=8):
        return None
    if exchange_calendar.is_session(now.date()) is not True:
        return None
    for start, end in ((time(9, 30), time(11, 30)), (time(13), time(14, 57))):
        if start <= now.time() < end:
            # check_plan 包含 valid_until，交易时段不包含结束时刻。
            return datetime.combine(now.date(), end, now.tzinfo) - timedelta.resolution
    return None


def size_plan(snapshot, quote, policy, now, *, side, price, stop, qty_limit) -> dict | None:
    """固定方向、限价和止损，优先试算含零股的清仓，再找合规的最大整手单。"""
    end = _session_end(now)
    if end is None or type(qty_limit) is not int or qty_limit <= 0:
        return None
    if type(price) is not int or price <= 0:
        return None
    try:
        until = min(end, now + timedelta(seconds=60),
                    trade_risk._timestamp(snapshot['asof']) + timedelta(seconds=120),
                    trade_risk._timestamp(quote['asof']) + timedelta(seconds=60))
        plan = dict(code=quote['code'], side=side, price=price, stop=stop, strategy='shadow-v1',
                    valid_from=now.isoformat(), valid_until=until.isoformat())
        high = min(qty_limit, policy['max_order'] // price) // 100
        if side == 'sell':
            held = next((p['qty'] for p in snapshot['positions'] if p['code'] == quote['code']), 0)
            if held % 100 and held <= qty_limit:
                close = dict(plan, qty=held)
                if trade_risk.check_plan(close, snapshot, quote, policy, now)['allowed']:
                    return close
    except (KeyError, TypeError, ValueError, OverflowError):
        return None

    # 单价固定后，金额、含费风险和所需可卖股数都随手数单调不减。
    low, best = 1, None
    while low <= high:
        lots = (low + high) // 2
        candidate = dict(plan, qty=lots * 100)
        if trade_risk.check_plan(candidate, snapshot, quote, policy, now)['allowed']:
            best = candidate
            low = lots + 1
        else:
            high = lots - 1
    return best


def _fresh(stamp, now, seconds):
    try:
        at = trade_risk._timestamp(stamp)
        return (at.date() == now.date() and now.utcoffset() == timedelta(hours=8)
                and timedelta() <= now - at <= timedelta(seconds=seconds))
    except (ValueError, TypeError):
        return False


def _quote_problem(quote, code, now):
    if not quote:
        return '缺失行情'
    if (type(quote) is not dict or quote.keys() != trade_risk._QUOTE or quote['code'] != code
            or type(quote['name']) is not str or not quote['name'].isprintable()
            or any(type(quote[k]) is not bool for k in ('tradable', 'flow_ok', 'conflict'))
            or any(type(quote[k]) is not int or quote[k] <= 0 for k in ('prev', 'last'))):
        return '行情字段无效'
    if not _fresh(quote['asof'], now, 60):
        return '行情过期或时间无效'
    if quote['conflict']:
        return '行情冲突'
    prev = quote['prev']
    if not (prev * 9 + 5) // 10 <= quote['last'] <= (prev * 11 + 5) // 10:
        return '行情超出涨跌停范围'
    return None


def inspect_positions(snapshot, quotes, now) -> list[dict]:
    """列出监测依据。sellable 为本次可复核股数，未套用单笔上限或整手限制。"""
    pending = any(o['status'] not in ('filled', 'cancelled', 'rejected') for o in snapshot['orders'])
    buys = {o['id']: o['code'] for o in snapshot['orders'] if o['side'] == 'buy'}
    today = Counter()
    for fill in snapshot['fills']:
        code = buys.get(fill['order_id'])
        if code and trade_risk._timestamp(fill['at']).date() == now.date():
            today[code] += fill['qty']

    fresh = _fresh(snapshot['asof'], now, 120)
    in_session = _session_end(now) is not None
    rows = []
    for position in snapshot['positions']:
        if position['qty'] <= 0:
            continue
        code = position['code']
        quote = quotes.get(code)
        problem = _quote_problem(quote, code, now)
        blockers = []
        if not fresh:
            blockers.append('账户快照过期或时间无效')
        if pending:
            blockers.append('账户有未终结或未核委托')
        if problem:
            blockers.append(problem)
        elif (not quote['tradable'] or code[:2] not in snapshot['permissions']
              or not board.tradable_name(normalize('NFKC', quote['name']))):
            blockers.append('交易受限')

        reasons = []
        stop_hit = None
        if fresh and not problem:
            stop_hit = quote['last'] * 100 <= position['cost'] * 93
            if stop_hit:
                reasons.append('现价较成本下跌达到或超过 7%，触及 -7% 初始止损线')
        reasons.extend(blockers)
        if not in_session:
            reasons.append('不在有效交易时段')
        overnight = max(0, position['qty'] - today[code])
        if today[code]:
            reasons.append(f'T+1 当日买入 {today[code]} 股不可卖')
        if position['sellable'] < overnight:
            reasons.append('账户可卖数量受限，待核 T+1 或冻结情况')
        sellable = min(position['sellable'], overnight) if in_session and not blockers else 0
        rows.append(dict(code=code, reason='，'.join(reasons) or '未触及 -7% 初始止损线',
                         urgent=bool(stop_hit or blockers), sellable=sellable,
                         broker_sellable=position['sellable'], stop_hit=stop_hit))
    return rows
