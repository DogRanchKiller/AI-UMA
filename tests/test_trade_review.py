"""用临时目录里的合成账户、回报和收盘档验证影子复盘。"""
from datetime import datetime, timedelta
import json

import pytest

from ashare import paths, trade_review, trading
from ashare.broker_account import ExportFileAdapter
from ashare.evo_store import LIBRARIES


DAYS = [f'2026-12-{d:02d}' for d in (1, 2, 3, 4, 7, 8, 9, 10, 11, 14, 15)]
START = datetime.fromisoformat(DAYS[0] + 'T10:00:00+08:00')
BUY, SELL = 'sh600000', 'sh600001'


def _save(path, data):
    path.write_text(json.dumps(data), encoding='utf-8')
    return path


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    _save(tmp_path / 'policy.json', dict(max_order=400000, max_stock=500000, max_exposure=700000,
          max_loss=30000, max_day_loss=30000, min_cash=50000, max_positions=3, max_orders=2, max_sell_qty=300))
    return tmp_path


def _submit(root, day=0, side='buy'):
    now = START.replace(day=int(DAYS[day][-2:]))
    journal = trading.Journal(root, now)
    stamp = now.isoformat()
    held = dict(code=SELL, name='虚构持仓', qty=200, sellable=200, cost=960, mark=1000)
    account = dict(account='acct-PRIVATE', asof=stamp, cash=1000000, available=1000000, equity=1200000,
                   pnl=0, permissions=['sh'], positions=[held], orders=[], fills=[])
    journal.sync(ExportFileAdapter(_save(root / 'snapshot.json', account)))
    code = BUY if side == 'buy' else SELL
    plan = dict(code=code, side=side, qty=200, price=1020 if side == 'buy' else 940, stop=930,
                strategy='shadow-v1', valid_from=stamp, valid_until=(now + timedelta(minutes=1)).isoformat())
    quote = dict(code=code, name='虚构标的', asof=stamp, prev=1000, last=1000, tradable=True, flow_ok=True, conflict=False)
    decision = dict(action=side, market_choice=code, evidence='私人备注', counter='反证', invalid='条件', missing=[])
    journal.prepare(_save(root / 'plan.json', dict(plan=plan, quote=quote, decision=decision)))
    journal.shadow()
    return journal


def _report(journal, status, prices=(), seconds=1):
    order = journal.state['order']
    created = datetime.fromisoformat(order['created_at'])
    journal.now = created + timedelta(seconds=seconds)
    fills = [dict(id=f'F{n}', qty=100, price=price, fee=500, tax=50 if order['side'] == 'sell' else 0,
                  at=(created + timedelta(seconds=n-1)).isoformat()) for n, price in enumerate(prices, 1)]
    row = {k: order[k] for k in ('id', 'code', 'side', 'price', 'qty')}
    row.update(status=status, fills=fills, filled=100 * len(fills), asof=journal.now.isoformat())
    journal.reconcile(_save(journal.root / 'report.json', row))


def _archive():
    for i, day in enumerate(DAYS):
        folder = paths.DAILY / day
        folder.mkdir(parents=True)
        _save(folder / 'summary.json', dict(day=day))
        pre = 10 if i < 2 else 10.5
        close = 10 if i == 0 else 10.5
        (folder / 'market.csv').write_text('code,name,open,close,preclose,amount,trade_date\n'
             f'{BUY},虚构标的,{pre},{close},{pre},1000000,{day}\n', encoding='utf-8')


