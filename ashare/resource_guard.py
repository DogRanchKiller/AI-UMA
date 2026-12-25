"""香港独立实例的大内存计算准入和运行采样；行情、模拟订单和发送不经过此队列。"""
from contextlib import contextmanager
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import sys
import time

from . import paths


MIB = 1024**2
# 单位 MiB；按已观察到的全市场计算量保留余量，不把 Swap 当成物理内存。
BUDGET = {'model': 4096, 'regime': 4608, 'weekly': 4608, 'forward': 2048, 'methods': 2048, 'screen': 4096}


def snapshot():
    values = {}
    for line in Path('/proc/meminfo').read_text().splitlines():
        name, _, rest = line.partition(':')
        if name in ('MemTotal','MemAvailable','SwapTotal','SwapFree'):
            values[name] = int(rest.split()[0]) // 1024
    rss = int(Path('/proc/self/statm').read_text().split()[1]) * os.sysconf('SC_PAGE_SIZE') // MIB
    return dict(available=values['MemAvailable'], total=values['MemTotal'], rss=rss, swap=values['SwapTotal'],
                swap_free=values['SwapFree'], disk_free=shutil.disk_usage(paths.HOME).free // MIB,
                load=round(os.getloadavg()[0], 2), cpus=os.cpu_count() or 1)


def _write(file, record):
    tmp = file.with_suffix(f'.{os.getpid()}.tmp')
    tmp.write_text(json.dumps(record, ensure_ascii=False), encoding='utf8')
    tmp.replace(file)


def _requirement(job, previous, sample):
    # 峰值包括进程现有常驻内存和可回收的文件映射；不重复预留，也不让旧峰值永久封死队列。
    reserve = max(768, sample['total'] // 10)
    peak = min(previous.get('peak_mib', 0), sample['total'] - 2 * reserve)
    return max(BUDGET[job], peak - sample['rss']) + reserve


def pressure(sample):
    ok = sample['available'] > sample['total'] * .10 and sample['disk_free'] >= 1024
    return ok, (f"可用内存 {sample['available']}/{sample['total']} MiB，磁盘剩余 {sample['disk_free']} MiB，"
                f"交换空间可用 {sample['swap_free']}/{sample['swap']} MiB，1 分钟负载 {sample['load']}。")


@contextmanager
def heavy(job):
    if sys.platform != 'linux' or paths.HOME == paths.ROOT or not paths.enabled('formal'):
        yield
        return
    import fcntl
    import resource
    folder = paths.DATA/'automation'/'resources'
    folder.mkdir(parents=True, exist_ok=True)
    start = datetime.now().astimezone()
    began = time.monotonic()
    record = dict(job=job, pid=os.getpid(), queued=start.isoformat(), status='queued')
    ticket = folder/f'{start:%Y%m%d-%H%M%S%f}-{job}.json'
    _write(ticket, record)
    with (paths.HOME/'heavy.lock').open('a') as lock, (folder/'model.lock').open('a') as priority:
        # 排队中的模型持共享标记。其他任务让出下一个空槽，不中断已开算的任务。
        if job == 'model':
            fcntl.flock(priority, fcntl.LOCK_SH)
        wait = {'model': 1200, 'forward': 180, 'screen': 180, 'regime': 1800}.get(job, 900)
        history = folder/f'{job}.json'
        previous = json.loads(history.read_bytes()) if history.exists() else {}
        while True:
            now = datetime.now().astimezone()
            elapsed = time.monotonic() - began
            sample = snapshot()
            need = _requirement(job, previous, sample)
            reason = '可用内存不足'
            if now.date() != start.date() or elapsed >= wait:
                record.update(status='deferred', end=now.isoformat(), sample=sample)
                _write(ticket, record)
                raise TimeoutError(f"{job} 排队到期：{record.get('reason','跨日')}，保留上次完整结果")
            if sample['available'] >= need and sample['disk_free'] >= 1024:
                try:
                    if job != 'model':
                        fcntl.flock(priority, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        fcntl.flock(priority, fcntl.LOCK_UN)
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    reason = '其他大任务运行中或模型优先'
                else:
                    # 释放前一任务的锁时其进程可能尚未退出，重新看实际可用内存。
                    sample = snapshot()
                    if sample['available'] >= need:
                        break
                    fcntl.flock(lock, fcntl.LOCK_UN)
            elif sample['disk_free'] < 1024:
                reason = '磁盘空间不足'
            if record.get('reason') != reason:
                record.update(reason=reason, sample=sample, need_mib=need)
                _write(ticket, record)
            time.sleep(min(10, wait-elapsed))
        record.update(status='running', start=now.isoformat(), sample=sample, need_mib=need,
                      wait_s=round(elapsed, 2))
        _write(ticket, record)
        started = time.monotonic()
        try:
            yield
        except BaseException as exc:
            record.update(status='failed', error=type(exc).__name__)
            raise
        else:
            record.update(status='done')
        finally:
            record.update(end=datetime.now().astimezone().isoformat(), seconds=round(time.monotonic()-started, 2),
                          peak_mib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024)
            _write(ticket, record)
            if record['status'] == 'done':
                _write(history, record)


def monitor(now):
    """只读内核指标，记录上次巡检以来的压力；不重复上报同一次 OOM。"""
    folder = paths.DATA/'automation'/'resources'
    folder.mkdir(parents=True, exist_ok=True)
    latest = folder/'latest.json'
    old = json.loads(latest.read_bytes()) if latest.is_file() else {}
    current = snapshot()
    events = Path('/sys/fs/cgroup/user.slice')/f'user-{os.getuid()}.slice/memory.events'
    if events.exists():
        current['oom'] = int(dict(line.split() for line in events.read_text().splitlines())['oom_kill'])
    ok, detail = pressure(current)
    if 'oom' in old and current.get('oom', 0) > old['oom']:
        ok, detail = False, '检测到进程因内存不足被终止。' + detail
    current.update(at=now.isoformat(), ok=ok, detail=detail)
    _write(latest, current)
    with (folder/f'{now:%Y%m%d}.jsonl').open('a', encoding='utf8') as log:
        print(json.dumps(current, ensure_ascii=False), file=log)
    return ok, detail
