import gzip
import hashlib

import pytest

from ashare.archive_identity import build
from ashare import archive_identity

pa = pytest.importorskip('pyarrow')
pq = pytest.importorskip('pyarrow.parquet')


def _source(root, rows):
    (root / 'meta.csv').write_text(
        'code,name,ipoDate,outDate,type,status\n'
        'sh.600069,退市银鸽,1997-04-30,2020-08-27,1,0\n'
        'sz.002024,ST易购,2004-07-21,,1,1\n', encoding='utf-8')
    table = pa.table(dict(zip(('date', 'code', 'tradestatus', 'isST'), zip(*rows))))
    pq.write_table(table, root / 'daily_identity.parquet')


def test_only_observed_flags_in_listing_window(tmp_path):
    _source(tmp_path, [('2022-05-06', 'sz.002024', 1, 1),
                       ('2019-01-02', 'sz.002024', 1, 0),
                       ('2019-01-02', 'sh.600069', 1, 0),
                       ('2019-01-03', 'sh.600069', 0, 0),
                       ('2019-01-04', 'sh.600069', 1, None),
                       ('2019-01-07', 'sh.600069', 1, 2)])
    stats = build(tmp_path)
    assert stats['delisted_rows'] == 1
    with gzip.open(tmp_path / 'identity.csv.gz', 'rt') as f:
        assert f.read().splitlines() == ['date,code,st', '2019-01-02,sh600069,0',
                                         '2019-01-02,sz002024,0', '2022-05-06,sz002024,1']


@pytest.mark.parametrize('day,reason', [('2019-01-02', '重复股票日'), ('2020-08-27', '超出上市区间')])
def test_reject_ambiguous_records(tmp_path, day, reason):
    _source(tmp_path, [('2019-01-02', 'sh.600069', 1, 0), (day, 'sh.600069', 1, 1)])
    with pytest.raises(ValueError, match=reason):
        build(tmp_path)


def test_disagreement_with_baostock(tmp_path):
    _source(tmp_path, [('2022-05-06', 'sz.002024', 1, 0)])
    (tmp_path / 'bao-2022-05-06.csv').write_text(
        'date,code,tradestatus,isST\n2022-05-06,sz.002024,1,1\n', encoding='utf-8')
    with pytest.raises(ValueError, match='原始截面不一致'):
        build(tmp_path)


def test_extra_bars_exclude_local_and_chain_across_suspension(tmp_path, monkeypatch):
    import pandas as pd

    seed = tmp_path / 'raw' / 'baostock_raw_v1'
    seed.mkdir(parents=True)
    (seed / 'sh600000.csv').write_text('date,close\n2019-01-02,9.70\n')
    with gzip.open(tmp_path / 'bars.csv.gz', 'wt') as out:
        out.write('date,code\n2026-12-11,sz000001\n')
    (tmp_path / 'meta.csv').write_text(
        'code,ipoDate,outDate,type\nsh.600000,1999-11-10,,1\nsz.000001,1991-04-03,,1\n'
        'sh.600069,1997-04-30,2020-08-27,1\n')
    rows = [('2019-01-02', 'sh.600000', 10., 11., 9., 10., 100, 1000., 10., 1),
            ('2019-01-02', 'sz.000001', 10., 11., 9., 10., 100, 1000., 10., 1),
            ('2019-01-04', 'sh.600069', 5., 6., 4., 5.5, 300, 1550., 5., 1),
            ('2019-01-03', 'sh.600069', 10., 11., 9., 10., 100, 1000., 10., 0),
            ('2019-01-02', 'sh.600069', 10., 11., 9., 10., 125, 1250., 10., 1),
            ('2019-01-07', 'sh.600069', 6., 5., 4., 5., 300, 1500., 5., 1),
            ('2019-01-08', 'sh.600069', 5., 6., 4., 5., 300, 0., 5., 1),
            ('2019-01-09', 'sh.600069', 5., 6., 4., 5., 300, 1500., None, 1)]
    archive = tmp_path / 'daily_bs.parquet'
    cols = ['date', 'code', 'open', 'high', 'low', 'close', 'volume', 'amount', 'preclose', 'tradestatus']
    pq.write_table(pa.table(dict(zip(cols, zip(*rows)))), archive)
    monkeypatch.setattr(archive_identity, 'RELEASE_SHA256', hashlib.sha256(archive.read_bytes()).hexdigest())
    stats = archive_identity.extra_bars(tmp_path, tmp_path)
    assert (stats['suspended'], stats['invalid'], stats['delisted_rows']) == (1, 3, 2)
    bars = pd.read_csv(tmp_path / 'extra_bars.csv.gz')
    assert bars.columns.tolist() == cols[:-1] + ['adj']
    assert bars.code.tolist() == ['sh600069', 'sh600069']
    assert bars.date.tolist() == ['2019-01-02', '2019-01-04']
    assert bars.volume.tolist() == [1.25, 3.]
    assert bars.adj.tolist() == [1., 2.]
