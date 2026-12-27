import hashlib
import json
from pathlib import Path

import pytest

from ashare import finance_intraday as intraday
from ashare.finance_window import inspect_minutes


DAY = '2026-12-16'


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(intraday, 'MINUTES', tmp_path)

    def write(channel, at, *, day=DAY, **changes):
        hm = at[:2] + ':' + at[2:]
        path = tmp_path / DAY / channel / f'{at}.json'
        path.parent.mkdir(parents=True, exist_ok=True)
        row = dict(price=10, volume=100, amount=1000, issues=[], quote_at='20261216' + at + '20',
                   collected_at=f'{DAY}T{hm}:21+08:00')
        row.update(changes)
        data = dict(day=day, minute=hm, source='腾讯', rows={'sh600000': row})
        path.write_text(json.dumps(data), encoding='utf-8')
        return path

    return write


@pytest.mark.parametrize('channel', ['slots', 'radar'])
def test_minute_reader_accepts_old_and_current_depth_rows(archive, channel):
    archive(channel, '0930')
    archive(channel, '0931', suspended=False, bid=9.99, bid_volume=120, limit_down=9)
    archive(channel, '0932', bid=0, bid_volume=0)
    archive(channel, '0933', suspended=True)
    archive(channel, '0934', suspended=False, issues=['停牌'])
    archive(channel, '0935', suspended=False, quote_at='20261216093522')
    result = intraday.minute_quality(DAY, channel)
    assert result['valid'] == 3 and result['skipped'] == 0
    assert result['issues'] == {'停牌': 2, '时点不符': 1}
    window = inspect_minutes(DAY, '0935')['channels'][channel]
    assert window['valid_slots'] == 3 and window['latest'] == '09:32'
    assert window['no_valid_slots'] == ['09:33', '09:34', '09:35']


@pytest.mark.parametrize('bad', [dict(suspended='false'), dict(bid=-1), dict(bid_volume=True),
                                 dict(limit_down=float('inf'))])
def test_malformed_depth_does_not_count_as_a_quote(archive, bad):
    archive('slots', '0930', **bad)
    result = intraday.minute_quality(DAY, 'slots')
    assert result['valid'] == 0 and result['issues'] == {'字段无效': 1}


def test_read_only_expected_files_and_stale_alone(archive, monkeypatch):
    allowed = set()
    for channel in ('slots', 'radar'):
        allowed.add(archive(channel, '0930'))
        allowed.add(archive(channel, '0931', issues=['过期报价'], quote_at='20261216093059'))
        archive(channel, '0932', day='2026-12-17')
    original = Path.read_bytes

    def guarded(path):
        assert path in allowed
        return original(path)

    monkeypatch.setattr(Path, 'read_bytes', guarded)
    result = inspect_minutes(DAY, '0931')
    assert result['issues'] == []
    assert result['files'] == {p.relative_to(intraday.MINUTES).as_posix(): hashlib.sha256(original(p)).hexdigest()
                               for p in allowed}
    for c in result['channels'].values():
        assert (c['expected'], c['present'], c['valid_slots'], c['stale']) == (2, 2, 1, 1)
        assert c['latest'] == '09:30' and c['latest_quote'] == '20261216093020'
        assert c['no_valid_slots'] == ['09:31'] and not c['invalid'] and not c['missing']
    archive('slots', '0930', amount=1100)
    after = inspect_minutes(DAY, '0931')['channels']
    assert after['slots']['sha256'] != result['channels']['slots']['sha256']
    assert after['radar'] == result['channels']['radar']


def test_missing_corrupt_wrong_day_and_unflagged_future(archive):
    archive('slots', '0930')
    bad = archive('slots', '0932')
    bad.write_bytes(b'{"rows":{},"rows":{}}')
    archive('slots', '0933', day='2026-12-15')
    archive('slots', '0934', quote_at='20261216093422')
    archive('slots', '0935', volume=99)
    archive('radar', '0930', quote_at='20261215093020')
    result = inspect_minutes(DAY, '0935')
    fixed, radar = result['channels'].values()
    assert (fixed['expected'], fixed['present'], fixed['valid_slots']) == (6, 5, 1)
    assert fixed['missing'] == ['09:31'] and fixed['longest_gap'] == 5
    assert fixed['invalid'] == {'09:32': 'corrupt', '09:33': 'day_mismatch'}
    assert fixed['reasons'] == {'未来报价': 1, '累计量倒退': 1}
    assert radar['latest'] is None and radar['valid_symbols'] == 0
    assert set(result['issues']) == {'slots_missing', 'slots_corrupt', 'slots_day_mismatch',
                                     'slots_interrupted', 'slots_future_quote', 'radar_day_mismatch',
                                     'radar_missing', 'radar_no_valid', 'radar_interrupted'}
    assert result['files'][f'{DAY}/slots/0932.json'] == hashlib.sha256(bad.read_bytes()).hexdigest()
    assert len(result['files']) == 6


@pytest.mark.parametrize('day,until', [('20261216', '0939'), ('2026-12-32', '1130'),
                                       (DAY, '09:39'), (DAY, '1200'), (DAY, '1501')])
def test_invalid_window(day, until):
    with pytest.raises(ValueError):
        inspect_minutes(day, until)


@pytest.mark.skipif(intraday.TREE.parts[-3:] != ('data', 'wt', 'finance-1217'), reason='隔离树公开存档')
def test_real_windows_and_prefix_hashes():
    previous = {}
    for until, expected, fixed, radar in [('0939', 10, (431, 62), (961, 961)),
                                          ('1130', 121, (5804, 62), (11379, 2989)),
                                          ('1500', 242, (12771, 62), (24854, 2989))]:
        result = inspect_minutes(DAY, until)
        json.dumps(result, allow_nan=False)
        assert result['issues'] == ['slots_future_quote', 'radar_future_quote']
        assert len(result['files']) == 2 * expected and previous.items() <= result['files'].items()
        previous = result['files']
        for channel, counts in [('slots', fixed), ('radar', radar)]:
            c = result['channels'][channel]
            assert c['expected'] == c['present'] == c['valid_slots'] == expected
            assert (c['valid'], c['valid_symbols']) == counts
            assert c['latest'].replace(':', '') == until
    assert result['channels']['slots']['reasons'] == {'未来报价': 2215, '过期报价': 18}
    assert result['channels']['radar']['reasons'] == {'未来报价': 3899, '过期报价': 196, '停牌': 20}
