import json
from copy import deepcopy

import pytest

from ashare.million_exits import evaluate


STOCK, OTHER = 'sh600000', 'sz000001'
FRI, MON, TUE, WED = '2026-12-18', '2026-12-21', '2026-12-22', '2026-12-23'


def quote(day=FRI, **overrides):
    market = dict(quote_at=day + 'T10:00:00+08:00', price_fen=1000, suspended=False,
                  bid=1000, bid_qty=1000, ask=1002, ask_qty=1000, limit_down=900, limit_up=1100)
    return {**market, **overrides}


def event(**overrides):
    original = dict(day=FRI, code=STOCK, price_fen=1000, qty=300, sellable=300,
                    quote=quote(), reduce_qty=100, replacement=None)
    return {**original, **overrides}


def test_four_paths_fees_bid_ask_and_net_attribution():
    other = dict(code=OTHER, price_fen=1000, quote=quote(), qty=300)
    start = event(replacement=other)
    days = [dict(day=FRI, closes={STOCK: 1100, OTHER: 1000}),
            dict(day=MON, closes={STOCK: 900, OTHER: 1100})]
    original = deepcopy((start, days))
    result = evaluate(start, days)
    assert (start, days) == original
    assert json.loads(json.dumps(result, allow_nan=False)) == result
    assert result['initial_fen'] == 300000
    paths = result['strategies']
    a, b, c, d = [paths[k]['horizons']['1'] for k in 'ABCD']
    assert a['net_return'] == -.1 and a['max_drawdown'] == pytest.approx(60000 / 330000)
    assert a['giveback_fen'] == 30000 and a['fees_fen'] == 0 and not a['orders']
    assert b['positions'] == {STOCK: 200} and b['net_fen'] == -20551
    assert b['avoided_loss_fen'] == 9449 and b['vs_hold_fen'] == 9449
    assert b['estimated_exit_fee_fen'] == 592 and b['fees_fen'] == 551
    assert c['cash_fen'] == 299347 and c['net_fen'] == -653 and not c['positions']
    assert paths['C']['daily'][0]['sold_early_fen'] == 30653 and c['estimated_exit_fee_fen'] == 0
    first = paths['D']['daily'][0]
    assert [t['price_fen'] for t in first['orders']] == [1000, 1002]
    assert first['replacement_sellable'] == 0 and d['replacement_sellable'] == 200
    assert d['positions'] == {OTHER: 200} and d['fees_fen'] == 1155
    assert d['cash_fen'] == 98445 and d['net_fen'] == 18445
    assert d['avoided_loss_fen'] == 48445 and d['vs_hold_fen'] == 48445 and d['sold_early_fen'] == 0
    assert paths['A']['horizons']['3'] is None


def test_only_initial_trade_even_if_later_depth_and_risk_change():
    start = event(qty=500, sellable=300, reduce_qty=100, quote=quote(bid=990, bid_qty=150))
    days = [dict(day=FRI, closes={STOCK: 1000}), dict(day=MON, reduce_qty=100, closes={STOCK: 990}),
            dict(day=TUE, quotes={STOCK: quote(TUE, bid_qty=350)}, closes={STOCK: 1000}),
            dict(day=WED, quotes={STOCK: quote(WED)}, closes={STOCK: 980}, reduce_qty=300)]
    paths = evaluate(start, days)['strategies']
    b, c = paths['B']['daily'], paths['C']['daily']
    assert b[0]['cash_fen'] == 98449 and b[0]['sellable'] == 200
    assert b[1]['sellable'] == 400 and c[0]['orders'][0]['requested'] == 300
    assert all(not p['orders'] and p['positions'] == {STOCK: 400} for p in b[1:] + c[1:])
    assert paths['D']['daily'] == c
    short = evaluate(start, days[:2])['strategies']
    assert all(short[k]['daily'] == paths[k]['daily'][:2] for k in 'ABCD')


def test_t_plus_one_and_no_late_switch_or_retroactive_event_fill():
    start = event(sellable=0, reduce_qty=0, replacement=dict(code=OTHER, price_fen=1000, quote=quote(), qty=100))
    days = [dict(day=FRI, quotes={STOCK: quote()}, closes={STOCK: 1050}),
            dict(day=MON, quotes={STOCK: quote(MON), OTHER: quote(MON)}, closes={STOCK: 1000})]
    paths = evaluate(start, days)['strategies']
    assert paths['D']['daily'][0]['orders'][0]['qty'] == 0
    assert paths['D']['daily'][1]['cash_fen'] == 0 and paths['D']['daily'][1]['positions'] == {STOCK: 300}
    assert not paths['B']['applicable']
    no_book = evaluate(event(quote=None), days)['strategies']['C']['daily'][0]
    assert no_book['positions'] == {STOCK: 300} and no_book['orders'][0]['issues']


