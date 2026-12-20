from datetime import datetime, timedelta

import pytest

from ashare.trade_position import inspect_positions, size_plan
from ashare.trade_risk import check_plan


@pytest.fixture
def case(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    now = datetime.fromisoformat('2026-12-18T10:00:00+08:00')
    snapshot = dict(account='acct-TEST', asof=now.isoformat(), cash=800000, available=800000,
                    equity=800000, pnl=0, permissions=['sh'], positions=[], orders=[], fills=[])
    quote = dict(code='sh600001', name='样本甲', asof=now.isoformat(), prev=1000, last=1000,
                 tradable=True, flow_ok=True, conflict=False)
    policy = dict(max_order=800000, max_stock=800000, max_exposure=800000, max_loss=50000,
                  max_day_loss=2000, min_cash=0, max_positions=3, max_orders=5, max_sell_qty=500)
    return snapshot, quote, policy, now


@pytest.fixture
def held(case):
    snapshot, quote, _, _ = case
    snapshot['positions'] = [dict(code=quote['code'], name=quote['name'], cost=1000, mark=1000,
                                  qty=400, sellable=400)]
    snapshot['equity'] += 400000
    return case


@pytest.mark.parametrize('limits,expected', [
    (dict(max_loss=6050), 100), (dict(max_loss=6049), 0),
    (dict(min_cash=499497), 300), (dict(min_cash=499498), 200),
    (dict(max_exposure=499999), 400), (dict(max_order=599999), 500),
    (dict(max_stock=600000), 600), (dict(max_positions=0), 0),
])
def test_largest_buy_passing_original_risk(case, limits, expected):
    snapshot, quote, policy, now = case
    policy.update(limits)
    plan = size_plan(*case, side='buy', price=1000, stop=950, qty_limit=1000)
    if not expected:
        assert plan is None
        return
    assert plan['qty'] == expected and plan['stop'] == 950
    assert check_plan(plan, *case)['allowed']
    assert not check_plan(dict(plan, qty=expected + 100), *case)['allowed']


@pytest.mark.parametrize('limit', [True, 99, -100, 100.0, None])
def test_bad_limit(case, limit):
    assert size_plan(*case, side='buy', price=1000, stop=950, qty_limit=limit) is None


def test_indivisible_residual_only_on_full_exit(held):
    snapshot, quote, policy, now = held
    snapshot['positions'][0].update(qty=137, sellable=137)
    plan = size_plan(*held, side='sell', price=1000, stop=0, qty_limit=137)
    assert plan['qty'] == 137
    assert not check_plan(dict(plan, qty=37), *held)['allowed']
    policy['max_sell_qty'] = 136
    assert size_plan(*held, side='sell', price=1000, stop=0, qty_limit=137)['qty'] == 100
    snapshot['positions'][0].update(qty=37, sellable=36)
    assert size_plan(*held, side='sell', price=1000, stop=0, qty_limit=37) is None


@pytest.mark.parametrize('age,delay,seconds', [(0, 0, 60), (115, 10, 5), (50, 59, 1), (120, 60, 0)])
def test_plan_expires_with_first_input(case, age, delay, seconds):
    snapshot, quote, _, now = case
    snapshot['asof'] = (now - timedelta(seconds=age)).isoformat()
    quote['asof'] = (now - timedelta(seconds=delay)).isoformat()
    plan = size_plan(*case, side='buy', price=1000, stop=950, qty_limit=299)
    end = now + timedelta(seconds=seconds)
    assert plan['qty'] == 200 and plan['valid_from'] == now.isoformat()
    assert datetime.fromisoformat(plan['valid_until']) == end
    assert check_plan(plan, *case[:3], end)['allowed']
    assert not check_plan(plan, *case[:3], end + timedelta.resolution)['allowed']


@pytest.mark.parametrize('hour,minute', [(11, 30), (14, 57)])
def test_no_plan_across_session_end(case, hour, minute):
    snapshot, quote, policy, now = case
    close = now.replace(hour=hour, minute=minute)
    now = close - timedelta(seconds=5)
    snapshot['asof'] = quote['asof'] = now.isoformat()
    request = dict(side='buy', price=1000, stop=950, qty_limit=100)
    plan = size_plan(snapshot, quote, policy, now, **request)
    end = datetime.fromisoformat(plan['valid_until'])
    assert now <= end < close and check_plan(plan, snapshot, quote, policy, end)['allowed']
    assert size_plan(snapshot, quote, policy, close, **request) is None


def test_no_add_or_trade_with_unresolved_order(held):
    snapshot, quote, _, now = held
    assert size_plan(*held, side='buy', price=1000, stop=950, qty_limit=100) is None
    snapshot['orders'] = [dict(id='O1', code='sh600002', status='unknown', side='buy',
                               price=1000, qty=100, filled=0)]
    assert size_plan(*held, side='sell', price=1000, stop=0, qty_limit=400) is None
    row, = inspect_positions(snapshot, {quote['code']: quote}, now)
    assert row['urgent'] and '未核委托' in row['reason'] and row['sellable'] == 0
    assert row['broker_sellable'] == 400


def test_stop_and_t_plus_one_with_partial_overnight_holding(held):
    snapshot, quote, policy, now = held
    quote.update(last=930, flow_ok=False)
    snapshot['orders'] = [dict(id='O1', code=quote['code'], status='filled', side='buy',
                               price=1000, qty=200, filled=200)]
    snapshot['fills'] = [dict(id='F1', order_id='O1', qty=200, price=1000, fee=502, tax=0,
                              at=now.isoformat())]
    snapshot['positions'][0]['sellable'] = 200
    row, = inspect_positions(snapshot, {quote['code']: quote}, now)
    assert row['urgent'] and row['stop_hit'] and row['sellable'] == 200
    assert '-7%' in row['reason'] and 'T+1' in row['reason']
    request = dict(side='sell', price=930, stop=0, qty_limit=400)
    plan = size_plan(*held, **request)
    assert plan['qty'] == 200 and check_plan(plan, *held)['allowed']
    policy['max_sell_qty'] = 199
    assert size_plan(*held, **request)['qty'] == 100
    snapshot['positions'][0].update(qty=200, sellable=0)
    snapshot['equity'] -= 200000
    assert size_plan(*held, **request) is None
    row, = inspect_positions(snapshot, {quote['code']: quote}, now)
    assert row['urgent'] and row['sellable'] == 0 and 'T+1' in row['reason']


@pytest.mark.parametrize('change,reason', [
    (None, '缺失行情'), (dict(asof='2026-12-18T09:58:59+08:00'), '过期'),
    (dict(asof='2026-12-18T10:00:01+08:00'), '时间无效'), (dict(conflict=True), '冲突'),
    (dict(code='sh600002'), '字段无效'), (dict(last=899), '涨跌停'), (dict(last=True), '字段无效'),
])
def test_unverified_price_cannot_trigger_stop(held, change, reason):
    snapshot, quote, _, now = held
    snapshot['positions'][0]['mark'] = 910
    snapshot['equity'] -= 36000
    quote['last'] = 910
    quotes = {} if change is None else {quote['code']: dict(quote, **change)}
    row, = inspect_positions(snapshot, quotes, now)
    assert row['urgent'] and row['stop_hit'] is None and reason in row['reason']
    assert row['sellable'] == 0


def test_quote_above_stop_and_restricted_quote_at_stop(held):
    snapshot, quote, _, now = held
    quote['last'] = 931
    row, = inspect_positions(snapshot, {quote['code']: quote}, now)
    assert row['code'] == quote['code'] and not row['urgent'] and row['stop_hit'] is False
    assert row['sellable'] == 400
    quote.update(last=930, tradable=False)
    row, = inspect_positions(snapshot, {quote['code']: quote}, now)
    assert row['urgent'] and row['stop_hit'] and '受限' in row['reason'] and row['sellable'] == 0
    assert size_plan(*held, side='sell', price=930, stop=0, qty_limit=400) is None
