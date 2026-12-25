from hashlib import sha256
import json
from pathlib import Path

import pandas as pd
import pytest

from ashare import finance_auction, finance_sessions as sessions, sources
from ashare.finance_daily_check import inspect_daily


PREV, DAY = '2026-12-15', '2026-12-16'


def _stamp(folder):
    digest = sha256((folder / 'midday.csv').read_bytes()).hexdigest()
    (folder / 'midday.sha256').write_text(f'{DAY} {digest}', encoding='utf-8')


@pytest.fixture
def folder(tmp_path, monkeypatch):
    daily = tmp_path / 'daily'
    monkeypatch.setattr(sessions, '_DAILY', daily)
    frame = pd.DataFrame(dict(code=['sh600000', 'sz000001'], name=['甲', '乙'], close=10.,
                              open=10., high=10., low=10., preclose=10., pct=0., volume=1.,
                              amount=1000., net_main=80., turnover=1., vol_ratio=1., industry='银行'))
    for day in (PREV, DAY):
        path = daily / day
        path.mkdir(parents=True)
        frame.assign(trade_date=day).to_csv(path / 'market.csv', index=False)
        (path / 'source.txt').write_text('东财', encoding='utf-8')
        (path / 'summary.json').write_text(json.dumps({'day': day}), encoding='utf-8')
    frame[['code', 'name', 'pct', 'close', 'amount']].assign(close=[10., 9.]).to_csv(
        path / 'auction.csv', index=False)
    (path / 'auction_picks.csv').touch()
    frame[['code', 'name', 'pct', 'amount', 'net_main']].assign(amount=700., net_main=20.).to_csv(
        path / 'midday.csv', index=False)
    (path / 'midday_source.txt').write_text('东财', encoding='utf-8')
    _stamp(path)
    return path


def test_sina_coverage_excludes_excess_but_keeps_raw_values(folder):
    previous = folder.parent / PREV
    path = previous / 'market.csv'
    frame = pd.read_csv(path)
    frame['net_main'] = [1000., -1001.]
    frame.to_csv(path, index=False)
    (previous/'source.txt').write_text(sources.SINA_SOURCE, encoding='utf-8')
    summary = dict(day=PREV, flow_source='新浪', flow_total=2, flow_count=1)
    (previous/'summary.json').write_text(json.dumps(summary))
    report = inspect_daily(DAY, 'am', PREV)
    prior = report['previous_market']
    assert not report['issues'] and prior['raw_equal'] and prior['usable_net'] == 1
    assert prior['exceeds_amount'] == 1 and prior['missing_net'] == 0
    summary['flow_count'] = 2
    (previous/'summary.json').write_text(json.dumps(summary))
    assert 'previous_market:invalid_snapshot' in inspect_daily(DAY, 'am', PREV)['issues']


def test_read_only_stage_boundaries_and_continuity(folder, monkeypatch):
    allowed = {'auction.csv'}
    original = Path.open

    def guarded(path, mode='r', *args, **kwargs):
        assert mode in ('r', 'rb')
        assert ((path.parent == folder and path.name in allowed) or
                (path.parent == folder.parent / PREV and path.name in {'market.csv', 'source.txt', 'summary.json'}))
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', guarded)
    earlier = {}
    for stage, extra in [('am', set()), ('noon', {'midday.csv', 'midday.sha256', 'midday_source.txt'}),
                         ('close', {'market.csv', 'summary.json', 'source.txt'})]:
        allowed.update(extra)
        r = inspect_daily(DAY, stage, PREV)
        assert r['issues'] == [] and earlier.items() <= r['files'].items()
        assert {k for k in r['files'] if k.startswith(DAY)} == {f'{DAY}/{name}' for name in allowed}
        assert r['continuity']['unexplained_codes'] == ['sz000001']
        assert r['continuity']['new_valid'] == r['continuity']['old_valid'] == 1
        assert r['auction']['date_basis'] == 'directory'
        earlier = r['files']
    assert r['splits']['new_valid'] == r['splits']['old_valid'] == 2
    assert r['midday']['date_basis'] == 'midday.sha256'
    assert r['files'][DAY + '/market.csv'] == sha256((folder / 'market.csv').read_bytes()).hexdigest()
    json.dumps(r, allow_nan=False)


