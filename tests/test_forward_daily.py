from datetime import datetime
import json
from pathlib import PurePosixPath

import pandas as pd
import pytest

from ashare import forward_daily as daily


def market(folder, dates, *, missing=False, revised=False):
    folder.mkdir(parents=True)
    (folder / 'meta.csv').write_text('code,ipoDate,outDate,type\nsh.600001,2000-01-01,,1\n'
                                    'sh.600002,2000-01-01,,1\n', encoding='utf8')
    data = []
    for day in dates:
        for code in ['sh.600001', 'sh.600002']:
            halt = code == 'sh.600002' and day >= daily.study.START
            if halt and missing:
                continue
            data.append(dict(code=code, date=day, open=10., high=10.2, low=9.9, close=10., preclose=10.,
                             volume=10000., amount=100000., isST=0, tradestatus=int(not halt)))
    if revised:
        data[0]['close'] = 10.1
    pd.DataFrame(data).astype({'isST': 'int8', 'tradestatus': 'int8'}).to_parquet(
        folder / 'daily_bs.parquet', index=False)
    for name in daily.FILES:
        path = folder / name
        daily.save(path.with_suffix('.receipt.json'), dict(name=name, digest='sha256:' + daily.digest(path)))
    return folder


class Clock(datetime):
    at = '2026-12-21T16:00:00+08:00'

    @classmethod
    def now(cls, tz):
        return cls.fromisoformat(cls.at).astimezone(tz)


@pytest.fixture
def book(tmp_path, monkeypatch):
    pytest.importorskip('pyarrow')
    code = tmp_path / 'code'
    home = tmp_path / 'home'
    monkeypatch.setattr(daily.paths, 'ROOT', code)
    monkeypatch.setattr(daily.paths, 'HOME', home)
    monkeypatch.setattr(daily, 'datetime', Clock)
    root = home / 'data/research/evo-r21'
    dates = pd.bdate_range(end=daily.study.START, periods=84).strftime('%Y-%m-%d').tolist()
    seed = market(root.parent / 'evo-history', dates)
    for key, path in dict(ROOT=root, FORWARD=root / 'forward', DAILY=root / 'daily', SEED=seed).items():
        monkeypatch.setattr(daily, key, path)
    daily.FORWARD.mkdir(parents=True)
    (code / 'ashare').mkdir(parents=True)
    module = code / 'ashare/evo_r21.py'
    module.write_bytes(b'# locked\r\n')
    spec = dict(through=daily.study.START, at='2026-12-21T00:00:00+08:00', modes=daily.study.MODES,
                capital=2000000, cutoff='09:15', inputs={r'data\research\evo-history\meta.csv':
                                                     daily.digest(seed / 'meta.csv')})
    daily.save(root / 'registration.json', spec)
    locks = {r'data\research\evo-r21\registration.json': daily.digest(root / 'registration.json'),
             r'ashare\evo_r21.py': daily.digest(module)}
    daily.save(root / 'lock.json', locks)
    monkeypatch.setattr(daily, 'VERSION', daily._digest(locks))
    frame, halted = daily.evo_history.load_bars(seed)
    px = daily.Panel(frame, halted)
    row = dict(day=daily.study.START, timely=True, next_day='2026-12-21', previous=daily.VERSION,
               history=dict(daily.study.history_hashes(frame, halted))[daily.study.START], skipped=[], observed=0,
               at='2026-12-21T00:01:00+08:00', **daily.study.select(px, len(dates)-1))
    row['accounts'] = daily.study.accounts(px, [row])
    monkeypatch.setattr(daily, 'FIRST', daily._digest(row))
    daily.save(daily.FORWARD / '2026-12-18.json', dict(row, digest=daily.FIRST))
    return dates


def status():
    return json.loads((daily.DAILY / 'status.json').read_bytes())


