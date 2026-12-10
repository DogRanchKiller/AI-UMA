"""各个计划任务共享的最近运行结果；读者始终看到完整 JSON。
竞价、午间、盘后另外每跑一次在 data/runs.jsonl 追加一行，历史页拿它写最近几天哪一档没有、为什么。"""
import json
import os
from contextlib import contextmanager
from datetime import datetime, time

from . import paths

# 哪一档 → (当天目录里存下的文件, 能取的时段起止)；盘后不限时段，只写计划任务的时刻（这之前算「还没到」）
TRACKED = {'auction': ('auction.csv', time(9, 25), time(9, 30)),
           'midday': ('midday.csv', time(11, 30), time(13, 0)),
           'close': ('summary.json', None, time(15, 40))}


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


def append_run(cmd: str, result: str, msg: str, started: datetime, day=None) -> None:
    if cmd not in TRACKED:
        return
    line = json.dumps({'cmd': cmd, 'day': str(day) if day else None, 'start': f'{started:%Y-%m-%d %H:%M:%S}',
                       'end': f'{datetime.now():%Y-%m-%d %H:%M:%S}', 'result': result, 'msg': msg[:200]},
                      ensure_ascii=False)
    with _locked_path():
        with (paths.DATA / 'runs.jsonl').open('a', encoding='utf-8') as fh:
            fh.write(line + '\n')


def runs() -> list[dict]:
    path = paths.DATA / 'runs.jsonl'
    out = []
    for line in path.read_text(encoding='utf-8').splitlines() if path.is_file() else []:
        try:
            r = json.loads(line)
            r['start'] = datetime.fromisoformat(r['start'])
        except (ValueError, TypeError, KeyError):
            continue      # 断电留下的半行
        out.append(r)
    return out


def _when(t: datetime, day: str) -> str:
    return f'{t:%H:%M}' if t.date().isoformat() == day else f'{t:%m-%d %H:%M} 补'


def _cell(cmd: str, day: str, now: datetime, log: list[dict], since: str | None) -> dict:
    name, begin, end = TRACKED[cmd]
    path = paths.day_dir(day) / name
    if path.is_file():
        if cmd == 'close':   # summary.json 以后补跑别的日子时可能重写，时刻看运行记录
            done = [r for r in log if r['cmd'] == 'close' and r.get('day') == day and r['result'] == 'ok']
            note = _when(done[0]['start'], day) if done else ''
        else:
            note = _when(datetime.fromtimestamp(path.stat().st_mtime), day)
        return dict(state='ok', text='有', note=note)
    if day == now.date().isoformat() and now.time() < end:
        return dict(state='none', text='还没到', note='')
    same = [r for r in log if r['cmd'] == cmd and r['start'].date().isoformat() == day]
    if cmd == 'close':
        failed = [r for r in log if r['cmd'] == 'close' and r['start'].date().isoformat() >= day and r['result'] == 'error']
        return dict(state='skip', text='还没整理', note=failed[-1]['msg'] if failed else '')
    window = f'{begin.hour}:{begin.minute:02d}–{end.hour}:{end.minute:02d}'
    inside = [r for r in same if begin <= r['start'].time() < end]
    if inside:
        return dict(state='err', text='没取到', note=inside[-1]['msg'])
    if same:
        return dict(state='err', text='没有', note=f'{same[0]["start"]:%H:%M} 才跑，不在 {window} 之间，补不回')
    if since and day >= since:
        return dict(state='err', text='没有', note=f'{window} 没有运行记录，电脑可能没开或睡着了')
    return dict(state='err', text='没有', note='')


def day_slots(now: datetime, n: int = 10) -> dict:
    """最近 n 个交易日的竞价、午间、盘后：数存下来没有，没有的话为什么。
    交易日只认 data/daily 里有数的日子，从头一回存下竞价或午间那天算起（之前的日子是后来补的复盘）。"""
    days = sorted(p.name for p in paths.DAILY.glob('????-??-??')
                  if any((p / f).is_file() for f, _, _ in TRACKED.values()))
    first = next((d for d in days if any((paths.day_dir(d) / TRACKED[k][0]).is_file() for k in ('auction', 'midday'))), None)
    log = runs()
    since = log[0]['start'].date().isoformat() if log else None
    rows = [dict(day=day, **{cmd: _cell(cmd, day, now, log, since) for cmd in TRACKED})
            for day in reversed([d for d in days if first and d >= first][-n:])]
    return dict(rows=rows, since=since)
