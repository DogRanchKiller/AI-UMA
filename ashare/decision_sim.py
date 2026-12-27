"""D1 本机前向实验：封存发生在目标日之前；只按封存指令结算，不回填错过的判断。"""
from __future__ import annotations

import json
import math
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta, timezone
from statistics import mean

from . import bars as history_bars, board, daily, decision_auto as rules, evidence, exchange_calendar, minute, paths, plan_review, sources, user_picks


BJ = timezone(timedelta(hours=8))
WINDOWS = (1, 3, 5, 20)


def _root():
    return paths.DATA / 'decision' / 'D1'


def _read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _save(path, data):
    daily._write_text(json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(',', ':')), path)


def watch(day):
    path = _root() / 'plans' / f'{day}.json'
    if not path.is_file():
        return []
    plan = _read(path)
    return [r['code'] for r in plan['rows'] if r['qty'] or r.get('held')]


def sealed_extra(day, candidates):
    target = exchange_calendar.next_session(date.fromisoformat(day))
    path = _root() / 'plans' / f'{target}.json'
    if target and path.is_file():
        plan = _read(path)
        if plan['day'] == day:
            return [r['code'] for r in plan['rows'] if r['code'] not in candidates]
    return None


def exposure(day):
    books = [p for p in (_root()/'book').glob('????-??-??.json') if p.stem <= day]
    positions = _read(max(books))['account']['positions'] if books else {}
    return set(positions) | set(watch(day))


def _market(day):
    folder = paths.day_dir(day)
    summary = evidence._summary(day)
    if (folder / 'summary.json').exists() and (not summary or summary.get('partial_snapshot')
                                              or '快照只取到' in (summary.get('source') or '')):
        return {}
    frame = sources.saved_table(folder / 'market.csv', require_date=True)
    return _market_bars(frame)


def _market_bars(frame):
    if frame is None or frame.empty or not {'preclose','open','high','low','close','volume','name'} <= set(frame):
        return {}
    bars = {}
    for row in frame.itertuples():
        if not isinstance(row.name, str) or not board.tradable_name(row.name):
            continue
        try:
            values = [float(x) for x in (row.preclose, row.open, row.high, row.low, row.close, row.volume)]
        except (ValueError, TypeError):
            continue
        if not all(math.isfinite(x) and x > 0 for x in values):
            continue
        prev, op, hi, lo, close = [round(x*100) for x in values[:5]]
        down, up = round(board.limit_down(prev/100)*100), round(board.limit_up(prev/100)*100)
        if 0 < down <= lo <= min(op, close) <= max(op, close) <= hi <= up:
            bars[row.code] = dict(prev=prev, op=op, close=close, down=down, up=up)
    return bars


def _checks(day, codes):
    result = {c: dict(samples=0) for c in codes}
    if not codes:
        return result
    for name in ('auction', 'midday'):
        frame = sources.saved_table(paths.day_dir(day) / (name + '.csv'))
        if frame is not None and 'pct' in frame:
            for c, pct in frame.set_index('code').pct.items():
                if c in codes and isinstance(pct, (float, int)) and math.isfinite(pct):
                    result[c][name] = pct
    folder = paths.DATA / 'minute' / day
    for hm in minute.SLOTS:
        rows, _ = minute._slot(folder, hm)
        for c in codes & rows.keys():
            q = rows[c]
            if q.get('issues') or not q.get('price'):
                continue
            row, price = result[c], q['price']
            row.update(samples=row['samples']+1, low=min(row.get('low', price), price), high=max(row.get('high', price), price))
    return result


