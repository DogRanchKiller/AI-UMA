from datetime import datetime, timedelta
from hashlib import sha256
import json
import sys
from types import SimpleNamespace

import pytest

from ashare import finance_watch as watch


@pytest.fixture
def trial(tmp_path, monkeypatch, capsys):
    daily = tmp_path / 'daily'
    for day in ('2026-12-16', '2026-12-17'):
        (daily / day).mkdir(parents=True)
        (daily / day / 'market.csv').write_bytes(day.encode())
        (daily / day / 'source.txt').write_bytes(b'first')
        (daily / day / 'summary.json').write_bytes(b'{}')
    before = tmp_path / 'data/accept-2/before.json'
    before.parent.mkdir(parents=True)
    before.write_text(json.dumps({'data/daily/2026-12-16/market.csv': sha256(b'2026-12-16').hexdigest()}))
    monkeypatch.setattr(watch, 'TREE', tmp_path)
    monkeypatch.setattr(watch, 'DAILY', daily)
    calls = []
    minutes = {'issues': [], 'files': {'0930.json': 'a' * 64}}
    quotes = {'issues': [], 'files': {'auction.csv': 'b' * 64}}

    def inspect_minutes(day, until):
        calls.append((day, until))
        return minutes

    def inspect_daily(day, stage, previous):
        calls.append((day, stage, previous))
        files = quotes['files'].copy()
        for target in ([previous, day] if stage == 'close' else [previous]):
            for path in (daily / target).iterdir():
                files[f'{target}/{path.name}'] = sha256(path.read_bytes()).hexdigest()
        return dict(quotes, files=files)

    window = SimpleNamespace(inspect_minutes=inspect_minutes)
    monkeypatch.setitem(sys.modules, 'ashare.finance_window', window)
    monkeypatch.setitem(sys.modules, 'ashare.finance_daily_check', SimpleNamespace(inspect_daily=inspect_daily))

    def run(stage='am', time='09:46', day='2026-12-17', replay=False, status=0, today=None):
        def now(tz):
            assert tz.utcoffset(None) == timedelta(hours=8)
            return datetime.fromisoformat(f'{today or day}T{time}+08:00')

        monkeypatch.setattr(watch, 'datetime', SimpleNamespace(now=now))
        code = watch.main([day, stage] + (['--replay'] if replay else []))
        output = capsys.readouterr().out
        assert code == status, output
        assert output.isascii() and output.count('\n') == 1
        flag, date, part, mode, codes, path = output.split()
        assert not any(c in codes for c in ',/\\')
        assert (flag, date, part, mode) == ('ALERT' if status else 'OK', day, stage, 'replay' if replay else 'live')
        return codes, tmp_path / path if path != '-' else None

    return SimpleNamespace(run=run, daily=daily, before=before, calls=calls,
                           minutes=minutes, quotes=quotes, window=window)


def test_gates_and_replay(trial):
    assert trial.run(time='09:45:59', status=2) == ('OUT_OF_WINDOW', None)
    assert trial.run(day='2026-12-16', status=2) == ('OUT_OF_WINDOW', None)
    assert trial.run(today='2026-12-18', status=2) == ('OUT_OF_WINDOW', None)
    assert trial.run(day='2026-12-19', replay=True, status=2) == ('CALENDAR', None)
    assert not trial.calls
    codes, path = trial.run(time='08:00', replay=True)
    assert codes == '-' and path.parent.parent.name == 'replay'
    assert trial.run('noon', '12:35:59', status=2) == ('OUT_OF_WINDOW', None)
    assert trial.run('noon', '12:36', status=1)[0] == 'MISSING'
    codes, path = trial.run(time='09:47', status=1)
    assert codes == 'LATE' and json.loads(path.read_bytes())['issues'] == ['LATE']


def test_cross_day_and_revision(trial):
    day = '2026-12-17'
    trial.run(time='09:46:59')
    trial.minutes['files']['1030.json'] = 'c' * 64
    trial.run('noon', '12:36')
    _, close = trial.run('close', '16:26')
    close_raw = close.read_bytes()
    assert trial.run('final', '19:35:59', status=2) == ('OUT_OF_WINDOW', None)
    for name in ('market.csv', 'source.txt', 'summary.json'):
        (trial.daily / day / name).write_bytes(b'upgraded')
    codes, final = trial.run('final', '19:36')
    assert codes == 'CLOSE_REVISED' and close.read_bytes() == close_raw
    changes = json.loads(final.read_bytes())['close_revisions']
    assert set(changes) == {f'{day}/market.csv', f'{day}/source.txt', f'{day}/summary.json'}
    assert changes[f'{day}/market.csv'] == {'close': sha256(day.encode()).hexdigest(),
                                           'final': sha256(b'upgraded').hexdigest()}
    assert trial.calls[::2] == [(day, '0939'), (day, '1130'), (day, '1500'), (day, '1500')]
    assert trial.calls[-1] == (day, 'close', '2026-12-16')
    assert trial.calls[1] == (day, 'am', '2026-12-16')
    tomorrow = '2026-12-18'
    _, original = trial.run(day=tomorrow)
    assert trial.calls[-1] == (tomorrow, 'am', day)
    raw = original.read_bytes()
    assert json.loads(raw)['expected_market'] == sha256(b'upgraded').hexdigest()
    assert trial.run(day=tomorrow) == ('-', original)
    (trial.daily / day / 'market.csv').write_bytes(b'revised')
    codes, revised = trial.run(day=tomorrow, status=1)
    assert codes == 'PREVIOUS_CHANGED+PREVIOUS_UNVERIFIED+REVISION'
    assert original.read_bytes() == raw and revised != original and revised.is_file()
    assert 'REVISION' in trial.run('noon', '12:36', tomorrow, status=1)[0]