@pytest.mark.parametrize('bad', [dict(suspended=True), dict(suspended=None), dict(bid_qty=0),
                                  dict(halted=True), dict(limit_locked=True), dict(bid=899), dict(limit_down=1001),
                                 dict(limit_down=1000), dict(limit_down=None), dict(code=OTHER),
                                 dict(quote_at=MON+'T10:00:00+08:00'), dict(quote_at=FRI+'T12:00:00+08:00')])
def test_ineligible_quotes_do_not_become_fills(bad):
    paths = evaluate(event(quote=quote(**bad)), [dict(day=FRI, closes={STOCK: 950})])['strategies']
    for k in 'BCD':
        row = paths[k]['daily'][0]
        assert row['net_fen'] == -15000 and row['fees_fen'] == 0 and row['orders'][0]['issues']


@pytest.mark.parametrize('code,held,depth,first,cleared', [
    ('sh688001', 450, 305, 225, 305), ('sh688001', 180, 179, 0, 0), ('sh688001', 180, 180, 0, 180),
    ('bj920001', 350, 205, 175, 205), (STOCK, 350, 270, 100, 250), (STOCK, 50, 100, 0, 50)])
def test_board_units_and_odd_lots(code, held, depth, first, cleared):
    start = event(code=code, qty=held, sellable=held, quote=quote(bid_qty=depth), reduce_qty=first)
    paths = evaluate(start, [dict(day=FRI, closes={code: 1000})])['strategies']
    if first:
        assert paths['B']['applicable'] and paths['B']['daily'][0]['orders'][0]['qty'] == first
    else:
        assert not paths['B']['applicable'] and not paths['B']['daily'] and paths['B']['reason']
        assert all(v is None for v in paths['B']['horizons'].values())
    assert paths['C']['daily'][0]['orders'][0]['qty'] == cleared


@pytest.mark.parametrize('market,cap,expected', [
    (quote(ask_qty=150), 300, 100), (quote(), 100, 100), (quote(ask_qty=99), 300, 0),
    (quote(quote_at=FRI+'T10:00:01+08:00'), 300, 0), (quote(quote_at=FRI+'T09:59:59+08:00'), 300, 0),
    (quote(limit_up=1000), 300, 0), (None, 100, 0)])
def test_switch_respects_budget_approval_depth_and_time(market, cap, expected):
    other = dict(code=OTHER, price_fen=1000, quote=market, qty=cap)
    paths = evaluate(event(replacement=other), [dict(day=FRI, closes={STOCK: 1000})])['strategies']
    d = paths['D']['daily'][0]
    assert d['positions'].get(OTHER, 0) == expected
    if expected:
        assert d['missing_closes'] == [OTHER] and d['net_return'] is None
        assert d['sold_early_fen'] is d['avoided_loss_fen'] is d['estimated_exit_fee_fen'] is None
    else:
        assert d['cash_fen'] == 299347 and d['orders'][1]['issues']


def test_missing_session_preserves_offsets_and_only_affected_measures_are_unknown():
    days = [dict(day=FRI, closes={STOCK: 1100}), dict(day=TUE, closes={STOCK: 980}),
            dict(day=WED, closes={STOCK: 1050})]
    paths = evaluate(event(), days)['strategies']
    gap = paths['A']['horizons']['1']
    assert gap['missing_day'] and gap['day'] == MON and gap['net_fen'] is None
    cash = paths['C']['horizons']['1']
    assert cash['equity_fen'] == 299347 and cash['sold_early_fen'] is None and cash['vs_hold_fen'] is None
    after = paths['A']['horizons']['3']
    assert after['day'] == WED and after['net_fen'] == 15000
    assert not after['path_complete'] and after['max_drawdown'] is None and after['giveback_fen'] is None
    assert paths['C']['horizons']['3']['max_drawdown'] == pytest.approx(653 / 300000)


def test_complete_horizons_skip_market_holidays():
    days = [dict(day=FRI), dict(day='2027-04-01')]
    horizons = evaluate(event(), days)['strategies']['A']['horizons']
    assert {key: row['day'] for key, row in horizons.items()} == {
        '1': MON, '3': WED, '5': '2026-12-25', '10': '2027-01-04', '20': '2027-01-18', '60': '2027-03-23'}


def test_duplicate_session_cannot_release_locked_shares():
    with pytest.raises(ValueError, match='严格递增'):
        evaluate(event(sellable=0), [dict(day=FRI), dict(day=FRI)])
