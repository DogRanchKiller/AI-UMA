"""只替换清洗接口；文件、压缩、Parquet 和校验均走真实实现。"""
import gzip
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import pandas as pd
import pytest

from ashare import finance_store as store


DAY = '2026-12-16'
SUMMARY = {'day': DAY, 'flow_source': '新浪'}
CSV = b'code,net_main,trade_date\n000001,-12,2026-12-16\n000002,,2026-12-16\n'
START = '2026-12-17T00:47:24+08:00'
PROBE = {'rank': {'start': START, 'rows': {'000001': ['10.5']}},
         'tdx20261216': {'start': START}, 'tdx20261215': {'rows': {}}}


@pytest.fixture
def sample(tmp_path, monkeypatch):
    probe = tmp_path / 'data/review/p0-1217/pc-probe.json.gz'
    market = tmp_path / 'data/daily/2026-12-16/market.csv'
    probe.parent.mkdir(parents=True)
    market.parent.mkdir(parents=True)
    probe.write_bytes(gzip.compress(json.dumps(PROBE).encode()))
    market.write_bytes(CSV)
    market.with_name('summary.json').write_text(json.dumps({**SUMMARY, 'unrelated': 'not-for-archive'}),
                                               encoding='utf-8')

    def build_market(probe, market, day):
        assert probe == PROBE
        assert market.code.tolist() == ['000001', '000002']
        assert day == DAY
        return {
            'quotes': pd.DataFrame([dict(day=day, code='000001', source='rank', close=10.5)]),
            'flows': market.assign(day=day, source='market'),
            'checks': pd.DataFrame([dict(day=day, code='000001', matched=True)]),
        }

    module = SimpleNamespace(build_market=build_market)
    monkeypatch.setitem(sys.modules, 'ashare.finance_market', module)
    store._DATA.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=store._DATA) as output:
        yield tmp_path, Path(output), probe, market, module


def test_originals_provenance_and_parquet_roundtrip(sample):
    source, output, probe, market, _ = sample
    originals = {'probe': probe.read_bytes(), 'market': market.read_bytes()}
    batch = store.archive_batch(source, output, DAY)
    root = output / 'batches' / batch
    info = store.verify_batch(output, batch)
    assert info['identity']['schema_version'] == info['identity']['transform_version'] == 2
    assert info['identity']['flow_evidence'] == {'path': 'data/daily/2026-12-16/summary.json', **SUMMARY}
    assert 'not-for-archive' not in (root / 'manifest.json').read_text(encoding='utf-8')
    assert {p.name for p in (root / 'bronze').iterdir()} == {probe.name, market.name}
    for key, path in [('probe', probe), ('market', market)]:
        assert path.read_bytes() == (root / 'bronze' / path.name).read_bytes() == originals[key]
        record = info['identity']['inputs'][key]
        assert record['path'] == path.relative_to(source).as_posix()
        assert record['sha256'] == hashlib.sha256(originals[key]).hexdigest()
    assert datetime.fromisoformat(info['extracted_at']).tzinfo is not None
    assert info['sources']['rank']['request_started_at'] == START
    assert info['sources']['market']['request_started_at'] is None
    assert all(item['available_at'] is None for item in info['sources'].values())
    assert info['tables']['flows']['rows'] == 2
    tables = store.read_batch(output, batch)
    assert tables['quotes'].iloc[0].to_dict() == dict(day=DAY, code='000001', source='rank', close=10.5)
    assert tables['flows'].code.tolist() == ['000001', '000002']
    assert pd.isna(tables['flows'].net_main.iloc[1])
    assert tables['checks'].matched.tolist() == [True]


def test_replay_reuses_and_revision_keeps_previous_batch(sample, monkeypatch):
    source, output, _, market, _ = sample
    first = store.archive_batch(source, output, DAY)
    old = store.verify_batch(output, first)
    with monkeypatch.context() as patch:
        patch.setitem(sys.modules, 'ashare.finance_market', None)
        assert store.archive_batch(source, output, DAY) == first
        assert store.list_batches(output) == [first]
    market.write_bytes(CSV.replace(b',-12,', b',21,'))
    second = store.archive_batch(source, output, DAY)
    assert second != first
    assert set(store.list_batches(output)) == {first, second}
    assert store.verify_batch(output, first) == old
    assert store.read_batch(output, first)['flows'].net_main.iloc[0] == -12
    assert store.read_batch(output, second)['flows'].net_main.iloc[0] == 21


