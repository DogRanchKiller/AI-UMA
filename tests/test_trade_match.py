"""只用合成盘口和临时目录中的影子日志。"""
import json
from copy import deepcopy
from datetime import datetime, timedelta

import pytest

from ashare.trade_match import match
from ashare.trade_orders import apply_report, create_order
from ashare.trading import Journal


START = datetime.fromisoformat('2026-12-17T10:00:00+08:00')
T1, T2, T3 = (START + timedelta(seconds=n) for n in (1, 2, 3))
END = START + timedelta(minutes=5)


def order(side='buy', *, start=START, end=END, qty=200, price=1000):
    plan = dict(code='sh600000', side=side, price=price, qty=qty, stop=940, strategy='shadow-v1',
                valid_from=start.isoformat(), valid_until=end.isoformat())
    return create_order(plan, 'S12', start)


def tick(at=T1, **changes):
    return dict(dict(code='sh600000', asof=at.isoformat(), bid=998, bid_qty=200,
                     ask=999, ask_qty=75), **changes)


def test_buy_one_level_replay_and_cancel_in_journal(tmp_path):
    j = Journal(tmp_path, START)
    base = dict(cash=300000, available=300000, positions=[])
    j.record('模拟提交', order=order(), base=base, estimate=502)
    before = deepcopy(j.state['order'])
    book = tick()
    report = match(j.state['order'], book, T2)
    assert j.state['order'] == before and book == tick()
    assert report['fills'] == [dict(id='F1', qty=75, price=999, fee=501, tax=0, at=T1.isoformat())]
    path = tmp_path / 'report.json'
    path.write_text(json.dumps(report), encoding='utf-8')
    j = Journal(tmp_path, T2)
    j.reconcile(path)
    seq = j.seq
    j.reconcile(path)
    assert j.seq == seq and j.state['shadow']['reserved'] == 125001
    partial = j.state['order']
    assert partial['status'] == 'partial' and partial['remaining'] == 125
    with pytest.raises(ValueError):
        match(partial, book, T3)
    cancelled = match(partial, tick(T3), T3, cancel=True)
    assert cancelled['filled'] == 75 and cancelled['fills'] == report['fills']
    path.write_text(json.dumps(cancelled), encoding='utf-8')
    j = Journal(tmp_path, T3)
    j.reconcile(path)
    assert j.state['order']['status'] == 'cancelled'
    assert j.state['shadow'] == dict(cash=224574, available=224574, reserved=0, qty=75,
                                     sellable=0, gross=74925, fees=501, open_qty=0)
    with pytest.raises(ValueError):
        match(j.state['order'], None, END)


def test_sell_cumulative_commission_transfer_and_tax():
    initial = order('sell', qty=3000)
    first = match(initial, tick(bid=1001, bid_qty=1000, ask=1002), T1)
    partial = apply_report(initial, first, T1)
    assert first['fills'] == [dict(id='F1', price=1001, qty=1000, fee=510, tax=501, at=T1.isoformat())]
    wait = apply_report(partial, match(partial, tick(T2), T2), T2)
    assert wait['status'] == 'partial' and wait['fills'] == first['fills']
    last = match(wait, tick(T3, bid=1000, bid_qty=5000, ask=1001), T3)
    assert last['fills'][1] == dict(id='F2', price=1000, qty=2000, fee=270, tax=1000, at=T3.isoformat())
    assert apply_report(wait, last, T3)['status'] == 'filled'
    last['fills'][0]['qty'] = 1
    assert wait['fills'][0]['qty'] == 1000


@pytest.mark.parametrize('side,price,book', [
    ('buy', 1000, tick(ask=1001)), ('sell', 1000, tick()),
    ('buy', 1100, tick(bid=1100, ask=None, ask_qty=0)),
    ('sell', 900, tick(bid=None, bid_qty=0, ask=900)),
    ('buy', 1000, tick(bid=None, bid_qty=0, ask=None, ask_qty=0)),
])
def test_no_opposing_liquidity_or_outside_limit(side, price, book):
    initial = order(side, price=price)
    accepted = apply_report(initial, match(initial, book, T1), T1)
    assert accepted['status'] == 'accepted' and not accepted['fills']
    with pytest.raises(ValueError):
        match(accepted, tick(T1, ask=1000), T2)


@pytest.mark.parametrize('changes', [
    dict(extra=1), dict(code='sh600001'), dict(ask_qty=0), dict(bid_qty=True), dict(ask=None),
    dict(bid=0), dict(ask=999.0), dict(ask_qty=-1), dict(bid=999), dict(bid=1000),
    dict(asof='2026-12-17T02:00:01Z'), dict(asof=START.isoformat()), dict(asof=T2.isoformat()),
])
def test_bad_book(changes):
    with pytest.raises(ValueError):
        match(order(), tick(**changes), T1)


def test_freshness_and_out_of_order():
    initial = order()
    later = T2 + timedelta(seconds=60)
    assert match(initial, tick(T2), later)['filled'] == 75
    partial = apply_report(initial, match(initial, tick(T2), T2), T2)
    for book in (tick(T1), tick(T2)):
        with pytest.raises(ValueError):
            match(partial, book, T3)
    with pytest.raises(ValueError):
        match(initial, tick(T1), later)
    with pytest.raises(ValueError):
        match(initial, tick(), T1.replace(tzinfo=None))


@pytest.mark.parametrize('at', [START.replace(hour=11, minute=30), START.replace(hour=12),
                                START.replace(hour=14, minute=57), START + timedelta(days=1)])
def test_outside_continuous_session(at):
    with pytest.raises(ValueError):
        match(order(end=START.replace(hour=15)), tick(at), at)


def test_weekend_and_lunch_boundary():
    saturday = START + timedelta(days=2)
    at = saturday + timedelta(seconds=1)
    with pytest.raises(ValueError):
        match(order(start=saturday, end=at + timedelta(minutes=1)), tick(at), at)
    noon = START.replace(hour=11, minute=30)
    initial = order(end=START.replace(hour=15))
    with pytest.raises(ValueError):
        match(initial, tick(noon - timedelta(seconds=1)), noon)
    afternoon = START.replace(hour=13)
    with pytest.raises(ValueError):
        match(initial, tick(afternoon - timedelta(seconds=1)), afternoon)
    assert match(initial, tick(afternoon), afternoon)['filled'] == 75


def test_expiration_without_new_quote_cannot_recover_unknown(tmp_path):
    initial = order()
    partial = apply_report(initial, match(initial, tick(), T1), T1)
    with pytest.raises(ValueError):
        match(partial, None, T2)
    for book, now in ((tick(END), END), (None, END), (None, END + timedelta(days=1))):
        expired = apply_report(partial, match(partial, book, now), now)
        assert expired['status'] == 'expired' and expired['fills'] == partial['fills']
    j = Journal(tmp_path, T2)
    j.record('模拟部分成交', order=partial, base=dict(cash=300000, available=300000, positions=[]),
             estimate=502)
    j.reconcile()
    for book, now, cancel in ((tick(T3), T3, False), (tick(T3), T3, True), (None, END, False)):
        with pytest.raises(ValueError):
            match(j.state['order'], book, now, cancel=cancel)