def test_windows_lock_keys_split_roots_and_exact_bytes(book, monkeypatch):
    files = daily.manifest()
    assert 'data/research/evo-history/meta.receipt.json' in files
    assert 'ashare/evo_r21.py' in files
    assert daily.main(['--check']) == 0 and status()['state'] == 'verified'
    with monkeypatch.context() as ctx:
        ctx.setattr(daily.paths, 'ROOT', PurePosixPath('/app'))
        ctx.setattr(daily.paths, 'HOME', PurePosixPath('/var/market'))
        assert str(daily.registered_file(r'ashare\evo_r21.py')) == '/app/ashare/evo_r21.py'
        assert str(daily.registered_file(r'data\research\x')) == '/var/market/data/research/x'
    (daily.paths.ROOT / 'ashare/evo_r21.py').write_bytes(b'# locked\n')
    assert daily.main(['--check']) == 1 and '执行版本' in status()['error']


def test_delta_replay_and_late_close(book, tmp_path, monkeypatch):
    first = daily.FORWARD / '2026-12-18.json'
    old = first.read_bytes()
    delta = market(tmp_path / 'delta', ['2026-12-21'])
    assert daily.main(['--source', str(delta)]) == 0
    assert status()['state'] == 'sealed' and status()['observed'] == 1
    path = daily.FORWARD / '2026-12-21.json'
    stamp = path.stat().st_mtime_ns
    assert path.with_suffix('.md').exists()
    assert daily.main(['--fetch']) == 0 and status()['state'] == 'existing'
    assert path.stat().st_mtime_ns == stamp and first.read_bytes() == old
    monkeypatch.setattr(Clock, 'at', '2026-12-24T09:15:00+08:00')
    delta = market(tmp_path / 'later', ['2026-12-22', '2026-12-23'])
    assert daily.main(['--source', str(delta)]) == 0
    assert status()['state'] == 'late' and status()['skipped'] == ['2026-12-22']
    row = json.loads((daily.FORWARD / '2026-12-23.json').read_bytes())
    assert not (daily.FORWARD / '2026-12-22.json').exists()
    assert not any(o['signal'] == row['day'] for a in row['accounts'].values() for o in a['orders'])
    assert daily.main(['--check']) == 0
    (daily.DAILY / 'increments/2026-12-21/meta.csv').write_bytes(b'changed')
    assert daily.main(['--check']) == 1 and '回执' in status()['error']


def test_missing_halt_gap_or_wrong_receipt_does_not_seal(book, tmp_path, monkeypatch):
    delta = market(tmp_path / 'delta', ['2026-12-21'], missing=True)
    assert daily.main(['--source', str(delta)]) == 1 and '名册' in status()['error']
    assert status()['day'] == '2026-12-21'
    (delta / 'daily_bs.parquet').write_bytes(b'corrupt')
    assert daily.main(['--source', str(delta)]) == 1 and '回执' in status()['error']
    monkeypatch.setattr(Clock, 'at', '2026-12-22T18:00:00+08:00')
    gap = market(tmp_path / 'gap', ['2026-12-22'])
    assert daily.main(['--source', str(gap)]) == 1 and '交易日' in status()['error']
    assert not (daily.DAILY / 'increments').exists()
    assert [p.stem for p in daily.FORWARD.glob('*.json')] == [daily.study.START]


def test_full_release_revisions_rejected_even_with_valid_receipts(book, tmp_path):
    dates = [*book, '2026-12-21']
    bad = market(tmp_path / 'bad', dates, revised=True)
    assert daily.main(['--source', str(bad)]) == 1 and '历史行情变化' in status()['error']
    assert not (daily.FORWARD / '2026-12-21.json').exists()
    good = market(tmp_path / 'good', dates)
    assert daily.main(['--source', str(good)]) == 0
    assert daily.main(['--check']) == 0 and status()['observed'] == 1
    assert daily.main(['--source', str(bad)]) == 1 and '原回执' in status()['error']


def publish(monkeypatch, source, updated='2026-12-21T07:30:00Z'):
    import requests

    assets = []
    responses = {}
    calls = []
    for i, name in enumerate(daily.FILES):
        url = 'https://github.com/angle1597/ashare-data/releases/download/data-latest/' + name
        file = source / name
        responses[url] = file.read_bytes()
        assets.append(dict(name=name, id=i, updated_at=updated, browser_download_url=url,
                           digest='sha256:' + daily.digest(file), size=file.stat().st_size))
    responses['https://api.github.com/repos/angle1597/ashare-data/releases/tags/data-latest'] = (
        json.dumps(dict(assets=assets)).encode())

    def get(url, **kwargs):
        calls.append(url)
        reply = requests.Response()
        reply.status_code = 200
        reply._content = responses[url]
        reply._content_consumed = True
        return reply

    monkeypatch.setattr(requests, 'get', get)
    return assets, responses, calls


