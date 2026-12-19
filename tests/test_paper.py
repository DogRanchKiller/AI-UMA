import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pandas as pd
import pytest

from ashare import backup, daily, paper, paths
from helpers import make_bars, trading_days
from test_online import site, remotes, _git_at

A, B, C = 'sh600000', 'sz000001', 'sh600001'
DAYS = ['2026-12-08', '2026-12-09', '2026-12-10', '2026-12-11']


def buy(**kwargs):
    return dict(dict(code=A, mode='open', max_price=10, shares=100, stop=9.5,
                     max_days=3, reason='观察'), **kwargs)


def draft(*buys):
    return dict(signal_day=DAYS[0], action='trade', buys=list(buys), sells=[], stops=[], top5=[A, B, C], note='')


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


@pytest.mark.parametrize('days,trips,k', [(119, 40, 9), (120, 39, 0), (120, 40, 9), (120, 40, 10)])
def test_verdict(days, trips, k):
    agent = dict(equity=[20000], trades=[{'sell_day': DAYS[2]}]*trips, undetermined=False)
    shadow = dict(final=[20000]*k + [19999]*(200-k), undetermined=[False]*200)
    v = paper._verdict(days, dict(end_n=120, capital=20000), agent, shadow)
    assert (v['k_min'], v['k_max'], v['round_trips']) == (k, k, trips)
    assert v['vs_median'] == 1 and v['vs_capital'] == 0 and 'p' not in v
    assert ('第 119 / 120' in v['text']) == (days < 120)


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


def test_known_limit_ex_rights_on_target_day():
    # 模拟页写明的已知局限，12-08 不改结算：目标日正好 10 送 10，隔夜单的最高买价和止损不折算，
    # 按除权后的开盘价 5 元买进，下一个交易日按旧止损 9.5 元「开盘止损」卖出，股价其实没跌，也没有标记
    frame = make_bars(A, [10, 5, 5], opens=[10, 5, 5], days=DAYS[:3])
    lookup = {(r['date'], A): r for r in frame.to_dict('records')}
    lookup[(DAYS[1], A)]['preclose'] = 5
    t = paper.simulate({DAYS[1]: draft(buy())}, lookup, DAYS[1:3], 20000, paper.FEES)['trades'][0]
    assert (t['buy_price'], t['sell_day'], t['sell_price'], t['sell_reason'], t['flags']) == (5, DAYS[2], 5, '开盘止损', [])


@pytest.mark.parametrize('valid,missing,small,shown', [
    (107, 12, 0, '覆盖 107 / 119（89.92%，未达 90%）'),
    (108, 11, 0, '覆盖 108 / 119（90.76%）'),
    (107, 11, 1, '覆盖 107 / 118（90.68%）'),       # 名单只有 5 只的那晚和判定一样不进覆盖率
])
def test_rank_coverage_shows_fraction(valid, missing, small, shown):
    from ashare import web_paper
    statuses = [('valid', 20)] * valid + [('missing', 20)] * missing + [('missing', 5)] * small + [('empty', 0)]
    day = lambda i: (datetime(2026, 12, 8) + timedelta(days=i)).date().isoformat()
    nights = [dict(signal_day=day(i), target_day=day(i + 1), status=s, M=m, top_mean=None, pool_mean=None,
                   score=.1 if s == 'valid' else 0., undetermined=False) for i, (s, m) in enumerate(statuses)]
    R = paper._rank_verdict(nights, paper.RANKING, 120, 120)
    html = web_paper._paper_rank(dict(R, series=nights), paper.RANKING)
    assert (R['text'] == '覆盖不足 90%，不下结论') == (valid * 100 < 90 * (valid + missing))
    assert shown in html and '覆盖 90%' not in html


def test_rank_note_explains_whole_list_nights_without_changing_score():
    from ashare import web_paper
    nights = [dict(signal_day='2026-12-08', status='valid', M=4, top_mean=1., pool_mean=1., score=0., undetermined=False),
              dict(signal_day='2026-12-09', status='valid', M=9, top_mean=1., pool_mean=1., score=0., undetermined=True)]
    html = web_paper._paper_rank(dict(series=nights), paper.RANKING)
    assert html.count('全报，超额必为 0') == 1 and '当晚名单只有 4 只' in html and '>待核<' in html


def test_positions_reconcile_cash_value_and_sell_fees_to_equity():
    # 12-09 第一次结算的真实账：现金 12,748.93 + 3,489.00 + 3,744.00 − 卖费 6.77 − 6.91 = 19,968.25
    from ashare import web_paper
    ps = [dict(code='sz002046', name='国机精工', shares=100., buy_price=34.73, last_close=34.89, last_day='2026-12-09'),
          dict(code='sh601727', name='上海电气', shares=600., buy_price=6.28, last_close=6.24, last_day='2026-12-09')]
    fees = dict(commission=.00025, min_commission=5., stamp_sell=.0005, transfer=1e-5)
    html = web_paper._paper_positions(ps, 12748.93, 19968.25, fees, '2026-12-09')
    assert '7,233.00' in html and '13.68' in html and '待核' not in html and '沿用' not in html
    assert '待核' in web_paper._paper_positions(ps, 12748.93, 19970., fees, '2026-12-09')
    assert '沿用 2026-12-09' in web_paper._paper_positions(ps, 12748.93, 19968.25, fees, '2026-12-10')
    assert '不可核' in web_paper._paper_positions(ps, None, 19968.25, fees, '2026-12-09')


