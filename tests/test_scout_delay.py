import json
from datetime import date, datetime, timedelta

import pytest

from ashare import paths, scout_archive as store, scout_delay, scout_eligibility as gate, web_research
from test_scout_eligibility import CODE, DAY, TARGET, TODAY, _slot, _strategy, setup


def test_window_and_replacement_use_original_minutes(setup):
    batch, clock, *_ = setup
    gate.record('plan', batch)
    for minute in range(35, 40):
        _slot(f'09:{minute}')
    clock[0] += timedelta(minutes=6)
    gate.record('plan', batch | {'plans': {}})
    gate.record('strategy', _strategy() | dict(status='paused', reason='之后暂停'))
    report = web_research.build(TODAY)[DAY]['scout']['tracking']['delay']
    assert report['forward'] and len(report['windows']) == 1
    line = report['windows'][0]
    assert '09:40:10' in line and '5 分 仍有效' in line and '10 分 已过窗口' in line
    _slot('09:37', ask=12.03)
    line = web_research.build(TODAY)[DAY]['scout']['tracking']['delay']['windows'][0]
    assert '5 分 09:37 卖一已变' in line


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(store, '_now', lambda: datetime.fromisoformat('2026-12-22T18:00:00+08:00'))
    universe = {CODE: dict(name='甲股', groups=['趋势', '突破'], close=10),
                'sz000001': dict(name='乙股', groups=[], close=10)}
    for t, ask in [('09:30', 10), ('09:35', 10.1), ('09:45', 11)]:
        _slot(t, preclose=10, price=10, limit_up=11, ask=ask)
    return dict(day=DAY, target=TARGET, version='a'*64, mode='replay', changed=[], scan=dict(universe=universe))


def _compare(archive, through='2026-12-22', second=10.5, pre=10):
    from types import SimpleNamespace
    days = []
    for i, (day, base, price) in enumerate([(TARGET, 10, 10), ('2026-12-21', pre, second),
                                              ('2026-12-22', second, second)], 1):
        row = SimpleNamespace(name='甲股', preclose=base, close=price, volume=1)
        days.append((f'D+{i} {day}', {CODE: row}, set(), ''))
    return scout_delay.compare(archive, dict(invalid=0), days, date.fromisoformat(through))


def test_matched_net_uses_both_fees_slippage_and_exit_coverage(archive):
    result = _compare(archive)
    assert not result['forward'] and not result['prior'] and not result['actual']
    rows = result['rows']
    assert [r['at'] for r in rows] == ['09:30', '09:35', '09:40', '09:45', '10:00']
    assert rows[0]['groups']['落选']['counts'] == {'unknown': 1}
    a, b, missing, limit, _ = [r['groups']['候选'] for r in rows]
    assert a['total'] == 1 and a['d2'] == dict(n=1, net=3.7236, worst=3.7236)
    assert b['d3'] == dict(n=1, net=2.7027, worst=2.7027, pairs=1, delta=-1.0209)
    assert missing['counts'] == {'unknown': 1} and missing['d2'] is None
    assert limit['counts'] == {'limit': 1} and limit['d3'] is None
    assert _compare(archive, TARGET)['rows'][0]['groups']['候选']['d2'] is None
    assert _compare(archive, pre=9.99)['rows'][0]['groups']['候选']['d3'] is None
    blocked = _compare(archive, second=9)['rows'][0]['groups']['候选']
    assert blocked['d2'] is None and blocked['d3']['worst'] < -10


def test_rotating_names_only_compare_matched_quotes_even_without_exit(archive):
    root = paths.DATA / 'minute' / TARGET
    (root / 'radar').mkdir()
    codes = ['sz000001', 'sz000002', 'sz000003', 'sz000004']
    archive['scan']['universe'].update({code: dict(name='乙股', groups=[], close=10) for code in codes})
    for hm, asks in [('0930', [10, 11, 10, None]), ('0935', [11, 10, None, 10])]:
        snap = json.loads((root / 'slots' / f'{hm}.json').read_bytes())
        snap['rows'] = {c: dict(snap['rows'][CODE], name='乙股', ask=a)
                        for c, a in zip(codes, asks) if a}
        (root / 'radar' / f'{hm}.json').write_bytes(store._encode(snap))
    rows = _compare(archive, TARGET)['rows']
    second = rows[1]['groups']['落选']
    assert (second['fixed'], second['rotating']) == (0, 3)
    assert second['matched'] == dict(known=2, both=0, lost=1, gained=1)
    assert second['d2'] is None
    assert rows[1]['groups']['候选']['matched']['both'] == 1
    assert rows[2]['groups']['落选']['matched']['known'] == 0


def test_confirmed_only_partial_and_t_plus_one(archive):
    prior = dict(id='earlier', confirmed=True, seen=DAY+'T11:28+08:00', sent=DAY+'T13:03+08:00',
                 confirmed_at=DAY+'T14:00+08:00')
    order = dict(id='private-order', confirmed=True, code=CODE, version=archive['version'],
                 seen=TARGET+'T09:31+08:00', sent=TARGET+'T09:39+08:00', bought=TARGET+'T09:41+08:00',
                 qty=200, filled=100, paid=100000, confirmed_at='2026-12-21T16:00+08:00',
                 sold='2026-12-21T10:00+08:00', sold_qty=100, received=92000)
    rows = [prior, order, order | dict(confirmed=False), order | dict(id='bad', sold=TARGET+'T10:00+08:00'),
            order | dict(id='open', sold_qty=50), order | dict(id='unfilled', paid=0, filled=0),
            order | dict(id='other', version='b'*64), order | dict(id='dup'), order | dict(id='dup')]
    file = paths.DATA / 'scout-execution' / 'confirmed.json'
    file.parent.mkdir()
    file.write_bytes(store._encode(rows))
    assert not _compare(archive, TARGET)['actual']
    result = _compare(archive)
    assert result['prior'] == 1 and result['rows'][-1]['at'] == '09:35'
    assert result['actual'] == dict(n=2, filled=2, partial=2, minutes=8, invalid=4,
                                    result=dict(n=1, net=-8, worst=-8))
    assert 'private-order' not in json.dumps(result)
    file.write_text('broken', encoding='utf-8')
    assert _compare(archive)['actual'] == dict(invalid=1)
