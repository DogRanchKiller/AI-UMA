import json
from datetime import datetime

import pandas as pd
import pytest

from ashare import __main__ as cli
from ashare import backup, daily, paper, paths
from helpers import make_bars
from test_online import site, remotes, _git_at
from test_paper import DAYS, buy, clock, draft


DAY = DAYS[0]
A, B, C, D, E, F, G = CODES = [f'sh60000{i}' for i in range(7)]


@pytest.fixture
def market(site, remotes, monkeypatch):
    monkeypatch.setattr(paper, 'A2_START', DAY)
    monkeypatch.setenv('GIT_ALLOW_PROTOCOL', 'file')
    clock(monkeypatch, DAY)
    folder = paths.DAILY / DAY
    folder.mkdir(parents=True)
    (folder / 'summary.json').write_text('{}')
    rows = [f'{c},{c[-1]},10,{"ladder" if c == A else "first"}' for c in CODES]
    rows += [f'{B},1,10,pullback', 'sh600010,missing,,first']
    (folder / 'picks.csv').write_text('code,name,close,list\n' + '\n'.join(rows) + '\n')
    paths.REPORTS.mkdir()
    (paths.REPORTS / f'{DAY}.md').write_text('report')
    (folder / 'published.txt').write_text('已发布', encoding='utf-8')
    monkeypatch.setattr(paths, 'BARS', site / 'bars.csv.gz')
    paths.BARS.touch()
    # A 次日开盘涨停，其余六只都是平价买入、平价估值。
    frames = [make_bars(c, [10, 11 if c == A else 10, 10], opens=[10, 11 if c == A else 10, 10],
                        days=DAYS[:3]) for c in CODES]
    frame = pd.concat(frames, ignore_index=True)
    monkeypatch.setattr(paper.bars, 'load', lambda: frame)
    calls = []
    def index(*args):
        calls.append(args)
        return {'data': {'sh000300': {'day': [[d, 100, 100] for d in DAYS[:3]]}}}
    monkeypatch.setattr(paper.net, 'get_json', index)
    return frame, calls


def proposal(**kwargs):
    leg = buy(code=B, wrong_if='破前低', stop_basis='信号日低点')
    return dict(draft(leg), **dict({'top5': CODES[1:6], 'top5_notes': ['观察'] * 5}, **kwargs))


def submit(site, data, account='A2'):
    file = site / 'draft.json'
    file.write_text(json.dumps(data), encoding='utf-8')
    return paper.order(file, account=account)


def snapshot(root):
    return {p.relative_to(root): paper._digest(p) for p in root.rglob('*') if p.is_file()}


def test_pack_cards_manifest_and_registration(market, monkeypatch):
    frame, _ = market
    frame.loc[(frame.code == C) & (frame.date == DAY), 'date'] = '2026-12-07'
    frame.drop(frame[frame.code == G].index, inplace=True)
    folder = paper.pack(account='A2')
    assert folder == paths.PAPER.parent / 'paper-a2' / 'inputs' / DAY
    assert {p.name for p in folder.glob('k_*.md')} == {f'k_{c}.md' for c in CODES[:-1]}
    manifest = paper._read(folder / 'manifest.json')
    assert set(manifest['files']) == {p.name for p in folder.iterdir()} - {'manifest.json'}
    assert all(manifest['asof'][f'k_{c}.md'] == DAY + ' 收盘' for c in CODES[:-1])
    lines = (folder / f'k_{B}.md').read_text(encoding='utf-8').splitlines()
    assert lines[:4] == [f'# {B} 1', '名单：首板、回调', '走势：均线缠绕；收在近 1 日最高；近 1 天没涨停',
                         '关键价：信号日收盘 10.00，最低 10.00，10 日线 —；近 1 天没涨停']
    assert lines[4:8] == ['价格是前复权（最后一根等于实际价），成交量单位是手，zt=1 是当天收盘涨停。', '', '```csv',
                          'date,open,high,low,close,pct,volume,ma5,ma10,ma20,zt']
    assert lines[8:] == ['12-08,10.0,10.0,10.0,10.0,0.0,1000,,,,0', '```']
    assert '关键价' not in (folder / f'k_{C}.md').read_text(encoding='utf-8')
    assert '走势：这只本日没有有效日线，最后一根是 12-07' in (folder / f'k_{C}.md').read_text(encoding='utf-8')
    with paper._account_dir('A2'):
        state, _ = paper._sealed(DAY)
        assert list(state['signal_close']) == CODES
        account = paper._read(paths.PAPER / 'account.json')
        assert (account['id'], account['version'], account['start'], account['seed']) == ('A2', 1, DAY, 'A2-2026-12-11')
        assert len(account['spec_sha256']) == 4 and account['ranking'] == paper.RANKING
        assert all(paper._digest(paths.ROOT / 'docs' / k) == v for k, v in account['spec_sha256'].items())
        (folder / f'k_{B}.md').write_text('changed')
        with pytest.raises(ValueError, match='封存资料已变化'):
            paper._sealed(DAY)