def test_fetch_uses_release_digests_and_retains_only_delta(book, tmp_path, monkeypatch):
    source = market(tmp_path / 'release', [*book, '2026-12-21'])
    assets, responses, _ = publish(monkeypatch, source)
    parquet = assets[1]['browser_download_url']
    responses[parquet] = b'wrong bytes'
    assert daily.main(['--fetch']) == 1 and '回执' in status()['error']
    responses[parquet] = (source / 'daily_bs.parquet').read_bytes()
    assert daily.main(['--fetch']) == 0 and status()['state'] == 'sealed'
    increment = daily.DAILY / 'increments/2026-12-21'
    assert daily.receipts(increment)['daily_bs.parquet']['source']['digest'] == assets[1]['digest']
    assert pd.read_parquet(increment / 'daily_bs.parquet').date.tolist() == ['2026-12-21'] * 2


def test_stalled_release_probe_and_wait_preserve_seed(book, monkeypatch, capsys):
    monkeypatch.setattr(Clock, 'at', '2026-12-23T21:50:00+08:00')
    _, _, calls = publish(monkeypatch, daily.SEED, '2026-12-18T09:45:00Z')
    seed = daily.FORWARD / '2026-12-18.json'
    old = seed.read_bytes()
    assert daily.main(['--probe']) == 0
    info = json.loads(capsys.readouterr().out)
    assert info['day'] == '2026-12-18' and info['target_day'] == '2026-12-23'
    assert info['download_needed'] is False and info['observed'] == 0
    assert not daily.DAILY.exists()
    assert daily.main(['--fetch']) == 2
    assert status()['state'] == 'waiting' and status()['day'] == '2026-12-18'
    assert status()['pending_days'] == ['2026-12-21', '2026-12-22', '2026-12-23']
    assert status()['release_updated_at'] == '2026-12-18T17:45:00+08:00'
    assert calls == ['https://api.github.com/repos/angle1597/ashare-data/releases/tags/data-latest'] * 2
    assert not (daily.DAILY / 'increments').exists()
    assert list(daily.FORWARD.iterdir()) == [seed] and seed.read_bytes() == old


@pytest.mark.parametrize('day,field,value', [
    ('2026-12-22', 'digest', 'broken'),
    ('2026-12-22', 'previous', 'broken'),
    ('2026-12-22', 'observed', 99),
    ('2026-12-22', 'observed', 2.0),
    ('2026-12-21', 'digest', 'broken'),
])
def test_wait_and_probe_reject_broken_chain_before_request(book, tmp_path, monkeypatch, capsys, day, field, value):
    for stamp in ('2026-12-21', '2026-12-22'):
        monkeypatch.setattr(Clock, 'at', stamp + 'T18:10:00+08:00')
        assert daily.main(['--source', str(market(tmp_path / stamp, [stamp]))]) == 0
    monkeypatch.setattr(Clock, 'at', '2026-12-23T18:10:00+08:00')
    _, _, calls = publish(monkeypatch, daily.SEED, '2026-12-18T09:45:00Z')
    file = daily.FORWARD / f'{day}.json'
    row = json.loads(file.read_bytes())
    row[field] = value
    if field != 'digest':
        # 即使本行摘要自洽，断链或虚增观察日仍须被拒绝。
        row.pop('digest')
        row['digest'] = daily._digest(row)
    file.write_text(json.dumps(row), encoding='utf8')
    old = status()
    capsys.readouterr()
    assert daily.main(['--probe']) == 1
    probe = json.loads(capsys.readouterr().out)
    assert probe['state'] == 'failed' and day in probe['error'] and 'observed' not in probe
    assert status() == old
    assert daily.main(['--fetch']) == 1
    assert status()['state'] == 'failed' and day in status()['error'] and 'observed' not in status()
    assert not calls and not (daily.FORWARD / '2026-12-23.json').exists()


