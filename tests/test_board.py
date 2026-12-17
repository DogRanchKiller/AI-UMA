import json
import re
from datetime import datetime

import pandas as pd
import pytest

from ashare import __main__ as cli
from ashare import daily, paths, recap, report


@pytest.fixture
def store(tmp_path, monkeypatch):
    for attr, name in [('DATA', 'data'), ('DAILY', 'data/daily'), ('REPORTS', 'reports'), ('LOG', 'data/run.log'),
                       ('SITE', 'data/site'), ('SITE_KEY', 'data/site_key.json'), ('PAPER', 'data/paper')]:
        monkeypatch.setattr(paths, attr, tmp_path / name)
    monkeypatch.setattr(daily, 'INFO', paths.DATA / 'info.csv')


def test_store_isolates_online_paths(store, tmp_path):
    assert paths.SITE.is_relative_to(tmp_path)
    assert paths.SITE_KEY.is_relative_to(tmp_path)
    assert paths.PAPER.is_relative_to(tmp_path)  # close 之后会跑 paper.settle，不能写到真账本


def _market():
    prev, day = '2026-12-03', '2026-12-04'
    codes = ['sz000001', 'sz000002', 'sz000003', 'sz000004', 'sz000005', 'sz000006', 'sz000007']
    yesterday = pd.DataFrame({'code': codes[:6], 'date': prev, 'zt': True, 'boards': [1, 1, 1, 2, 4, 3]})
    today = pd.DataFrame({'code': [*codes[:4], codes[5], codes[6]], 'date': day, 'zt': [True] + [False] * 5,
                          'boards': [2, 0, 0, 0, 0, 0], 'pct': [.1, -.1, .025, -.03, .1, .1],
                          'dt': [False, True, False, False, False, False]})
    f = pd.concat([yesterday, today], ignore_index=True).assign(close=10., amount=1e8, c=10., cmax6=10., volume=10,
                                                               v5=10, ma10=10., pullback=False, breakout=False,
                                                               since_zt=1)
    info = pd.DataFrame({'code': codes, 'name': ['甲', '乙', '丙', '丁', '戊', '*ST己', '庚'], 'industry': '计算机设备'})
    return f, info, codes


def test_fate_priority_missing_prices_and_shared_denominator():
    f, info, codes = _market()
    y = info.assign(y_boards=[1, 1, 1, 2, 4, 3, 1], pct=[10., -10., 2.5, -3., 0., 10., 10.])
    pools = {'yzt': y, 'zt': info.iloc[:1].assign(boards=2), 'dt': info.iloc[:2], 'zb': info.iloc[:3]}
    r = recap.build('2026-12-04', f, pools, info=info)
    fate, s = r['fate'], r['summary']
    assert fate.columns.tolist() == ['code', 'name', 'industry', 'y_boards', 'fate', 'boards', 'pct', 'net_main']
    assert list(zip(fate['code'], fate['fate'])) == [(codes[4], '停牌或缺行情'), (codes[3], '其他'),
                                                    (codes[0], '连板'), (codes[2], '炸板'), (codes[1], '跌停')]
    assert pd.isna(fate.iloc[0]['pct']) and fate['boards'].dropna().tolist() == [2]
    assert s['fate'] == [
        {'level': 1, 'n': 3, '连板': 1, '炸板': 1, '跌停': 1, '其他': 0, '停牌或缺行情': 0, 'median': 2.5},
        {'level': 2, 'n': 1, '连板': 0, '炸板': 0, '跌停': 0, '其他': 1, '停牌或缺行情': 0, 'median': -3.0},
        {'level': 3, 'n': 1, '连板': 0, '炸板': 0, '跌停': 0, '其他': 0, '停牌或缺行情': 1, 'median': None}]
    assert len(fate) == sum(row['n'] for row in s['fate']) == s['y_zt'] == 5
    assert s['y_promote_n'] == 4 and s['y_missing'] == 1
    assert s['y_promote'] == 0.25 and s['y_first_promote'] == 0.333
    text = report.daily(s, [s], r['lists'], None, datetime(2026, 12, 4), fate=fate)
    assert '| 首板 | 3 | 1 | 1 | 1 | 0 | 0 | +2.50% |' in text


