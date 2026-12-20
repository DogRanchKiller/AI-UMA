"""影子限价单的累计回执状态机。订单及回执均可直接序列化为 JSON。"""

from copy import deepcopy
from datetime import datetime, timedelta
import re


_PLAN = {'code', 'side', 'price', 'qty', 'stop', 'valid_from', 'valid_until', 'strategy'}
_IDENTITY = ('id', 'code', 'side', 'price', 'qty')
_REPORT = {*_IDENTITY, 'status', 'filled', 'fills', 'asof'}
_FILL = {'id', 'qty', 'price', 'fee', 'tax', 'at'}
_FINAL = {'filled', 'cancelled', 'rejected', 'expired'}
_STATUSES = _FINAL | {'accepted', 'partial', 'unknown'}
_LOCAL = timedelta(hours=8)


def _require(condition):
    if not condition:
        raise ValueError('影子订单数据无效')


def _time(value):
    _require(isinstance(value, str) and re.fullmatch(
        r'[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?\+08:00', value
    ))
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        raise ValueError('影子订单数据无效') from None


def _integer(value, minimum):
    return type(value) is int and value >= minimum


def create_order(plan: dict, order_id: str, now: datetime) -> dict:
    _require(isinstance(plan, dict) and _PLAN <= plan.keys())
    _require(isinstance(order_id, str) and re.fullmatch(r'S[0-9]+', order_id))
    _require(isinstance(now, datetime) and now.utcoffset() == _LOCAL)
    _require(plan['side'] in ('buy', 'sell') and isinstance(plan['code'], str) and plan['code'])
    _require(_integer(plan['price'], 1) and _integer(plan['qty'], 1) and _integer(plan['stop'], 0))
    _require(_time(plan['valid_from']) <= now <= _time(plan['valid_until']))
    stamp = now.isoformat()
    return {
        **{key: deepcopy(plan[key]) for key in _PLAN}, 'id': order_id, 'status': 'submitted',
        'filled': 0, 'fills': [], 'remaining': plan['qty'], 'created_at': stamp,
        'updated_at': stamp, 'asof': stamp, 'confirmed_status': 'submitted', 'confirmed_asof': stamp,
    }


def _check_fills(order, report, asof):
    fills = report['fills']
    _require(isinstance(fills, list) and _integer(report['filled'], 0))
    previous_time = max(_time(order['created_at']), _time(order['valid_from']))
    latest = min(asof, _time(order['valid_until']))
    seen = set()
    total = 0
    for index, fill in enumerate(fills):
        _require(isinstance(fill, dict) and fill.keys() == _FILL)
        fid = fill['id']
        _require(isinstance(fid, str) and re.fullmatch(r'F[0-9]{1,12}', fid) and fid not in seen)
        seen.add(fid)
        _require(_integer(fill['qty'], 1) and _integer(fill['price'], 1))
        _require(_integer(fill['fee'], 0) and _integer(fill['tax'], 0))
        _require(fill['fee'] + fill['tax'] <= fill['qty'] * fill['price'])
        if order['side'] == 'buy':
            _require(fill['price'] <= order['price'] and fill['tax'] == 0)
        else:
            _require(fill['price'] >= order['price'])
        at = _time(fill['at'])
        if index == len(order['fills']):
            previous_time = max(previous_time, _time(order['confirmed_asof']))
        _require(previous_time <= at <= latest)
        previous_time = at
        total += fill['qty']
    _require(fills[:len(order['fills'])] == order['fills'])
    _require(total == report['filled'] and total <= order['qty'])


def _check_status(order, status, filled):
    previous = order['confirmed_status']
    if previous in _FINAL:
        _require(status == previous and filled == order['filled'])
    if status == 'unknown':
        # 未知只标记回读状态，不确认新成交。恢复时仍以最后可靠状态为准。
        _require(filled == order['filled'])
    elif status in ('accepted', 'rejected'):
        _require(filled == 0)
        if status == 'rejected':
            _require(previous in ('submitted', 'rejected'))
    elif status == 'partial':
        _require(0 < filled < order['qty'])
    elif status == 'filled':
        _require(filled == order['qty'])
    else:  # cancelled / expired 可带部分成交
        _require(filled < order['qty'])


def apply_report(order: dict, report: dict, now: datetime) -> dict:
    """应用一次累计快照；asof 是回执时刻，updated_at 是本次状态写入时刻。"""
    _require(isinstance(report, dict) and report.keys() == _REPORT)
    _require(_integer(report['price'], 1) and _integer(report['qty'], 1))
    _require(all(report[key] == order[key] for key in _IDENTITY))
    status = report['status']
    _require(isinstance(status, str) and status in _STATUSES)
    _require(isinstance(now, datetime) and now.utcoffset() == _LOCAL)
    asof = _time(report['asof'])
    _require(_time(order['asof']) <= asof <= now and _time(order['updated_at']) <= now)
    if status == 'expired':
        _require(asof >= _time(order['valid_until']))
    _check_fills(order, report, asof)
    _check_status(order, status, report['filled'])

    result = deepcopy(order)
    if status == order['status'] and asof == _time(order['asof']) and report['fills'] == order['fills']:
        return result
    result.update(status=status, asof=asof.isoformat(), updated_at=now.isoformat(),
                  filled=report['filled'], fills=deepcopy(report['fills']),
                  remaining=order['qty'] - report['filled'])
    if status != 'unknown':
        result['confirmed_status'] = status
        result['confirmed_asof'] = result['asof']
    return result
