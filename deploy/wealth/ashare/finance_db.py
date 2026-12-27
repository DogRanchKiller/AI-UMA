"""独立树公开样本试验：SQLite 记批次，DuckDB 只存 Parquet 视图。"""
import argparse
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb

from .finance_store import verify_batch


_ROOT = Path(__file__).resolve().parents[1]
_DATA = _ROOT / 'data'
_CATALOG = _DATA / 'db-test' / 'catalog'
_STORE = _DATA / 'finance-local'
_TABLES = {'quotes': 'silver', 'flows': 'silver', 'checks': 'gold'}
_CONFIG = {'autoinstall_known_extensions': 'false', 'autoload_known_extensions': 'false',
           'temp_directory': ''}


def _current():
    path = _CATALOG / 'current.json'
    if (_ROOT.parts[-3:] != ('data', 'wt', 'finance-1217')
            or not _CATALOG.is_relative_to(_DATA / 'db-test')
            or path.resolve() != path or _STORE.resolve() != _STORE):
        raise ValueError('仅允许独立树 data/db-test 下的试验库')
    if not path.exists():
        return 1, {}
    state = json.loads(path.read_text(encoding='utf-8'))
    if type(state['slot']) is not int or state['slot'] not in (0, 1) or not state['batches']:
        raise ValueError('试验库指针无效')
    return state['slot'], state['batches']


def _verify(db, number, key, digest, *, create=False):
    manifest = verify_batch(_STORE, key)
    root = _STORE / 'batches' / key
    actual = (root / 'manifest.sha256').read_text(encoding='ascii').strip()
    if digest is not None and actual != digest:
        raise ValueError(f'{key} 登记后清单已变')
    schema = f'b{number}'
    if create:
        db.execute(f'CREATE SCHEMA {schema}')
    else:
        views = dict(db.execute('''SELECT view_name, sql FROM duckdb_views()
                                   WHERE database_name = current_database() AND schema_name = ?''',
                                [schema]).fetchall())
    data = {}
    for name, layer in _TABLES.items():
        info = manifest['tables'][name]
        relative = f'{layer}/{name}.parquet'
        if info['path'] != relative:
            raise ValueError(f'{name} 路径不符')
        view = f'{schema}.{name}'
        literal = (root / relative).as_posix().replace("'", "''")
        definition = f"CREATE VIEW {view} AS SELECT * FROM read_parquet('{literal}',"
        if create:
            # CREATE VIEW 不支持绑定文件名；名称只用内部序号和固定表名。
            db.execute(definition + ' hive_partitioning=false)')
        elif not views.get(name, '').startswith(definition):
            raise ValueError(f'{view} 视图与登记批次不符')
        result = db.execute(f'SELECT * FROM {view}')
        columns = [col[0] for col in result.description]
        required = {'day', 'code'} if name == 'checks' else {'day', 'code', 'source'}
        if columns != info['columns'] or not required.issubset(columns):
            raise ValueError(f'{name} 列不符')
        rows = result.fetchall()
        if len(rows) != info['rows']:
            raise ValueError(f'{key} {name} 行数不符')
        if not create:
            data[name] = [dict(zip(columns, row)) for row in rows]
    return actual, manifest, data


def _publish(slot, batches):
    # 单写者：临时库完整关库后替换备用槽，最后一次原子替换同时发布两库。
    _CATALOG.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=_CATALOG) as tmp:
        stage = Path(tmp)
        index, views = f'{slot}.sqlite', f'{slot}.duckdb'
        with closing(sqlite3.connect(stage / index)) as sql, duckdb.connect(str(stage / views), config=_CONFIG) as db:
            sql.execute('''CREATE TABLE batches (
                number INTEGER PRIMARY KEY, batch_id TEXT UNIQUE NOT NULL, day TEXT NOT NULL,
                manifest_sha256 TEXT NOT NULL, verified_at TEXT NOT NULL, status TEXT NOT NULL)''')
            for number, key in enumerate(batches, 1):
                digest, manifest, _ = _verify(db, number, key, batches[key], create=True)
                batches[key] = digest
                sql.execute('INSERT INTO batches VALUES (?,?,?,?,?,?)',
                            (number, key, manifest['identity']['day'], digest,
                             datetime.now(timezone.utc).isoformat(), 'verified'))
            sql.commit()
        state = stage / 'current.json'
        state.write_text(json.dumps({'slot': slot, 'batches': batches}, ensure_ascii=False, indent=2),
                         encoding='utf-8')
        for name in (index, views, state.name):
            (stage / name).replace(_CATALOG / name)


def register(batch_id):
    """只登记指定的 finance-local 批次；重复登记复验但不改变顺序。"""
    slot, batches = _current()
    if batch_id in batches:
        read_batch(batch_id)
    else:
        batches[batch_id] = None
        _publish(1 - slot, batches)
    return {'batch_id': batch_id, 'manifest_sha256': batches[batch_id], 'batches': len(batches)}


def read_batch(batch_id=None):
    """默认读最后登记的批次，同时核对 SQLite、上游清单和原文件。"""
    slot, batches = _current()
    if not batches:
        raise ValueError('尚无批次')
    if batch_id is None:
        batch_id = next(reversed(batches))
    index, views = _CATALOG / f'{slot}.sqlite', _CATALOG / f'{slot}.duckdb'
    if any(p.resolve(strict=True) != p for p in (index, views)):
        raise ValueError('试验库路径异常')
    with closing(sqlite3.connect(index.as_uri() + '?mode=ro', uri=True)) as sql:
        sql.row_factory = sqlite3.Row
        row = sql.execute('SELECT * FROM batches WHERE batch_id=?', (batch_id,)).fetchone()
        if row is None:
            raise KeyError(batch_id)
    number = row['number']
    if (row['status'] != 'verified' or batches.get(batch_id) != row['manifest_sha256']
            or not 1 <= number <= len(batches) or list(batches)[number - 1] != batch_id):
        raise ValueError('SQLite 与试验库指针不符')
    with duckdb.connect(str(views), read_only=True, config=_CONFIG) as db:
        _, manifest, data = _verify(db, number, batch_id, batches[batch_id])
    return {**row, 'tables': manifest['tables'], 'data': data}


def rebuild():
    """只用登记指针和原存档重建两库。"""
    slot, batches = _current()
    if not batches:
        raise ValueError('缺少登记指针')
    _publish(1 - slot, batches)
    return {'batches': len(batches), 'latest': next(reversed(batches))}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(required=True)
    add = commands.add_parser('register')
    add.add_argument('batch_id')
    add.set_defaults(run=register)
    read = commands.add_parser('read')
    read.add_argument('batch_id', nargs='?')
    read.add_argument('--limit', type=int, default=3, help='各表预览行数，默认 3')
    read.set_defaults(run=read_batch)
    commands.add_parser('rebuild').set_defaults(run=rebuild)
    args = vars(parser.parse_args())
    run, limit = args.pop('run'), args.pop('limit', None)
    output = run(**args)
    if limit is not None:
        output['data'] = {k: v[:max(0, limit)] for k, v in output['data'].items()}
    print(json.dumps(output, ensure_ascii=False, default=str))