def test_card_prices_since_last_limit_up():
    k = dict(d=['12-04', '12-07', '12-08', '12-09'], l=[9.5, 9.8, 9.6, 9.9], c=[9.7, 10.67, 10.2, 10.1],
             ma10=[None, None, 9.85, 9.9], zt=[True, True, False, False])
    # 最近一次涨停是 12-07，那天的低点也算进去；12-04 那次更早，不算
    assert paper._card_prices(k) == '关键价：信号日收盘 10.10，最低 9.90，10 日线 9.90；最近一次涨停 12-07，那天以来最低 9.60'


@pytest.mark.parametrize('changes,leg,reason', [
    ({'sells': [dict(code=B, mode='open')]}, {}, '不能卖出'),
    ({'stops': [dict(code=B, stop=10)]}, {}, '上调止损'),
    ({'top5': CODES[:5]}, {}, 'top5 不能选连板'),
    ({}, {'code': A}, '不能买连板'),
    ({}, {'code': G}, '买单必须在 top5'),
    ({}, {'max_days': 2}, 'max_days 必须是 3'),
    ({}, {'wrong_if': []}, 'wrong_if'),
    ({}, {'stop_basis': 'a' * 61}, 'stop_basis'),
    ({}, {'stop': 8.99}, '90%–97%'),
    ({}, {'mode': 'limit', 'limit_price': 10, 'stop': 9.71}, '90%–97%'),
    # 97% 是 9.7873、90% 是 9.054，先取整再比会各多放过一分钱
    ({}, {'max_price': 10.09, 'stop': 9.79}, '90%–97%'),
    ({}, {'max_price': 10.06, 'stop': 9.05}, '90%–97%'),
    ({'shadow': 0, 'seed': 'x'}, {}, '不认得的字段：seed、shadow'),
    ({}, {'limit_price': 10}, '不认得的字段：limit_price'),
    ({'note': {}}, {}, 'note 须为'),
    ({'top5_notes': ['a'] * 4}, {}, 'top5_notes'),
    ({'top5_notes': ['a', 'a', 'a', 'a', {}]}, {}, 'top5_notes'),
    ({'top5': [{}], 'buys': 7}, None, 'buys 必须是数组'),
])
def test_rejects(market, site, changes, leg, reason):
    paper.pack('A2')
    data = proposal(**changes)
    if leg is not None:
        data['buys'][0].update(leg)
    with pytest.raises(ValueError, match=reason):
        submit(site, data)
    root = site / 'paper-a2'
    row, = paper._rows(root / 'rejects' / f'{DAY}.csv')
    assert reason in row['errors'] and row['draft_sha256'] == paper._digest(site / 'draft.json')
    assert not (root / 'orders').exists() and not paths.PAPER.exists()


@pytest.mark.parametrize('price,stop', [(10, 9), (10, 9.70), (10.06, 9.06), (10.09, 9.78)])
def test_small_pool_and_audit(market, site, monkeypatch, price, stop):
    folder = paths.DAILY / DAY
    picks = folder / 'picks.csv'
    picks.write_text('\n'.join(picks.read_text().splitlines()[:6]) + '\n')
    (folder / 'published.txt').touch()
    paper.pack('A2')
    with pytest.raises(ValueError, match='top5_notes'):
        submit(site, proposal(top5=CODES[:5], top5_notes=[]))
    cfg = site / '.StanAgent/agents/paper-trader-a2.md'
    cfg.parent.mkdir(parents=True)
    cfg.write_text('---\nmodel: test-a2\n---\n')
    monkeypatch.setattr(paths, 'ROOT', site)
    monkeypatch.setattr(paths, 'HOME', site)
    data = proposal(top5=[B,C,D,E,A])
    data['buys'][0].update(max_price=price, stop=stop)
    assert '单子收下了' in submit(site, data)
    root = site / 'paper-a2'
    record = paper._read(root / 'orders' / f'{DAY}.json')
    assert record['order'] == data and record['code'] == paper._fingerprint()
    assert record['agent'] == dict(model='test-a2', config_sha256=paper._digest(cfg), rejected=1,
                                   reject_reasons=[paper._rows(root / 'rejects' / f'{DAY}.csv')[0]['errors']])
    assert paper._read(root / 'orders' / f'{DAY}.receipt.json')['pushed'] is False


