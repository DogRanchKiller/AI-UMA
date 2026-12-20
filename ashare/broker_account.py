"""只读导入脱敏券商快照。金额单位为分，数量单位为股。"""
import json
import re
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from unicodedata import normalize

from . import board


_ERROR = '账户快照无效'
_FIELDS = {
    'snapshot': 'account asof cash available equity pnl permissions positions orders fills',
    'positions': 'code name qty sellable cost mark',
    'orders': 'id code side price qty status filled',
    'fills': 'id order_id qty price fee tax at',
}


def _require(condition):
    if not condition:
        raise ValueError(_ERROR)


def _fields(row, kind):
    _require(type(row) is dict and row.keys() == set(_FIELDS[kind].split()))


def _pattern(value, pattern):
    _require(type(value) is str and re.fullmatch(pattern, value, re.ASCII))


def _time(value):
    _pattern(value, r'\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?\+08:00')
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        pass
    raise ValueError(_ERROR)


def _integer(value, minimum=0):
    _require(type(value) is int and value >= minimum)


def _code(value, permissions):
    _pattern(value, r'(?:sh|sz)[0-9]{6}')
    _require(board.is_main(value) and value[:2] in permissions)


def _index(data, kind, key, validate):
    rows = data[kind]
    _require(type(rows) is list)
    unique = {}
    for row in rows:
        _fields(row, kind)
        validate(row)  # 先验类型再比对，避免把 True 或 1.0 当作整数 1 去重。
        previous = unique.setdefault(row[key], row.copy())
        _require(previous == row)
    return unique


def validate_snapshot(data: dict, now: datetime) -> dict:
    """核对单份快照并返回独立副本；相同代号的相同记录仅计一次。"""
    _fields(data, 'snapshot')
    _pattern(data['account'], r'acct-[A-Z]{1,8}')
    asof = _time(data['asof'])
    _require(isinstance(now, datetime) and now.utcoffset() is not None)
    _require(timedelta(0) <= now - asof <= timedelta(seconds=120))
    for field in ('cash', 'available', 'equity'):
        _integer(data[field])
    _require(data['available'] <= data['cash'] and type(data['pnl']) is int)
    permissions = data['permissions']
    _require(type(permissions) is list and all(p in ('sh', 'sz') for p in permissions))

    def position(row):
        _code(row['code'], permissions)
        name = row['name']
        _require(type(name) is str and name.isprintable() and board.tradable_name(normalize('NFKC', name)))
        for field in ('qty', 'cost', 'mark'):
            _integer(row[field], 1)
        _integer(row['sellable'])
        _require(row['sellable'] <= row['qty'])

    def order(row):
        _pattern(row['id'], r'O[0-9]{1,12}')
        _code(row['code'], permissions)
        _require(row['side'] in ('buy', 'sell'))
        qty, filled = row['qty'], row['filled']
        _integer(qty, 1)
        _integer(row['price'], 1)
        _integer(filled)
        _require(filled <= qty and (row['side'] == 'sell' or qty % 100 == 0))
        status = row['status']
        _require(type(status) is str and {
            'accepted': filled == 0, 'rejected': filled == 0, 'partial': 0 < filled < qty,
            'filled': filled == qty, 'cancelled': filled < qty, 'unknown': True,
        }.get(status, False))

    positions = _index(data, 'positions', 'code', position)
    market_value = sum(p['qty'] * p['mark'] for p in positions.values())
    _require(data['equity'] == data['cash'] + market_value)
    orders = _index(data, 'orders', 'id', order)

    def fill(row):
        _pattern(row['id'], r'F[0-9]{1,12}')
        _pattern(row['order_id'], r'O[0-9]{1,12}')
        parent = orders.get(row['order_id'])
        _require(parent is not None)
        _integer(row['qty'], 1)
        _integer(row['price'], 1)
        _integer(row['fee'])
        _integer(row['tax'])
        _require(row['fee'] + row['tax'] <= row['qty'] * row['price'])
        if parent['side'] == 'buy':
            _require(row['tax'] == 0 and row['price'] <= parent['price'])
        else:
            _require(row['price'] >= parent['price'])
        _require(_time(row['at']) <= asof)

    fills = _index(data, 'fills', 'id', fill)
    executed = Counter()
    locked_shares = Counter()
    for row in fills.values():
        parent = orders[row['order_id']]
        executed[parent['id']] += row['qty']
        if parent['side'] == 'buy' and row['at'][:10] == data['asof'][:10]:
            locked_shares[parent['code']] += row['qty']

    reserved_cash = 0
    for row in orders.values():
        _require(executed[row['id']] == row['filled'])
        if row['status'] in ('accepted', 'partial'):
            remaining = row['qty'] - row['filled']
            if row['side'] == 'sell':
                locked_shares[row['code']] += remaining
            else:
                reserved_cash += remaining * row['price']
    _require(reserved_cash <= data['cash'] - data['available'])
    for code, locked in locked_shares.items():
        holding = positions.get(code)
        _require(holding is not None and locked <= holding['qty'] - holding['sellable'])

    return {**data, 'permissions': list(dict.fromkeys(permissions)), 'positions': list(positions.values()),
            'orders': list(orders.values()), 'fills': list(fills.values())}


def _object(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


class ExportFileAdapter:
    def __init__(self, path):
        self.path = path

    def _read(self):
        try:
            text = Path(self.path).read_text(encoding='utf-8-sig')
            return json.loads(text, object_pairs_hook=_object)
        except (OSError, TypeError, ValueError, RecursionError):
            pass
        raise ValueError(_ERROR)

    def snapshot(self, now: datetime) -> dict:
        return validate_snapshot(self._read(), now)


class ReadbackAdapter(ExportFileAdapter):
    """核对脱敏后的四份同批全量查询。查询成功和总条数须由采集端独立确认。"""

    def snapshot(self, now: datetime) -> dict:
        batch = self._read()
        parts = ('cash', 'positions', 'orders', 'fills')
        _require(type(batch) is dict and batch.keys() == set(parts))
        data = {}
        for part in parts:
            result = batch[part]
            _require(type(result) is dict and result.keys() == {
                'account', 'asof', 'ok', 'complete', 'total', 'rows'})
            _require(result['ok'] is True and result['complete'] is True)
            rows = result['rows']
            _integer(result['total'])
            _require(type(rows) is list and len(rows) == result['total'])
            if part == 'cash':
                _require(len(rows) == 1 and type(rows[0]) is dict and rows[0].keys() == {
                    'cash', 'available', 'equity', 'pnl', 'permissions'})
                data = dict(rows[0], account=result['account'], asof=result['asof'])
            else:
                _require(result['account'] == data['account'] and result['asof'] == data['asof'])
                data[part] = rows
        snapshot = validate_snapshot(data, now)
        for part in parts[1:]:
            _require(len(snapshot[part]) == batch[part]['total'])
        _require(all(f['at'][:10] == snapshot['asof'][:10] for f in snapshot['fills']))
        return snapshot