def test_rules_spell_out_open_at_limit_and_known_limits():
    from ashare import web_paper
    text = web_paper._paper_rules({})
    assert '开盘等于或低于挂价按开盘价成交' in text and '已知局限' in text and '除权除息' in text and '目标日戴帽' in text


@pytest.fixture
def market(site, remotes, monkeypatch):
    monkeypatch.setattr(paths, 'PAPER', site / 'paper')
    monkeypatch.setenv('GIT_ALLOW_PROTOCOL', 'file')
    now = datetime(2026, 12, 8, 18, 20, tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr(paper, '_now', lambda: now)
    folder = paths.DAILY / DAYS[0]
    folder.mkdir(parents=True)
    (folder / 'summary.json').write_text('{}')
    # sh600002 没取到收盘价（11-27 的名单里真有这种行）
    (folder / 'picks.csv').write_text(f'code,name,close\n{A},A,10\n{B},B,10\n{C},C,10\nsh600002,D,\n')
    paths.REPORTS.mkdir()
    (paths.REPORTS / f'{DAYS[0]}.md').write_text('test')
    (folder / 'published.txt').write_text('已发布', encoding='utf-8')
    monkeypatch.setattr(paths, 'BARS', site / 'bars.csv.gz')
    paths.BARS.touch()
    frames = [make_bars(c, [10, 11 if c == A else 10, 10], opens=[10, 11 if c == A else 10, 10],
                        days=DAYS[:3]) for c in (A, B, C)]
    frame = pd.concat(frames, ignore_index=True).astype({'high': float, 'close': float})
    monkeypatch.setattr(paper.bars, 'load', lambda: frame)
    monkeypatch.setattr(paper.net, 'get_json', lambda *args: {'data': {'sh000300': {'day':
        [[DAYS[0], 100, 100], [DAYS[1], 101, 102], [DAYS[2], 102, 103]]}}})
    paper.pack()
    return frame


def clock(monkeypatch, day, hour=18):
    now = datetime.fromisoformat(f'{day}T{hour:02d}:20:00+08:00')
    monkeypatch.setattr(paper, '_now', lambda: now)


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
    clock(monkeypatch, DAYS[1])
    assert paper.settle()['missed'] == [DAYS[0]]


def test_cli_utf8_pack_and_relative_draft(market, site):
    # 真实 -m 入口，子进程的数据目录和北京时间固定在临时市场。
    paper.bars.save(market, site / 'data/bars.csv.gz')
    (site / 'sitecustomize.py').write_text('''
import os
from datetime import datetime
from pathlib import Path
from ashare import paper, paths
root = Path.cwd()
paths.DATA = root / 'data'
paths.PAPER = paths.DATA / 'paper'
paths.LOG = paths.DATA / 'run.log'
paths.BARS = paths.DATA / 'bars.csv.gz'
paper.net.get_json = lambda *args: {'data': {'sh000300': {'day': []}}}
paths.DAILY = root / 'daily'
paths.REPORTS = root / 'reports'
paths.SITE = root / 'site'          # 交单后会重出模拟页、打包线上页：不碰正式的线上副本
paths.SITE_KEY = root / 'site_key.json'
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
    assert '线上模拟页尚未更新' in result.stderr  # 测试站没有发布密钥，不能把未发布说成锁单失败
    page = (site / 'reports' / '模拟.html').read_text(encoding='utf-8')
    assert '还没有单子' not in page and '2026-12-08' in page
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
    clock(monkeypatch, DAYS[2])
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


def test_corrections_and_adjustment(market, site, monkeypatch):
    file = site / 'draft.json'
    file.write_text(json.dumps(draft(buy(code=B))))
    assert '没有时间凭证' in paper.order(file)
    clock(monkeypatch, DAYS[2])
    ledger = paper.settle()
    assert ledger['agent']['equity'] == [19989.48, 19989.48]
    settled = (paths.PAPER / 'settled.csv').read_bytes()
    mask = (market.code == B) & (market.date == DAYS[2])
    market.loc[mask, ['adj', 'open', 'high', 'low', 'close', 'preclose']] = [2, 5, 5.2, 5, 5.2, 5]
    revised = paper.settle()
    pos = revised['agent']['positions'][0]
    assert (pos['shares'], pos['stop']) == (200, 4.75)
    assert pos['flags'] == [f'{DAYS[2]} 除权，按昨收折算'] and not revised['agent']['undetermined']
    assert revised['corrections'] == 1 and paper.settle() == revised
    assert settled == (paths.PAPER / 'settled.csv').read_bytes()
    assert paper._rows(paths.PAPER / 'corrections.csv')[0]['now'] == '20029.46'


def submit(site, data):
    file = site / 'draft.json'
    file.write_text(json.dumps(data), encoding='utf-8')
    return paper.order(file)


def publish(day):
    folder = paths.DAILY / day
    folder.mkdir(exist_ok=True)
    (folder / 'summary.json').write_text('{}')
    (folder / 'picks.csv').write_text(f'code,name,close\n{B},B,10\n')
    (paths.REPORTS / f'{day}.md').write_text(day)
    (folder / 'published.txt').write_text('已发布', encoding='utf-8')
    return folder / 'published.txt'


@pytest.mark.parametrize('top', [None, [], [A, A, C], [A, B, 'x'], [A, B, C, A], [A, B, {}]])
def test_top5_reject_and_audit(market, site, monkeypatch, top):
    bad = dict(draft(), action='none', top5=top)
    with pytest.raises(ValueError, match='top5'):
        submit(site, bad)
    with pytest.raises(ValueError, match='trade 单没有委托'):
        submit(site, draft())
    cfg = site / '.StanAgent/agents/paper-trader.md'
    cfg.parent.mkdir(parents=True)
    cfg.write_text('---\nmodel: demo\n---\n', encoding='utf-8')
    monkeypatch.setattr(paths, 'ROOT', site)
    monkeypatch.setattr(paths, 'HOME', site)
    submit(site, dict(draft(), action='none'))
    audit = paper._orders()[0]['agent']
    assert audit['model'] == 'demo' and audit['config_sha256'] == paper._digest(cfg)
    rows = paper._rows(paths.PAPER / 'rejects' / f'{DAYS[0]}.csv')
    assert audit['rejected'] == len(rows) == 2 and audit['reject_reasons'] == [r['errors'] for r in rows]
    assert rows[0]['draft_sha256'] == paper.hashlib.sha256(json.dumps(bad).encode()).hexdigest()


def test_empty_pool_and_registration(market, site, monkeypatch):
    config = paths.PAPER / 'account.json'
    account = paper._read(config)
    assert (account['version'], account['start'], account['ranking']) == (2, DAYS[0], paper.RANKING)
    assert len(account['spec_sha256']) == 3 and all(paper._digest(paths.ROOT/'docs'/k) == v
                                                   for k, v in account['spec_sha256'].items())
    folder = paths.PAPER / 'inputs' / DAYS[0]
    shutil.rmtree(folder)
    daily_dir = paths.DAILY / DAYS[0]
    (daily_dir/'picks.csv').write_text('code,name,close\n')
    (daily_dir/'published.txt').touch()
    paper.pack()
    submit(site, dict(draft(), action='none', top5=[]))
    clock(monkeypatch, DAYS[1])
    ledger = paper.settle()
    night, = ledger['ranking']['series']
    assert (night['M'], night['status'], ledger['verdict']['ranking']['counted']) == (0, 'empty', 0)
    assert paper._read(config) == account
    config.unlink()
    monkeypatch.setattr(paths, 'ROOT', site)
    with pytest.raises(daily.Skip, match='缺登记文件'):
        paper.settle()
    assert not config.exists()


@pytest.mark.parametrize('stop', [9, 9.01])
def test_intraday_stop_resealed_or_open(stop):
    quotes = [(10, 10, 10, 10), (10, 10, 9, 9)]
    result = run(quotes, buy(stop=stop))
    assert result['positions'][0]['pending_sell']
    t = run(quotes + [(9.2, 9.2, 9.2, 9.2)], buy(stop=stop))['trades'][0]
    assert (t['sell_day'], t['sell_price'], t['sell_reason']) == (DAYS[3], 9.2, '止损')
    t = run([quotes[0], (10, 10, 9, 9.1)], buy(stop=stop))['trades'][0]
    assert (t['sell_price'], t['sell_reason']) == (stop, '跌停打开' if stop == 9 else '止损')


def test_limit_sell_expires_after_reference_changes():
    state = dict(rules=dict(top_n=5, max_positions=2), positions=[dict(code=A, last_close=11)], signal_close={}, cash=0)
    limit = dict(code=A, mode='limit', limit_price=9.9)
    assert '高于跌停价' in '；'.join(paper._validate(dict(draft(), sells=[limit], top5=[]), state))
    frame = make_bars(A, [10.0, 9.9, 10.0], days=DAYS[1:])
    frame.loc[1, ['open', 'high', 'low', 'preclose']] = [9.9, 9.9, 9.9, 11]
    quotes = {(r['date'], A): r for r in frame.to_dict('records')}
    orders = {DAYS[1]: draft(buy(stop=8)), DAYS[2]: dict(sells=[dict(limit, limit_price=9.8)])}
    result = paper.simulate(orders, quotes, DAYS[1:], 20000, paper.FEES)
    assert not result['positions'][0]['pending_sell'] and result['trades'][0]['sell_day'] is None


@pytest.mark.parametrize('pre,adj,discarded,shares,unknown', [
    (10, float('nan'), False, 100, False), (5, float('nan'), False, 100, True),
    (5, 1, False, 200, False), (5, 1, True, 100, True)])
def test_adjustment_across_gap(pre, adj, discarded, shares, unknown):
    frame = make_bars(A, [10, 10], days=[DAYS[1], DAYS[3]])
    frame['adj'] = [float('nan'), adj]
    frame.loc[1, 'preclose'] = pre
    quotes = {(r['date'], A): r for r in frame.to_dict('records')}
    result = paper.simulate({DAYS[1]: draft(buy())}, quotes, DAYS[1:], 20000, paper.FEES,
                            discarded={(DAYS[2], A)} if discarded else set())
    pos, = result['positions']
    assert (pos['shares'], pos['last_day']) == (shares, DAYS[3])
    assert any('除权未核' in f for f in pos['flags']) == unknown
    assert result['undetermined']  # 中间缺一根日线本身待核


@pytest.mark.parametrize('bad', [0, float('nan')])
def test_bad_quotes_and_unknown_stock_in_small_pool(market, site, monkeypatch, bad):
    submit(site, draft(buy(code=B)))
    market.loc[(market.code == B) & (market.date == DAYS[1]), 'preclose'] = bad
    clock(monkeypatch, DAYS[2])
    ledger = paper.settle()
    t, = ledger['agent']['trades']
    assert (t['target_day'], t['status']) == (DAYS[1], '没买到：没有行情，待核')
    assert f'{DAYS[1]} {B} 行情不全，待核' in ledger['flags'] and ledger['agent']['undetermined']
    first = ledger['ranking']['series'][0]
    assert (first['M'], first['score'], first['stock_pending'], first['undetermined']) == (3, 0, True, False)


def test_bad_gap_propagates_to_position(market, site, monkeypatch):
    submit(site, draft(buy(code=B)))
    extra = make_bars(B, [10], days=[DAYS[3]])
    extra['preclose'] = 5
    market.loc[(market.code == B) & (market.date == DAYS[2]), 'high'] = float('inf')
    monkeypatch.setattr(paper.bars, 'load', lambda: pd.concat([market, extra]))
    clock(monkeypatch, DAYS[3])
    result = paper.settle()['agent']
    pos, = result['positions']
    assert pos['shares'] == 100 and f'{DAYS[3]} 跨缺口，除权未核' in pos['flags'] and result['undetermined']


def test_union_calendar_and_intraday_cache(market, site, monkeypatch):
    submit(site, draft(buy(code=B)))
    monkeypatch.setattr(paper.bars, 'load', lambda: market[market.date != DAYS[1]])
    clock(monkeypatch, DAYS[2], 12)
    ledger = paper.settle()
    t, = ledger['agent']['trades']
    assert ledger['days'] == [DAYS[1]] and t['target_day'] == DAYS[1] and '待核' in t['status']
    assert [r['day'] for r in paper._rows(paths.PAPER/'hs300.csv')] == DAYS[:2]
    clock(monkeypatch, DAYS[2])
    publish(DAYS[2])
    state = paper._read(paper.pack()/'state.json')
    assert state['positions'] == [] and state['equity'] == paper.settle()['agent']['equity'][-1]
    assert paper._index_curve(DAYS[0], DAYS[1:], {DAYS[0]: 100, DAYS[2]: 105}, 20000) == [None, 21000, None]


@pytest.mark.parametrize('ordered,removed,reason', [(False, False, ''), (True, False, '资料包校验失败'),
                                                     (True, True, '资料包不见了')])
def test_bad_pack_truncation(market, site, monkeypatch, ordered, removed, reason):
    if ordered:
        submit(site, draft(buy()))
    folder = paths.PAPER/'inputs'/DAYS[0]
    if removed:
        shutil.rmtree(folder)
    else:
        (folder/'holdings.csv').write_text('bad')
    clock(monkeypatch, DAYS[1])
    publish(DAYS[1])
    ledger = paper.settle()
    if ordered:
        assert ledger['blocked'] == dict(day=DAYS[1], reason=reason) and not ledger['days']
        assert ledger['pending'] == [dict(signal_day=DAYS[0], reason=reason)]
        with pytest.raises(daily.Skip, match='账户状态没核清'):
            paper.pack()
    else:
        night, = ledger['ranking']['series']
        assert (night['M'], night['status'], night['score']) == (None, 'missing', 0)
        assert ledger['days'] == [DAYS[1]] and not ledger['blocked'] and paper.pack().is_dir()


def test_start_without_pack_and_missing_start(market, monkeypatch):
    shutil.rmtree(paths.PAPER)
    clock(monkeypatch, DAYS[0], 17)
    assert paper.settle() is None and not (paths.PAPER/'account.json').exists()
    clock(monkeypatch, DAYS[1])
    ledger = paper.settle()
    assert ledger['account']['start'] == DAYS[0] and ledger['missed'] == DAYS[:1]
    assert ledger['ranking']['series'][0]['status'] == 'missing'
    (paths.PAPER/'hs300.csv').unlink()
    monkeypatch.setattr(paper.net, 'get_json', lambda *_: {})
    monkeypatch.setattr(paper.bars, 'load', lambda: market[market.date > DAYS[0]])
    ledger = paper.settle()
    assert ledger['blocked'] == dict(day=DAYS[0], reason='起始日不在日历里') and not ledger['days']


def test_calendar_gap_day_80_and_absent_signal(market, monkeypatch):
    dates = trading_days(83, datetime.fromisoformat(DAYS[0]).date())
    dates.pop(80)
    frame = make_bars(B, [10]*len(dates), days=dates)
    monkeypatch.setattr(paper.bars, 'load', lambda: frame)
    monkeypatch.setattr(paper.net, 'get_json', lambda *_: {})
    clock(monkeypatch, dates[-1])
    ledger = paper.settle()
    assert ledger['days'] == dates[1:80] and ledger['blocked'] == dict(day=dates[80], reason='日历没核清')
    for v in ledger['verdict'].values():
        assert all(x in v['text'] for x in (dates[79], dates[80], '日历没核清', '不下结论'))
    assert ledger['verdict']['ranking']['passed'] is None
    record = dict(order=dict(signal_day=DAYS[1]))
    result = paper._timeline([record], ledger['account'], market, [DAYS[0], DAYS[2]], {DAYS[2]: 100})
    assert result[2:5] == ([], [dict(signal_day=DAYS[1], reason='信号日不在日历里')],
                           dict(day=DAYS[1], reason='信号日不在日历里'))


@pytest.mark.parametrize('cause', ['早于名单', '摘要', '待发布', '日线重做'])
def test_pack_retries_whole_snapshot(market, monkeypatch, cause):
    shutil.rmtree(paths.PAPER/'inputs'/DAYS[0])
    marker = paths.DAILY/DAYS[0]/'published.txt'
    loads, sleeps = [], []
    def load():
        loads.append(1)
        if cause == '日线重做' and len(loads) == 1:
            os.utime(paths.BARS, (1000000, 1000000))
        return market
    def sleep(seconds):
        sleeps.append(seconds)
        if cause == '待发布':
            marker.write_text('等盘中页', encoding='utf-8')
    monkeypatch.setattr(paper.bars, 'load', load)
    monkeypatch.setattr(paper.time, 'sleep', sleep)
    if cause == '早于名单':
        os.utime(marker, (1000000, 1000000))
    elif cause == '待发布':
        marker.write_text('待发布', encoding='utf-8')
    elif cause == '摘要':
        copy = shutil.copyfile
        def corrupt(src, dst):
            copy(src, dst)
            if dst.name == '复盘.md':
                dst.write_text('wrong')
        monkeypatch.setattr(shutil, 'copyfile', corrupt)
    if cause in ('早于名单', '摘要'):
        with pytest.raises(daily.Skip, match='复盘正在重做'):
            paper.pack()
        assert len(loads) == 3 and sleeps == [20, 20] and not list((paths.PAPER/'inputs').iterdir())
    else:
        folder = paper.pack()
        assert len(loads) == (2 if cause == '日线重做' else 1) and sleeps == [20]
        manifest = paper._read(folder/'manifest.json')
        assert manifest['asof'].keys() == manifest['files'].keys() and manifest['asof']['state.json'] == DAYS[0]+' 收盘'
        assert paper._rows(folder/'holdings.csv') == []


def test_pack_holdings_and_late_receipt(market, site, monkeypatch):
    submit(site, draft(buy(code=B)))
    receipt = paths.PAPER/'orders'/f'{DAYS[0]}.receipt.json'
    paper._write(receipt, dict(pushed=True, commit='abc', local_time=DAYS[0]+'T19:01:02+08:00'))
    assert paper.settle()['pending'] == [dict(signal_day=DAYS[0], reason='待结算')]
    clock(monkeypatch, DAYS[1])
    publish(DAYS[1])
    rows = paper._rows(paper.pack()/'holdings.csv')
    assert [(r['code'], r['date']) for r in rows] == [(B,d) for d in DAYS[:2]]
    o, = paper.settle()['orders']
    assert o['evidence'] == '已推送，是否在 19:00 前以 Activity 页为准' and o['late_local'] and o['commit'] == 'abc'


def test_shadow_legal_draw_risk_and_funnel():
    leg = buy(max_price=99.90, stop=96.10)
    state = dict(signal_close={A:99.90, B:2.50, C:1000}, equity=20000)
    order = dict(draft(leg, leg), state=state, names={}, shadow=1, seed='abc')
    funds = Decimal(20000)
    assert paper._risk(Decimal('99.9'), Decimal('96.1'), 100, paper.FEES) == Decimal('395.01')
    assert paper._risk(Decimal('2.50'), Decimal('2.40'), 4000, paper.FEES) == Decimal('415.00')
    funnel = dict(sent=0, slot=0, cand=0, filled=0)
    attempts = []
    legs = paper._shadow_buys(order, {A}, funds, funds, paper.FEES, funnel, attempts)
    assert [(b['code'], b['shares']) for b in legs] == [(B, 3800)]
    assert funnel == dict(sent=2, slot=1, cand=1, filled=0)
    assert attempts[1]['reason'] == '没名额'
    paper._shadow_buys(order, {A}, Decimal(1), funds, paper.FEES, funnel, attempts)
    assert attempts[-1]['reason'] == '没候选'
    frame = make_bars(B, [2.5], days=[DAYS[1]])
    quotes = {(DAYS[1], B): frame.to_dict('records')[0]}
    result = paper.simulate({DAYS[1]: order}, quotes, DAYS[1:2], funds, paper.FEES, mechanical=True)
    repeat = paper.simulate({DAYS[1]: order}, quotes, DAYS[1:2], funds, paper.FEES, mechanical=True)
    assert result == repeat and result['funnel'] == dict(sent=2, slot=2, cand=2, filled=1)
    assert all(t['planned_risk'] <= 400 and t['code'] != C for t in result['trades'])


def test_ranking_stop_fractional_fees_and_limit():
    frame = make_bars(A, [12.03, 12.03], days=DAYS[1:3], lows=[11, 10])
    lookup = {(r['date'], A):r for r in frame.to_dict('records')}
    def score():
        return paper._rank_return(A, DAYS[0], DAYS[1], lookup, DAYS[1:3], {A:12}, paper.FEES, paper.RANKING)
    # 按 12.03 开盘买，止损 11.19，卖出金额 9301.75，费 9.74；买入费 5.10。
    assert score() == ((Decimal('9301.75') - Decimal('9.74') - Decimal('10005.10')) / Decimal('10005.10'), False)
    lookup[DAYS[1], A]['open'] = 13.23
    assert score() == (0, False)
    lookup[DAYS[1], A]['preclose'] = 13
    assert score() == (0, False)  # 目标日没涨停，但超过信号日上限
    del lookup[DAYS[1], A]
    assert score() == (0, True)


def test_newey_west_and_rank_decisions():
    assert paper._newey_west([], 5) == (None, None, None)
    assert paper._newey_west([2.5], 5) == (2.5, None, None)
    assert paper._newey_west([0]*6, 5) == (0, None, None)
    se = (179/216)**.5
    assert paper._newey_west([1, 2, 3, 4, 5, 6], 2) == pytest.approx((3.5, se, 3.5/se))
    assert paper._t_crit(119, .05) == pytest.approx(1.65776, abs=.0001)
    row = dict(status='valid', M=6, score=0, undetermined=False)
    def verdict(rows):
        return paper._rank_verdict(rows, paper.RANKING, 120, 120)
    coverage = verdict([row, dict(row, M=None, status='missing'), dict(row, M=3), dict(row, M=0, status='empty')])
    assert coverage['coverage'] == .5 and coverage['passed'] is None and '覆盖不足' in coverage['text']
    for rows in ([], [row], [row]*3):
        v = verdict(rows)
        assert v['t'] is v['t_crit'] is v['passed'] is None
    uncertain = verdict([dict(row, undetermined=True)])
    assert uncertain['alt'] == dict(mean=None, t=None) and '待核' in uncertain['text']
    for sign in (1, -1):
        v = verdict([dict(row, score=sign*(1+i%2)) for i in range(120)])
        assert v['passed'] == (sign == 1) and v['mean'] == sign*1.5


def test_account_unknown_shadow_bounds():
    account = dict(end_n=120, capital=20000)
    shadow = dict(final=[20000, 21000, 19000, 18000], undetermined=[False, True, True, False])
    agent = dict(equity=[20000], trades=[], undetermined=False)
    v = paper._verdict(1, account, agent, shadow)
    assert (v['k_min'], v['k_max'], v['k_est']) == (1, 3, None) and '1–3' in v['text']
    v = paper._verdict(1, account, dict(agent, undetermined=True), shadow)
    assert (v['k_min'], v['k_max'], v['k_est']) == (None, None, 2) and '暂估' in v['text']


def test_fingerprint_coverage(monkeypatch):
    first = paper._fingerprint()
    with monkeypatch.context() as mp:
        mp.setattr(paper.board, 'LIMIT', Decimal('1.11'))
        assert paper._fingerprint() != first
    seen = set()
    original = paper.inspect.getsource
    def getsource(func):
        seen.add(func.__name__)
        return original(func) + ('\n# test' if func is paper._validate else '')
    monkeypatch.setattr(paper.inspect, 'getsource', getsource)
    assert paper._fingerprint() != first
    assert {'_validate', '_valid_price', '_sealed', '_check_copy', '_calendar', '_rank_return', '_rank_nights',
            '_newey_west', '_t_crit', '_rank_verdict', 'limit_up', 'limit_down', '_index_curve'} <= seen


def test_large_pool_ranking_reuses_scores_and_marks_only_valid_unknown(monkeypatch):
    codes = [f'sh60000{i}' for i in range(6)]
    account = dict(start=DAYS[0], fees=paper.FEES, ranking=paper.RANKING)
    packs = {DAYS[0]:dict(signal_close=dict.fromkeys(codes, 10))}
    orders = {DAYS[1]:dict(top5=codes[:5])}
    lookup = {}
    for code in codes[:5]:
        frame = make_bars(code, [10, 10.5], days=DAYS[1:3])
        lookup.update({(r['date'], code):r for r in frame.to_dict('records')})
    actual, calls = paper._rank_return, []
    def count(code, *args):
        calls.append(code)
        return actual(code, *args)
    monkeypatch.setattr(paper, '_rank_return', count)
    series = paper._rank_nights(DAYS[1:3], packs, orders, lookup, account, set())
    valid, missing = series
    assert calls == codes and valid['M'] == 6 and valid['undetermined'] and valid['stock_pending']
    assert valid['top_mean'] > valid['pool_mean'] > 0 and valid['score'] == pytest.approx(valid['top_mean']/6)
    assert missing['M'] is None and missing['score'] == 0 and not missing['undetermined']
    assert paper._rank_nights(DAYS[1:3], packs, orders, lookup, account, set()) == series
    missing, = paper._rank_nights(DAYS[1:2], packs, {}, lookup, account, set())
    assert missing['M'] == 6 and missing['stock_pending'] and not missing['undetermined'] and missing['score'] == 0


def test_pack_without_current_local_day(market, monkeypatch):
    clock(monkeypatch, DAYS[1])
    publish(DAYS[1])
    monkeypatch.setattr(paper.bars, 'load', lambda: market[market.date != DAYS[1]])
    with pytest.raises(daily.Skip, match='缺今天的市场日线'):
        paper.pack()
    assert not (paths.PAPER/'inputs'/DAYS[1]).exists()


def test_curve_breaks_at_missing_index_and_names_last_day():
    from ashare import web_paper
    days = ['2026-12-09', '2026-12-10', '2026-12-11', '2026-12-14']
    L = dict(account=dict(capital=20000, end_n=120), days=days, agent=dict(equity=[20000]*4),
             hs300=[20000, None, 20100, None], shadow={}, verdict={})
    curve = web_paper._paper_curve(L)
    assert curve.count('<polyline class="hs300"') == 2 and curve.count('<polyline class="agent"') == 1
    assert '12-14 缺，这是 12-11 的' in web_paper._paper_kpis(L)


def test_history_chart_draws_missing_not_zero():
    from ashare import web_history
    rows = [dict(day='2026-12-04', zt=32, dt=None, mood='偏弱'), dict(day='2026-12-07', zt=47, dt=41, mood='一般')]
    svg = web_history._hist_chart(rows)
    assert svg.count('<rect class="miss"') == 1 and '跌停 没取到' in svg and '不是 0 家' in svg
    assert 'class="miss"' not in web_history._hist_chart(rows[1:])


def test_trades_pair_with_mechanical_and_show_fees():
    from ashare import web_paper
    quotes, leg = [(10, 10, 10, 10), (10, 10.5, 10, 10), (10, 10, 10, 10.1)], buy(max_days=2)
    agent, mirror = run(quotes, leg, sell=True)['trades'], run(quotes, leg, sell=True, mechanical=True)['trades']
    assert (agent[0]['pnl'], mirror[0]['pnl']) == (9.47, -0.53)      # agent 10.2 限价卖，机械第 2 天到期按收盘 10.1
    html = web_paper._paper_trades(agent, mirror)
    assert '到期' in html and 'agent 多 <span class="up">+10</span> 元' in html and '费 10.53（1.05%）' in html
    assert '没买到' in web_paper._paper_trades(agent, [dict(mirror[0], buy_price=None, status='没买到：现金不足')])
    held = run(quotes[:2], leg, sell=True, mechanical=True)['trades']
    assert '拿着' in web_paper._paper_trades(agent, held) and 'agent 多' not in web_paper._paper_trades(agent, held)


def test_zero_settled_days_do_not_show_rank():
    from ashare import web_paper
    L = dict(account=dict(capital=20000, end_n=120), days=[], agent={}, shadow=dict(final=[20000]*200),
             verdict=dict(account=dict(k_min=200, k_max=200, round_trips=0), ranking={}))
    L['verdict']['account']['text'] = '第 0 / 120 天……200 个替身里有 200 个不低于 A1'
    html = web_paper._paper_kpis(L)
    assert '还没有结算日' in html and '200<small' not in html and '200 个不低于' not in html


def test_mirror_reports_its_actual_fill_even_if_agent_missed():
    from ashare import web_paper
    quotes = [(10, 10, 10, 10), (10, 10.5, 10, 10)]
    held = run(quotes)['trades'][0]
    sold = run(quotes, sell=True)['trades'][0]
    missed = dict(held, buy_price=None, status='没买到：现金不足')
    assert '拿着' in web_paper._mirror_cell(missed, held)
    assert '12-10' in web_paper._mirror_cell(missed, sold)
    assert '不比' in web_paper._mirror_cell(missed, sold)
    assert '没买到' not in web_paper._mirror_cell(sold, None)
    assert '名额' not in web_paper._mirror_cell(sold, dict(missed, status='没买到：没有行情，待核'))


# 下面几条只锁住现有结算口径（12-09 同类项目借鉴 B 部分第 2 条），不改 paper.py。
FIVE = DAYS + ['2026-12-14']


def bars_of(rows, days=FIVE):
    """rows: 每天 (开, 高, 低, 收)；None 表示那天没有行情。第一天是信号日。"""
    kept = [(d, r) for d, r in zip(days, rows) if r is not None]
    op, high, low, close = zip(*(r for _, r in kept))
    frame = make_bars(A, list(close), opens=list(op), highs=list(high), lows=list(low), days=[d for d, _ in kept])
    return {(r['date'], A): r for r in frame.to_dict('records')}


@pytest.mark.parametrize('base,low,limit,bought', [
    (1.50, 1.50, 1.50, 1.50),     # 0.3% 阈值 1.4955 四舍五入到 1.50：碰价就成交
    (1.67, 1.67, 1.67, None),     # 1.66499 → 1.66，要再低一分
    (1.67, 1.66, 1.67, 1.67),
])
def test_cheap_limit_buy_threshold_rounds_to_cent(base, low, limit, bought):
    lookup = bars_of([(base,)*4, (base + .02, base + .03, low, base + .01)], FIVE[:2])
    orders = {FIVE[1]: draft(buy(mode='limit', limit_price=limit, stop=round(base*.9, 2)))}
    t = paper.simulate(orders, lookup, FIVE[1:2], 20000, paper.FEES)['trades'][0]
    assert t['buy_price'] == bought


@pytest.mark.parametrize('price,high,sold', [(1.50, 1.50, True), (1.67, 1.67, False), (1.67, 1.68, True)])
def test_cheap_limit_sell_threshold_rounds_to_cent(price, high, sold):
    lookup = bars_of([(price,)*4, (price,)*4, (price - .02, high, price - .02, price - .01)], FIVE[:3])
    orders = {FIVE[1]: draft(buy(max_price=price, stop=round(price*.9, 2))),
              FIVE[2]: dict(sells=[dict(code=A, mode='limit', limit_price=price)], stops=[])}
    t = paper.simulate(orders, lookup, FIVE[1:3], 20000, paper.FEES)['trades'][0]
    assert (t['sell_price'] == price) == sold


def test_open_at_limit_then_opens_open_vs_limit_order():
    # 开 11.00（涨停价）、最低 10.99：开盘单作废；挂 11.00 的限价单按开盘价 11.00 记账（不证明开盘排得到）
    lookup = bars_of([(10,)*4, (11, 11, 10.99, 11)], FIVE[:2])
    run_leg = lambda leg: paper.simulate({FIVE[1]: draft(leg)}, lookup, FIVE[1:2], 20000, paper.FEES)['trades'][0]
    assert run_leg(buy(max_price=11))['status'] == '没买到：开盘涨停'
    t = run_leg(buy(mode='limit', limit_price=11, stop=10.4))
    assert (t['buy_price'], t['status']) == (11, '买到')


def test_missing_bar_drops_new_open_sell_but_keeps_pending():
    # 目标日没有行情：前一晚交的开盘卖单不转待卖，下一天也不卖；原来就待卖的，复牌后照卖
    flat = (10, 10, 10, 10)
    lookup = bars_of([flat, flat, None, (10.2, 10.3, 10.1, 10.2)], FIVE[:4])
    orders = {FIVE[1]: draft(buy()), FIVE[2]: dict(sells=[dict(code=A, mode='open')], stops=[])}
    result = paper.simulate(orders, lookup, FIVE[1:4], 20000, paper.FEES)
    assert result['trades'][0]['sell_day'] is None and not result['positions'][0]['pending_sell']
    assert result['trades'][0]['flags'] == [f'{FIVE[2]} 没有行情，待核']
    lookup = bars_of([flat, flat, (9, 9, 9, 9), None, (9.1, 9.3, 9.0, 9.2)])
    result = paper.simulate({FIVE[1]: draft(buy())}, lookup, FIVE[1:], 20000, paper.FEES)
    t = result['trades'][0]
    assert (t['sell_day'], t['sell_price'], t['sell_reason']) == (FIVE[4], 9.1, '开盘止损')


def test_ex_rights_sell_reconciles_cash():
    # 10 元买 100 股 → 10 送 10（昨收 5）→ 到期 5 元卖 200 股：毛额 1,000，买费 5.01，卖费 5.51，净亏 10.52
    lookup = bars_of([(10,)*4, (10,)*4, (5,)*4], FIVE[:3])
    lookup[(FIVE[2], A)]['preclose'] = 5
    result = paper.simulate({FIVE[1]: draft(buy(max_days=1))}, lookup, FIVE[1:3], 20000, paper.FEES)
    t = result['trades'][0]
    assert (t['shares'], t['buy_fee'], t['sell_price'], t['sell_fee'], t['pnl']) == (100, 5.01, 5, 5.51, -10.52)
    assert t['flags'] == [f'{FIVE[2]} 除权，按昨收折算'] and t['sell_reason'] == '到期'
    assert result['daily'][-1]['cash'] == 19989.48


def test_prices_after_last_counted_day_change_nothing(market, site, monkeypatch):
    # 终点以后的行情怎么改，算到终点为止的账户、机械卖法、替身、前 5 榜都不变（终点这里取第 1 个交易日）
    submit(site, draft(buy(code=B)))
    config = paths.PAPER / 'account.json'
    account = json.loads(config.read_text(encoding='utf-8'))
    config.write_text(json.dumps(dict(account, end_n=1), ensure_ascii=False), encoding='utf-8')
    clock(monkeypatch, DAYS[2])
    keys = ('days', 'agent', 'mirror', 'shadow', 'ranking', 'verdict')
    before = {k: paper.settle()[k] for k in keys}
    later = market.date == DAYS[2]
    market.loc[later, ['open', 'high', 'low', 'close']] = [5, 20, 4, 19]
    after = {k: paper.settle()[k] for k in keys}
    assert before['days'] == [DAYS[1]] and before == after
