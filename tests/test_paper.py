import json
import os
import subprocess
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pandas as pd
import pytest

from ashare import backup, daily, paper, paths
from helpers import make_bars
from test_online import site, remotes, _git_at

A, B, C = 'sh600000', 'sz000001', 'sh600001'
DAYS = ['2026-12-08', '2026-12-09', '2026-12-10', '2026-12-11']


def buy(**kwargs):
    return dict(dict(code=A, mode='open', max_price=10, shares=100, stop=9.5,
                     max_days=3, reason='观察'), **kwargs)


def draft(*buys):
    return dict(signal_day=DAYS[0], action='trade', buys=list(buys), sells=[], stops=[], note='')


def run(quotes, leg=None, *, sell=False, mechanical=False):
    # 昨收由 make_bars 按前一根日线生成。
    days = DAYS[:len(quotes)+1]
    op, high, low, close = zip((10, 10, 10, 10), *quotes)
    frame = make_bars(A, list(close), opens=list(op), highs=list(high), lows=list(low), days=days)
    lookup = {(r['date'], A): r for r in frame.to_dict('records')}
    orders = {DAYS[1]: draft(leg or buy())}
    if sell:
        orders[DAYS[2]] = dict(sells=[dict(code=A, mode='limit', limit_price=10.2)], stops=[])
    return paper.simulate(orders, lookup, days[1:], 20000, paper.FEES, mechanical=mechanical)


@pytest.mark.parametrize('op,low,leg,price,status', [
    (11, 10, buy(max_price=11), None, '没买到：开盘涨停'),
    (10.01, 10, buy(), None, '没买到：高于最高买价'),
    (9.9, 9.8, buy(mode='limit', limit_price=10), 9.9, '买到'),
    (10.1, 9.97, buy(mode='limit', limit_price=10), 10, '买到'),
    (10.1, 9.98, buy(mode='limit', limit_price=10), None, '没买到：未穿价'),
    (11, 11, buy(mode='limit', limit_price=11), None, '没买到：一字涨停'),
])
def test_buy(op, low, leg, price, status):
    result = run([(op, op, low, op)], leg)['trades'][0]
    assert (result['buy_price'], result['status']) == (price, status)


def test_t1_gap_and_fees():
    result = run([(10, 10, 9.1, 10), (9.4, 10, 9.2, 9.8)])
    t = result['trades'][0]
    assert (t['sell_day'], t['sell_price'], t['sell_reason']) == (DAYS[2], 9.4, '开盘止损')
    assert (t['buy_fee'], t['sell_fee'], t['pnl'], t['planned_risk']) == (5.01, 5.48, -70.49, 60.50)
    assert result['daily'][0]['equity'] == 19989.48
    assert paper._fee(22020, paper.FEES, True) == Decimal('16.74')
    assert paper._fee(1000, paper.FEES) == Decimal('5.01')


def test_limit_down_pending_and_reopen():
    quotes = [(10, 10, 10, 10), (9, 9, 9, 9)]
    assert run(quotes)['positions'][0]['pending_sell']
    assert run(quotes + [(8.9, 9, 8.8, 9)])['trades'][0]['sell_price'] == 8.9
    t = run([quotes[0], (9, 9.1, 9, 9)])['trades'][0]
    assert (t['sell_price'], t['sell_reason']) == (9, '跌停打开')


def test_expiry_down_limit():
    # 买入后先上涨，提高次日跌停价；到期当天未触止损。
    result = run([(10, 11, 10, 11), (10, 10, 9.9, 9.9)], buy(stop=9.80, max_days=1))
    assert result['positions'][0]['pending_sell']
    assert result['trades'][0]['sell_price'] is None


def test_sell_priority_and_mechanical():
    flat = (10, 10, 10, 10)
    assert run([flat, (10, 10.5, 9.4, 10)], sell=True)['trades'][0]['sell_reason'] == '止损'
    assert run([flat, (10, 10.5, 10, 10)], sell=True)['trades'][0]['sell_price'] == 10.2
    assert run([flat, (10, 10.5, 10, 10)], sell=True, mechanical=True)['positions']