def test_ladder_fill_order(market, site):
    folder = paths.DAILY / DAY
    # 去掉连板只剩 B–E 四只；连板按名单顺序是 F、A、G，所以只能用 F 补第 5 只，放在最后
    rows = [f'{F},f,10,ladder', f'{A},a,10,ladder', f'{B},b,10,first', f'{C},c,10,first', f'{G},g,10,ladder',
            f'{D},d,10,first', f'{E},e,10,breakout', f'{B},b,10,pullback']
    (folder / 'picks.csv').write_text('code,name,close,list\n' + '\n'.join(rows) + '\n')
    (folder / 'published.txt').touch()
    paper.pack('A2')
    for top in ([F, A, G, B, C], [B, C, D, E, A], [B, C, D, F, E]):
        with pytest.raises(ValueError, match=f'按名单顺序补连板 {F}'):
            submit(site, proposal(top5=top))
    assert '单子收下了' in submit(site, proposal(top5=[C, B, E, D, F]))


def test_isolation_calendar_and_ranking(market, site, monkeypatch):
    frame, calls = market
    # 两本账都从当晚开始；A1 缓存预先覆盖次日和第三日。
    paper._csv(paths.PAPER / 'hs300.csv', [dict(day=d, close=100) for d in DAYS[:3]], ['day', 'close'])
    a1_snapshot = snapshot(paths.PAPER)
    folder = paper.pack('A2')
    submit(site, proposal())
    clock(monkeypatch, DAYS[2])
    ledger = paper.settle(account='A2')
    root = site / 'paper-a2'
    assert ledger == paper._read(root / 'ledger.json')
    first, missing = ledger['ranking_extra']
    assert [n['signal_day'] for n in ledger['ranking_extra']] == [n['signal_day'] for n in ledger['ranking']['series']]
    assert missing == dict(signal_day=DAYS[1], picks_sha256=None, nonladder_mean=None)
    # 六只均以 1 万元平买平估，买费 5.10，卖费 10.10。连板开盘涨停记零。
    expected = -15.20 / 10005.10 * 100
    assert first['nonladder_mean'] == pytest.approx(expected)
    assert ledger['ranking']['series'][0]['pool_mean'] == pytest.approx(expected * 6 / 7)
    assert first['picks_sha256'] == paper._digest(folder / 'picks.csv')
    assert not calls and (root / 'hs300.csv').read_bytes() == (paths.PAPER / 'hs300.csv').read_bytes()
    assert snapshot(paths.PAPER) == a1_snapshot
    a2_snapshot = snapshot(root)
    clock(monkeypatch, DAY)
    assert not list(paper.pack().glob('k_*.md'))
    submit(site, dict(draft(buy(code=A)), top5=CODES[:5]), account='A1')
    assert 'ranking_extra' not in paper.settle()
    assert snapshot(root) == a2_snapshot


def test_shorter_cache_and_prestart(market, site, monkeypatch):
    clock(monkeypatch, '2026-12-07')
    with pytest.raises(daily.Skip):
        paper.pack('A2')
    clock(monkeypatch, DAY, 17)
    assert paper.settle(account='A2') is None and not (site / 'paper-a2').exists()
    clock(monkeypatch, DAY)
    paper.pack('A2')
    root = site / 'paper-a2'
    original = (root / 'hs300.csv').read_bytes()
    paper._write(paths.PAPER / 'hs300.csv', 'day,close\n2026-12-07,99\n')
    paper.settle(account='A2')
    assert (root / 'hs300.csv').read_bytes() == original and len(market[1]) == 1


