import json
from datetime import datetime, timedelta, timezone

import pytest

from ashare import paths, scout_slots as slots


DAY, CODE = '2026-12-18', 'sh600000'


def _at(hms):
    return datetime.fromisoformat(f'{DAY}T{hms}+08:00')


@pytest.fixture
def folder(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    root = tmp_path / 'minute' / DAY / 'slots'
    root.mkdir(parents=True)
    return root


def _slot(folder, hm='09:30', **changes):
    row = dict(name='浦发银行', quote_at='20261218' + hm.replace(':', '') + '12',
               collected_at=f'{DAY}T{hm}:16+08:00', issues=[], price=10.01, preclose=10,
               limit_up=11, volume=200, amount=200100, ask=10.02, ask_volume=3.0)
    snap = dict(day=DAY, minute=hm, source='腾讯', rows={CODE: row}) | changes
    file = folder / (hm.replace(':', '') + '.json')
    file.write_text(json.dumps(snap), encoding='utf8')
    return file, row


def test_snapshot_requires_quote_after_start_and_receipt_by_cutoff(folder):
    _slot(folder)
    _slot(folder, '09:31')
    at, now = _at('09:30:12'), _at('09:30:16')
    assert slots.snapshot(DAY, at.astimezone(timezone.utc), now) == {
        CODE: dict(name='浦发银行', status='ok', ask=1002, shares=300, preclose=1000, price=1001)}
    assert slots.snapshot(DAY, at, now - timedelta(microseconds=1)) == {}
    assert slots.snapshot(DAY, at + timedelta(microseconds=1), _at('09:32')) == {}
    assert slots.snapshot(DAY, _at('09:32'), _at('15:00')) == {}
    assert slots.snapshot('2026-12-17', at, now) == {}
    assert slots.snapshot(DAY, at.replace(tzinfo=None), now) == {}
    assert slots.snapshot(DAY, at, now.replace(tzinfo=None)) == {}


def test_book_states_keep_names_and_only_count_available_shares(folder):
    _, row = _slot(folder)
    rows = {CODE: row, 'sz000001': row | dict(name='平安银行', ask=0, ask_volume=0),
            'sz000002': row | dict(name='万 科Ａ', ask=11),
            'sh600001': row | dict(name='甲股', price=11, ask=0, ask_volume=0),
            'sh600002': row | dict(name='乙股', price=11, ask=10.99),
            'sh600003': row | dict(name='丙股', ask_volume=0),
            'sh600004': {k: v for k, v in row.items() if k != 'ask'}}
    _slot(folder, rows=rows)
    data = slots.snapshot(DAY, _at('09:30'), _at('15:00'))
    assert {c: q['name'] for c, q in data.items()} == {c: r['name'] for c, r in rows.items()}
    assert {c: (q['status'], q['ask'], q['shares']) for c, q in data.items()} == {
        CODE: ('ok', 1002, 300), 'sz000001': ('no_ask', None, 0), 'sz000002': ('limit', 1100, 0),
        'sh600001': ('limit', None, 0), 'sh600002': ('limit', 1099, 0),
        'sh600003': ('no_ask', None, 0), 'sh600004': ('unknown', None, 0)}


def test_bad_rows_do_not_hide_other_quotes(folder):
    _, row = _slot(folder)
    changes = [dict(name=n) for n in ('*ST甲', '乙退', 'N丙', '', None)]
    changes += [dict(issues=['停牌']), dict(error='缺报价'), dict(volume=0), dict(amount=float('nan')),
                dict(price=True), dict(price=8.99), dict(price=11.01), dict(price=10.001),
                dict(preclose=10.001), dict(limit_up=11.01), dict(quote_at='20261218092959'),
                dict(quote_at='20261218093017'), dict(quote_at='2026121809301'),
                dict(collected_at=DAY+'T09:30:16'), dict(collected_at=DAY+'T09:31:00+08:00')]
    rows = {f'sh600{i:03}': row | change for i, change in enumerate(changes, 1)}
    rows.update({CODE: row, 'sz300001': row, 'sh688001': row, 'sz000001': None})
    _slot(folder, rows=rows)
    assert list(slots.snapshot(DAY, _at('09:30'), _at('15:00'))) == [CODE]


def test_bad_book_is_unknown_not_executable(folder):
    _, row = _slot(folder)
    bad = [dict(ask=11.01), dict(ask=8.99), dict(ask=10.001), dict(ask=0)]
    bad.extend(dict(ask_volume=n) for n in (True, -1, 1.001, float('inf'), '3', None))
    _slot(folder, rows={f'sh600{i:03}': row | fields for i, fields in enumerate(bad)})
    data = slots.snapshot(DAY, _at('09:30'), _at('15:00'))
    assert len(data) == len(bad)
    assert all(q['status'] == 'unknown' and q['shares'] == 0 and q['ask'] is None for q in data.values())


def test_rotating_quotes_are_checked_independently_and_never_carried_forward(folder):
    radar = folder.parent / 'radar'
    radar.mkdir()
    fixed, row = _slot(folder)
    other = 'sz000001'
    extra = row | dict(name='平安银行')
    _slot(radar, rows={CODE: row, other: extra})

    def quotes():
        return slots.snapshot(DAY, _at('09:30'), _at('09:31'))

    assert set(quotes()) == {CODE, other}
    assert not quotes()[CODE].get('rotating') and quotes()[other]['rotating']
    _slot(radar, rows={CODE: row | dict(ask=10.04), other: extra})
    assert set(quotes()) == {other}
    fixed.write_text('broken', encoding='utf8')
    assert set(quotes()) == {CODE, other}
    assert slots.snapshot(DAY, _at('09:31'), _at('09:32')) == {}
    _slot(radar, rows={other: extra | dict(collected_at=DAY+'T09:31:00+08:00')})
    assert not quotes()
    _slot(radar, minute='09:31')
    assert not quotes()


def test_header_and_duplicate_keys(folder):
    for change in (dict(day='2026-12-17'), dict(minute='09:31'), dict(source='其他'), dict(rows=[])):
        _slot(folder, **change)
        assert slots.snapshot(DAY, _at('09:30'), _at('15:00')) == {}
    file, _ = _slot(folder)
    raw = file.read_text(encoding='utf8')
    file.write_text(raw.replace('"rows": {', '"rows": {"sh600000": {},'), encoding='utf8')
    assert slots.snapshot(DAY, _at('09:30'), _at('15:00')) == {}


@pytest.mark.parametrize('hm,valid', [('09:29', False), ('09:30', True), ('11:29', True), ('11:30', False),
                                     ('12:59', False), ('13:00', True), ('14:56', True), ('14:57', False)])
def test_continuous_hours(folder, hm, valid):
    _slot(folder, hm)
    assert bool(slots.snapshot(DAY, _at(hm), _at('15:00'))) is valid
    assert slots.delayed(_at(hm), 0, _at('15:00')) == (_at(hm) if valid else None)


def test_delay_skips_lunch_preserves_seconds_and_expires():
    start = _at('11:25:08.500').astimezone(timezone.utc)
    assert slots.delayed(start, 5, _at('13:01')) == _at('13:00:08.500')
    assert slots.delayed(start, 10, _at('13:05:08.500')) is None
    assert slots.delayed(start, 15, _at('13:11')) == _at('13:10:08.500')
    assert slots.delayed(start, 30, _at('12:30')) is None
    assert slots.delayed(_at('14:52'), 5, _at('15:00')) is None
    assert slots.delayed(start, 5, _at('15:00') + timedelta(days=1)) is None
    assert slots.delayed(start, -1, _at('15:00')) is None
    assert slots.delayed(start, 0, _at('15:00').replace(tzinfo=None)) is None
