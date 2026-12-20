"""离线影子限价校验。policy 由受信调用方提供，金额、单价均为整数分。"""
import re
from datetime import datetime, time, timedelta
from unicodedata import normalize

from . import board, exchange_calendar

_PLAN = {'code', 'side', 'price', 'qty', 'stop', 'valid_from', 'valid_until', 'strategy'}
_QUOTE = {'code', 'name', 'asof', 'prev', 'last', 'tradable', 'flow_ok', 'conflict'}
_POLICY = {'max_order', 'max_stock', 'max_exposure', 'max_loss', 'max_day_loss',
           'min_cash', 'max_positions', 'max_orders', 'max_sell_qty'}
_STAMP = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?\+08:00')


def _timestamp(value):
    if type(value) is not str or not _STAMP.fullmatch(value):
        raise ValueError
    return datetime.fromisoformat(value)


def _valid_fields(plan, quote, policy):
    if any(type(data) is not dict or data.keys() != fields
           for data, fields in ((plan, _PLAN), (quote, _QUOTE), (policy, _POLICY))):
        return False
    code = plan['code']
    return (type(code) is str and code.isascii() and board.is_main(code)
            and type(quote['code']) is str and quote['code'] == code
            and plan['strategy'] == 'shadow-v1' and plan['side'] in ('buy', 'sell')
            and type(quote['name']) is str and quote['name'].isprintable()
            and board.tradable_name(normalize('NFKC', quote['name']))
            and all(type(quote[k]) is bool for k in ('tradable', 'flow_ok', 'conflict'))
            and all(type(n) is int and n > 0 for n in
                    (plan['qty'], plan['price'], quote['prev'], quote['last']))
            and type(plan['stop']) is int and plan['stop'] >= 0
            and all(type(n) is int and n >= 0 for n in policy.values()))


def _valid_time(plan, snapshot, quote, now):
    if not isinstance(now, datetime) or now.utcoffset() != timedelta(hours=8):
        return False
    start, end = _timestamp(plan['valid_from']), _timestamp(plan['valid_until'])
    account_at, quote_at = _timestamp(snapshot['asof']), _timestamp(quote['asof'])
    clock = now.time()
    return (all(t.date() == now.date() for t in (start, end, account_at, quote_at))
            and start <= now <= end
            and timedelta() <= now - account_at <= timedelta(seconds=120)
            and timedelta() <= now - quote_at <= timedelta(seconds=60)
            and exchange_calendar.is_session(now.date()) is True
            and (time(9, 30) <= clock < time(11, 30) or time(13) <= clock < time(14, 57)))


def _fee(gross, sell=False):
    # 佣金万 2.5（最低五元）、过户费十万一、卖出印花税万五，分项四舍五入。
    commission = max(500, (gross + 2000) // 4000)
    transfer = (gross + 50000) // 100000
    return commission + transfer + ((gross + 1000) // 2000 if sell else 0)


def sold_cost(total, held, sold):
    """按股数分摊含费总成本，尾差留在剩余持仓，清仓时全部结清。"""
    return (total * sold + held // 2) // held


def _reject(reason):
    return {'allowed': False, 'reasons': [reason], 'gross': 0, 'fee': 0}


def _sale_allowed(code, qty, position, snapshot, policy, today):
    if not position or qty > min(position['sellable'], policy['max_sell_qty']):
        return False
    buys = {o['id'] for o in snapshot['orders'] if o['code'] == code and o['side'] == 'buy'}
    bought_today = sum(f['qty'] for f in snapshot['fills'] if f['order_id'] in buys
                       and _timestamp(f['at']).date() == today)
    return qty <= position['qty'] - bought_today


def check_plan(plan, snapshot, quote, policy, now: datetime) -> dict:
    """接收已验证的账户快照。拒绝时只返回固定原因和零金额。"""
    try:
        if not _valid_fields(plan, quote, policy):
            return _reject('计划、行情或策略字段无效')
        if not _valid_time(plan, snapshot, quote, now):
            return _reject('不在有效交易时段或数据已过期')
        code, price, qty = plan['code'], plan['price'], plan['qty']
        if code[:2] not in snapshot['permissions'] or not quote['tradable'] or quote['conflict']:
            return _reject('市场权限或行情状态不允许交易')
        if any(o['status'] not in ('filled', 'cancelled', 'rejected') for o in snapshot['orders']):
            return _reject('存在未终结或状态不明的订单')
        if len(snapshot['orders']) >= policy['max_orders']:
            return _reject('超过当日委托数上限')
        prev = quote['prev']
        low, high = (prev * 9 + 5) // 10, (prev * 11 + 5) // 10
        if not (low <= price <= high and low <= quote['last'] <= high):
            return _reject('价格超出涨跌停范围')
        sell = plan['side'] == 'sell'
        gross = price * qty
        fee = _fee(gross, sell)
        if gross > policy['max_order']:
            return _reject('超过单笔金额上限')
        held = {p['code']: p for p in snapshot['positions'] if p['qty'] > 0}
        if qty % 100 and not (sell and code in held and qty == held[code]['qty']):
            return _reject('零股只允许一次清仓')
        if sell:
            if not _sale_allowed(code, qty, held.get(code), snapshot, policy, now.date()):
                return _reject('超过当日可卖数量')
        else:
            if not quote['flow_ok'] or code in held or snapshot['pnl'] <= -policy['max_day_loss']:
                return _reject('资金条件、已有持仓或当日亏损限制开仓')
            stop = plan['stop']
            if not 0 < stop < price or (price - stop) * qty + fee + _fee(stop * qty, True) > policy['max_loss']:
                return _reject('止损价或含费止损预算不符')
            exposure = sum(p['mark'] * p['qty'] for p in held.values())
            if (len(held) >= policy['max_positions'] or gross > policy['max_stock']
                    or exposure + gross > policy['max_exposure']):
                return _reject('超过持仓数量或金额上限')
            if min(snapshot['cash'], snapshot['available']) - gross - fee < policy['min_cash']:
                return _reject('扣费后可用资金不足')
        return {'allowed': True, 'reasons': [], 'gross': gross, 'fee': fee}
    except (KeyError, TypeError, ValueError, OverflowError):
        return _reject('输入无效')