def test_context_and_page(site, remotes, monkeypatch):
    with pytest.raises(ValueError, match='中断'):
        with paper._account_dir('A2'):
            assert paths.PAPER == site / 'paper-a2'
            with pytest.raises(RuntimeError):
                with paper._account_dir('A1'):
                    pytest.fail('不应进入嵌套上下文')
            raise ValueError('中断')
    assert paths.PAPER == site / 'paper'
    a1 = dict(generated=DAY + 'T19:00:00+08:00')
    a2 = dict(generated=DAYS[1] + 'T18:30:00+08:00')
    paper._write(paths.PAPER / 'ledger.json', a1)
    paper._write(site / 'paper-a2/ledger.json', a2)
    calls = []
    def page(L, generated, a2=None):
        calls.append((L, generated, a2, paths.PAPER))
        return 'two accounts'
    monkeypatch.setattr(paper.web, 'paper_page', page)
    paper.write_page()
    assert calls == [(a1, datetime.fromisoformat(a2['generated']), a2, site / 'paper')]
    assert (paths.REPORTS / '模拟.html').read_text() == 'two accounts'


def test_page_tabs_waiting_and_both(site, monkeypatch):
    from ashare import web

    night = dict(signal_day=DAY, target_day=DAYS[1], status='valid', M=7, top_mean=1.0, pool_mean=0.5, score=0.5)
    a1 = dict(account=dict(id='A1', start=DAY, capital=20000, end_n=120, ranking=paper.RANKING), last_settled=DAYS[1],
              days=[DAYS[1]], ranking=dict(series=[night]),
              verdict=dict(account=dict(text='总资产 20000.00 元；200 个替身里有 9 个不低于 A1'), ranking={}))
    when = datetime.fromisoformat(DAYS[1] + 'T19:00:00+08:00')
    html = web.paper_page(a1, when)
    one, two = html.split('id="acct-A2"')
    panel = one.split('id="acct-A1"')[1]
    assert 'role="tablist"' in one and 'id="p-now"' in panel
    assert 'id="p-both"' not in panel and '固定步骤' not in panel
    assert f'A2 从 {paper.A2_START[5:]} 晚开始' in two and 'id="a2-now"' in two and 'id="a2-both"' not in two
    a2 = json.loads(json.dumps(a1))
    a2['account']['id'] = 'A2'
    a2['ranking']['series'][0].update(top_mean=1.3, score=0.8)
    a2['ranking_extra'] = [dict(signal_day=DAY, nonladder_mean=0.6, picks_sha256='same')]
    paper._write(paths.PAPER / 'inputs' / DAY / 'manifest.json', dict(files={'picks.csv': 'same'}))
    _, two = web.paper_page(a1, when, a2=a2).split('id="acct-A2"')
    both = two.split('id="a2-both"')[1].split('</section>')[0]
    # A2 − A1 = 0.8 − 0.5；A2 比不买连板 = 1.3 − 0.6；两边资料包的名单摘要一样
    assert '1 晚两边都有效（待核的晚不算）：A2 平均比 A1 多 0.30 点/只' in both and '+0.70' in both and '>同<' in both
    assert '结算到的日子不同' not in both and '<small>待核</small>' not in both
    assert '不低于 A2' in two and '18:30 叫 agent 下单' in two and '固定步骤' in two
    # A2 那晚待核：A2 超额和差额标待核、不进平均；A2 多结算了一天要写出来
    later = dict(night, signal_day=DAYS[1], target_day=DAYS[2])
    a1['ranking']['series'].append(later)
    a2['ranking']['series'].append(dict(later, score=2.0, undetermined=True))
    a2['last_settled'] = DAYS[2]
    _, two = web.paper_page(a1, when, a2=a2).split('id="acct-A2"')
    both = two.split('id="a2-both"')[1].split('</section>')[0]
    assert '1 晚两边都有效（待核的晚不算）：A2 平均比 A1 多 0.30 点/只' in both
    assert both.count('<small>待核</small>') == 2 and f'A1 到 {DAYS[1]}，A2 到 {DAYS[2]}' in both