def _execute(account, order, bar, day):
    c, qty, action = order['code'], order['qty'], order['action']
    positions = account['positions']
    pos = positions.get(c)
    sell = action in ('清仓', '减仓')
    rec = dict(code=c, name=order['name'], action=action, qty=qty, method=order['method'], fee=0)
    rec.update(trigger=order['reason'], opening=bar['op'] if bar else None)
    if not bar:
        reason = '停牌、缺档或报价不适用'
    elif bar['prev'] != order['close']:
        reason = '昨收基准变化，需核对除权除息'
    elif sell and (not pos or pos['lastBuy'] >= day or qty > pos['qty']):
        reason = 'T+1 或可卖数量不足'
    elif sell and bar['op'] <= bar['down']:
        reason = '开盘跌停'
    elif not sell and bar['op'] >= bar['up']:
        reason = '开盘涨停'
    elif not sell and not order['low'] <= bar['op'] <= order['high']:
        reason = '开盘超出预案区间'
    else:
        reason = ''
    if reason:
        if sell and pos:
            pos['pending'] = dict(action=action, qty=qty, reason='上次卖出未成交：' + reason)
        return dict(rec, reason=reason)
    price = bar['op']
    gross = qty * price
    fee = rules.fees(gross, sell)
    if sell:
        basis = round(pos['cost'] * qty / pos['qty'])
        account['cash'] += gross - fee
        rec['realized'] = gross - fee - basis
        pos['qty'] -= qty
        pos['cost'] -= basis
        pos.pop('pending', None)
        if not pos['qty']:
            del positions[c]
    else:
        if gross + fee > min(account['cash'], order['budget']):
            return dict(rec, reason='现金或预算不足')
        account['cash'] -= gross + fee
        if not pos:
            pos = positions[c] = dict(name=order['name'], sector=order['sector'], method=order['method'],
                                      days=0, qty=0, cost=0, stop=0, mark=bar['prev'])
        pos.update(qty=pos['qty']+qty, cost=pos['cost']+gross+fee, lastBuy=day,
                   added=action == '加仓', stop=max(pos['stop'], (price*93+50)//100))
        rec['stop'] = pos['stop']
    return dict(rec, price=price, fee=fee)


def _compare(day, plan, trades, bars, cohorts):
    """每批同一入口、同一持有期、各一手。先算旧批的出口，再纳入今天的开盘样本。"""
    results, active = [], []
    for batch in cohorts:
        age = batch['age'] + 1
        prices = batch['prices']
        for code, (entry, mark) in list(prices.items()):
            b = bars.get(code)
            if not b or b['prev'] != mark:
                del prices[code]
            else:
                prices[code] = [entry, b['close']]
        if age in WINDOWS:
            for group, codes in batch['groups'].items():
                returns = []
                for code in codes:
                    if code not in prices or bars[code]['op'] <= bars[code]['down']:
                        continue
                    cost, out = prices[code][0]*100, bars[code]['op']*100
                    returns.append(100*((out-rules.fees(out, True))/(cost+rules.fees(cost))-1))
                results.append(dict(start=batch['day'], days=age, group=group, n=len(returns), total=len(codes),
                                    net=round(mean(returns), 4) if returns else None))
        if age < WINDOWS[-1]:
            active.append(dict(batch, age=age))
    if plan:
        fills = [t['code'] for t in trades if t.get('price') and t['action'] in ('建仓', '加仓')]
        groups = {'D1 成交': fills, '等待': [r['code'] for r in plan['rows'] if r['action'] == '等待'],
                  '买入未成交': [t['code'] for t in trades if not t.get('price') and t['action'] in ('建仓', '加仓')]}
        cutoff = datetime.combine(date.fromisoformat(day), time(9, 15), BJ)
        locks = [x for x in user_picks.receipts() if x['day'] == plan['day'] and
                 max(datetime.fromisoformat(x[k]) for k in ('locked_at','received_at')) < cutoff]
        if locks:
            groups['人工锁定'] = max(locks, key=lambda x:x['locked_at'])['picks']
        ref = {r['code']:r.get('close') for r in plan['rows']}
        groups = {k:v for k,v in groups.items() if v}
        prices = {c:[bars[c]['op'],bars[c]['close']] for codes in groups.values() for c in codes
                  if c in bars and bars[c]['op'] < bars[c]['up'] and bars[c]['prev'] == ref.get(c)}
        if groups:
            active.append(dict(day=day, age=0, groups=groups, prices=prices))
    return results, active


def _settle(day, plan, previous, bars):
    account = previous['account']
    positions = account['positions']
    orders = [r for r in plan['rows'] if r['qty']] if plan else []
    checks = _checks(day, set(positions) | {o['code'] for o in orders})
    trades = [_execute(account, o, bars.get(o['code']), day) for o in orders]
    for c, p in positions.items():
        p['days'] += 1
        if c not in bars:
            p['stale'] = '持仓缺有效报价'
        elif p.get('stale') == '昨收基准变化，权益待核' or bars[c]['prev'] != p['mark']:
            p['stale'] = '昨收基准变化，权益待核'
        else:
            p.pop('stale', None)
            p['mark'] = bars[c]['close']
    equity = None if any(p.get('stale') for p in positions.values()) else (
        account['cash'] + sum(p['mark']*p['qty'] for p in positions.values()))
    realized = previous['realized'] + sum(t.get('realized', 0) for t in trades)
    if account['cash'] < 0 or account['cash'] + sum(p['cost'] for p in positions.values()) != rules.CAPITAL + realized:
        raise ValueError('D1 现金与持仓成本不平')
    peak = max(previous['peak'], equity or 0)
    draw = round((equity / peak - 1)*100, 3) if equity is not None else None
    results, cohorts = _compare(day, plan, trades, bars, previous['cohorts'])
    return dict(day=day, account=account, equity=equity, peak=peak, draw=draw, realized=realized,
                trades=trades, checks=checks, results=results, cohorts=cohorts, planned=bool(plan))


def _halt(day, plan, previous):
    """停采日当作没有交易：指令作废，持仓、现金、估值和持有天数都不动，对照样本缺档。"""
    trades = [dict(code=r['code'], name=r['name'], action=r['action'], qty=r['qty'], method=r['method'], fee=0,
                   trigger=r['reason'], opening=None, reason='停采，当日不交易，指令作废')
              for r in plan['rows'] if r['qty']] if plan else []
    results, cohorts = _compare(day, plan, trades, {}, previous['cohorts'])
    return dict(day=day, account=previous['account'], equity=previous['equity'], peak=previous['peak'],
                draw=previous.get('draw'), realized=previous['realized'], trades=trades, checks={}, results=results,
                cohorts=cohorts, planned=bool(plan), paused=previous.get('paused') or previous.get('day') or day)


def _rebase(day, state, bars):
    """停采后首日把估值接到前一日收盘。日线从停采前连到昨日、复权因子没变才接，否则留待核。"""
    since, positions = state['paused'], state['account']['positions']
    if not positions:
        return
    frame = history_bars.load()
    frame = frame[frame.code.isin(positions) & (frame.date >= since) & (frame.date <= day)]
    for code, p in positions.items():
        if code not in bars or p.get('stale'):
            continue
        rows = frame[frame.code == code].sort_values('date')
        old = rows[rows.date < day]
        cents = [round(x*100) for x in old.close]
        if (cents and old.date.iloc[0] == since and cents[0] == p['mark'] and cents[-1] == bars[code]['prev']
                and rows.adj.notna().all() and rows.adj.max() - rows.adj.min() < 1e-9):
            p['mark'] = bars[code]['prev']
        else:
            p['stale'] = '昨收基准变化，权益待核'


def _advance(day, plan, previous, bars):
    """正式结算和复核重放共用的一天。"""
    if paths.paused(day):
        return _halt(day, plan, previous)
    if previous.get('paused'):
        _rebase(day, previous, bars)
    return _settle(day, plan, previous, bars)


def _ledger(day, update, now):
    root = _root()
    starts = [f.stem for folder in ('plans', 'book') for f in (root/folder).glob('????-??-??.json') if f.stem <= day]
    history = []
    state = dict(account=dict(cash=rules.CAPITAL, positions={}), equity=rules.CAPITAL,
                 realized=0, peak=rules.CAPITAL, cohorts=[])
    current = date.fromisoformat(min(starts)) if starts else None
    issue = ''
    while current and str(current) <= day and datetime.combine(current, time(15), BJ) <= now:
        stamp = str(current)
        path = root / 'book' / f'{stamp}.json'
        if path.is_file():
            state = _read(path)
            if state['day'] != stamp:
                raise ValueError('D1 结算日期不符')
        elif update:
            original = root/'plans'/f'{stamp}.json'
            plan = _read(original) if original.is_file() else None
            if plan is not None:
                _seal_target(plan, datetime.fromisoformat(plan['sealed']), stamp)
            bars = _market(stamp)
            # 只剩对照组时，缺档日仍占一个市场日，不能把后一天的价格当成到期价。
            if not bars and not paths.paused(stamp) and (plan or state['account']['positions']):
                issue = stamp + ' 待结算，暂停新预案'
                break
            state = _advance(stamp, plan, state, bars)
            _save(path, state)
        else:
            issue = stamp + ' 待结算，暂停新预案'
            break
        history.append({k:v for k,v in state.items() if k not in ('account','cohorts')})
        current = exchange_calendar.next_session(current)
        if current is None and stamp < day:
            issue = '交易日历待核'
    return state, history, issue


def _portfolio(plan, state, issue):
    """按最终采用的预案解释资金去向，不用新版重筛结果补写原封存。"""
    account, equity = state['account'], state['equity']
    positions, risk = account['positions'], plan['risk']
    buys = sum(bool(r['qty'] and r.get('budget')) for r in plan['rows'])
    reasons = Counter(r['reason'] for r in plan['rows'] if r['action'] in ('等待', '待核', '持有'))
    if issue:
        return dict(label=issue, reasons=[])
    if equity is None or risk.get('risk') is None:
        return dict(label='持仓估值待核，暂停新增', reasons=reasons.most_common())
    if buys:
        label = ('已有持仓' if positions else '当前空仓') + f'，拟新增 {buys} 只'
    elif positions:
        label = '仍有持仓，本次不新增'
    elif plan['counts'].get('待核'):
        label = '当前空仓，资料待核，暂无新增'
    else:
        label = '继续空仓，暂无符合条件的候选'
    current = sum(rules.pressure(p['cost'], p['mark'], p['qty']) for p in positions.values())
    limit = equity * rules.PORTFOLIO_RISK_PCT // 100
    return dict(label=label, reasons=reasons.most_common(), remaining=account['cash'] - risk['reserved'],
                current=current, limit=limit, headroom=limit - risk['risk'])


def _seal_target(plan, stamp, filename_day):
    signal = date.fromisoformat(plan['day'])
    target = exchange_calendar.next_session(signal)
    if (not target or not exchange_calendar.is_session(signal) or str(target) != plan['target'] or filename_day != plan['target']
            or not datetime.combine(signal, time(15), BJ) <= stamp < datetime.combine(target, time(), BJ)
            or plan['version'] not in (1, 2)):
        raise ValueError('封存时窗或版本不符')
    return target


def _review(h):
    """只向出页副本追加证据；原指令核不准时仍保留独立的结算结果。"""
    day = h['day']
    trades = {t['code']: t for t in h['trades']}
    signal = None
    h['original'] = {}
    try:
        plan = _read(_root() / 'plans' / f'{day}.json')
        stamp = datetime.fromisoformat(plan['sealed'])
        _seal_target(plan, stamp, day)
        orders = [r for r in plan['rows'] if r['qty']]
        if not h['planned'] or Counter(r['code'] for r in orders) != Counter(t['code'] for t in h['trades']):
            raise ValueError('委托与结算不符')
        signal = plan['day']
        for r in orders:
            c = r['code']
            t = trades[c]
            if (any(t[k] != r[k] for k in ('action', 'qty', 'method')) or t['trigger'] != r['reason']
                    or t.get('price') and t['price'] != t['opening']):
                continue
            if r['action'] in ('建仓', '加仓'):
                if not 0 < r['low'] <= r['high']:
                    continue
                inside = t['opening'] is not None and r['low'] <= t['opening'] <= r['high']
                if (t.get('price') and not inside) or (t.get('reason') == '开盘超出预案区间' and inside):
                    continue
            h['original'][c] = dict(sealed=stamp.astimezone(BJ).isoformat(), version=plan['version'],
                                    low=r.get('low'), high=r.get('high'), why=r['why'], exit=r.get('exit'))
    except (OSError, KeyError, ValueError, TypeError):
        h['original'] = {}
    h['review'] = plan_review.execution(signal, day, set(trades))


def report(d, *, update=False, now=None):
    now = now.astimezone(BJ) if now else datetime.now(BJ)
    day = d['day']
    today = str(now.date())
    closed = day < today or day == today and now.hour >= 15
    update = update and paths.private_jobs() and not d['fallback'] and closed
    state, history, issue = _ledger(day, update, now)
    plan = rules.decide(d, state['account'])
    target = plan['target']
    path = _root() / 'plans' / f'{target}.json'
    status, trial = '', None
    if target and path.is_file() and not d['fallback'] and not issue and closed:
        sealed = _read(path)
        _seal_target(sealed, datetime.fromisoformat(sealed['sealed']), target)
        if sealed['version'] == 1 and sealed['day'] == day and sealed['dataTime'] == d['feed'].get('updated'):
            fields = ('close', 'net', 'method', 'why', 'against', 'caution')
            def inputs(p):
                return {r['code']: [r.get(k) for k in fields] for r in p['rows']}
            if inputs(plan) == inputs(sealed):
                trial = plan
        plan = sealed
        if target < today or (target == today and now.time() >= time(9, 25)):
            status = '开盘已过，原预案待结算'
    # 跨日仍可结算、复用原件和只读预览，但不能补封新预案。
    elif (issue or d['fallback'] or not target or target <= today or not closed
          or (update and day != today)):
        if not closed:
            issue = '尚未收盘，暂停执行'
        issue = issue or ('行情或交易日待核，已停用预案' if not target or d['fallback'] else '不补录过期预案')
        for row in plan['rows']:
            row.update(action='待核', qty=0, reason=issue)
        plan.update(counts={'待核':len(plan['rows'])}, risk={}, single=None)
    elif update and now.time() >= time(20, 45):
        plan.update(sealed=now.isoformat(timespec='seconds'), dataTime=d['feed'].get('updated'))
        _save(path, plan)
    stats = defaultdict(list)
    for h in history:
        for r in h['results']:
            stats[r['days'],r['group']].append(r)
    comparison = []
    for (days, group), rows in sorted(stats.items()):
        valid = [r['net'] for r in rows if r['net'] is not None]
        comparison.append(dict(days=days, group=group, n=sum(r['n'] for r in rows), total=sum(r['total'] for r in rows),
                               sessions=len(valid), net=round(mean(valid),3) if valid else None))
    fills = [t for h in history for t in h['trades'] if t.get('price')]
    pnl = f"已实现盈亏 {state['realized']/100:+,.2f} 元" if any('realized' in t for t in fills) else '尚无卖出'
    if state['account']['positions']:
        pnl += ('，持仓浮盈亏待核' if state['equity'] is None else
                f"，持仓浮盈亏 {(state['equity'] - rules.CAPITAL - state['realized'])/100:+,.2f} 元")
    for h in history[-30:]:
        if h['trades']:
            _review(h)
    return dict(plan=plan, trial=trial, account=state['account'], equity=state['equity'], realized=state['realized'], issue=issue, status=status,
                portfolio=_portfolio(plan, state, issue), capital=rules.CAPITAL,
                fees=sum(t['fee'] for t in fills), fills=len(fills), sessions=sum(not h.get('paused') for h in history), pnl=pnl,
                worst=min((h['draw'] for h in history if h['draw'] is not None), default=None),
                history=history[-30:][::-1], comparison=comparison)
