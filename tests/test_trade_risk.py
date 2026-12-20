from datetime import datetime, timedelta

import pytest

from ashare.trade_risk import check_plan


@pytest.fixture
def case():
    now = datetime.fromisoformat('2026-12-18T10:00:00+08:00')
    plan = dict(code='sh600001', side='buy', price=1000, qty=100, stop=950,
                valid_from=now.isoformat(), valid_until=now.isoformat(), strategy='shadow-v1')
    snapshot = dict(account='synthetic', asof=(now - timedelta(seconds=120)).isoformat(),
                    cash=200000, available=200000, equity=200000, pnl=0,
                    permissions=['sh'], positions=[], orders=[], fills=[])
    quote = dict(code=plan['code'], name='样本甲', asof=(now - timedelta(seconds=60)).isoformat(),
                 prev=1000, last=1000, tradable=True, flow_ok=True, conflict=False)
    policy = dict(max_order=100000, max_stock=100000, max_exposure=100000, max_loss=6050,
                  max_day_loss=2000, min_cash=99499, max_positions=1, max_orders=3, max_sell_qty=100)
    return plan, snapshot, quote, policy, now


def denied(case):
    result = check_plan(*case)
    assert result.keys() == {'allowed', 'reasons', 'gross', 'fee'}
    assert result['allowed'] is False and result['gross'] == result['fee'] == 0
    assert type(result['reasons']) is list and result['reasons']
    assert all(type(reason) is str and 'private-marker' not in reason for reason in result['reasons'])


def test_buy_exact_cash_fees_exposure_and_loss(case):
    assert check_plan(*case) == dict(allowed=True, reasons=[], gross=100000, fee=501)


@pytest.mark.parametrize('index,key,value', [
    (0, 'strategy', 'private-marker'), (0, 'qty', True), (0, 'qty', 101), (0, 'side', 'market'),
    (0, 'price', 899), (0, 'price', 1101), (0, 'stop', 1000), (0, 'stop', 0), (0, 'price', 1000.0),
    (0, 'max_order', 999999), (2, 'extra', 'private-marker'), (3, 'override', 'private-marker'),
    (2, 'code', 'sz000002'), (2, 'last', 1101), (2, 'tradable', False), (2, 'tradable', 1),
    (2, 'conflict', True), (2, 'flow_ok', False), (2, 'name', '*ST样本'), (2, 'name', 'N样本'),
    (2, 'name', '＊ＳＴ样本'), (0, 'valid_from', '2026-12-18T10:00+08:00'),
    (2, 'name', '退市样本'), (1, 'permissions', ['sz']), (1, 'pnl', -2000), (1, 'cash', 199999),
    (1, 'available', 199999), (3, 'max_loss', 6049), (3, 'min_cash', 99500),
    (3, 'max_order', 99999), (3, 'max_stock', 99999), (3, 'max_exposure', 99999),
    (3, 'max_positions', 0), (3, 'max_orders', 0), (3, 'max_loss', '6050'),
    (3, 'max_positions', True), (3, 'min_cash', -1), (0, 'valid_from', 'private-marker'),
    (0, 'valid_from', '2026-12-17T10:00:00+08:00'), (0, 'valid_until', '2026-12-19T10:00:00+08:00'),
    (0, 'valid_until', '2026-12-18T09:59:59+08:00'), (1, 'asof', '2026-12-18T09:57:59+08:00'),
    (2, 'asof', '2026-12-18T09:58:59+08:00'), (2, 'asof', '2026-12-18T10:00:01+08:00'),
    (2, 'asof', '2026-12-18T02:00:00Z'),
])
def test_reject_invalid_or_over_limit(case, index, key, value):
    case[index][key] = value
    denied(case)


@pytest.mark.parametrize('index,key', [(0, 'strategy'), (1, 'asof'), (2, 'conflict'), (3, 'max_orders')])
def test_missing_field(case, index, key):
    del case[index][key]
    denied(case)


@pytest.mark.parametrize('code', ['sz300001', 'sh688001', 'bj830001', '600001', 'sh６００００１'])
def test_board(case, code):
    case[0]['code'] = case[2]['code'] = code
    denied(case)


@pytest.mark.parametrize('stamp,allowed', [
    ('2026-12-18T09:29:59', False), ('2026-12-18T09:30:00', True),
    ('2026-12-18T11:30:00', False), ('2026-12-18T13:00:00', True),
    ('2026-12-18T14:56:59', True), ('2026-12-18T14:57:00', False),
    ('2026-12-19T10:00:00', False), ('2026-10-01T10:00:00', False),
    ('2024-12-18T10:00:00', False),
])
def test_session(case, stamp, allowed):
    stamp += '+08:00'
    case[0].update(valid_from=stamp, valid_until=stamp)
    case[1]['asof'] = case[2]['asof'] = stamp
    assert check_plan(*case[:4], datetime.fromisoformat(stamp))['allowed'] is allowed


@pytest.mark.parametrize('status,allowed', [('accepted', False), ('partial', False), ('unknown', False),
                                          ('private-marker', False), ('filled', True),
                                          ('cancelled', True), ('rejected', True)])
def test_existing_order_any_symbol(case, status, allowed):
    case[1]['orders'] = [dict(id='O1', code='sz000002', side='buy', price=100, qty=100,
                              status=status, filled=100 if status == 'filled' else 0)]
    assert check_plan(*case)['allowed'] is allowed
    case[3]['max_orders'] = 1
    denied(case)


def test_add_and_other_stock_exposure(case):
    position = dict(code=case[0]['code'], name='样本甲', qty=100, sellable=100, cost=998, mark=1000)
    case[1]['positions'] = [position]
    case[3].update(max_positions=2, max_exposure=200000)
    denied(case)
    position['code'] = 'sh600002'
    assert check_plan(*case)['allowed']
    case[3]['max_exposure'] -= 1
    denied(case)


def test_sale_only_overnight_shares_with_sell_cap(case):
    plan, snapshot, quote, policy, now = case
    plan['side'] = 'sell'
    quote['flow_ok'] = False
    snapshot['pnl'] = -2000
    position = dict(code=plan['code'], name='样本甲', qty=200, sellable=200, cost=980, mark=1000)
    snapshot['positions'] = [position]
    snapshot['orders'] = [dict(id='O1', code=plan['code'], side='buy', price=1000, qty=100,
                               status='filled', filled=100)]
    snapshot['fills'] = [dict(id='F1', order_id='O1', qty=100, price=1000, fee=501, tax=0,
                              at=(now - timedelta(minutes=10)).isoformat())]
    assert check_plan(*case) == dict(allowed=True, reasons=[], gross=100000, fee=551)
    position.update(qty=100, sellable=100)
    denied(case)
    snapshot['fills'][0]['at'] = (now - timedelta(days=1)).isoformat()
    assert check_plan(*case)['allowed']
    position['sellable'] = 0
    denied(case)
    position['sellable'] = 100
    policy['max_sell_qty'] = 99
    denied(case)


def test_rounding_by_fee_component(case):
    plan, snapshot, quote, policy, _ = case
    plan.update(price=20020, qty=100, stop=20000)
    quote.update(prev=20000, last=20020)
    snapshot.update(cash=3000000, available=3000000, equity=3000000)
    policy.update(max_order=2500000, max_stock=2500000, max_exposure=2500000)
    assert check_plan(*case) == dict(allowed=True, reasons=[], gross=2002000, fee=521)
