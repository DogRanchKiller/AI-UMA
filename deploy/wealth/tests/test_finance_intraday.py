import gzip
import hashlib
import json
from datetime import datetime

import pytest

from ashare import finance_intraday as intraday


def test_local_source_is_per_observation_and_missing_is_not_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(intraday, 'FLOW', tmp_path)
    path = tmp_path / 'local-snapshots.csv.gz'
    with gzip.open(path, 'wt', encoding='utf-8') as stream:
        stream.write('code,am,full,date,mid_source,end_source\n'
                     'sh600000,0,-3,2026-12-09,东财,新浪\n'
                     'sh600000,-2,,2026-12-11,新浪,新浪\n')
    assert intraday.flow_series('东财', 'end', 'local') == []
    assert intraday.flow_series('东财', 'am', 'local')[0]['net_cny'] == 0
    rows = intraday.flow_series('新浪', 'end', 'local')
    assert [r['net_cny'] for r in rows] == [-3, None]
    assert rows[1]['line'] == 3 and rows[1]['available_at'] is None
    with pytest.raises(ValueError):
        intraday.flow_series('新浪', '1530', 'full')


def test_ft_clock_component_check_and_file_lineage(tmp_path, monkeypatch):
    monkeypatch.setattr(intraday, 'FLOW', tmp_path)
    folder = tmp_path / 'ftshare'
    folder.mkdir()
    path = folder / '2026-12-07-1530.json.gz'
    stamp = datetime.fromisoformat('2026-12-07T15:30:00+08:00')
    doc = dict(query={'date': '20261207', 'time': '1530'}, ts_nanos=int(stamp.timestamp()) * 10**9,
               total=5000, flags={}, rows={'600000.SH': ['0', '1', '-1'], '000001.SZ': ['9', '1', '1'],
                                          '000002.SZ': ['NaN', '1', '1'], '688981.SH': [2, 1, 1]})
    path.write_bytes(gzip.compress(json.dumps(doc).encode()))
    assert intraday.flow_series('FTShare', '1530', 'full') == []
    row, = intraday.flow_series('FTShare', '1530', 'excerpt')
    assert row['code'] == 'sh600000' and row['net_cny'] == 0 and row['rejected'] == 2
    assert row['sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()
    doc['ts_nanos'] -= 1
    path.write_bytes(gzip.compress(json.dumps(doc).encode()))
    assert intraday.flow_series('FTShare', '1530', 'excerpt') == []
    assert next(intraday._archives())['scope'] == 'invalid'


@pytest.mark.parametrize('channel', ['slots', 'radar'])
def test_minute_revalidation_and_no_interpolation(tmp_path, monkeypatch, channel):
    monkeypatch.setattr(intraday, 'MINUTES', tmp_path)
    day, code = '2026-12-16', 'sh600000'
    folder = tmp_path / day / channel
    folder.mkdir(parents=True)
    for m in (30, 31, 33, 34, 35, 36, 37):
        row = dict(price=10, volume=100 if m == 35 else 100 + m, amount=50000 + m,
                   quote_at=f'2026121609{m}20', collected_at=f'{day}T09:{m}:21+08:00', issues=[])
        if m == 34:
            row['quote_at'] = '20261216093422'
        if m == 36:
            row['unexpected'] = True
        slot = dict(day=day, minute=f'09:{m}', source='腾讯' if m != 37 else '其他', rows={code: row})
        if m in (30, 31):
            slot['rows']['sz000001'] = {'issues': ['停牌']}
            slot['rows']['sz000002'] = {'issues': ['过期报价']} if m == 30 else row
        (folder / f'09{m}.json').write_text(json.dumps(slot), encoding='utf-8')
    (folder / '0938.json').write_text('{"rows":{},"rows":{}}', encoding='utf-8')
    summary = intraday.minute_quality(day, channel, code=code)
    assert summary['invalid'] == ['09:37', '09:38'] and '09:32' in summary['missing']
    assert (summary['valid'], summary['skipped']) == (4, 1)
    assert (summary['symbols'], summary['valid_symbols'], summary['invalid_only_symbols']) == (3, 2, 1)
    assert summary['invalid_only_issues'] == {'停牌': 2}
    assert summary['issues'] == {'时点不符': 1, '累计量倒退': 1, '停牌': 2, '过期报价': 1}
    assert summary['intervals'] == (1 if channel == 'slots' else 0)
    points = summary['points']
    assert 'delta_volume' not in points[2] and 'price' not in points[3]
    assert points[2]['sha256'] == hashlib.sha256((folder / '0933.json').read_bytes()).hexdigest()
    with pytest.raises(ValueError):
        intraday.minute_quality(day, 'plan')


@pytest.mark.skipif(intraday.TREE.parts[-3:] != ('data', 'wt', 'finance-1217'), reason='隔离树公开存档')
def test_local_history_and_consumer_cross_check():
    result = intraday.flow_quality()
    assert (result['signal_days'], result['paired_days'], result['paired_signals']) == (257, 7, 873)
    assert result['consumer_checked'] == 20153 and not result['ft_problems']
    assert result['mixed_origin'] == 3192 and result['local_missing'] == {'新浪/end': 18}
    assert result['partial_signals'] == 45 and result['ft_main']['partial/1530'] == 1184
    row, = intraday.flow_series('FTShare', '1530', 'partial', code='sh600000')
    assert row['net_cny'] == 37510047.18 and row['file'] == '20260202-1530-p2.json.gz'
    fixed = intraday.minute_quality('2026-12-15', 'slots')
    assert len(fixed['missing']) == 140 and fixed['valid'] == 7728
    radar = intraday.minute_quality('2026-12-16', 'radar', code='sh600000')
    assert (radar['symbols'], radar['valid_symbols'], radar['invalid_only_symbols']) == (2991, 2989, 2)
    assert radar['invalid_only_issues'] == {'停牌': 20, '过期报价': 10}
    assert radar['valid'] == 24854 and radar['intervals'] == 0 and radar['issues']['停牌'] == 20
    assert len(radar['points']) == 10 and radar['points'][0]['price'] == 10.33