def test_repacked_release_same_day_waits_only_after_history_check(book, tmp_path, monkeypatch):
    source = market(tmp_path / 'delta', ['2026-12-21'])
    assert daily.main(['--source', str(source)]) == 0
    monkeypatch.setattr(Clock, 'at', '2026-12-22T18:10:00+08:00')
    dates = [*book, '2026-12-21']
    _, _, calls = publish(monkeypatch, market(tmp_path / 'same', dates), '2026-12-22T08:00:00Z')
    assert daily.main(['--fetch']) == 2 and len(calls) == 3
    assert status()['state'] == 'waiting' and status()['observed'] == 1
    publish(monkeypatch, market(tmp_path / 'revised', dates, revised=True), '2026-12-22T09:00:00Z')
    assert daily.main(['--fetch']) == 1 and '历史行情变化' in status()['error']


def test_delayed_release_catches_up_once_then_continues_before_cutoff(book, tmp_path, monkeypatch):
    monkeypatch.setattr(Clock, 'at', '2026-12-23T18:10:00+08:00')
    dates = [*book, '2026-12-21', '2026-12-22']
    source = market(tmp_path / 'through22', dates)
    publish(monkeypatch, source, '2026-12-22T10:00:00Z')
    assert daily.main(['--fetch', '--day', '2026-12-23']) == 1
    assert daily.main(['--source', str(source)]) == 1
    assert daily.main(['--fetch']) == 2
    result = status()
    assert result['state'] == 'late' and result['day'] == '2026-12-22' and result['timely'] is False
    assert result['skipped'] == ['2026-12-21'] and result['pending_days'] == ['2026-12-23']
    assert result['observed'] == 2 and result['at'] == Clock.at
    assert not (daily.FORWARD / '2026-12-21.json').exists()
    path = daily.FORWARD / '2026-12-22.json'
    old = path.read_bytes()
    row = json.loads(old)
    assert not any(o['signal'] == row['day'] for a in row['accounts'].values() for o in a['orders'])
    monkeypatch.setattr(Clock, 'at', '2026-12-23T21:50:00+08:00')
    _, _, calls = publish(monkeypatch, source, '2026-12-23T11:00:00Z')
    assert daily.main(['--fetch']) == 2 and status()['state'] == 'waiting'
    assert len(calls) == 1 and status()['observed'] == 2
    monkeypatch.setattr(Clock, 'at', '2026-12-24T07:55:00+08:00')
    publish(monkeypatch, market(tmp_path / 'through23', [*dates, '2026-12-23']), '2026-12-23T22:00:00Z')
    assert daily.main(['--fetch']) == 0
    assert status()['state'] == 'sealed' and status()['day'] == '2026-12-23'
    assert status()['pending_days'] == [] and status()['observed'] == 3
    assert json.loads((daily.FORWARD / '2026-12-23.json').read_bytes())['previous'] == row['digest']
    assert daily.main(['--check']) == 0 and path.read_bytes() == old


@pytest.mark.parametrize('dates,updated,reason', [
    (['2026-12-22'], '2026-12-22T11:00:00Z', '缺交易日'),
    (['2026-12-21', '2026-12-22'], '2026-12-22T06:59:00Z', '早于'),
    (['2026-12-24'], '2026-12-24T09:00:00Z', '其他日期'),
])
def test_lag_does_not_relax_calendar_or_close_check(book, tmp_path, monkeypatch, dates, updated, reason):
    monkeypatch.setattr(Clock, 'at', '2026-12-23T21:50:00+08:00')
    publish(monkeypatch, market(tmp_path / 'bad', [*book, *dates]), updated)
    assert daily.main(['--fetch']) == 1 and reason in status()['error']
    assert not (daily.DAILY / 'increments').exists()
    assert [p.stem for p in daily.FORWARD.glob('*.json')] == [daily.study.START]


def test_last_closed_day():
    before = datetime.fromisoformat('2026-12-21T14:59:59+08:00')
    assert daily.target_day(before) == '2026-12-18'
    assert daily.target_day(before.replace(hour=15, minute=0)) == '2026-12-21'
