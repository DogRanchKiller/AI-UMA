"""合成探针与行情，只在独立树 data/db-test 的临时目录内建库。"""
import gzip
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from ashare import finance_db as db
from ashare.finance_store import archive_batch


@pytest.fixture
def sample(monkeypatch):
    base = db._DATA / 'db-test'
    assert base.resolve() == Path(__file__).resolve().parents[1] / 'data/db-test'
    assert base.parts[-5:] == ('data', 'wt', 'finance-1217', 'data', 'db-test')
    base.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=base, prefix="synthetic-'") as tmp:
        root = Path(tmp)
        monkeypatch.setattr(db, '_STORE', root / 'finance-local')
        monkeypatch.setattr(db, '_CATALOG', root / 'catalog')
        probe = root / 'data/review/p0-1217/pc-probe.json.gz'
        probe.parent.mkdir(parents=True)
        raw = {'rank': {'total': 1, 'rows': {'SH600000': ['10', '100', '10', '1', '', '合成', None]}}}
        probe.write_bytes(gzip.compress(json.dumps(raw).encode()))
        market = root / 'data/daily/2026-12-16/market.csv'
        market.parent.mkdir(parents=True)
        market.with_name('summary.json').write_text('{"flow_source":"新浪","day":"2026-12-16"}', encoding='utf-8')

        def archive(net):
            market.write_text('code,name,trade_date,close,open,high,low,volume,amount,net_main\n'
                              f'sh600000,合成,2026-12-16,10,10,10,10,100,100000,{net}\n', encoding='utf-8')
            return archive_batch(root, db._STORE, '2026-12-16')

        yield archive


def test_history_idempotent_and_rebuild_without_either_database(sample):
    first, second = sample(-12), sample(21)
    assert db.register(first)['batches'] == 1
    assert db.register(second)['batches'] == 2
    pointer = db._CATALOG / 'current.json'
    before = pointer.read_bytes()
    assert db.register(first)['batches'] == 2
    assert pointer.read_bytes() == before
    assert db.read_batch()['batch_id'] == second
    original = db.read_batch(first)
    assert original['status'] == 'verified' and original['day'] == '2026-12-16'
    assert original['data']['checks'][0]['flow_comparison'] == 'opposite'
    assert original['tables']['quotes']['rows'] == 2
    assert {r['source']: r['net_main_yuan'] for r in original['data']['flows']} == {
        'tencent_rank': 10000, 'sina': -12}
    for path in db._CATALOG.iterdir():
        if path.suffix in ('.duckdb', '.sqlite'):
            path.rename(path.with_suffix(path.suffix + '.offline'))
    assert db.rebuild() == {'batches': 2, 'latest': second}
    assert db.read_batch(first)['data'] == original['data']
    assert db.read_batch()['data']['checks'][0]['flow_comparison'] == 'same'


@pytest.mark.parametrize('table', ['quotes', 'flows', 'checks'])
def test_wrong_batch_view_with_same_shape_is_rejected(sample, table):
    first, second = sample(-12), sample(21)
    db.register(first)
    db.register(second)
    slot = json.loads((db._CATALOG / 'current.json').read_bytes())['slot']
    with db.duckdb.connect(str(db._CATALOG / f'{slot}.duckdb'), config=db._CONFIG) as conn:
        conn.execute(f'CREATE OR REPLACE VIEW b1.{table} AS SELECT * FROM b2.{table}')
    with pytest.raises(ValueError, match='批次'):
        db.read_batch(first)
    assert db.read_batch(second)['data']['checks'][0]['flow_comparison'] == 'same'
    db.rebuild()
    assert db.read_batch(first)['data']['checks'][0]['flow_comparison'] == 'opposite'


def test_corrupt_archive_blocks_read_and_recovery(sample):
    first, second = sample(1), sample(2)
    db.register(first)
    db.register(second)
    pointer = db._CATALOG / 'current.json'
    before = pointer.read_bytes()
    path = db._STORE / 'batches' / first / 'silver/flows.parquet'
    path.write_bytes((db._STORE / 'batches' / second / 'silver/flows.parquet').read_bytes())
    with pytest.raises(ValueError, match='校验失败'):
        db.read_batch(first)
    with pytest.raises(ValueError, match='校验失败'):
        db.rebuild()
    assert pointer.read_bytes() == before
    assert db.read_batch()['batch_id'] == second


@pytest.mark.parametrize('field,value', [('rows', 500), ('path', '../../other.parquet'), ('columns', [])])
def test_bad_table_metadata_never_replaces_active_version(sample, field, value):
    first, bad = sample(1), sample(2)
    db.register(first)
    root = db._STORE / 'batches' / bad
    path = root / 'manifest.json'
    manifest = json.loads(path.read_bytes())
    manifest['tables']['quotes'][field] = value
    path.write_bytes(json.dumps(manifest).encode())
    (root / 'manifest.sha256').write_text(hashlib.sha256(path.read_bytes()).hexdigest(), encoding='ascii')
    with pytest.raises(ValueError, match='quotes'):
        db.register(bad)
    assert db.read_batch()['batch_id'] == first


def test_failed_switch_and_invalid_inputs(sample, monkeypatch):
    first, second = sample(1), sample(2)
    db.register(first)
    replace = Path.replace

    def fail_switch(path, target):
        if target.name == 'current.json':
            raise PermissionError('指针被占用')
        return replace(path, target)

    monkeypatch.setattr(Path, 'replace', fail_switch)
    with pytest.raises(PermissionError):
        db.register(second)
    with pytest.raises(ValueError):
        db.register('../other')
    with pytest.raises(KeyError):
        db.read_batch("' OR 1=1 --")
    assert db.read_batch()['batch_id'] == first
    monkeypatch.setattr(db, '_CATALOG', db._DATA / 'outside-db-test')
    with pytest.raises(ValueError, match='仅允许'):
        db.register(first)