def test_only_public_evidence_affects_identity_and_is_checked_before_replay(sample):
    source, output, _, market, _ = sample
    path = market.with_name('summary.json')
    first = store.archive_batch(source, output, DAY)
    path.write_text(json.dumps(SUMMARY), encoding='utf-8')
    assert store.archive_batch(source, output, DAY) == first
    path.write_text(json.dumps(dict(SUMMARY, trade_date=DAY)), encoding='utf-8')
    second = store.archive_batch(source, output, DAY)
    assert second != first
    assert store.verify_batch(output, second)['identity']['flow_evidence']['trade_date'] == DAY
    path.write_text(json.dumps(dict(SUMMARY, flow_source='东财')), encoding='utf-8')
    with pytest.raises(ValueError, match='flow_source'):
        store.archive_batch(source, output, DAY)
    path.unlink()
    with pytest.raises(FileNotFoundError):
        store.archive_batch(source, output, DAY)
    assert store.read_batch(output, first)['flows'].net_main.iloc[0] == -12
    assert set(store.list_batches(output)) == {first, second}


@pytest.mark.parametrize('summary', [{'day': DAY}, dict(SUMMARY, flow_source=None),
                                     dict(SUMMARY, flow_source='未知'), dict(SUMMARY, day='2026-12-15'),
                                     dict(SUMMARY, date='2026-12-15'), dict(SUMMARY, trade_date=None)])
def test_reject_unverified_or_conflicting_summary(sample, summary):
    source, output, _, market, _ = sample
    market.with_name('summary.json').write_text(json.dumps(summary), encoding='utf-8')
    with pytest.raises(ValueError, match='summary.json'):
        store.archive_batch(source, output, DAY)
    assert store.list_batches(output) == []


@pytest.mark.parametrize('csv', [CSV.replace(b'2026-12-16', b'2026-12-15', 1),
                                 CSV.replace(b'trade_date', b'other'),
                                 CSV.replace(b'net_main', b'flow_source')])
def test_reject_wrong_market_provenance(sample, csv):
    source, output, _, market, _ = sample
    market.write_bytes(csv)
    with pytest.raises(ValueError, match='market.csv'):
        store.archive_batch(source, output, DAY)
    assert store.list_batches(output) == []


def test_transform_version_has_its_own_batch(sample, monkeypatch):
    source, output, *_ = sample
    monkeypatch.setattr(store, '_TRANSFORM_VERSION', 1)
    first = store.archive_batch(source, output, DAY)
    monkeypatch.setattr(store, '_TRANSFORM_VERSION', 2)
    second = store.archive_batch(source, output, DAY)
    assert store.verify_batch(output, first)['identity']['transform_version'] == 1
    assert store.verify_batch(output, second)['identity']['transform_version'] == 2


@pytest.mark.parametrize('file', ['bronze/pc-probe.json.gz', 'bronze/market.csv',
                                  'silver/quotes.parquet', 'silver/flows.parquet',
                                  'gold/checks.parquet', 'manifest.json', 'manifest.sha256'])
def test_corruption_blocks_read_and_reuse(sample, file):
    source, output, *_ = sample
    batch = store.archive_batch(source, output, DAY)
    path = output / 'batches' / batch / file
    path.write_bytes(b'broken')
    with pytest.raises(ValueError, match='校验失败'):
        store.read_batch(output, batch)
    with pytest.raises(ValueError, match='校验失败'):
        store.archive_batch(source, output, DAY)
    assert path.read_bytes() == b'broken'


def test_failure_during_gold_never_exposes_partial_revision(sample, monkeypatch):
    source, output, _, market, _ = sample
    first = store.archive_batch(source, output, DAY)
    market.write_bytes(CSV.replace(b',-12,', b',21,'))
    write = pd.DataFrame.to_parquet

    def interrupted(frame, path, **kwargs):
        if path.name == 'checks.parquet':
            assert (path.parents[1] / 'silver/flows.parquet').is_file()
            assert store.list_batches(output) == [first]
            raise OSError('写入中断')
        return write(frame, path, **kwargs)

    monkeypatch.setattr(pd.DataFrame, 'to_parquet', interrupted)
    with pytest.raises(OSError, match='写入中断'):
        store.archive_batch(source, output, DAY)
    assert [p.name for p in (output / 'batches').iterdir()] == [first]
    assert store.read_batch(output, first)['flows'].net_main.iloc[0] == -12


def test_reject_wrong_scope_and_nonflat_table(sample, monkeypatch):
    source, output, _, _, module = sample
    with pytest.raises(ValueError, match=DAY):
        store.archive_batch(source, output, '2026-12-15')
    # --basetemp 可能就在项目 data 下，显式划出同级的许可与越界目录。
    with monkeypatch.context() as patch:
        patch.setattr(store, '_DATA', source / 'isolated-data')
        with pytest.raises(ValueError, match='隔离树'):
            store.archive_batch(source, source / 'data/archive', DAY)
    with pytest.raises(ValueError, match='批次 ID'):
        store.read_batch(output, '../other')
    build = module.build_market

    def nested(*args):
        tables = build(*args)
        tables['checks']['detail'] = [['nested']]
        return tables

    module.build_market = nested
    with pytest.raises(ValueError, match='扁平列'):
        store.archive_batch(source, output, DAY)
    assert store.list_batches(output) == []
