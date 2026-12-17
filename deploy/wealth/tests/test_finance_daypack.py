import gzip
import json
from decimal import Decimal as D

import pytest

from ashare import finance_daypack as dp


DAY = '2026-12-16'


def _probe(host, folder, *, day=DAY, amount=103.5, sha=None, repeat=False):
    pack = dict(start='2026-12-17T00:47:24+08:00', seconds=9.5, status=200,
                sha=sha or dp._SHA[day], size=200, records={'sh': 3},
                rows={'sh600000': [1, 1.1, 1, 1.04, 100, amount],
                      'sh600004': [0, 0, 0, 7.1, 0, 0], 'sh688001': [1, 1, 1, 1, 100, 100]})
    text = json.dumps({'tdx' + day.replace('-', ''): pack})
    if repeat:
        text = text.replace('"sh600000":', '"sh600000": [1,1,1,1,100,100], "sh600000":')
    (folder / f'{host}-probe.json.gz').write_bytes(gzip.compress(text.encode()))


def test_query_requires_observed_day_and_positive_main(tmp_path, monkeypatch):
    monkeypatch.setattr(dp, '_PROBES', tmp_path)
    assert dp.lookup(DAY, 'sh600000', as_of=DAY) is None
    assert dp.lookup('2022-01-04', 'sh600000', as_of='2026-12-16') is None
    assert dp.lookup('2026-12-14', 'sh600000', as_of='2026-12-17') is None
    for host in ('pc', 'hk'):
        _probe(host, tmp_path)
    row = dp.lookup(DAY, 'sh600000', as_of='2026-12-17')
    assert (row['high'], row['volume_shares'], row['amount_yuan']) == (D('1.1'), 100, D('103.5'))
    assert row['available_at'] is None and row['date_basis'] == 'probe_key'
    assert not {'preclose', 'isST', 'name', 'net_main', 'adj_factor'} & row.keys()
    for code in ('sh600004', 'sh688001', 'sz000001'):
        assert dp.lookup(DAY, code, as_of='2026-12-17') is None


@pytest.mark.parametrize('change,reason', [({'repeat': True}, '重复键'), ({'amount': 103.49}, 'rows'),
                                            ({'sha': dp._SHA['2022-01-04']}, '摘要'),
                                            ({'day': '2026-12-15'}, '缺失')])
def test_untrusted_pair_rejected(tmp_path, monkeypatch, change, reason):
    monkeypatch.setattr(dp, '_PROBES', tmp_path)
    _probe('pc', tmp_path)
    _probe('hk', tmp_path, **change)
    with pytest.raises(ValueError, match=reason):
        dp.lookup(DAY, 'sh600000', as_of='2026-12-17')


def test_compare_retains_rounding_direction_missing_and_conflicts():
    a = [D('10'), D('11'), D('9'), D('10'), 150, D('1500.5')]
    b = [D('10'), D('11'), None, D('10.01'), D('200'), D('1500')]
    report = dp._compare(DAY, {'sh600000': a, 'sh600004': a}, {'sh600000': b, 'sz000001': b})
    assert report['only_tdx'] == ['sh600004'] and report['only_reference'] == ['sz000001']
    f = report['fields']
    assert f['low']['missing'] == ['sh600000']
    assert f['close']['rules'] == {'unexplained': 1}
    assert f['volume_shares']['rules'] == {'tdx_to_100_half_up': 1}
    assert f['amount_yuan']['differences']['sh600000'] == [D('1500.5'), D('1500'), 'tdx_to_yuan_half_even']
    assert dp._rounding(DAY, 'sh600000', 'volume_shares', 149, D(200)) == 'unexplained'
    assert dp._rounding('2026-12-15', 'sh600000', 'amount_yuan', D('1500.5'), D(1500)) == 'unexplained'


def test_long_archive_empirical_pattern_is_not_a_tolerance():
    day = '2022-01-04'
    assert dp._rounding(day, 'sh600000', 'amount_yuan', D(11), D('10.5')) == 'reference_to_yuan_half_up'
    assert dp._rounding(day, 'sz000001', 'amount_yuan', D(11), D('10.5')) == 'unexplained'
    assert dp._rounding(day, 'sz002354', 'volume_shares', 346093240, D(346093248)) == 'tdx_to_16_half_up_pattern'
    assert dp._rounding(day, 'sz002354', 'volume_shares', 346093240, D(346093241)) == 'unexplained'