def test_fate_uses_bars_when_pools_absent():
    f, info, codes = _market()
    r = recap.build('2026-12-04', f, {}, info=info)
    assert r['summary']['y_zt'] == 5
    rows = r['fate'].set_index('code')
    assert rows.loc[codes[0], ['fate', 'boards', 'pct']].tolist() == ['连板', 2, 10.0]
    assert rows.loc[codes[1], 'fate'] == '跌停' and rows.loc[codes[2], 'fate'] == '其他'
    assert rows.loc[codes[4], 'fate'] == '停牌或缺行情'
    assert r['summary']['fate'][0]['median'] == 2.5


def test_industry_full_names_history_fallback_and_unique_picks(store):
    f, info, codes = _market()
    previous, day = '2026-12-03', '2026-12-04'
    info.loc[[2, 3, 4], 'industry'] = '银行'
    daily._write_csv(info, daily.INFO)
    prev, d = paths.day_dir(previous), paths.day_dir(day)
    daily._write_csv(info.iloc[[2, 3, 4]].assign(list='first', boards=1), prev / 'picks.csv')
    zt = info.iloc[[0, 1, 5]].assign(industry='计算机设', boards=[1, 2, 3])
    daily._write_csv(zt, d / 'zt.csv')
    daily._write_csv(zt.iloc[[0, 2]], d / 'zb.csv')
    daily._write_csv(info.iloc[[0, 1, 2, 5]].assign(net_main=[1e8, 2e8, -1e8, 8e8]), d / 'market.csv')
    daily._write_csv(info.iloc[[0, 0, 1, 5]].assign(list=['first', 'pullback', 'ladder', 'first']), d / 'picks.csv')
    ind = daily.industry_days(day)
    assert ind == {'days': [previous, day], 'rows': [
        {'industry': '计算机设备', 'zt': [0, 2], 'first': 1, 'ladder': 1, 'zb': 1, 'top': 2, 'net': 3., 'picks': 2},
        {'industry': '银行', 'zt': [3, 0], 'first': 0, 'ladder': 0, 'zb': 0, 'top': 0, 'net': -1., 'picks': 0}]}
    assert '| 计算机设备 | 0 | 2 | 1 | 1 | 1 | 2 | +3.00亿 | 2 |' in report._industry_section(ind)
    (d / 'market.csv').unlink()
    assert daily.industry_days(day)['rows'][0]['net'] is None


def test_history_rows_old_and_incomplete_archives(store):
    for day in ['2026-12-02', '2026-12-01']:
        d = paths.day_dir(day)
        daily._write_text(json.dumps({'zt': 2, 'mood': '一般'}), d / 'summary.json')
    daily._write_text('东财\n', d / 'source.txt')
    daily._write_text('page', paths.REPORTS / '2026-12-01.html')
    daily._write_csv(pd.DataFrame({'list': ['first', 'first', 'ladder']}), d / 'picks.csv')
    daily._write_text('code', paths.day_dir('2026-12-03') / 'auction.csv')
    a, b = daily.history_rows()
    assert a == {'day': '2026-12-01', 'mood': '一般', 'zt': 2, 'dt': None, 'zb': None, 'zb_rate': None,
                 'y_zt': None, 'y_zt_avg': None, 'y_promote': None, 'top_boards': None, 'net_main': None,
                 'amount': None, 'source': '', 'source_kind': '', 'snap': '东财', 'page': True, 'published': True,
                 'lists': {'first': 2, 'ladder': 1, 'pullback': 0, 'breakout': 0}}
    assert (b['day'], b['snap'], b['page']) == ('2026-12-02', '', False) and all(n is None for n in b['lists'].values())
    from ashare import web
    table = web._hist_table([a, b])
    assert '>1/2/0/0</td>' in table and '>—/—/—/—</td>' in table


