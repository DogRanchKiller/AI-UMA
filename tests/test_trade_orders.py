from copy import deepcopy
from datetime import datetime, timedelta

import pytest

from ashare.trade_orders import apply_report, create_order


START = datetime.fromisoformat('2026-01-05T09:30:00+08:00')
T1 = START + timedelta(minutes=1)
T2 = START + timedelta(minutes=2)
T3 = START + timedelta(minutes=3)
PLAN = dict(code='600000', side='buy', price=1000, qty=200, stop=920,
            valid_from=START.isoformat(), valid_until=T3.isoformat(), strategy='shadow')
ERROR = '^影子订单数据无效$'


def report(order, status, fills=(), at=T1):
    identity = {key: order[key] for key in ('id', 'code', 'side', 'price', 'qty')}
    return dict(identity, status=status, fills=list(fills), filled=sum(f['qty'] for f in fills),
                asof=at.isoformat())


def fill(fid='F1', qty=40, price=998, at=T1):
    return dict(id=fid, qty=qty, price=price, fee=10, tax=0, at=at.isoformat())


@pytest.fixture
def order():
    return create_order(PLAN, 'S123', START)


def test_create_and_replay_are_independent(order):
    assert (order['id'], order['status'], order['filled'], order['remaining']) == ('S123', 'submitted', 0, 200)
    assert order['created_at'] == order['updated_at'] == START.isoformat()
    accepted = apply_report(order, report(order, 'accepted'), T1)
    received = report(order, 'partial', [fill(at=T2)], T2)
    partial = apply_report(accepted, received, T2)
    assert partial['filled'] == 40 and partial['remaining'] == 160
    replay = apply_report(partial, received, T3)
    assert replay == partial
    replay['fills'][0]['qty'] = 90
    received['fills'][0]['price'] = 800
    assert partial['fills'] == [fill(at=T2)]
    assert accepted['fills'] == order['fills'] == []


@pytest.mark.parametrize('status', ['cancelled', 'expired', 'filled'])
def test_partial_unknown_recovers_then_closes(order, status):
    first = fill()
    partial = apply_report(order, report(order, 'partial', [first]), T1)
    unknown = apply_report(partial, report(order, 'unknown', [first], T2), T2)
    assert unknown['fills'] == [first] and unknown['remaining'] == 160
    second = fill('F2', 160 if status == 'filled' else 30, at=T2)
    received = report(order, status, [first, second], T3)
    closed = apply_report(unknown, received, T3)
    assert closed['remaining'] == (0 if status == 'filled' else 130)
    assert closed['status'] == status and closed['fills'] == [first, second]
    assert apply_report(closed, received, T3) == closed
    with pytest.raises(ValueError, match=ERROR):
        apply_report(closed, dict(received, status='unknown'), T3)


def test_rejection_is_terminal_and_sell_can_fill_at_better_price():
    sell = create_order(dict(PLAN, side='sell'), 'S4', START)
    rejected = apply_report(sell, report(sell, 'rejected'), T1)
    with pytest.raises(ValueError, match=ERROR):
        apply_report(rejected, report(sell, 'accepted', at=T2), T2)
    with pytest.raises(ValueError, match=ERROR):
        apply_report(sell, report(sell, 'partial', [fill()]), T1)
    received = report(sell, 'filled', [fill(qty=200, price=1001)])
    assert apply_report(sell, received, T1)['remaining'] == 0


@pytest.mark.parametrize('change', [
    {'extra': 'private'}, {'id': 'private'}, {'code': 'other'}, {'side': 'sell'},
    {'price': 999}, {'qty': 100}, {'qty': 200.0}, {'price': 1000.0},
    {'status': []}, {'status': 'submitted'}, {'status': 'partial'}, {'status': 'filled'},
    {'filled': False}, {'filled': 1}, {'fills': None}, {'asof': 'private'},
    {'asof': '2026-02-31T09:30:00+08:00'}, {'asof': '2026-01-05T01:30:00Z'},
    {'asof': (START - timedelta(seconds=1)).isoformat()}, {'asof': T2.isoformat()},
])
def test_strict_report(order, change):
    received = dict(report(order, 'accepted'), **change)
    with pytest.raises(ValueError, match=ERROR):
        apply_report(order, received, T1)


@pytest.mark.parametrize('change', [
    {'extra': 1}, {'id': 'F1234567890123'}, {'id': 'F１'}, {'id': 'S1'},
    {'qty': 0}, {'qty': True}, {'qty': 201}, {'price': 1001}, {'price': 0},
    {'fee': -1}, {'fee': 39921}, {'tax': 1}, {'tax': False}, {'at': T2.isoformat()},
    {'at': (START - timedelta(seconds=1)).isoformat()},
])
def test_strict_fill(order, change):
    received = report(order, 'partial', [dict(fill(), **change)])
    with pytest.raises(ValueError, match=ERROR):
        apply_report(order, received, T1)


def test_reject_missing_fields(order):
    received = report(order, 'partial', [fill()])
    for target in (received, received['fills'][0]):
        for key in list(target):
            value = target.pop(key)
            with pytest.raises(ValueError, match=ERROR):
                apply_report(order, received, T1)
            target[key] = value


def test_expiration_requires_elapsed_deadline(order):
    with pytest.raises(ValueError, match=ERROR):
        apply_report(order, report(order, 'expired'), T1)
    with pytest.raises(ValueError, match=ERROR):
        create_order(PLAN, 'S2', T3 + timedelta(seconds=1))


def test_reject_conflicting_history_and_clock_reversal(order):
    partial = apply_report(order, report(order, 'partial', [fill()]), T2)
    for received in (
        report(order, 'cancelled'), report(order, 'accepted'), report(order, 'rejected'),
        report(order, 'partial', [dict(fill(), fee=11)]),
        report(order, 'partial', [fill(), fill()]),
        report(order, 'partial', [fill(), fill('F2', at=START)]),
        report(order, 'partial', [fill()], START),
        report(order, 'unknown', [fill(), fill('F2')]),
    ):
        before = deepcopy(partial)
        with pytest.raises(ValueError, match=ERROR):
            apply_report(partial, received, T2)
        assert partial == before
    with pytest.raises(ValueError, match=ERROR):
        apply_report(partial, report(order, 'partial', [fill()]), T1)


def test_new_fill_can_date_from_unknown_interval(order):
    accepted = apply_report(order, report(order, 'accepted', at=T1), T1)
    unknown = apply_report(accepted, report(order, 'unknown', at=T2), T2)
    with pytest.raises(ValueError, match=ERROR):
        apply_report(unknown, report(order, 'partial', [fill(at=START)], T3), T3)
    delayed = fill(at=T1 + timedelta(seconds=30))
    recovered = apply_report(unknown, report(order, 'partial', [delayed], T3), T3)
    assert recovered['fills'] == [delayed]


@pytest.mark.parametrize('order_id, now, change', [
    ('private', START, {}), ('S1', START.replace(tzinfo=None), {}),
    ('S1', START, {'price': True}), ('S1', START, {'qty': 2.5}),
    ('S1', START, {'stop': 'private'}), ('S1', START, {'valid_until': 'private'}),
])
def test_invalid_creation(order_id, now, change):
    with pytest.raises(ValueError, match=ERROR):
        create_order(dict(PLAN, **change), order_id, now)
