"""百万模拟退出对照。只读事前事件和逐日快照，不访问账户、行情或文件。"""
from datetime import date, datetime

from . import ai_million, decision_auto, exchange_calendar


HORIZONS = (1, 3, 5, 10, 20, 60)


def _sessions(start, days):
    previous = None
    for row in days:
        day = date.fromisoformat(row['day'])
        if previous is None:
            if row['day'] != start:
                raise ValueError('首日须为退出复核日')
        elif day <= previous:
            raise ValueError('交易日须严格递增')
        if exchange_calendar.is_session(day) is not True:
            raise ValueError(f'{day} 不是已核实的交易日')
        if previous is not None:
            gap = exchange_calendar.next_session(previous)
            while gap and gap < day:
                yield dict(day=gap.isoformat(), missing_day=True)
                gap = exchange_calendar.next_session(gap)
            if gap is None:
                raise ValueError('交易日历未覆盖观察区间')
        yield row
        previous = day
    if previous is None:
        raise ValueError('缺退出复核日')


def _size(code, cap, sellable):
    """按盘口上限取最大合法股数。卖出可一次带走零股，买入时 sellable 为 None。"""
    if code.startswith(('sh68', 'bj')):
        return cap if cap >= (200 if code.startswith('sh68') else 100) or cap == sellable else 0
    odd = sellable % 100 if sellable else 0
    return cap // 100 * 100 + (odd if cap % 100 >= odd else 0)


def _order(day, code, quote, requested, *, held=0, sellable=None, cash=0, reference=None, sale_at=None):
    sell = sellable is not None
    side = 'bid' if sell else 'ask'
    trade = dict(code=code, action='卖出' if sell else '买入', requested=requested,
                 qty=0, fee_fen=0, price_fen=None)
    if sell and not sellable:
        return dict(trade, issues=['T+1 无可卖量'])
    if not quote:
        return dict(trade, issues=['缺盘口'])
    try:
        stamp = datetime.fromisoformat(quote['quote_at'])
    except (KeyError, ValueError, TypeError):
        return dict(trade, issues=['缺有效盘口时刻'])
    if stamp.tzinfo is None or stamp.astimezone(ai_million.BJ).date().isoformat() != day:
        return dict(trade, issues=['盘口日期或时区不符'])
    trade['quote_at'] = stamp.astimezone(ai_million.BJ).isoformat()
    if sale_at and (trade['quote_at'][:16] != sale_at[:16] or stamp > datetime.fromisoformat(sale_at)):
        return dict(trade, issues=['替代品盘口须在卖出当分钟且不晚于卖出时刻'])
    last = quote.get('price_fen', reference)
    if quote.get('code', code) != code or (reference is not None and last != reference):
        return dict(trade, issues=['盘口与复核标的不符或价格不一致'])
    price, depth = quote.get(side), quote.get(side + '_qty')
    if any(type(n) is not int or n <= 0 for n in (last, price, depth)):
        return dict(trade, issues=['缺现价或无有效对手盘'])
    cap = min(requested, depth, sellable) if sell else ai_million._affordable(cash, price, min(requested, depth))
    qty = _size(code, cap, sellable)
    if not qty:
        return dict(trade, issues=['数量、深度或含费资金不足一个合法交易单位'])
    row = dict(code=code, finish=trade['quote_at'], action=trade['action'], price_fen=last, market=quote)
    check = ai_million._liquidity(row, qty, sellable or 0, held)
    if check['status'] != '盘口可覆盖':
        return dict(trade, issues=check['issues'] + check['unknown'])
    fee = decision_auto.fees(price * qty, sell)
    if sell and price * qty + cash < fee:
        return dict(trade, issues=['卖出款与现金不足以支付费用'])
    return dict(trade, qty=qty, price_fen=price, fee_fen=fee, issues=[])