def test_cli_status_ok_skip_error_preserves_previous_results(store, monkeypatch):
    assert daily.status() == {}
    monkeypatch.setattr(daily, 'midday', lambda: None)
    def skip():
        raise daily.Skip('错过竞价')
    def fail(force=False):
        raise ValueError('错' * 130)
    monkeypatch.setattr(daily, 'auction', skip)
    monkeypatch.setattr(daily, 'close', fail)
    assert [cli.main([cmd]) for cmd in ('midday', 'auction', 'close')] == [0, 0, 1]
    state = daily.status()
    assert {k: (v['result'], v['msg']) for k, v in state.items()} == {
        'midday': ('ok', '完成'), 'auction': ('skip', '错过竞价'), 'close': ('error', '错' * 120)}
    assert all(re.fullmatch(r'\d{4}-\d\d-\d\d \d\d:\d\d', v['at']) for v in state.values())


def test_checkup_regenerates_docs_and_live_packages_existing_pages(store, monkeypatch, tmp_path):
    from ashare import checkup, online

    copy_dir = tmp_path / 'copy'
    monkeypatch.setenv('ASHARE_REPORT_COPY_DIR', str(copy_dir))
    monkeypatch.setattr(paths, 'NOTES', tmp_path / 'notes.json')
    def checkup_docs(log):
        for kind in ('规则', '体检'):
            daily._write_text(f'# {kind}\n\n本地正文。', paths.REPORTS / f'{kind}.md')

    monkeypatch.setattr(checkup, 'main', checkup_docs)
    assert cli.main(['checkup']) == 0
    captured = {}
    def save_pages(data, log, pages):
        captured.update(pages)
        return True

    monkeypatch.setattr(online, 'publish', save_pages)
    assert daily.refresh_live()
    assert set(captured) == {'历史', '规则', '体检'}
    for kind in captured:
        copied = (copy_dir / f'{kind}.html').read_text(encoding='utf-8')
        assert copied.split('</nav>', 1)[1] == captured[kind].split('</nav>', 1)[1]
        assert set(re.findall(r'<a href="([^"#]+\.html)" data-v=', copied)) == {'历史.html', '体检.html', '规则.html', '盘中.html'}
    assert '本地正文' in captured['规则'] and '本地正文' in captured['体检']


def test_missing_yesterday_boards_use_previous_limit_or_unknown():
    f, info, codes = _market()
    f.loc[f['code'] == codes[1], 'zt'] = False
    y = info.iloc[:2].assign(y_boards=float('nan'), pct=2.)
    snap = info.assign(pct=2., turnover=1., amount=1e8)  # 旧快照无 net_main 列
    r = recap.build('2026-12-04', f, {'yzt': y}, snap=snap, info=info)
    assert [(g['level'], g['n']) for g in r['summary']['fate']] == [(1, 1), (None, 1)]
    assert r['summary']['y_zt'] == 2 and r['summary']['y_first_promote'] == 1.
    assert r['summary']['net_main'] is None and r['fate']['net_main'].isna().all()
    assert pd.isna(r['fate'].set_index('code').loc[codes[1], 'y_boards'])
    text = report.daily(r['summary'], [], r['lists'], None, datetime.now(), fate=r['fate'])
    assert '| 板数未知 | 1 |' in text


def test_unknown_industry_values_and_true_zero(store):
    day = '2026-12-04'
    d = paths.day_dir(day)
    _, info, _ = _market()
    daily._write_csv(info.iloc[:1].assign(boards=float('nan')), d / 'zt.csv')
    daily._write_csv(info.iloc[:2], d / 'market.csv')
    ind = daily.industry_days(day)
    row = ind['rows'][0]
    assert (row['first'], row['ladder'], row['top'], row['zb'], row['net']) == (None,) * 5
    assert '| 计算机设备 | 1 | — | — | — | — | — | 0 |' in report._industry_section(ind)
    daily._write_csv(info.iloc[:0], d / 'zb.csv')
    daily._write_text('已核实',d/'zb.empty')
    daily._write_csv(info.iloc[:2].assign(net_main=[1., float('nan')]), d / 'market.csv')
    ind = daily.industry_days(day)
    assert ind['rows'][0]['net'] is None and ind['rows'][0]['zb'] == 0
    assert '| 计算机设备 | 1 | — | — | 0 | — | — | 0 |' in report._industry_section(ind)


