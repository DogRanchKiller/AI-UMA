"""只复用同批纯计算。每阶段只留最近一次成功结果，不读正式报告作缓存。"""
import hashlib
import json
import logging
import sys
from importlib import metadata
from pathlib import Path

import numpy as np
import pandas as pd

from . import daily
from .lab import challengers, learning, sample


# 2 的 states、3 的 candidates 和 6 的 ranking/paired 都是后续阶段的输入。
_BREADTH = ('date', 'close', 'ma20', 'high20', 'r1', 'r5', 'y5', 'end5')
_COLUMNS = {
    'environment': _BREADTH,
    'strategies': (*_BREADTH, 'code', 'is_limit', 'ma60', 'r60',
                   *(f'{prefix}{h}' for h in sample.HORIZONS if h != 5 for prefix in ('y', 'end'))),
    'learning': ('date', 'code', *learning._FEATURES, 'y5', 'end5'),
}


def _digest(values):
    # 数值按原始精度和行序取字节。日期、代码、实际退出日逐块字典编码，缺失为 -1；
    # 不把数百万行面板整体复制或转 JSON，也不对 object 数组里的指针取摘要。
    digest = hashlib.sha256(repr(values.dtype).encode())
    for start in range(0, len(values), 65536):
        block = values[start:start + 65536]
        if values.dtype.kind == 'O':
            block, names = pd.factorize(block)
            digest.update(json.dumps(names.tolist()).encode())
        digest.update(np.ascontiguousarray(block))
    return digest.hexdigest()


def _models():
    versions = {}
    for name in ('scikit-learn', 'lightgbm', 'scipy', 'threadpoolctl'):
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = None
    # 安装了包也可能因动态库不可用而跳过对照。
    return list(challengers.available([])), versions


class Checkpoints:
    def __init__(self, ctx):
        self.folder = ctx['out'] / 'checkpoints'
        self.panel = ctx['panel']
        index = self.panel.index
        self.batch = (ctx['version'], hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                      sys.version, np.__version__, pd.__version__, ctx['day'], ctx['calendar'],
                      len(index), repr(index) if isinstance(index, pd.RangeIndex) else _digest(index))
        self.columns = {}

    def _key(self, name):
        inputs = {}
        for col in _COLUMNS[name]:
            if col not in self.columns:
                self.columns[col] = _digest(self.panel[col])
            inputs[col] = self.columns[col]
        identity = (name, self.batch, inputs, _models() if name == 'learning' else None)
        return hashlib.sha256(json.dumps(identity).encode()).hexdigest()

    def run(self, name, compute, ctx):
        if name not in _COLUMNS:
            result = compute(ctx)
            json.dumps(result, allow_nan=False)
            return result

        key = self._key(name)
        path = self.folder / f'{name}.json'
        try:
            saved = json.loads(path.read_text(encoding='utf-8'))
            if isinstance(saved, dict) and saved.get('key') == key:
                body = saved['body']
                if isinstance(body, str) and saved.get('checksum') == hashlib.sha256((key + body).encode()).hexdigest():
                    return json.loads(body)
        except (OSError, ValueError, KeyError):
            pass  # 断点缺失或损坏，按本次输入重新计算。

        result = compute(ctx)
        body = json.dumps(result, ensure_ascii=False, allow_nan=False)
        saved = dict(key=key, body=body, checksum=hashlib.sha256((key + body).encode()).hexdigest())
        try:
            daily._write_text(json.dumps(saved, ensure_ascii=False), path)
        except OSError as exc:
            logging.getLogger(__name__).warning('阶段 %s 断点未保存：%s', name, exc)
        return result
