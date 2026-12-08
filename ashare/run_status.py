"""各个计划任务共享的最近运行结果；读者始终看到完整 JSON。"""
import json
import os
from contextlib import contextmanager
from datetime import datetime

from . import paths


@contextmanager
def _locked_path():
    path = paths.DATA / 'status.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    # 不同命令可能同时结束，锁覆盖「读、改、替换」而非只锁写入；关闭文件时释放。
    with path.with_suffix('.lock').open('a+b') as lock:
        lock.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield path


def _read(path):
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or not all(isinstance(v, dict) for v in data.values()):
            raise ValueError('状态格式错误')
        return data
    except ValueError as exc:
        from .daily import log
        backup = path.with_suffix('.json.bad')
        if backup.exists():
            backup = path.with_suffix(f'.{datetime.now():%Y%m%d%H%M%S%f}.bad')
        path.replace(backup)
        log(f'运行状态文件损坏，已保留 {backup.name}，按空状态继续：{exc}')
        return {}


def status() -> dict:
    with _locked_path() as path:
        return _read(path)


def record(cmd: str, result: str, msg: str) -> None:
    with _locked_path() as path:
        data = _read(path)
        data[cmd] = {'at': f'{datetime.now():%Y-%m-%d %H:%M}', 'result': result, 'msg': msg[:120]}
        if os.environ.get('ASHARE_TASK_RUN'):
            data[cmd]['run'] = os.environ['ASHARE_TASK_RUN']
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding='utf-8')
        os.replace(tmp, path)
