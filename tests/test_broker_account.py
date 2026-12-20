import json
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest

from ashare.broker_account import ExportFileAdapter, validate_snapshot


STAMP = '2026-12-18T10:30:00+08:00'
NOW = datetime.fromisoformat(STAMP)
ERROR = '^账户快照无效$'


@pytest.fixture
def data():
    return {
        'account': 'acct-TEST', 'asof': STAMP, 'cash': 200000, 'available': 100000,
        'equity': 500000, 'pnl': -120, 'permissions': ['sh', 'sz'],
        'positions': [dict(code='sh600001', name='样本甲', qty=300, sellable=200, cost=980, mark=1000)],
        'orders': [dict(id='O1', code='sh600001', side='buy', price=1000, qty=200,
                        status='partial', filled=100)],
        'fills': [dict(id='F1', order_id='O1', qty=100, price=990, fee=500, tax=0, at=STAMP)],
    }


def test_file_roundtrip_deduplicates_without_mutating(data, tmp_path):
    original = deepcopy(data)
    for key in ('permissions', 'positions', 'orders', 'fills'):
        data[key].append(deepcopy(data[key][0]))
    assert validate_snapshot(data, NOW) == original
    assert len(data['fills']) == 2
    path = tmp_path / 'sample.json'
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8-sig')
    assert ExportFileAdapter(path).snapshot(NOW.astimezone(timezone.utc)) == original


def test_empty_account_and_freshness_boundary(data):
    data.update(positions=[], orders=[], fills=[], cash=0, available=0, equity=0, pnl=0, permissions=[])
    assert validate_snapshot(data, NOW + timedelta(seconds=120)) == data
    for now in (NOW - timedelta(microseconds=1), NOW + timedelta(seconds=120, microseconds=1),
                NOW.replace(tzinfo=None), None):
        with pytest.raises(ValueError, match=ERROR):
            validate_snapshot(data, now)


@pytest.mark.parametrize(('section', 'field', 'bad'), [
    ('', 'account', 'acct-TEST9'), ('', 'account', 'acct-ABCDEFGHI'), ('', 'account', 'acct-'),
    ('', 'cash', True), ('', 'available', 200001), ('', 'available', 100001), ('', 'cash', -1),
    ('', 'equity', 499999), ('', 'pnl', '-120'), ('', 'permissions', ['sh', []]),
    ('', 'permissions', ['sz']), ('', 'orders', {}), ('', 'fills', [None]), ('', 'positions', None),
    ('', 'asof', '2026-12-18T02:30:00Z'), ('', 'asof', '2026-13-18T10:30:00+08:00'),
    ('positions', 'name', '*ＳＴ样本'), ('positions', 'name', '  '), ('positions', 'code', 'sz300001'),
    ('positions', 'code', 'sh６００００１'), ('positions', 'qty', 0), ('positions', 'sellable', 201),
    ('positions', 'sellable', -1), ('positions', 'cost', False), ('positions', 'mark', 0),
    ('orders', 'id', 'O1234567890123'), ('orders', 'side', 'other'), ('orders', 'price', 0),
    ('orders', 'qty', 101), ('orders', 'filled', 201), ('orders', 'status', []),
    ('orders', 'status', 'filled'), ('orders', 'status', 'accepted'), ('orders', 'status', 'rejected'),
    ('fills', 'id', 'F１'), ('fills', 'order_id', 'O2'), ('fills', 'price', 1001),
    ('fills', 'tax', 1), ('fills', 'fee', -1), ('fills', 'fee', 99001), ('fills', 'fee', 0.5),
    ('fills', 'qty', 99), ('fills', 'qty', 0), ('fills', 'at', '2026-12-18T10:30:01+08:00'),
])
def test_invalid_field(data, section, field, bad):
    (data[section][0] if section else data)[field] = bad
    with pytest.raises(ValueError, match=ERROR):
        validate_snapshot(data, NOW)


@pytest.mark.parametrize('section', ['', 'positions', 'orders', 'fills'])
@pytest.mark.parametrize('extra', [True, False])
def test_exact_keys(data, section, extra):
    row = data[section][0] if section else data
    if extra:
        row['unexpected'] = 'private'
    else:
        row.pop(next(iter(row)))
    with pytest.raises(ValueError, match=ERROR):
        validate_snapshot(data, NOW)


@pytest.mark.parametrize(('section', 'changes'), [
    ('orders', {'status': 'unknown'}), ('positions', {'cost': 981}),
    ('fills', {'fee': 501}), ('fills', {'fee': 500.0}),
])
def test_conflicting_duplicates(data, section, changes):
    data[section].append({**data[section][0], **changes})
    with pytest.raises(ValueError, match=ERROR):
        validate_snapshot(data, NOW)


@pytest.mark.parametrize('status', ['cancelled', 'unknown', 'filled'])
def test_final_state_retains_known_fills(data, status):
    data['orders'][0].update(status=status, qty=100 if status == 'filled' else 200)
    data['available'] = data['cash']
    assert validate_snapshot(data, NOW) == data
    data['fills'].clear()
    with pytest.raises(ValueError, match=ERROR):
        validate_snapshot(data, NOW)


def test_sell_reservation_and_t_plus_one_accumulate(data):
    data['orders'].append(dict(id='O2', code='sh600001', side='sell', price=1010, qty=120,
                               status='partial', filled=20))
    data['fills'].append(dict(id='F2', order_id='O2', price=1020, qty=20, fee=5, tax=10, at=STAMP))
    data['positions'][0]['sellable'] = 100
    assert validate_snapshot(data, NOW) == data
    data['positions'][0]['sellable'] = 101
    with pytest.raises(ValueError, match=ERROR):
        validate_snapshot(data, NOW)
    data['fills'][0]['at'] = '2026-12-17T15:00:00+08:00'
    assert validate_snapshot(data, NOW) == data
    data['fills'][1]['price'] = 1000
    with pytest.raises(ValueError, match=ERROR):
        validate_snapshot(data, NOW)


def test_sold_out_position(data):
    data.update(positions=[], equity=data['cash'])
    data['orders'][0].update(side='sell', status='filled', qty=100)
    data['fills'][0].update(price=1000, tax=50)
    assert validate_snapshot(data, NOW) == data
    data['orders'][0].update(status='partial', qty=200)
    with pytest.raises(ValueError, match=ERROR):
        validate_snapshot(data, NOW)


@pytest.mark.parametrize('damage', ['top', 'nested', 'syntax', 'encoding', 'missing'])
def test_file_errors_hide_path_and_payload(data, tmp_path, damage):
    path = tmp_path / 'private-path.json'
    text = json.dumps(data)
    if damage == 'top':
        text = text.replace('"cash":', '"cash": 200000, "cash":')
    elif damage == 'nested':
        text = text.replace('"fee":', '"fee": 500, "fee":')
    elif damage == 'syntax':
        text = 'private-value'
    if damage != 'missing':
        path.write_bytes(b'\xff' if damage == 'encoding' else text.encode())
    with pytest.raises(ValueError, match=ERROR) as error:
        ExportFileAdapter(path).snapshot(NOW)
    assert error.value.__context__ is None
