import csv
import gzip
from io import StringIO

import pytest

from ashare import finance_lists as lists


def _csv(*rows):
    data = StringIO()
    writer = csv.DictWriter(data, fieldnames=lists.TEXT + lists.NUMBERS)
    writer.writeheader()
    writer.writerows(rows)
    return data.getvalue().encode()


def test_separate_original_and_reference(tmp_path, monkeypatch):
    monkeypatch.setattr(lists, 'OUTPUT', tmp_path)
    row = dict(code='sh600000', name='浦发银行', list='first', boards=1, net_main=0)
    day = '2026-11-27'
    revision, rows = lists._archive(day, {'picks.csv': _csv(row)}, '次日重建')
    assert rows[0]['close'] is None and rows[0]['net_main'] == 0
    assert lists._price_status(rows[0]['close'], 1.11) == 'missing_original'
    assert lists._price_status(1.11, None) == 'missing_reference'
    assert lists._price_status(1.11, 1.12) == 'different'
    (tmp_path / f'{day}-{revision}.json.gz').write_bytes(gzip.compress(b'{}'))
    with pytest.raises(ValueError, match='摘要'):
        lists.read_lists(day, revision)


def test_reject_duplicate_and_invalid_list():
    row = dict(code='sz000001', name='平安银行', list='first', boards=1)
    for rows in ((row, row), ({**row, 'list': 'other'},), ({**row, 'boards': 1.5},), ({**row, 'close': 'NaN'},)):
        with pytest.raises(ValueError):
            lists._parse(_csv(*rows))


def test_production_industry_groups_preserve_basis_without_auction(tmp_path, monkeypatch):
    monkeypatch.setattr(lists, 'OUTPUT', tmp_path)
    row = dict(code='sz000001', name='平安银行', industry='银行', list='first', boards=1, close=10.0)
    groups = lists._groups('2026-12-16', {}, [row, {**row, 'list': 'pullback', 'boards': None}])
    assert groups['short'][0]['industry'] == '银行'
    assert groups['short'][0]['rows'][0]['basis'] == [{'list': 'first', 'boards': 1}]
    assert groups['pull'][0]['rows'][0]['basis'] == [{'list': 'pullback', 'boards': 0}]
    (tmp_path / 'no-daily').mkdir()
    with pytest.raises(ValueError, match='隔离'):
        lists._groups('2026-12-16', {}, [row])


@pytest.mark.skipif(lists.TREE.parts[-3:] != ('data', 'wt', 'finance-1217'), reason='仅隔离树有指定的历史版本')
def test_pinned_public_lists(tmp_path, monkeypatch):
    monkeypatch.setattr(lists, 'OUTPUT', tmp_path)
    report = lists.audit()
    days = {x['day']: x for x in report['days']}
    total = report['totals']
    assert len(days) == 23 and sum(d['layer'] == 'market' for d in days.values()) == 9
    assert total['lists'] == {'ladder': 400, 'first': 1168, 'pullback': 451, 'breakout': 158}
    assert total['groups'] == {'short': 780, 'pull': 411}
    assert total['close'] == {'matched': 2176, 'missing_original': 1}
    assert total['net'] == {'no_snapshot': 1327, 'ok': 849, 'exceeds_amount': 1}
    # 12-07、08、11 原榜有分段，午间档却没有日期凭据，仅保留在原报。
    assert total['segments']['ok'] == 46 and total['original_only_segments'] == 382
    assert total['segments']['unverified_midday_date'] == 382
    assert total['segments']['source_conflict'] == 160 and total['segments']['missing_midday'] == 260
    assert {d: r['rebuilt_from'] for d, r in days.items() if r['rebuilt']} == {
        '2026-11-27': '2026-11-30', '2026-11-30': '2026-12-01'}
    day = '2026-11-27'
    history = lists.read_lists(day, days[day]['list_revision'])
    assert history['available_at'] is None and history['pool_note'] == lists.daily.ZT_REBUILT
    assert all(r['net_main'] is None for r in history['rows'])
    assert [r['code'] for r in history['rows'] if r['close'] is None] == ['sh600567']
    assert days['2026-12-14']['pools']['zb']['exceptions'][0]['code'] == 'sh600255'
    assert days['2026-12-11']['exceptions'] == [{'code': 'sz003032', 'issue': 'exceeds_amount'}]
    assert sum(d['pools']['zt']['industry_prefix'] for d in days.values()) == 424
