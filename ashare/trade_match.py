"""离线影子单一档预演。盘口不能证明真实成交，也不能恢复断线或冲突回报。"""

from copy import deepcopy
from datetime import datetime, time, timedelta

from . import exchange_calendar, trade_orders, trade_risk


_TICK = {'code', 'asof', 'bid', 'bid_qty', 'ask', 'ask_qty'}


def _continuous(at):
    clock = at.time()
    return time(9, 30) <= clock < time(11, 30) or time(13) <= clock < time(14, 57)


def _book_time(tick, order, now, created, previous):
    if type(tick) is not dict or tick.keys() != _TICK or tick['code'] != order['code']:
        raise ValueError('盘口字段或标的不符')
    for side in ('bid', 'ask'):
        price, qty = tick[side], tick[side + '_qty']
        if (type(qty) is not int or qty < 0
                or not (qty == 0 and price is None or qty > 0 and type(price) is int and price > 0)):
            raise ValueError('盘口价格与数量不符')
    if tick['bid_qty'] and tick['ask_qty'] and tick['bid'] >= tick['ask']:
        raise ValueError('连续竞价盘口锁定或倒挂')
    at = trade_orders._time(tick['asof'])
    if not (created.date() == at.date() == now.date() and previous < at <= now
            and now - at <= timedelta(seconds=60) and _continuous(at) and _continuous(now)):
        raise ValueError('盘口重复、乱序、过期或不在连续竞价时段')
    return at


def _fill(fills, price, qty, sell, at):
    # 佣金最低额和分项舍入均按整单累计，成交明细只记本次增量。
    gross = price * qty + sum(f['price'] * f['qty'] for f in fills)
    total_fee = trade_risk._fee(gross)
    fee = total_fee - sum(f['fee'] for f in fills)
    tax = trade_risk._fee(gross, sell) - total_fee - sum(f['tax'] for f in fills)
    if min(fee, tax) < 0 or fee + tax > price * qty:
        raise ValueError('费用与累计成交不符')
    used = {f['id'] for f in fills}
    fid = next(f'F{i}' for i in range(1, len(used) + 2) if f'F{i}' not in used)
    return dict(id=fid, price=price, qty=qty, fee=fee, tax=tax, at=at.isoformat())


def match(order: dict, tick: dict | None, now: datetime, *, cancel=False) -> dict:
    """用最新 Journal 影子单生成累计回执。调用方须先排除 Journal.report_error。

    正常回执取盘口时点，显式撤余不追加成交。到期优先，允许传 None 在
    休市或跨日后仅按时钟结束余单。调用方必须回写回执后才能处理下一档。
    """
    if (not isinstance(order, dict) or order.get('strategy') != 'shadow-v1'
            or order.get('status') not in ('submitted', 'accepted', 'partial')
            or order['status'] != order.get('confirmed_status')):
        raise ValueError('需要状态明确且未终结的影子委托')
    if type(cancel) is not bool or not isinstance(now, datetime) or now.utcoffset() != timedelta(hours=8):
        raise ValueError('撤余标志或本地时间无效')
    created = trade_orders._time(order['created_at'])
    previous = trade_orders._time(order['asof'])
    end = trade_orders._time(order['valid_until'])
    if not (created <= previous < now and trade_orders._time(order['updated_at']) <= now
            and created.date() == end.date() and exchange_calendar.is_session(created.date()) is True):
        raise ValueError('委托日期或回执时点无效')

    at = now if tick is None else _book_time(tick, order, now, created, previous)
    report = {k: order[k] for k in ('id', 'code', 'side', 'price', 'qty', 'filled')}
    fills = deepcopy(order['fills'])
    if now >= end:
        return dict(report, status='expired', asof=now.isoformat(), fills=fills)
    if tick is None:
        raise ValueError('尚未到期，需要新盘口')
    if cancel:
        return dict(report, status='cancelled', asof=at.isoformat(), fills=fills)

    sell = order['side'] == 'sell'
    side = 'bid' if sell else 'ask'
    price = tick[side]
    if price is not None and (price >= order['price'] if sell else price <= order['price']):
        qty = min(order['remaining'], tick[side + '_qty'])
        fills.append(_fill(fills, price, qty, sell, at))
        report['filled'] += qty
    status = 'filled' if report['filled'] == order['qty'] else 'partial' if fills else 'accepted'
    return dict(report, status=status, asof=at.isoformat(), fills=fills)