@pytest.mark.parametrize('day,name,issue,unavailable', [
    (PREV, 'market.csv', 'previous_market:missing:market.csv', 'continuity'),
    (DAY, 'auction.csv', 'auction:missing:auction.csv', 'continuity'),
    (DAY, 'auction_picks.csv', 'auction:missing_marker', 'continuity'),
    (DAY, 'midday.sha256', 'midday:missing:midday.sha256', 'splits'),
    (DAY, 'midday_source.txt', 'midday:missing:midday_source.txt', 'splits'),
    (DAY, 'source.txt', 'market:missing:source.txt', 'splits'),
    (DAY, 'summary.json', 'market:missing:summary.json', 'splits'),
])
def test_missing_files(folder, day, name, issue, unavailable):
    (folder.parent / day / name).unlink()
    r = inspect_daily(DAY, 'close', PREV)
    assert issue in r['issues'] and unavailable not in r
    assert f'{day}/{name}' not in r['files']


@pytest.mark.parametrize('name,key', [('auction.csv', 'auction'), ('market.csv', 'market'),
                                      ('midday.sha256', 'midday'), ('summary.json', 'market')])
def test_wrong_day(folder, name, key):
    file = folder / name
    if name.endswith('.csv'):
        pd.read_csv(file).assign(trade_date=PREV).to_csv(file, index=False)
    else:
        file.write_text(file.read_text(encoding='utf-8').replace(DAY, PREV), encoding='utf-8')
    r = inspect_daily(DAY, 'close', PREV)
    assert any(issue.startswith(key + ':') for issue in r['issues'])
    assert ('continuity' if key == 'auction' else 'splits') not in r


def test_wrong_pair_and_calendar():
    assert finance_auction._following(DAY) == '2026-12-17'
    assert finance_auction._following('2026-12-17') == '2026-12-18'
    r = inspect_daily('2026-12-18', 'am', DAY)
    assert r['issues'] == ['continuity:non_adjacent'] and not r['files']


@pytest.mark.parametrize('source,net,issue', [('未知', 10., 'midday:unknown_source'),
                                               (sources.QQ_SOURCE, None, 'midday:no_usable_net'),
                                               ('东财', None, 'midday:no_usable_net'),
                                               ('东财', 701., 'midday:no_usable_net'),
                                               (sources.SINA_SOURCE, 10., 'splits:source_conflict')])
def test_unusable_flow(folder, source, net, issue):
    (folder / 'midday_source.txt').write_text(source, encoding='utf-8')
    file = folder / 'midday.csv'
    pd.read_csv(file).assign(net_main=net).to_csv(file, index=False)
    _stamp(folder)
    r = inspect_daily(DAY, 'close', PREV)
    assert issue in r['issues']
    assert 'splits' not in r or r['splits']['new_valid'] == 0


def test_no_common_net(folder):
    for filename, values in [('midday.csv', [20., None]), ('market.csv', [None, 30.])]:
        file = folder / filename
        pd.read_csv(file).assign(net_main=values).to_csv(file, index=False)
    _stamp(folder)
    r = inspect_daily(DAY, 'close', PREV)
    assert r['issues'] == ['splits:no_usable_net']
    assert r['splits']['status'] == {'missing_net': 2}


@pytest.mark.skipif(not (sessions._DAILY / DAY).is_dir(), reason='无本机公开日档')
def test_real_december_public_snapshots():
    prior = inspect_daily(PREV, 'close', '2026-12-14')
    assert {'auction:missing:auction.csv', 'splits:source_conflict'} <= set(prior['issues'])
    assert 'continuity' not in prior and prior['splits']['new_valid'] == 0
    r = inspect_daily(DAY, 'close', PREV)
    assert r['issues'] == ['splits:invalid_amount']
    assert [r[k]['rows'] for k in ('previous_market', 'auction', 'midday', 'market')] == [3190, 3170, 3189, 3189]
    pair, splits = r['continuity'], r['splits']
    assert pair['comparable'] == 3045 and pair['unexplained'] == 6
    assert pair['old_valid'] == pair['new_valid'] == 3039
    assert splits['old_valid'] == splits['new_valid'] == 3044
    assert splits['status'] == {'ok': 3044, '午后净额绝对值超过午后成交额': 5, 'missing_net': 2}
    assert splits['code_diff'] == splits['am_diff'] == splits['pm_diff'] == 0
    json.dumps(r, allow_nan=False)
