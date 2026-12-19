"""各个计划任务共享的最近运行结果；读者始终看到完整 JSON。
竞价、午间、盘后另外每跑一次在 data/runs.jsonl 追加一行，历史页拿它写最近几天哪一档没有、为什么。"""
import json
import os
from contextlib import contextmanager
from datetime import date, datetime, time

from . import exchange_calendar, paths

# 哪一档 → (当天目录里存下的文件, 能取的时段起止)；盘后不限时段，只写计划任务的时刻（这之前算「还没到」）
TRACKED = {'auction': ('auction.csv', time(9, 25), time(9, 30)),
           'midday': ('midday.csv', time(11, 30), time(13, 0)),
           'close': ('summary.json', None, time(15, 40))}


def close_archive(day, ready):
    """主站与财富版使用同一套正式收盘核对。"""
    from . import daily, report
    folder = paths.day_dir(day)
    page = paths.REPORTS/f'{day}.html'
    missing = [p.name for p in (folder/'market.csv', folder/'source.txt', folder/'summary.json',
               folder/'picks.csv', folder/'published.txt', page, page.with_suffix('.md')) if not p.is_file()]
    if missing:
        detail = f'{day} 正式收盘缺档，缺 ' + '、'.join(missing)
        if (paths.DATA/'supplement-close'/f'{day}.json').is_file() or (paths.REPORTS/f'{day}-事后复盘.html').is_file():
            detail += '。事后补取资料单列，不计入事前名单和模拟结算'
        return False, detail
    try:
        source = (folder/'source.txt').read_text('utf8').strip()
        html = page.read_text('utf8')
        text = page.with_suffix('.md').read_text('utf8')
        if not text.startswith(f'# {report._day(day)} 主板复盘\n') or not text.partition('\n')[2].strip():
            return False, '日期版 Markdown 日期或正文待核'
        if not source or not ready(day) or not daily._page_universe(html):
            return False, '收盘来源、日期、快照或发布标记待核'
        daily._check_picks(daily._read_csv(folder/'picks.csv'), day, html)
    except (daily.Skip, OSError, ValueError, TypeError, AttributeError, KeyError):
        return False, '正式名单与日期页未通过核对'
    return True, f'{day} · {source}，正式名单与日期页相符'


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
        failed = [r for r in log if r['cmd'] == 'close' and r['result'] == 'error'
                  and (r.get('day') or r['start'].date().isoformat()) == day]
        if failed:
            return dict(state='err', text='失败', note=failed[-1]['msg'])
        return dict(state='skip', text='还没整理' if same else '未执行', note='缺收盘记录' if not same else '')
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
    从首份竞价或午间开始，补列交易所已确认且整日无档的日期。"""
    days = sorted(p.name for p in paths.DAILY.glob('????-??-??')
                  if any((p / f).is_file() for f, _, _ in TRACKED.values()))
    first = next((d for d in days if any((paths.day_dir(d) / TRACKED[k][0]).is_file() for k in ('auction', 'midday'))), None)
    log = runs()
    since = log[0]['start'].date().isoformat() if log else None
    if first:
        confirmed = exchange_calendar.confirmed_sessions(date.fromisoformat(first),now.date())
        days = sorted(set(days).union(map(str,confirmed)))
    rows = [dict(day=day, **{cmd: _cell(cmd, day, now, log, since) for cmd in TRACKED})
            for day in reversed([d for d in days if first and d >= first][-n:])]
    return dict(rows=rows, since=since)