@pytest.mark.parametrize('days,trips,k,text', [(119, 40, 9, '不能当结论'),
    (120, 39, 0, '样本不足'), (120, 40, 9, '比较里领先随机'), (120, 40, 10, '没有领先随机')])
def test_verdict(days, trips, k, text):
    v = paper._verdict(days, 120, [{'sell_day': DAYS[2]}] * trips, [20000]*k + [19999]*(200-k), 20000)
    assert v['k'] == k and text in v['text']
    if k == 9:
        assert v['p'] == pytest.approx(0.04975124378109453)


def test_pending_hold_on_missing_bar_and_stop_update():
    frame = make_bars(A, [10, 10, 10.3], opens=[10, 10, 10.2], days=[DAYS[0], DAYS[1], DAYS[3]])
    lookup = {(r['date'], A): r for r in frame.to_dict('records')}
    orders = {DAYS[1]: draft(buy()), DAYS[2]: dict(stops=[dict(code=A, stop=10.4)])}
    result = paper.simulate(orders, lookup, DAYS[1:], 20000, paper.FEES)
    trade = result['trades'][0]
    assert trade['sell_day'] == DAYS[3] and trade['sell_price'] == 10.2
    assert trade['flags'] == [f'{DAYS[2]} 没有行情，待核']
    mirror = paper.simulate(orders, lookup, DAYS[1:], 20000, paper.FEES, mechanical=True)
    assert mirror['positions'][0]['held_days'] == 1 and mirror['positions'][0]['stop'] == 9.5


