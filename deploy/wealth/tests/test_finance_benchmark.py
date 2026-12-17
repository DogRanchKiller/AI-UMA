"""离线分片、时点、缺口与口径隔离。"""
import hashlib
import json

import pytest

from ashare.finance_benchmark import Benchmarks, compare


def _save(root, files):
    manifest = []
    for name, rows in files.items():
        content = json.dumps(rows).encode()
        (root / name).write_bytes(content)
        manifest.append(f'{hashlib.sha256(content).hexdigest()}  {name}')
    (root / 'sha256.txt').write_text('\n'.join(manifest), encoding='utf8')


@pytest.fixture
def files():
    dates = ['20151231', '20160101', '20160102', '20160104', '20160105', '20160106']
    return {
        '000001.json': [dict(tradeDate=d, indexCode='000001', tradingVol=0 if d == '20160101' else 8,
                             close=3000) for d in dates],
        'H00300.json': [dict(tradeDate=d, indexCode='H00300', close=4400+i) for i, d in enumerate(dates)],
        'sh510300-2014.json': [['2015-12-31', 3, 3.1, 3.2, 3, 10]],
        'sh510300-2016.json': [['2016-01-04', 3.1, 3, 3.1, 3, 11],
                               ['2016-01-06', 3, 4, 4, 3, 20]],
        'sh510300-hfq-2016.json': [['2016-01-04', 1.1, 1, 1.1, 1, 11]],
    }


def test_cross_shard_cutoff_and_gaps(tmp_path, files):
    _save(tmp_path, files)
    b = Benchmarks(tmp_path, '2016-01-05')
    frame = b.history('sh510300', 'raw', '2015-12-31', '2016-01-06')
    assert frame.index.strftime('%Y-%m-%d').tolist() == ['2015-12-31', '2016-01-04', '2016-01-05']
    assert frame.close.iloc[:2].tolist() == [3.1, 3.0]
    assert frame.iloc[2].isna().all()
    assert b.coverage()['sh510300:raw']['gaps'] == 1
    assert b.close('H00300', 'tri', '2016-01-04') == 4403
    assert b.close('H00300', 'tri', '2016-01-06') is None
    assert b.close('sh510300', 'raw', '2016-01-06') is None
    assert b.close('sh510300', 'hfq', '2016-01-04') == 1
    assert b.close('sh510300', 'hfq', '2015-12-31') is None
    assert b.close('000001', 'tri', '2016-01-04') is None
    assert b.close('H00300', 'price', '2016-01-04') is None
    assert b.close('sh515180', 'hfq', '2016-01-04') is None
    assert b.close('H00905', 'tri', '2016-01-04') is None
    with pytest.raises(ValueError, match='完整'):
        compare(b, ())


def test_mismatch_duplicate_and_bad_quote_are_not_prices(tmp_path, files):
    files['H00300.json'][0]['indexCode'] = 'H00905'
    files['H00300.json'][3]['close'] = None
    files['H00300.json'][4]['close'] = 'NaN'
    files['sh510300-2016.json'] += [['2016-01-04', 3, 3, 3, 3, 2], ['2016-01-05', 3, 3, 3, 3, 0],
                                    ['2015-12-31', 4, 4, 4, 4, 2]]
    _save(tmp_path, files)
    b = Benchmarks(tmp_path, '2016-01-06')
    assert b.history('H00300', 'tri', '2015-12-31', '2016-01-05').close.isna().all()
    assert b.close('sh510300', 'raw', '2015-12-31') == 3.1
    assert b.close('sh510300', 'raw', '2016-01-04') is None
    assert b.close('sh510300', 'raw', '2016-01-05') is None
    assert b.close('sh510300', 'raw', '2016-01-06') == 4
    assert any('分片错配' in s for s in b.issues)


def test_etf_without_embedded_code_requires_manifest(tmp_path, files):
    _save(tmp_path, files)
    (tmp_path / 'sh510300-2016.json').write_bytes((tmp_path / 'sh510300-hfq-2016.json').read_bytes())
    b = Benchmarks(tmp_path, '2016-01-04')
    assert b.close('sh510300', 'raw', '2016-01-04') is None
    assert b.close('sh510300', 'hfq', '2016-01-04') == 1
    assert any('sh510300-2016.json' in s and 'SHA-256' in s for s in b.issues)


def test_no_calendar_or_future_dividend(tmp_path):
    before = Benchmarks(tmp_path, '2014-01-20')
    assert before.coverage()['H00300:tri']['gaps'] is None
    assert before.dividends('sh510300') == []
    assert before.close('000001', 'price', '2014-01-20') is None
    ex = Benchmarks(tmp_path, '2014-01-21')
    assert ex.dividends('sh510300') == [('2014-01-20', '2014-01-21', None, .048)]
    paid = Benchmarks(tmp_path, '2014-01-27')
    assert paid.dividends('sh510300') == [('2014-01-20', '2014-01-21', '2014-01-27', .048)]
    with pytest.raises(ValueError):
        Benchmarks(tmp_path, '2014-02-30')


def test_snapshot_does_not_extend_to_requested_day(tmp_path, files):
    files['000001.json'].append(dict(tradeDate='20261214', indexCode='000001', tradingVol=21, close=4000))
    _save(tmp_path, files)
    b = Benchmarks(tmp_path, '2026-12-17')
    assert b.close('000001', 'price', '2026-12-14') is None
    assert any('2026-12-11' in issue for issue in b.issues)
