"""按内容去重的冷备：同一内容只存一份，每晚一份清单。恢复时逐件核对大小和摘要。

目录：`objects/摘要前两位/摘要`（能压小的加 `.gz`），清单由调用方命名，和 `objects` 放在同一目录。
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import tempfile
import zlib

FORMAT = 'ashare-store-1'
_BLOCK = 1 << 20


class Damaged(ValueError):
    """存放的内容缺失或损坏。`digest` 供调用方从原件补存。"""

    def __init__(self, digest):
        super().__init__(f'备份内容缺失或损坏：{digest}')
        self.digest = digest


def digest(path):
    with path.open('rb') as f:
        return hashlib.file_digest(f, 'sha256').hexdigest()


def _paths(folder, key):
    if not re.fullmatch('[0-9a-f]{64}', key):
        raise ValueError('内容摘要格式不符')
    base = folder/'objects'/key[:2]/key
    return base, base.with_name(key+'.gz')


def find(folder, key):
    return next((p for p in _paths(folder, key) if p.is_file()), None)


def put(folder, src, key):
    """存入一份内容，已有就不重存。原件和登记的摘要不一致时报错。"""
    if find(folder, key):
        return
    plain, packed = _paths(folder, key)
    plain.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder, prefix='put-') as t:
        temp = Path(t)/'object'
        seen = hashlib.sha256()
        with src.open('rb') as f, temp.open('wb') as raw, gzip.GzipFile('', 'wb', 6, raw, 0) as out:
            while block := f.read(_BLOCK):
                seen.update(block)
                out.write(block)
        if seen.hexdigest() != key:
            raise ValueError(f'备份期间发生变化 {src.name}')
        if temp.stat().st_size < src.stat().st_size*.95:
            temp.replace(packed)
            return
        # parquet、gz 之类压不动的原样存，恢复时少一次解压。
        shutil.copyfile(src, temp)
        if digest(temp) != key:
            raise ValueError(f'备份期间发生变化 {src.name}')
        temp.replace(plain)


def drop(folder, key):
    for path in _paths(folder, key):
        path.unlink(missing_ok=True)


def read(manifest):
    doc = json.loads(manifest.read_bytes())
    if doc.get('format') != FORMAT or not doc.get('files'):
        raise ValueError(f'备份清单格式不符：{manifest.name}')
    return doc


def _copy(src, dest, key, size):
    seen = hashlib.sha256()
    try:
        with (gzip.open(src) if src.suffix == '.gz' else src.open('rb')) as f, dest.open('xb') as out:
            while block := f.read(_BLOCK):
                seen.update(block)
                out.write(block)
                if out.tell() > size:
                    raise Damaged(key)
    except (EOFError, gzip.BadGzipFile, zlib.error) as exc:
        raise Damaged(key) from exc
    if seen.hexdigest() != key or dest.stat().st_size != size:
        raise Damaged(key)


def restore(manifest, target, expected):
    """把一份清单完整恢复到全新目录，并写出和旧整包相同格式的 `manifest.json`。"""
    if target.exists():
        raise ValueError('请使用全新恢复目录')
    if digest(manifest) != expected:
        raise ValueError('清单 SHA256 不符')
    doc = read(manifest)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        root = Path(temp)/'release'
        for name, (key, size, mode, mtime) in doc['files'].items():
            parts = PurePosixPath(name)
            if parts.is_absolute() or '..' in parts.parts or '\\' in name or ':' in parts.parts[0] or name == 'manifest.json':
                raise ValueError(f'备份路径不安全：{name}')
            src = find(manifest.parent, key)
            if src is None:
                raise Damaged(key)
            dest = root/name
            dest.parent.mkdir(parents=True, exist_ok=True)
            _copy(src, dest, key, size)
            os.utime(dest, ns=(mtime, mtime))
            dest.chmod(mode & 0o755 | 0o600)
        old = dict(doc, files={name: row[0] for name, row in doc['files'].items()})
        del old['format']
        (root/'manifest.json').write_text(json.dumps(old, ensure_ascii=False, sort_keys=True, indent=1), encoding='utf8')
        root.rename(target)
    print(f"恢复 {doc['day']} 共 {len(doc['files'])} 份，版本 {doc['version']}")


def prune(folder):
    """删掉所有清单都不再引用的内容。有一份清单读不出就整体不删。"""
    manifests = [p for p in folder.glob('*.json') if p.name != 'verified.json']
    if not manifests:
        raise ValueError('没有备份清单，不清理')
    keep = {row[0] for p in manifests for row in read(p)['files'].values()}
    gone = 0
    for path in (folder/'objects').glob('??/*'):
        if path.name.removesuffix('.gz') not in keep:
            gone += path.stat().st_size
            path.unlink()
    return gone


def size(folder):
    return sum(p.stat().st_size for p in (folder/'objects').glob('??/*'))
