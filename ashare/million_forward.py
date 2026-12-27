"""百万账户退出对照。只读封存预案、分钟原件和日结行情，每日单独记录研究进度。"""
from datetime import date, datetime
import json

from . import ai_million as ledger, daily, exchange_calendar, investment, million_exits, paths


def _replacement(packet, reports, samples, quote):
    # 固定在原股首次观测时，后到的买入信号和复评版本不能进入换股组。
    cutoff = datetime.fromisoformat(quote['collected_at'])
    # 复评保留此前越界的路径，只有原股当分钟已收到的盘口可用于换股。
    visible = [q for q in samples if q['quote_at'] <= quote['quote_at'] and investment._observed(q,cutoff)]
    offers = {q['code']:q for q in sorted(visible,key=lambda q:q['quote_at'])
              if q['quote_at'][:16]==quote['quote_at'][:16]}
    candidates = [r for r in reports if r['plan']['action']=='买入' and r['code'] not in packet['positions']]
    if not candidates:
        return None, '无候选'
    buys = []
    for report in candidates:
        code = report['code']
        if code not in offers:
            continue
        plan = report['plan']
        if code in packet.get('last_exits', {}):
            plan = dict(plan,last_exit=packet['last_exits'][code])
        buys.append(dict(report,plan=plan,tradable=True))
    if not buys:
        return None, '候选盘口不可比'
    snapshot = dict(positions=packet['positions'],trades=[])
    decision = investment.decide(dict(day=packet['day'],universe=packet['stocks']), buys, visible, cutoff, snapshot)
    for plan in decision['actions']:
        code = plan['code']
        if code != decision['market']['first']:
            continue
        q = offers[code]
        ask = q.get('ask')
        if not ask or not plan['low'] <= ask <= plan['high'] or ask >= q.get('limit_up',0):
            continue
        qty = plan.get('qty')
        if plan.get('buy_pct'):
            budget = packet['cash'] * plan['buy_pct'] // 100
            qty = ledger._affordable(budget, ask, budget // ask)
        if plan.get('target_pct') and packet['positions'].keys() <= offers.keys():
            equity = packet['cash'] + packet.get('receivable',0) + sum(p['qty']*offers[c]['price_fen'] for c,p in packet['positions'].items())
            budget = equity * plan['target_pct'] // 100
            qty = ledger._affordable(budget, ask, budget // ask)
        if qty:
            return dict(code=code,price_fen=q['price_fen'],qty=qty,quote=q,message_id=plan['message_id']), None
    if any(row['issues'] == ['卖量不足一个交易单位'] for row in decision['reviews'].values()):
        return None, '候选未成交，对手盘不足'
    return None, '候选未通过复核'


def _register(day, root):
    file = root/'research'/f'{day}.json'
    if not file.is_file():
        return [], '缺事前研究'
    research = json.loads(file.read_bytes())
    packet = research['packet']
    if (research['target'] != day or packet['target'] != day or research['status'] not in ('已有预案','主动空仓')
            or str(exchange_calendar.next_session(date.fromisoformat(packet['day']))) != day
            or research['reviewed_at'][:10] != packet['day']):
        return [], '事前研究未核'
    monitor = root/'monitor'/f'{day}.json'
    samples = json.loads(monitor.read_bytes())['samples'] if monitor.is_file() else []
    reports = {r['code']:r for r in research['reports']}
    events = []
    for code, holding in packet['positions'].items():
        plan = reports[code]['plan']
        event = dict(day=day,code=code,qty=holding['qty'],cost_fen=holding['cost'],action=plan['action'],
                     message_id=plan['message_id'],model=research['model'],policy=plan.get('exit_policy'),
                     sellable=holding['qty'],replacement=None)
        events.append(event)
        quote = min((q for q in samples if q['code']==code and q['quote_at'][:10]==day
                     and ('09:30' <= q['quote_at'][11:16] < '11:30' or '13:00' <= q['quote_at'][11:16] < '14:57')),
                    key=lambda q:q['quote_at'],default=None)
        if not quote:
            event['issue'] = '缺首次有效分钟'
            continue
        received = investment._instant(quote.get('collected_at'))
        times = investment._observed(quote,received) if received else None
        if not times or received.astimezone(ledger.BJ).strftime('%Y-%m-%dT%H:%M') != quote['quote_at'][:16]:
            event['issue'] = '首次报价或采集时刻待核'
            continue
        event.update(quote=quote,price_fen=quote['price_fen'])
        if (quote.get('suspended') is not False or quote.get('halted') or quote.get('limit_locked')
                or not quote.get('bid') or not quote.get('bid_qty') or not quote.get('limit_down')
                or quote['price_fen'] <= quote['limit_down'] or quote['bid'] < quote['limit_down']):
            event['issue'] = '首次盘口缺失、停牌或跌停，整组待核'
            continue
        half = holding['qty']//2
        if code.startswith(('sh68','bj')):
            event['reduce_qty'] = half if half >= (200 if code.startswith('sh68') else 100) else 0
        else:
            event['reduce_qty'] = half//100*100
        event['replacement'], event['cash_reason'] = _replacement(packet,research['reports'],samples,quote)
    return events, None


def _value(event, frames):
    if event.get('issue'):
        return dict(event=event,issue=event['issue'])
    tracked = {event['code']}
    if event['replacement']:
        tracked.add(event['replacement']['code'])
    days, blocked, gaps = [], set(), []
    for frame in frames:
        day = frame['day']
        blocked.update(tracked.intersection(frame['rights']))
        for code in tracked:
            if code in blocked:
                gaps.append(f'{day} {code} 权息待核')
            elif code in frame['suspended']:
                gaps.append(f'{day} {code} 停牌')
            elif code not in frame['closes']:
                gaps.append(f'{day} {code} 缺收盘价')
        days.append(dict(day=day,closes={c:p for c,p in frame['closes'].items()
                                        if c in tracked and c not in blocked and c not in frame['suspended']}))
    if event['code'] in frames[0]['rights']:
        return dict(event=event,issue='起点权息或股数待核')
    result = million_exits.evaluate(event,days)
    orders = result['strategies']['D']['daily'][0]['orders']
    route = '换股' if len(orders)>1 and orders[1]['qty'] else '留现金' if orders[0]['qty'] else '未卖出'
    reason = None
    if route=='留现金':
        reason = ('候选未成交，' + '、'.join(orders[1]['issues']) if len(orders)>1 else event.get('cash_reason'))
    elif route=='未卖出':
        reason = '、'.join(orders[0]['issues'])
    return dict(event=event,route=route,route_reason=reason,gaps=gaps,**result)


def _rights(book, history, day, closes, bases):
    # 逐股跳过缺档和停牌，用最近一笔可见收盘核对昨收基准。
    flags = {a['code'] for a in book['actions'] if a['day']==day}
    pending = set(closes)
    for key in sorted(book['marks'].keys() | history.keys(), reverse=True):
        if key >= day:
            continue
        for c in pending.copy():
            prior = history.get(key,{}).get(c) or book['marks'].get(key,{}).get(c)
            if prior:
                if prior != bases.get(c):
                    flags.add(c)
                pending.remove(c)
        if not pending:
            break
    return sorted(flags | {c for c in pending if not bases.get(c)})


def settle(book, now):
    """先保存当日可见的原始快照，再按交易日序号复算各组，不向主账回写。"""
    day = str(now.date())
    if now.hour < 15 or not exchange_calendar.is_session(now.date()):
        return
    if not book['days'] or book['days'][-1]['day'] != day:
        raise ValueError('当日日结尚未完成')
    folder = paths.DATA/'research'/'million-exits'
    target = folder/f'{day}.json'
    sessions = [r['day'] for r in book['days'] if r['session']][-61:]
    frames, history = [], {}
    for key in sessions:
        p = folder/f'{key}.json'
        if p.is_file():
            frame = json.loads(p.read_bytes())
            frames.append(frame)
            history[key] = frame['closes']
        elif key != day:
            # 缺档日也可能正好除权。账本只用于查权息，不补研究收益。
            rights = _rights(book,history,key,book['marks'].get(key,{}),book['bases'].get(key,{}))
            frames.append(dict(day=key,events=[],closes={},suspended=[],rights=rights,issue='缺日结研究'))
    if not target.is_file():
        events, issue = _register(day,paths.DATA/'ai_million')
        frame = dict(day=day,version='exit-v1',events=events,issue=issue,closes={},
                     suspended=book['days'][-1]['suspended'],rights=[])
        frames.append(frame)
        codes = {c for f in frames for e in f['events'] if not e.get('issue')
                 for c in (e['code'],(e.get('replacement') or {}).get('code')) if c}
        bases = dict(book['bases'].get(day,{}))
        if codes:
            saved = {c:v for c,v in book['marks'].get(day,{}).items() if c in codes}
            frame['closes'] = ledger._marks(now.date(),codes-set(frame['suspended']),saved,bases,online=False)
            frame['rights'] = _rights(book,history,day,frame['closes'],bases)
        ledger._save(target,frame)
    groups = [_value(event,frames[i:]) for i,f in enumerate(frames) for event in f['events']]
    isolated = sum(g['event']['model']=='隔离验证' for g in groups)
    result = dict(day=day,version='exit-v1',groups=groups,issue=frames[-1]['issue'],
                  isolated_samples=isolated, forward_samples=len(groups)-isolated)
    ledger._save(folder/'latest.json',result)
    lines = ['# 百万模拟账户退出对照', '', f'{day}　最近 61 个交易日内登记 {len(groups)} 个持仓样本。重叠持仓不独立。',
             f"前向登记 {result['forward_samples']} 个，隔离验证 {isolated} 个。登记含待核样本。",
             'A 持有，B 起点减半并向下取整，C 卖出可卖量，D 换股或留现金。仅作研究。',
             '以首个有效分钟市值为起点，按买一卖一及深度扣费。回撤按收盘计算。金额单位为元。未到期的周期留待更新。', '']
    if result['issue']:
        lines.append(result['issue'])
    for group in reversed(groups):
        event = group['event']
        lines.extend(['',f"## {event['day']} {event['code']}　{event['action']}　{event['model']}",''])
        if group.get('issue'):
            lines.append(group['issue'])
            continue
        reason = f"（{group['route_reason']}）" if group['route_reason'] else ''
        lines.append(f"D 组{group['route']}{reason}。" + '、'.join(group['gaps']))
        for order in group['strategies']['D']['daily'][0]['orders']:
            lines.append(f"- {order['action']} {order['code']} 计划 {order['requested']} 股，成交 {order['qty']} 股，"
                         f"未成交 {order['requested']-order['qty']} 股，费用 {ledger._money(order['fee_fen'])} 元。")
        lines.extend(['','|方案|交易日|净盈亏|净收益率|最大回撤|利润回吐|卖早|避损|已付费用|',
                      '|---|---:|---:|---:|---:|---:|---:|---:|---:|'])
        for key, strategy in group['strategies'].items():
            if not strategy['applicable']:
                lines.append(f"|{key}|不适用|{strategy['reason']}|||||||")
                continue
            for row in [strategy['daily'][0],*strategy['horizons'].values()]:
                if row:
                    amounts = [ledger._money(row[k]) for k in ('giveback_fen','sold_early_fen','avoided_loss_fen','fees_fen')]
                    lines.append('|'.join(['',key,str(row['offset']),ledger._money(row['net_fen']),ledger._pct(row['net_return']),
                                           ledger._pct(row['max_drawdown']),*amounts,'']))
    daily._write_text('\n'.join(lines)+'\n',paths.REPORTS/'百万模拟退出对照.md')
    return result


def after_close(book, now):
    try:
        return settle(book,now)
    except Exception as exc:
        # 日结与交易回执已保存，研究故障单独报告。
        print(f'退出对照研究失败 {now.date()} {type(exc).__name__}: {exc}')