def test_history_sources_and_copied_date_pages(store, tmp_path, monkeypatch):
    target = tmp_path / 'mirror'
    monkeypatch.setenv('ASHARE_REPORT_COPY_DIR', str(target))
    for day, source in [('2026-12-01', daily.ZT_REBUILT), ('2026-12-02', '日线推算（涨停池没取到）')]:
        daily._write_text(json.dumps({'source': source}), paths.day_dir(day) / 'summary.json')
        daily._write_text(day, paths.REPORTS / f'{day}.html')
    assert [r['source_kind'] for r in daily.history_rows()] == ['rebuilt', 'bars']
    daily.write_history_page()
    history = (target / '历史.html').read_text(encoding='utf-8')
    for day in ['2026-12-01', '2026-12-02']:
        assert f'href="{day}.html"' in history and (target / f'{day}.html').read_text(encoding='utf-8') == day


def test_corrupt_status_recovers_and_online_skip_survives(store, tmp_path, monkeypatch):
    from ashare import online, run_status
    monkeypatch.setattr(paths, 'SITE_KEY', tmp_path / 'missing-key')
    path = paths.DATA / 'status.json'
    daily._write_text('{', path)
    assert not online.publish({}, lambda msg: None)
    assert daily.status()['online']['result'] == 'skip'
    assert path.with_suffix('.json.bad').read_text(encoding='utf-8') == '{'
    assert '状态文件损坏' in paths.LOG.read_text(encoding='utf-8')
    daily._write_text('[]', path)
    assert run_status.status() == {}


def test_concurrent_status_readers_and_writers_keep_every_command(store):
    from concurrent.futures import ThreadPoolExecutor
    from ashare import run_status

    def write(cmd):
        for i in range(16):
            run_status.record(cmd, 'ok', str(i))

    with ThreadPoolExecutor(max_workers=3) as workers:
        jobs = [workers.submit(write, cmd) for cmd in ('close', 'note')]
        for _ in range(64):
            assert isinstance(run_status.status(), dict)
        for job in jobs:
            job.result()
    assert {k: v['msg'] for k, v in run_status.status().items()} == {'note': '15', 'close': '15'}


@pytest.mark.parametrize('failure', ['record', 'history'])
def test_cli_status_cleanup_cannot_change_success(store, monkeypatch, failure):
    from ashare import run_status
    def broken(*args):
        raise PermissionError('locked')
    monkeypatch.setattr(daily, 'midday', lambda: None)
    daily._write_text('history', paths.REPORTS / '历史.html')
    if failure == 'record':
        monkeypatch.setattr(run_status, 'record', broken)
    else:
        monkeypatch.setattr(daily, 'write_history_page', broken)
    assert cli.main(['midday']) == 0
    assert 'locked' in paths.LOG.read_text(encoding='utf-8')


def test_live_package_includes_paper_page(store):
    # 线上版的栏目包带上模拟页；还没生成时不放，线上点开时提示「网站上还没有」
    assert '模拟' not in daily._pages()
    daily._write_text('模拟页', paths.REPORTS / '模拟.html')
    assert daily._pages()['模拟'] == '模拟页'


def test_home_turnover_keeps_gaps_and_two_day_intraday_reference(store, monkeypatch):
    monkeypatch.setattr(paths, 'NOTES', paths.DATA / 'notes.json')
    for day, amount, partial in [('2026-12-15', 8352.59, False), ('2026-12-16', 3200, True),
                                 ('2026-12-17', 7951.83, False)]:
        summary = dict(day=day, amount=amount, partial_snapshot=partial)
        daily._write_text(json.dumps(summary), paths.DAILY / day / 'summary.json')
    data = daily.live_data(pages={})
    assert data['turnover'] == [['2026-12-15', 8352.59], ['2026-12-16', None], ['2026-12-17', 7951.83]]
    assert [s['day'] for s in data['days']] == ['2026-12-16', '2026-12-17']