def test_replay_cumulative_reports_isolated_orders_and_privacy(root):
    first = _submit(root)
    _report(first, 'partial', [995])
    _report(first, 'partial', [995], 2)
    _report(first, 'cancelled', [995], 3)
    second = _submit(root, 1, 'sell')
    _report(second, 'partial', [990])
    _report(second, 'filled', [990, 1010], 2)
    third = _submit(root, 2, 'sell')
    _report(third, 'expired', [950], 61)
    third.deliver(lambda *_: True)
    replayed = trading.Journal(root, third.now)
    result = trade_review.summarize(replayed)
    assert result == trade_review.summarize(third)
    scores = result['scores']
    assert '共 3 笔，买 1 / 卖 2，全部成交 1，部分成交后撤余 1 / 到期 1' in scores['影子委托']
    assert '4 笔成交，共 400 股，成交额 3945.00 元，费用 21.50 元（含税 1.50 元）' in scores['影子成交']
    assert '合计 +45.00 元' in scores['影子滑点']
    assert '新建 1 笔，买入当日不可卖 100 股，减仓 1 笔，清仓 1 笔' == scores['影子持仓']
    assert '可核 2/2 笔，扣费税后合计 +53.50 元' == scores['影子卖出已实现盈亏']
    assert {case['kind'] for case in result['cases']} == {'成功', '失败'} <= set(LIBRARIES)
    assert '+69.00 元' in result['cases'][0]['detail'] and '-15.50 元' in result['cases'][1]['detail']
    assert all(set(row) == {'area', 'title', 'priority', 'source', 'detail'} for row in result['findings'])
    text = json.dumps(result, ensure_ascii=False)
    for token in ('acct-PRIVATE', BUY, SELL, '私人备注', '虚构持仓', '虚构标的', 'F1', first.state['order']['id'],
                  second.state['order']['id'], third.state['order']['id']):
        assert token not in text


def test_empty_pending_conflicting_final_and_recovery(root):
    empty = trade_review.summarize(trading.Journal(root, START))
    assert empty['scores']['影子卖出已实现盈亏'] == '待核' and not empty['cases']
    j = _submit(root, side='sell')
    _report(j, 'partial', [990])
    j.reconcile()
    pending = trade_review.summarize(j)
    assert '未成交 0，待核 1' in pending['scores']['影子委托']
    assert any('状态未知 1' in gap and '已成交 100 股，未结余量 100 股' in gap for gap in pending['gaps'])
    _report(j, 'cancelled', [990], 2)
    with pytest.raises(ValueError, match='回报待核'):
        _report(j, 'cancelled', [999], 3)
    conflict = trade_review.summarize(trading.Journal(root, j.now))
    assert not conflict['cases'] and conflict['scores']['影子卖出已实现盈亏'] == '待核'
    assert any('回报冲突 1' in gap for gap in conflict['gaps'])
    _report(j, 'cancelled', [990], 4)
    assert '+24.50 元' in trade_review.summarize(j)['scores']['影子卖出已实现盈亏']


def test_terminal_without_execution_does_not_generate_results(root):
    for i, status in enumerate(('rejected', 'cancelled', 'expired')):
        j = _submit(root, i)
        _report(j, status, seconds=61)
    result = trade_review.summarize(j)
    assert '未成交 3，待核 0' in result['scores']['影子委托']
    assert '已撤 1，被拒 1，到期 1' in result['scores']['影子未成交']
    assert not result['cases'] and result['scores']['影子滑点'] == '待核'
    assert result['scores']['影子买后 1 日'] == '待核'


def test_cost_includes_fee_market_cutoff_and_trading_days(root):
    _archive()
    j = _submit(root)
    _report(j, 'cancelled', [995])
    early = trade_review.summarize(trading.Journal(root, START.replace(day=15, hour=14)))
    assert early['scores']['影子买后 10 日'] == '待核'
    assert any('未到期' in gap for gap in early['gaps'])
    final = trade_review.summarize(trading.Journal(root, START.replace(day=15, hour=15)))
    for n in (1, 3, 5, 10):
        assert '可比 1/1 笔，平均 +5.00%' in final['scores'][f'影子买后 {n} 日']


@pytest.mark.parametrize('issue', ['partial', 'discontinuous', 'missing'])
def test_incomplete_middle_session_never_bridged(root, issue):
    _archive()
    j = _submit(root)
    _report(j, 'filled', [995, 995])
    middle = paths.DAILY / DAYS[2]
    if issue == 'partial':
        _save(middle / 'summary.json', dict(day=DAYS[2], partial_snapshot=True))
    elif issue == 'discontinuous':
        market = middle / 'market.csv'
        market.write_text(market.read_text('utf-8').replace('10.5,1000000', '10.4,1000000'), encoding='utf-8')
    else:
        (middle / 'summary.json').unlink()
    result = trade_review.summarize(trading.Journal(root, START.replace(day=15, hour=16)))
    assert '+5.00%' in result['scores']['影子买后 1 日']
    for n in (3, 5, 10):
        assert result['scores'][f'影子买后 {n} 日'] == '待核'
    assert any('可比 0/1' in gap for gap in result['gaps'])