@pytest.fixture
def market(site, remotes, monkeypatch):
    monkeypatch.setattr(paths, 'PAPER', site / 'paper')
    monkeypatch.setenv('GIT_ALLOW_PROTOCOL', 'file')
    now = datetime(2026, 12, 8, 18, 20, tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr(paper, '_now', lambda: now)
    folder = paths.DAILY / DAYS[0]
    folder.mkdir(parents=True)
    (folder / 'summary.json').write_text('{}')
    (folder / 'published.txt').write_text('已发布', encoding='utf-8')
    # sh600002 没取到收盘价（11-27 的名单里真有这种行）
    (folder / 'picks.csv').write_text(f'code,name,close\n{A},A,10\n{B},B,10\n{C},C,10\nsh600002,D,\n')
    paths.REPORTS.mkdir()
    (paths.REPORTS / f'{DAYS[0]}.md').write_text('test')
    frames = [make_bars(c, [10, 11 if c == A else 10, 10], opens=[10, 11 if c == A else 10, 10],
                        days=DAYS[:3]) for c in (A, B, C)]
    frame = pd.concat(frames, ignore_index=True).astype({'high': float, 'close': float})
    monkeypatch.setattr(paper.bars, 'load', lambda: frame)
    monkeypatch.setattr(paper.net, 'get_json', lambda *args: {'data': {'sh000300': {'day':
        [[DAYS[0], 100, 100], [DAYS[1], 101, 102], [DAYS[2], 102, 103]]}}})
    paper.pack()
    return frame


@pytest.mark.parametrize('legs,reason', [([buy(shares=1000, stop=9)], '2%'),
    ([buy(shares=2000, stop=9.99)], '现金'), ([buy(), buy(code=B), buy(code=C)], '名额'),
    ([buy(code='sh600002')], '收盘价'), ([buy(code='sh600003')], '名单'), ([buy(), buy()], '重复')])
def test_invalid(market, site, legs, reason):
    file = site / 'draft.json'
    file.write_text(json.dumps(draft(*legs)))
    with pytest.raises(ValueError, match=reason):
        paper.order(file)
    assert not (paths.PAPER / 'orders').exists()


def test_deadline(market, site, monkeypatch):
    now = paper._now().replace(hour=19, minute=0)
    monkeypatch.setattr(paper, '_now', lambda: now)
    file = site / 'draft.json'
    file.write_text(json.dumps(draft(buy())))
    with pytest.raises(ValueError, match='19:00'):
        paper.order(file)
    with pytest.raises(daily.Skip):
        paper.pack()
    assert paper.settle()['missed'] == [DAYS[0]]


def test_cli_utf8_pack_and_relative_draft(market, site):
    # 真实 -m 入口，子进程的数据目录和北京时间固定在临时市场。
    (site / 'sitecustomize.py').write_text('''
import os
from datetime import datetime
from pathlib import Path
from ashare import paper, paths
root = Path.cwd()
paths.DATA = root / 'data'
paths.PAPER = paths.DATA / 'paper'
paths.DAILY = root / 'daily'
paths.REPORTS = root / 'reports'
paper._now = lambda: datetime.fromisoformat('2026-12-08T18:20:00+08:00')
''', encoding='utf-8')
    env = dict(os.environ, PYTHONIOENCODING='gbk', PYTHONPATH=os.pathsep.join(
        map(str, (site, Path(paper.__file__).resolve().parents[1]))))
    cmd = [sys.executable, '-m', 'ashare', 'paper']
    options = dict(cwd=site, env=env, capture_output=True, encoding='utf-8')
    assert subprocess.run([*cmd, 'pack'], **options).returncode == 0
    rel = 'data/paper/drafts/2026-12-08.json'
    (site / rel).parent.mkdir()
    (site / rel).write_text(json.dumps(draft(buy())))
    result = subprocess.run([*cmd, 'order', rel], **options)
    assert result.returncode == 0 and '单子收下了' in result.stdout
    repeat = subprocess.run([*cmd, 'order', rel], **options)
    assert repeat.returncode == 1 and '已经交单' in repeat.stderr


def test_seal_shadow_and_private_push(market, site, remotes, monkeypatch):
    (site / 'backup_enabled').touch()
    file = site / 'draft.json'
    file.write_text(json.dumps(draft(buy())))
    assert '已推送' in paper.order(file)
    with pytest.raises(ValueError, match='已经交单'):
        paper.order(file)
    receipt = paper._read(paths.PAPER / 'orders' / f'{DAYS[0]}.receipt.json')
    assert receipt['commit'] == _git_at(remotes[1], 'rev-parse', 'main')
    files = _git_at(remotes[1], 'ls-tree', '-r', '--name-only', 'main').splitlines()
    assert set(files) == {'paper/account.json', f'paper/inputs/{DAYS[0]}/manifest.json', f'paper/orders/{DAYS[0]}.json'}
    ledger = paper.settle()
    assert ledger['agent']['trades'][0]['status'] == '没买到：开盘涨停'
    assert set(ledger['shadow']['final']) == {20000, 19989.48}
    assert ledger['hs300'] == [20400, 20600]
    assert ledger['code_changed'] is False
    monkeypatch.setattr(paper.net, 'get_json', lambda *args: pytest.fail('不应再次取数'))
    later = paper._now() + timedelta(minutes=1)
    monkeypatch.setattr(paper, '_now', lambda: later)
    assert paper.settle() == ledger
    backup.sync(print, DAYS[0])
    files = _git_at(remotes[1], 'ls-tree', '-r', '--name-only', 'main').splitlines()
    assert f'paper/orders/{DAYS[0]}.receipt.json' in files and 'paper/ledger.json' in files
    assert not any('state.json' in f or 'hs300' in f for f in files)


def test_corrections_and_adjustment(market, site):
    file = site / 'draft.json'
    file.write_text(json.dumps(draft(buy(code=B))))
    assert '没有时间凭证' in paper.order(file)
    ledger = paper.settle()
    assert ledger['agent']['equity'] == [19989.48, 19989.48]
    settled = (paths.PAPER / 'settled.csv').read_bytes()
    mask = (market.code == B) & (market.date == DAYS[2])
    market.loc[mask, ['adj', 'open', 'high', 'low', 'close', 'preclose']] = [2, 5, 5.2, 5, 5.2, 5]
    revised = paper.settle()
    pos = revised['agent']['positions'][0]
    assert (pos['shares'], pos['stop']) == (200, 4.75)
    assert '复权因子变了' in pos['flags'][0]
    assert revised['corrections'] == 1 and paper.settle() == revised
    assert settled == (paths.PAPER / 'settled.csv').read_bytes()
    assert paper._rows(paths.PAPER / 'corrections.csv')[0]['now'] == '20029.46'