def test_command_state_and_page_version_at_upload(store, monkeypatch, tmp_path):
    from ashare import online, run_status, web
    monkeypatch.setattr(paths, 'NOTES', tmp_path / 'notes.json')
    assert daily.live_data()['pages_v'] == ''
    run_status.record('online', 'error', '旧推送')
    run_status.record('live', 'error', '旧命令')
    # 固定生成时间的影响，只观察传给渲染器的实际状态和待发页面内容。
    monkeypatch.setattr(web, 'history_page', lambda rows, state, now, *rest: json.dumps(state, ensure_ascii=False))
    captured = []
    def transport(data, log, pages):
        captured.append((data, pages))
        return True
    monkeypatch.setattr(online, 'publish', transport)
    assert cli.main(['live']) == 0
    data, pages = captured[0]
    state = json.loads(pages['历史'])
    assert state['live']['result'] == 'ok' and state['online']['note'] == '截至打包前'
    assert state['online']['msg'] == '旧推送' and 'note' not in daily.status()['online']
    assert len(data['pages_v']) == 16 and data['pages_v'] == daily.live_data(pages)['pages_v']
    assert data['pages_v'] != daily.live_data({**pages, '复盘': '新竞价表'})['pages_v']


def test_old_date_recalculates_exits_and_includes_fate_only_cards(store, monkeypatch, tmp_path):
    from ashare import online, track
    from helpers import make_bars, trading_days
    days = trading_days(39)
    cutoff = days[36]
    # 日线明确包含截止日次日的解封价，若截取预先算好的特征，原名单会被错误结算。
    b = make_bars('sz000001', [10.] * 36 + [9., 9.5, 9.8], lows=[10.] * 36 + [9., 9.5, 9.8],
                  opens=[10.] * 36 + [9., 9.5, 9.8], highs=[10.] * 36 + [9., 9.5, 9.8], days=days)
    monkeypatch.setattr(paths, 'PICKS', tmp_path / 'picks.csv')
    monkeypatch.setattr(paths, 'TRACK', tmp_path / 'track.csv')
    monkeypatch.setattr(paths, 'NOTES', tmp_path / 'notes.json')
    monkeypatch.setattr(online, 'publish', lambda *args, **kw: True)
    picks = pd.DataFrame({'date': [days[34], days[37]], 'code': 'sz000001', 'list': 'first'}).reindex(columns=track.PICK_COLS)
    daily._write_csv(picks, paths.PICKS)
    daily._write_text('最新总账', paths.TRACK)
    features = daily._features(b)
    r = recap.build(cutoff, features, {'yzt': pd.DataFrame({'code': ['sz000001'], 'y_boards': [2], 'pct': [-10.]})})
    text = daily.publish(cutoff, r, features, b)
    assert '| 首板 | 1 | 1 | 0 | +0.00% | — | — | — | — |' in text
    assert paths.TRACK.read_text(encoding='utf-8') == '最新总账'
    page = (paths.REPORTS / f'{cutoff}.html').read_text(encoding='utf-8')
    cards = json.loads(re.search(r'id="cards">(.*?)</script>', page, re.S)[1])
    assert cards['sz000001']['k']['c'][-1] == 9.0 and cards['sz000001']['k']['d'][-1] == cutoff[5:]
    adv = json.loads(re.search(r'id="advice">(.*?)</script>', page, re.S)[1])   # 「分析所选」也只用截止日以前的
    assert adv['day'] == cutoff and adv['stocks']['sz000001']['p'] == [[days[34][5:], 'first']]
    assert adv['stocks']['sz000001']['c'] == 9.0