def test_final_still_rejects_intraday_edits(trial):
    trial.run()
    trial.quotes['files']['midday.csv'] = 'e' * 64
    trial.run('noon', '12:36')
    trial.run('close', '16:26')
    trial.minutes['files']['0930.json'] = 'f' * 64
    trial.quotes['files']['auction.csv'] = 'a' * 64
    trial.quotes['files']['midday.csv'] = 'b' * 64
    (trial.daily / '2026-12-17/source.txt').write_bytes(b'new')
    codes, path = trial.run('final', '19:36', status=1)
    assert codes == 'CLOSE_REVISED+FILE_CHANGED'
    assert set(json.loads(path.read_bytes())['issues']) == {
        'FILE_CHANGED:minutes:0930.json', 'FILE_CHANGED:daily:auction.csv', 'FILE_CHANGED:daily:midday.csv'}


def test_only_unique_final_can_anchor_next_day(trial):
    trial.run()
    trial.run('noon', '12:36')
    trial.run('close', '16:26')
    assert trial.run(day='2026-12-18', status=1)[0] == 'MISSING+PREVIOUS_UNVERIFIED'
    assert trial.run('final', '19:36')[0] == '-'
    (trial.daily / '2026-12-17/summary.json').write_bytes(b'change')
    assert trial.run('final', '19:36', status=1)[0] == 'CLOSE_REVISED+REVISION'
    codes, path = trial.run(day='2026-12-18', status=1)
    assert 'PREVIOUS_UNVERIFIED' in codes
    assert 'REVISION:2026-12-17:final' in json.loads(path.read_bytes())['issues']


def test_stable_problem_codes(trial):
    trial.minutes['issues'] = ['slots_missing', 'radar_future_quote', 'slots_missing']
    trial.quotes['issues'] = ['auction:missing:auction.csv', 'continuity:price_mismatch']
    codes, _ = trial.run(status=1)
    assert codes == ('DAILY_AUCTION_MISSING_AUCTION_CSV+DAILY_CONTINUITY_PRICE_MISMATCH+'
                     'MINUTES_RADAR_FUTURE_QUOTE+MINUTES_SLOTS_MISSING')


def test_changed_or_missing_inputs(trial):
    trial.run()
    trial.minutes['files']['0930.json'] = 'd' * 64
    trial.quotes['files'] = {'midday.csv': 'e' * 64}
    codes, path = trial.run('noon', '12:36', status=1)
    assert codes == 'FILE_CHANGED'
    assert set(json.loads(path.read_bytes())['issues']) == {
        'FILE_CHANGED:minutes:0930.json', 'FILE_CHANGED:daily:auction.csv'}
    assert 'PRIOR_ALERT' in trial.run('close', '16:26', status=1)[0]


def test_corrupt_receipt_and_missing_previous_close(trial):
    _, path = trial.run()
    path.write_bytes(b'{}')
    assert trial.run('noon', '12:36', status=1)[0] == 'INVALID'
    assert trial.run(day='2026-12-18', status=1)[0] == 'MISSING+PREVIOUS_UNVERIFIED'


def test_baseline_and_inspector_errors(trial):
    trial.before.write_text('{}')
    (trial.daily / '2026-12-16/market.csv').unlink()
    trial.quotes['issues'].append('缺竞价')

    def fail(day, until):
        raise ValueError('坏分钟档')

    trial.window.inspect_minutes = fail
    codes, path = trial.run(status=1)
    assert codes == 'BASELINE_ERROR+DAILY_ISSUE+MARKET_MISSING+MINUTES_ERROR+PREVIOUS_UNVERIFIED'
    assert json.loads(path.read_bytes())['minutes']['issues'] == ['坏分钟档']


def test_holiday_calendar():
    assert watch._previous('2026-10-08') == '2026-09-30'
