import json

import pytest

from ashare import paths, study_window


DAY = '2026-12-17'
CODE = 'sh600048'


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    folder = tmp_path / 'minute' / DAY
    (folder / 'slots').mkdir(parents=True)
    (folder / 'radar').mkdir()

    def save(events, through='09:50', outside=False, quotes=(), **extra):
        stock = dict(name='保利发展', outside=outside, events=events)
        data = dict(day=DAY, through=through, stocks={CODE: stock}, **extra)
        (folder / 'radar.json').write_text(json.dumps(data), encoding='utf-8')
        for hm in quotes:
            stamp = hm.replace(':', '')
            q = dict(name='保利发展', issues=[], quote_at='20261217'+stamp+'02',
                     collected_at=DAY+'T'+hm+':04+08:00', price=5.4, volume=600, amount=324000)
            slot = dict(day=DAY, minute=hm, source='腾讯', rows={CODE: q})
            path = folder / ('radar' if outside else 'slots') / (stamp+'.json')
            path.write_text(json.dumps(slot), encoding='utf-8')
        return study_window.build(DAY)
    return save


def test_older_repeated_on_cannot_revive_withdrawn_version(archive):
    on = dict(at='09:30:02', received='09:30:04', on=[4, 6])
    off = dict(at='09:40:02', off=[4])
    report = archive([off, on, on], quotes=study_window.SLOTS[:21])
    assert report == archive([on, off]) == study_window.build(DAY)
    row, = report['rows']
    assert '09:40 条件撤销' in row['title']
    assert '+5 分钟 09:35 5.40 元' in row['detail']
    assert '+10 分钟 条件撤销' in row['detail']
    assert '+15 分钟 条件撤销' in row['detail']
    json.dumps(report, allow_nan=False)


@pytest.mark.parametrize('gap', [dict(at='09:33', label='缺数中断'), dict(at='09:33:02', lost=[1])])
def test_reobservation_is_separate_and_old_row_shows_latest(archive, gap):
    report = archive([dict(at='09:36:02', on=[1]), gap, dict(at='09:30:02', on=[1]),
                      dict(at='09:44:02', off=[1])], quotes=study_window.SLOTS[:21])
    new, old = report['rows']
    assert old['title'] == new['title']
    assert '最新 V2 · 09:44 条件撤销' in old['title']
    assert '09:33 资料中断待核' in old['detail'] and old['available'] == 0
    assert new['available'] == 1


@pytest.mark.parametrize(('start', 'through', 'reason'), [('11:26', '11:30', '午休'), ('14:56', '15:00', '收盘')])
def test_boundary_expires_even_with_no_target_quote(archive, start, through, reason):
    report = archive([dict(at=start, on=[5])], through, True, [start])
    assert f'过期待核（{reason}）' in report['rows'][0]['title']
    assert all(count == {f'过期待核（{reason}）': 1} for count in report['counts'].values())


def test_sparse_quotes_and_archive_cutoff_do_not_borrow_later_data(archive):
    report = archive([dict(at='09:30', on=[5]), dict(at='09:43', off=[5])], '09:40', True,
                     ['09:30', '09:34', '09:36', '09:40', '09:45'])
    row, = report['rows']
    assert '09:43' not in str(row)
    assert '+5 分钟 缺报价待核' in row['detail']
    assert '+10 分钟 09:40 5.40 元' in row['detail']
    assert '+15 分钟 档案截止，后续待核' in row['detail']


def test_fixed_quote_gap_does_not_restart_old_version(archive):
    report = archive([dict(at='09:30', on=[5])], quotes=['09:30', '09:35', '09:40', '09:45'])
    row, = report['rows']
    assert '09:31 缺报价待核' in row['title'] and row['available'] == 0


def test_missing_and_reconstructed_archive(archive):
    assert '待核' in study_window.build(DAY)['summary']
    assert not archive([dict(at='09:30', on=[5])], reconstructed=True)['rows']
