"""金融中心离线样本库：原件与派生表整批发布，读取必须指定批次。"""
import argparse
import gzip
import hashlib
import json
import re
from datetime import datetime, timezone
from importlib.metadata import version
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd


_DATA = Path(__file__).resolve().parents[1] / 'data'
# rank 没有逐行报价时间，不能把这份快照套到探针内其他日期的通达信包上。
_DAY = '2026-12-16'
_INPUTS = {
    'probe': 'data/review/p0-1217/pc-probe.json.gz',
    'market': f'data/daily/{_DAY}/market.csv',
}
_SUMMARY = f'data/daily/{_DAY}/summary.json'
_TABLES = {'quotes': 'silver', 'flows': 'silver', 'checks': 'gold'}
_SCHEMA_VERSION = 2
_TRANSFORM_VERSION = 2


def _batches(output: Path | str) -> Path:
    root = Path(output).resolve()
    batches = root / 'batches'
    if _DATA not in root.parents or batches.resolve() != batches:
        raise ValueError('存档必须位于当前隔离树的 data 子目录内')
    return batches


def _read_bytes(root: Path, relative: str) -> bytes:
    path = root / relative
    if path.resolve() != path:
        raise ValueError(f'拒绝经链接读取：{relative}')
    return path.read_bytes()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _batch_id(identity: dict) -> str:
    return _sha(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode())


def _flow_evidence(summary: dict, day: str) -> dict:
    # 只投影来源与交易日，不把日档其他内容或整个文件的摘要带入公开清单。
    if not isinstance(summary, dict) or summary.get('flow_source') != '新浪':
        raise ValueError('summary.json 的 flow_source 未确认是新浪，拒绝归档')
    dates = {k: summary[k] for k in ('day', 'date', 'trade_date', 'trade_day') if k in summary}
    if any(value != day for value in dates.values()):
        raise ValueError('summary.json 交易日不符')
    return {'path': _SUMMARY, 'flow_source': summary['flow_source'], **dates}


def list_batches(output: Path | str) -> list[str]:
    """仅列已发布目录，按 ID 排序，不表示时间顺序或校验结果。"""
    return sorted(p.name for p in _batches(output).glob('*')
                  if re.fullmatch('[0-9a-f]{64}', p.name) and p.is_dir())


def verify_batch(output: Path | str, batch_id: str) -> dict:
    """校验清单、批次身份、两份原件与三张表；返回该批次的清单。"""
    if not re.fullmatch('[0-9a-f]{64}', batch_id):
        raise ValueError('批次 ID 应为 64 位小写十六进制')
    root = _batches(output) / batch_id
    raw = _read_bytes(root, 'manifest.json')
    if _sha(raw) != _read_bytes(root, 'manifest.sha256').decode().strip():
        raise ValueError('清单校验失败：manifest.json')
    manifest = json.loads(raw)
    identity = manifest['identity']
    if _batch_id(identity) != batch_id or manifest['batch_id'] != batch_id:
        raise ValueError('批次身份不符')
    if identity['schema_version'] == 2:
        evidence = identity.get('flow_evidence')
        if identity['day'] != _DAY or _flow_evidence(evidence, _DAY) != evidence:
            raise ValueError('批次资金来源证据不符')
    elif identity['schema_version'] != 1:
        raise ValueError('不支持的批次格式')
    for key, relative in _INPUTS.items():
        name = Path(relative).name
        if _sha(_read_bytes(root, f'bronze/{name}')) != identity['inputs'][key]['sha256']:
            raise ValueError(f'原件校验失败：{name}')
    for name, layer in _TABLES.items():
        data = _read_bytes(root, f'{layer}/{name}.parquet')
        if _sha(data) != manifest['tables'][name]['sha256']:
            raise ValueError(f'表校验失败：{name}')
    return manifest


