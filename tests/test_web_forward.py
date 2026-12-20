from datetime import date, datetime
import json

import pytest

from ashare import paths, web_forward, web_research
from ashare.duel import _digest


@pytest.fixture
def archive(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return cls(2026, 12, 22, 18, tzinfo=tz)

    monkeypatch.setattr(web_forward, 'datetime', Clock)
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    monkeypatch.setattr(paths, 'REPORTS', tmp_path/'reports')
    root = tmp_path/'research'/'evo-r21'
    (root/'forward').mkdir(parents=True)
    (root/'lock.json').write_text('{}')

    def save(day='2026-12-18', following='2026-12-21', previous=_digest({}), pause='', **extra):
        accounts = {name: dict(ledger=dict(day=day, held=0, waiting=0), n=0, drawdown=0.,
                               pause=pause, orders=['PRIVATE_ORDER'], cash=99775533, decisions=[])
                    for name in ('灵活单仓', '修复站稳', '留空站稳', '密集择强', '低吸确认')}
        row = dict(day=day, next_day=following, at=day+'T19:00:00+08:00', timely=True, previous=previous,
                   observed=0, breadth5=.4074, accounts=accounts, tracked=[], history='PRIVATE_HISTORY',
                   candidates=[dict(code='sh600323', key='E1', keep=False, accepted=[], peer_missing=True,
                                    reason='PRIVATE_REASON')]) | extra
        row['digest'] = _digest(row)
        (root/'forward'/f'{day}.json').write_text(json.dumps(row))
        return row['digest']

    return root, save


def test_sealed_projection_and_later_followup(archive):
    _, save = archive
    first = save()
    save('2026-12-21', '2026-12-22', first, observed=1, candidates=[], tracked=[dict(
        signal='2026-12-18', code='sh600323', key='E1', day='2026-12-21', horizon=1,
        status='可核', change=-1.25, other='PRIVATE_TRACK')])
    before = web_forward.read(paths.DATA, date(2026, 12, 18))
    assert not before['2026-12-18']['candidates'][0]['follow']
    days = web_research.build(date(2026, 12, 21))
    first = days['2026-12-18']['forward']
    assert first['observed'] == 0 and [g['status'] for g in first['groups']] == ['空仓'] * 5
    item = first['candidates'][0]
    assert '40.74%' in item['reason'] and item['missing'] and not item['groups']
    assert item['follow'][0]['change'] == -1.25
    assert days['2026-12-21']['forward']['tracked'][0]['code'] == '600323'
    page = web_research.page(days)
    assert 'PRIVATE_' not in page and '99775533' not in page and first['at'] in page


def test_pause_is_visible_and_held_waiting_is_rejected(archive):
    root, save = archive
    save(pause='2026-12-18')
    result = web_forward.read(paths.DATA, date(2026, 12, 18))
    assert result['2026-12-18']['groups'][0]['pause'] == '2026-12-18'
    assert '回撤暂停' in web_research.page(web_research.build(date(2026, 12, 18)))
    file = root/'forward'/'2026-12-18.json'
    row = json.loads(file.read_bytes())
    row['accounts']['灵活单仓']['ledger'].update(held=1, waiting=1)
    row['digest'] = _digest({k:v for k,v in row.items() if k != 'digest'})
    file.write_text(json.dumps(row))
    assert web_forward.read(paths.DATA, date(2026, 12, 18)) is None


def test_broken_chain_suppresses_results(archive):
    root, save = archive
    first = save()
    save('2026-12-21', '2026-12-22', 'wrong', observed=1)
    assert web_forward.read(paths.DATA, date(2026, 12, 21)) is None
    save('2026-12-21', '2026-12-22', first, observed=1)
    file = root/'forward'/'2026-12-18.json'
    file.write_text(json.dumps(json.loads(file.read_bytes()) | {'observed': 99}))
    assert web_forward.read(paths.DATA, date(2026, 12, 21)) is None


def test_late_or_unsafe_fields(archive):
    _, save = archive
    save(at='2026-12-21T09:15:00+08:00', timely=False)
    assert web_forward.read(paths.DATA, date(2026, 12, 21))['2026-12-18']['candidates'] == []
    save(at='2026-12-21T09:15:00+08:00', timely=True)
    assert web_forward.read(paths.DATA, date(2026, 12, 21)) is None
    save(candidates=[dict(code='sh600323', key='C2', keep=True, accepted=['PRIVATE'], peer_missing=False)])
    assert web_forward.read(paths.DATA, date(2026, 12, 21)) is None