def _simulate(strategy, event, sessions, initial):
    code, held = event['code'], event['qty']
    sellable = event['sellable']
    requested = event.get('reduce_qty', 0) if strategy == 'B' else sellable
    if strategy == 'B' and not requested:
        return dict(applicable=False, reason='可卖量不足拆分', daily=[],
                    horizons={str(n): None for n in HORIZONS})
    replacement = event.get('replacement') if strategy == 'D' else None
    cash = fees = bought = 0
    orders, daily = [], []
    if strategy != 'A':
        sale = _order(event['day'], code, event.get('quote'), requested, held=held, sellable=sellable,
                      reference=event['price_fen'])
        orders.append(sale)
        if sale['qty']:
            held -= sale['qty']
            sellable -= sale['qty']
            fees = sale['fee_fen']
            cash = sale['qty'] * sale['price_fen'] - fees
            if replacement:
                buy = _order(event['day'], replacement['code'], replacement.get('quote'), replacement['qty'],
                             cash=cash, reference=replacement['price_fen'], sale_at=sale['quote_at'])
                orders.append(buy)
                bought = buy['qty']
                if bought:
                    cash -= bought * buy['price_fen'] + buy['fee_fen']
                    fees += buy['fee_fen']

    positions = {code: held} if held else {}
    if bought:
        positions[replacement['code']] = bought
    peak, drawdown, complete = initial, 0.0, True
    for offset, row in enumerate(sessions):
        day, closes = row['day'], row.get('closes') or {}
        missing = [c for c in positions if type(closes.get(c)) is not int or closes[c] <= 0]
        equity = net = giveback = exit_fee = None
        if missing:
            complete = False
        else:
            equity = cash + sum(q * closes[c] for c, q in positions.items())
            exit_fee = sum(decision_auto.fees(q * closes[c], True) for c, q in positions.items())
            net = equity - initial
            if complete:
                peak = max(peak, equity)
                drawdown = max(drawdown, (peak - equity) / peak)
                giveback = peak - max(initial, equity)

        # 同期 A 的净值为原股全量收盘市值。差额含已付费用和换股损益。
        close = closes.get(code)
        valid = type(close) is int and close > 0
        diff = equity - close * event['qty'] if valid and equity is not None else None
        daily.append(dict(day=day, offset=offset, missing_day=row.get('missing_day', False),
                          orders=[] if offset else orders, positions=positions.copy(), sellable=held if offset else sellable,
                          replacement_sellable=bought if offset else 0, cash_fen=cash, fees_fen=fees,
                          estimated_exit_fee_fen=exit_fee,
                          missing_closes=missing, missing_original_close=not valid, path_complete=complete,
                          equity_fen=equity, net_fen=net, net_return=net / initial if net is not None else None,
                          max_drawdown=drawdown if complete else None, giveback_fen=giveback,
                          sold_early_fen=max(0, -diff) if diff is not None else None,
                          avoided_loss_fen=max(0, diff) if diff is not None else None, vs_hold_fen=diff))
    return dict(applicable=True, daily=daily, horizons={str(n): daily[n] if n < len(daily) else None for n in HORIZONS})


def evaluate(event, days):
    """按复核时原股市值独立起算，返回 strategies[A-D].daily 和 horizons['1'…'60']。

    日期为交易所当地日期。仅用 event 盘口交易一次，days 只提供交易日和收盘价。
    B 的 reduce_qty 由调用方按可卖量一半向下取交易单位，0 表示无法拆分。
    C/D 起点卖可卖量。期末按收盘市值估值，估算退出费单列，卖早与避损按同期净值对比 A。
    替代品须由调用方事前独立核准。价格、费用、金额用分，股数用股，收益率及
    正值最大回撤为小数。回吐仅计相对起点曾有的盈利，缺持仓收盘后路径指标留空。
    """
    qty, sellable, price = event['qty'], event['sellable'], event['price_fen']
    if (not ai_million.CODE.fullmatch(event['code']) or type(qty) is not int or qty <= 0
            or type(price) is not int or price <= 0 or type(sellable) is not int or not 0 <= sellable <= qty):
        raise ValueError('复核标的、持仓、可卖量或基准价无效')
    other = event.get('replacement')
    if other is not None and (not ai_million.CODE.fullmatch(other['code']) or other['code'] == event['code']
                              or any(type(other[k]) is not int or other[k] <= 0 for k in ('qty', 'price_fen'))):
        raise ValueError('替代品须为不同的 A 股，数量上限及价格须为正整数')
    sessions = list(_sessions(event['day'], days))
    if type(event.get('reduce_qty', 0)) is not int or event.get('reduce_qty', 0) < 0:
        raise ValueError('减仓量须为非负整数')
    initial = qty * price
    return dict(day=event['day'], code=event['code'], initial_fen=initial,
                strategies={s: _simulate(s, event, sessions, initial) for s in 'ABCD'})