def test_broken_a2_panel_keeps_a1(site, monkeypatch):
    assert paths.REPORTS.is_relative_to(site)  # settle 即使只模拟账本，也会重写整张模拟页
    a1 = dict(account=dict(id='A1', start=DAY, capital=20000, end_n=120, ranking=paper.RANKING), last_settled=DAYS[1],
              days=[DAYS[1]], ranking=dict(series=[]), generated=DAYS[1] + 'T19:00:00+08:00',
              verdict=dict(account=dict(text='总资产 20000.00 元'), ranking={}))
    # 账本里 note 不是文字（A2 收单现在会拒），出 A2 那一栏时会报 TypeError
    a2 = dict(a1, account=dict(a1['account'], id='A2'), orders=[dict(signal_day=DAY, action='none', note={'x': 1})])
    paper._write(paths.PAPER / 'ledger.json', a1)
    paper._write(site / 'paper-a2/ledger.json', a2)
    monkeypatch.setattr(paper, '_settle', lambda log, account, original: {})
    logs = []
    assert paper.settle(logs.append) == {}
    html = (paths.REPORTS / '模拟.html').read_text(encoding='utf-8')
    assert 'id="p-now"' in html and 'A2 这一栏没出来：TypeError' in html and 'id="a2-rank"' not in html
    assert len(logs) == 1 and logs[0].startswith('模拟页 A2 那一栏没出来：TypeError')
    with pytest.raises(RuntimeError, match='A2 那一栏没出来'):
        paper.settle(account='A2')


def test_cli_order_and_settle_use_selected_account(market, site, monkeypatch, capfd):
    from ashare import scorecard

    monkeypatch.setattr(daily, 'refresh_live', lambda: False)
    roots = [site/'paper', site/'paper-a2']
    with capfd.disabled():
        for args, order in [([], dict(draft(buy(code=A)), top5=CODES[:5])), (['--account', 'A2'], proposal())]:
            assert cli.main(['paper', 'pack', *args]) == 0
            file = site/'draft.json'
            file.write_text(json.dumps(order), encoding='utf-8')
            assert cli.main(['paper', 'order', str(file), *args]) == 0
        clock(monkeypatch, DAYS[1])
        a1 = snapshot(roots[0])
        assert cli.main(['paper', 'settle', '--account', 'A2']) == 0
        assert snapshot(roots[0]) == a1
        a2 = snapshot(roots[1])
        assert cli.main(['paper', 'settle', '--account', 'A1']) == 0
        assert snapshot(roots[1]) == a2
    ledgers = [paper._read(p/'ledger.json') for p in roots]
    assert [l['account']['id'] for l in ledgers] == ['A1', 'A2']
    assert [l['agent']['trades'][0]['code'] for l in ledgers] == [A, B]
    # A 开盘涨停未成交，B 成交后按原规则扣买费。
    rows = scorecard.comparison_accounts(site)
    assert [r['day'] for r in rows[:2]] == [DAYS[1], DAYS[1]]
    assert rows[0]['equity'] == 2000000 and rows[1]['equity'] < 2000000


def test_cli_pack_and_private_push(market, site, remotes, capfd):
    with capfd.disabled():
        assert cli.main(['paper', 'pack', '--account', 'A2']) == 0
    root = site / 'paper-a2'
    assert (root / 'inputs' / DAY / 'manifest.json').is_file()
    (site / 'backup_enabled').touch()
    assert '已推送' in submit(site, proposal())
    receipt = paper._read(root / 'orders' / f'{DAY}.receipt.json')
    remote = remotes[1]
    commit = _git_at(remote, 'rev-parse', 'main')
    assert receipt['commit'] == commit and _git_at(remote, 'log', '-1', '--format=%s') == f'模拟单 A2 {DAY}'
    order_path = f'paper-a2/orders/{DAY}.json'
    assert _git_at(remote, 'rev-parse', f'{commit}:{order_path}') == _git_at(site, 'hash-object', '--no-filters', order_path)
    files = _git_at(remote, 'ls-tree', '-r', '--name-only', commit).splitlines()
    assert set(files) == {order_path, 'paper-a2/account.json', f'paper-a2/inputs/{DAY}/manifest.json'}
    assert {p.relative_to(root).as_posix() for p in backup._paper_files() if root in p.parents} == {
        'account.json', 'ledger.json', 'settled.csv', 'corrections.csv', f'inputs/{DAY}/manifest.json',
        f'orders/{DAY}.json', f'orders/{DAY}.receipt.json'}
    # A1 的即时推送只带 A1 的文件：A2 账本这时有了也不跟着推
    paper._write(root / 'ledger.json', {'changed': True})
    a1_order = site / 'paper' / 'orders' / f'{DAY}.json'
    a1_order.parent.mkdir(parents=True)
    a1_order.write_text('{}')
    assert backup.sync_paper(print)['pushed']
    assert _git_at(remote, 'show', '--name-only', '--format=', 'main').split() == [f'paper/orders/{DAY}.json']
