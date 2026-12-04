"""模拟操盘：下单清单要能算对股数、费用和账户余额。"""
import json
from pathlib import Path
from runpy import run_path

import pytest

from ashare import paper

ROOT = Path(__file__).resolve().parents[1]
T = run_path(str(ROOT / 'scripts/16_paper_trade.py'))


def signal(codes, weights, date='2026-11-20', risk_on=False, notice='市场闸门关闭'):
    return {'date': date, 'risk_on': risk_on, 'notice': notice,
            'buy': [{'code': code, 'name': code.upper(), 'weight_pct': weight}
                    for code, weight in zip(codes, weights)]}


def test_lots_never_exceed_budget_and_stay_whole():
    assert paper.lots_for(10000, 10.0) == 900            # 每手 1001 元，只能买 9 手
    assert paper.lots_for(1000, 10.0) == 0               # 不够一手就不买
    assert paper.lots_for(0, 10.0) == 0
    assert paper.lots_for(10000, 0) == 0
    assert paper.lots_for(10000, None) == 0


def test_slippage_and_fees_match_the_documented_rates():
    assert paper.buy_amount(1000, 10.0) == 10010.0       # 买入上浮千分之一
    assert paper.sell_amount(1000, 10.0) == 9990.0       # 卖出下浮千分之一
    assert paper.commission(1000.0, side='buy') == 5.0   # 最低 5 元
    assert paper.commission(100000.0, side='buy') == 25.0
    assert paper.commission(100000.0, side='sell') == 75.0  # 卖出加千分之 0.5 印花税


def test_empty_account_only_builds_buys_within_cash():
    account = paper.Account(capital=100000.0, cash=100000.0)
    sells, buys, _ = paper.plan_trades(signal(['sh601963'], [10.0]), {'sh601963': 10.0}, account)
    assert sells == [] and len(buys) == 1
    order = buys[0]
    assert order.shares == 900 and order.amount == 9009.0 and order.fee == 5.0
    assert order.weight_pct == 10.0


def test_positions_outside_the_list_are_sold_and_kept_ones_are_not():
    account = paper.Account(capital=100000.0, cash=0.0, positions={
        'sh600000': {'shares': 1000, 'cost': 9.0, 'name': '浦发银行'},
        'sz301399': {'shares': 400, 'cost': 12.0, 'name': '英特科技'},
    })
    prices = {'sh600000': 10.0, 'sz301399': 12.59}
    sells, buys, _ = paper.plan_trades(signal(['sz301399'], [5.01]), prices, account)
    assert [o.code for o in sells] == ['sh600000'] and sells[0].shares == 1000
    assert all(o.side == 'sell' for o in sells)
    # 已有持仓的市值已高于目标权重，就不会再加买
    target_value = (10000.0 + 400 * 12.59) * 0.0501
    assert buys == [] and 400 * 12.59 > target_value
    assert 'sz301399' not in [o.code for o in sells]


def test_gate_closed_returns_no_buys_and_says_why():
    account = paper.Account(capital=100000.0, cash=100000.0)
    sells, buys, notes = paper.plan_trades(signal(['sh601963'], [10.0]),
                                           {'sh601963': 10.0}, account, allow_buy=False)
    assert buys == [] and '闸门关闭' in notes[0]


def test_missing_price_is_reported_not_guessed():
    account = paper.Account(capital=100000.0, cash=100000.0, positions={
        'sh600000': {'shares': 100, 'cost': 9.0, 'name': '浦发银行'}})
    _, buys, notes = paper.plan_trades(signal(['sh601963'], [10.0]), {}, account)
    assert buys == [] and any('缺当日价格' in note for note in notes)
    assert account.missing_prices({}) == ['sh600000']
    assert account.equity({}) == 100000.0 + 100 * 9.0   # 缺价按成本计


def test_apply_orders_updates_cash_and_cost_without_mutating_input():
    account = paper.Account(capital=100000.0, cash=100000.0)
    orders = [paper.Order('sh601963', '重庆银行', 'buy', 900, 10.0, 9009.0, 5.0, 10.0)]
    after = paper.apply_orders(account, orders, {'sh601963': 10.0})
    assert account.positions == {} and account.cash == 100000.0
    assert after.cash == round(100000.0 - 9009.0 - 5.0, 2)
    assert after.positions['sh601963']['shares'] == 900
    assert after.positions['sh601963']['cost'] == pytest.approx((9009.0 + 5.0) / 900, abs=1e-4)

    sell = [paper.Order('sh601963', '重庆银行', 'sell', 900, 10.0, 9990.0, 9.99, 0.0)]
    flat = paper.apply_orders(after, sell, {'sh601963': 10.0})
    assert flat.positions == {}
    assert flat.cash == round(after.cash + 9990.0 - 9.99, 2)


def test_account_roundtrip_and_corrupt_file_is_ignored(tmp_path):
    path = tmp_path / 'account.json'
    assert paper.load_account(path) is None
    account = paper.Account(capital=100000.0, cash=90000.0,
                            positions={'sh601963': {'shares': 900, 'cost': 10.0, 'name': '重庆银行'}},
                            signal_date='2026-11-20')
    paper.save_account(path, account)
    loaded = paper.load_account(path)
    assert loaded is not None and loaded.signal_date == '2026-11-20'
    assert loaded.positions['sh601963']['name'] == '重庆银行'
    assert json.loads(path.read_text(encoding='utf-8'))['updated']
    path.write_text('{坏了', encoding='utf-8')
    assert paper.load_account(path) is None


def test_append_csv_writes_one_header(tmp_path):
    path = tmp_path / 'ledger.csv'
    paper.append_csv(path, {'date': 'x', 'code': 'a'}, ['date', 'code'])
    paper.append_csv(path, {'date': 'y', 'code': 'b'}, ['date', 'code'])
    lines = path.read_text(encoding='utf-8').splitlines()
    assert lines[0] == 'date,code' and len(lines) == 3


def test_upsert_csv_keeps_one_row_per_day(tmp_path):
    path = tmp_path / 'equity.csv'
    cols = ['date', 'equity']
    paper.upsert_csv(path, {'date': '2026-11-23', 'equity': 1}, cols)
    paper.upsert_csv(path, {'date': '2026-11-23', 'equity': 2}, cols)
    paper.upsert_csv(path, {'date': '2026-11-24', 'equity': 3}, cols)
    lines = path.read_text(encoding='utf-8').splitlines()
    assert lines == ['date,equity', '2026-11-23,2', '2026-11-24,3']


@pytest.mark.parametrize('force, expected', [(False, []), (True, ['sh601963'])])
def test_gate_is_frozen_on_signal_day(tmp_path, force, expected):
    path = tmp_path / 'signal.json'
    day = '2026-11-20'
    path.write_text(json.dumps(signal(['sh601963'], [10.0])), 'utf8')
    pending, _ = T['candidate'](path, day, [day], force)
    assert [row['code'] for row in pending['buy']] == expected


def test_gate_state_uses_signal_notice_verbatim():
    ok, note = T['gate_state']({'risk_on': True, 'notice': ''})
    assert ok is True
    ok, note = T['gate_state']({'risk_on': False, 'notice': '市场闸门关闭：基准位于 60 日均线下方'})
    assert ok is False and note == '市场闸门关闭：基准位于 60 日均线下方'
    _, note = T['gate_state']({'risk_on': False})
    assert '60 日均线' in note