def read_batch(output: Path | str, batch_id: str) -> dict[str, pd.DataFrame]:
    """只读指定批次的三张表；任一文件损坏时不返回部分数据。"""
    verify_batch(output, batch_id)
    root = _batches(output) / batch_id
    return {name: pd.read_parquet(root / layer / f'{name}.parquet', engine='pyarrow')
            for name, layer in _TABLES.items()}


def _write_tables(root: Path, tables: dict, day: str) -> dict:
    records = {}
    for name, layer in _TABLES.items():
        frame = tables[name]
        required = {'day', 'code'} if layer == 'gold' else {'day', 'code', 'source'}
        if not required.issubset(frame.columns) or not frame['day'].isin([day]).all():
            raise ValueError(f'{name} 缺少必要列或交易日不符')
        for column, values in frame.items():
            if values.dtype == object and not values.map(pd.api.types.is_scalar).all():
                raise ValueError(f'{name}.{column} 不是扁平列')
        path = root / layer / f'{name}.parquet'
        frame.to_parquet(path, engine='pyarrow', index=False)
        records[name] = {'path': path.relative_to(root).as_posix(), 'rows': len(frame),
                         'columns': list(frame.columns), 'sha256': _sha(path.read_bytes())}
    return records


def archive_batch(source: Path | str, output: Path | str, day: str) -> str:
    """从固定白名单读一次原件，以相同字节生成表和批次 ID。"""
    if day != _DAY:
        raise ValueError(f'本次探针只适用于 {_DAY}')
    batches = _batches(output)
    source = Path(source).resolve()
    if source / 'data' == _DATA:
        raise ValueError('源目录和隔离树必须分开')
    evidence = _flow_evidence(json.loads(_read_bytes(source, _SUMMARY)), day)
    raw = {key: _read_bytes(source, path) for key, path in _INPUTS.items()}
    extracted_at = datetime.now(timezone.utc).isoformat()
    identity = {
        'day': day, 'schema_version': _SCHEMA_VERSION, 'transform_version': _TRANSFORM_VERSION,
        'flow_evidence': evidence,
        'inputs': {key: {'path': path, 'sha256': _sha(raw[key]), 'bytes': len(raw[key])}
                   for key, path in _INPUTS.items()},
    }
    batch_id = _batch_id(identity)
    destination = batches / batch_id
    if destination.exists():
        verify_batch(output, batch_id)
        return batch_id

    from .finance_market import build_market

    probe = json.loads(gzip.decompress(raw['probe']))
    market = pd.read_csv(BytesIO(raw['market']), dtype={'code': str})
    if 'trade_date' not in market or not market['trade_date'].isin([day]).all():
        raise ValueError('market.csv 交易日缺失或不符')
    if 'flow_source' in market and not market['flow_source'].isin([evidence['flow_source']]).all():
        raise ValueError('market.csv 的 flow_source 与 summary.json 不符')
    sources = {
        key: {'input': 'probe', 'request_started_at': section.get('start'), 'available_at': None}
        for key, section in probe.items()
    }
    sources['market'] = {'input': 'market', 'request_started_at': None, 'available_at': None}
    tables = build_market(probe, market, day)
    batches.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=batches, prefix='.stage-') as tmp:
        stage = Path(tmp)
        for layer in ('bronze', 'silver', 'gold'):
            (stage / layer).mkdir()
        for key, path in _INPUTS.items():
            (stage / 'bronze' / Path(path).name).write_bytes(raw[key])
        manifest = {
            'batch_id': batch_id, 'identity': identity, 'extracted_at': extracted_at,
            'sources': sources, 'pandas': pd.__version__, 'pyarrow': version('pyarrow'),
            'tables': _write_tables(stage, tables, day),
        }
        payload = json.dumps(manifest, ensure_ascii=False, indent=2).encode('utf-8')
        (stage / 'manifest.json').write_bytes(payload)
        (stage / 'manifest.sha256').write_bytes(_sha(payload).encode())
        stage.rename(destination)
    return batch_id


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--day', required=True)
    args = parser.parse_args()
    print(archive_batch(args.source, args.output, args.day))
