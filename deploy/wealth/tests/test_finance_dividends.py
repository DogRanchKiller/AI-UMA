import gzip
from hashlib import sha256
import json

import pandas as pd
import pytest

from ashare import finance_dividends as dividends


DAY = '2026-11-25'
CODE = 'sh601009'
BAR = dict(day=DAY, code=CODE, close=13.20, bars_prior_day='2026-11-24',
           bars_prior_close=13.50, preclose=13.50, study_preclose=13.17)


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(dividends, '_ROOT', tmp_path)

    def write(rows, **overrides):
        content = ('code,ex_date,cash\n' + rows).encode()
        digest = sha256(content).hexdigest()
        monkeypatch.setattr(dividends, '_CSV_SHA', digest)
        (tmp_path / 'events.csv.gz').write_bytes(gzip.compress(content))
        lines = [r.split(',') for r in rows.splitlines()]
        meta = dict(start='2019-01-01', end='2026-12-11', missing='unknown',
                    unit='CNY/share before tax', sha256_csv=digest, events=len(lines),
                    codes=len({r[0] for r in lines}), first=min(r[1] for r in lines),
                    last=max(r[1] for r in lines))
        (tmp_path / 'coverage.json').write_text(json.dumps(meta | overrides), encoding='utf-8')

    return write


def test_main_board_inclusive_event_query_and_unknown(archive):
    archive('sh601009,2026-11-25,0.33122\nsz000001,2026-11-24,0.03\n'
            'sz300001,2026-11-25,0.1\nsh688001,2026-11-25,0.2\nbj920001,2026-11-25,0.3\n')
    data = dividends.events()
    assert list(data.code) == [CODE, 'sz000001']
    selected = dividends.events(CODE, DAY, DAY)
    assert selected.iloc[0].cash == 0.33122
    assert selected.iloc[0].cash_text == '0.33122'
    assert selected.attrs['unit'] == 'CNY/share before tax'
    empty = dividends.events('sh600000', DAY, DAY)
    assert empty.empty and empty.attrs['missing'] == 'unknown' and empty.attrs['available_at'] is None
    with pytest.raises(ValueError, match='主板'):
        dividends.events('sz300001')
    with pytest.raises(ValueError, match='查询日期'):
        dividends.events(CODE, DAY, '2026-11-24')
    with pytest.raises(ValueError, match='查询日期'):
        dividends.events(CODE, DAY, '2026-12-12')


@pytest.mark.parametrize('rows,meta,reason', [
    ('sh601009,2026-11-25,0.33\n', {'unit': 'CNY/10 shares'}, '单位'),
    ('sh601009,2026-11-25,0.33\n', {'missing': 'zero'}, '缺失'),
    ('sh601009,2026-11-25,0.33\n', {'events': 10}, '记录数'),
    ('sh601009,2026-11-25,0.33\n', {'sha256_csv': '0' * 64}, '摘要'),
    ('sh601009,2026-11-25,0.33\nsh601009,2026-11-25,0.2\n', {}, '重复'),
    ('sh601009,2026-11-28,0.33\n', {}, '除息日'),
    ('sh601009,2026-12-14,0.33\n', {}, '除息日'),
    ('sh601009,2026-11-25,0\n', {}, '有限正数'),
    ('sh601009,2026-11-25,inf\n', {}, '有限正数'),
])
def test_reject_invalid_archive(archive, rows, meta, reason):
    archive(rows, **meta)
    with pytest.raises(ValueError, match=reason):
        dividends.events()


def test_hash_over_uncompressed_original(archive, tmp_path):
    archive('sh601009,2026-11-25,0.33122\n')
    path = tmp_path / 'events.csv.gz'
    raw = gzip.decompress(path.read_bytes())
    path.write_bytes(gzip.compress(raw, mtime=1))
    assert len(dividends.events()) == 1
    path.write_bytes(gzip.compress(raw.replace(b'0.33122', b'0.33123')))
    with pytest.raises(ValueError, match='摘要'):
        dividends.events()


def test_ex_date_only_decimal_rounding_no_automatic_correction(archive, monkeypatch):
    archive('sh601009,2026-11-25,0.33122\nsh600000,2026-11-24,0.33\n'
            'sh600001,2026-11-25,0.335\nsh600002,2026-11-25,0.16\nsh600003,2026-11-25,0.33\n')
    bars = pd.DataFrame([BAR, dict(BAR, code='sh600000'), dict(BAR, code='sh600001'),
                         dict(BAR, code='sh600002'), dict(BAR, code='sh600003', bars_prior_close=None),
                         dict(BAR, code='sh600004', study_preclose=13.50)])
    before = bars.copy()
    monkeypatch.setattr(dividends, '_bars', lambda: bars)
    result = dividends.conflicts().set_index('code')
    assert len(result) == 5
    assert result.loc[CODE, 'cash_implied_preclose'] == '13.17'
    assert result.loc[CODE, 'matches_study'] and not result.loc[CODE, 'matches_report']
    assert result.loc['sh600001', 'cash_implied_preclose'] == '13.17'
    assert not result.loc['sh600002', 'matches_study']
    assert pd.isna(result.loc['sh600000', 'cash'])
    assert result.loc[['sh600000', 'sh600003'], ['matches_study', 'matches_report']].isna().all().all()
    pd.testing.assert_frame_equal(before, bars)


def test_consumer_window_excludes_lower_bound_and_future(archive):
    archive('sh601009,2025-11-25,1.0\nsh601009,2026-11-25,0.33122\n'
            'sh601009,2026-11-26,0.2\nsz300001,2026-11-25,0.1\n')
    bars = pd.DataFrame([BAR, dict(BAR, code='sh600000')])
    payouts = dividends.events()
    check = dividends._compare_yield(bars, payouts, dividends._load())
    assert (check['observed'], check['unknown']) == (1, 1)
    assert check['window_differences'] == check['consumer_differences'] == 0
    missing = payouts.loc[payouts.ex_date.ne(DAY)]
    assert dividends._compare_yield(bars, missing, dividends._load())['consumer_differences'] == 1
