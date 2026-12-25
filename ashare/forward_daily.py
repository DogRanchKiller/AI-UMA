"""按北京时间追加 R21 研究。--check 离线核账，--fetch 从原 GitHub 发布源更新。退出码 2 表示仍待上游。"""
import argparse
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import tempfile

from . import archive_identity, evo_history, evo_r21 as study, paths
from .duel import _digest
from .evo_r1 import Panel, digest, save
from .user_picks import BJ


ROOT = study.ROOT
SEED = evo_history.ROOT
FORWARD = ROOT / 'forward'
DAILY = ROOT / 'daily'
FILES = ('meta.csv', 'daily_bs.parquet')
RELEASE = 'angle1597/ashare-data/releases'
# 首次登记及首日记录固定在 Windows 上。路径字符串也参与原始 previous 的计算。
VERSION = 'ff82e851cf3e9bbbf627e41d84473054bcdd8cb4ec201789778e8b8c28cab9f0'
FIRST = '3172024632596fdf384e2f099f51fe3c825897b4b967016f16ba5981c5171596'


def registered_file(key):
    name = PureWindowsPath(key)
    if name.anchor or '..' in name.parts or name.parts[0] not in ('ashare', 'tests', 'docs', 'data'):
        raise ValueError(f'登记路径不符：{key}')
    home = paths.HOME if name.parts[0] == 'data' else paths.ROOT
    return home.joinpath(*name.parts)


def verify_registration():
    locks = json.loads((ROOT / 'lock.json').read_bytes())
    if _digest(locks) != VERSION:
        raise ValueError('R21 执行锁与首日不符')
    for folder, pattern in [('ashare', 'evo_r21*.py'), ('tests', 'test_evo_r21*.py')]:
        actual = {str(PureWindowsPath(folder, f.name)) for f in (paths.ROOT / folder).glob(pattern)}
        if actual != {key for key in locks if PureWindowsPath(key).match(f'{folder}/{pattern}')}:
            raise ValueError(f'执行版本文件集合变化：{pattern}')
    for key, expected in locks.items():
        if digest(registered_file(key)) != expected:
            raise ValueError(f'执行版本有变化：{key}')
    spec = json.loads((ROOT / 'registration.json').read_bytes())
    if (spec['through'], spec['modes'], spec['capital'], spec['cutoff']) != (
            study.START, study.MODES, study.r.CAP, '09:15'):
        raise ValueError('研究口径与登记不一致')
    for key, expected in spec['inputs'].items():
        if digest(registered_file(key)) != expected:
            raise ValueError(f'登记输入已变化：{key}')
    receipts(SEED)
    first = json.loads((FORWARD / f'{study.START}.json').read_bytes())
    if first.pop('digest') != FIRST or _digest(first) != FIRST or first['previous'] != VERSION:
        raise ValueError('首日封存不符')
    return spec, locks


def manifest():
    spec, locks = verify_registration()
    files = {PureWindowsPath(k).as_posix() for k in [*spec['inputs'], *locks]}
    files.add('data/research/evo-r21/lock.json')
    for name in FILES:
        files.add((SEED / name).with_suffix('.receipt.json').relative_to(paths.HOME).as_posix())
    for folder in (FORWARD, DAILY / 'increments'):
        files.update(f.relative_to(paths.HOME).as_posix() for f in folder.rglob('*') if f.is_file())
    return sorted(files)


def receipts(folder):
    result = {}
    for name in FILES:
        file = folder / name
        item = json.loads(file.with_suffix('.receipt.json').read_bytes())
        if (item['name'] != name or item['digest'] != 'sha256:' + digest(file)
                or ('size' in item and item['size'] != file.stat().st_size)):
            raise ValueError(f'原档与下载回执不符：{file}')
        result[name] = item
    return result


def release_assets():
    import requests

    with requests.get(f'https://api.github.com/repos/{RELEASE}/tags/data-latest', timeout=30) as response:
        response.raise_for_status()
        assets = {item['name']: item for item in response.json()['assets']}
    for name in FILES:
        item = assets[name]
        url = f'https://github.com/{RELEASE}/download/data-latest/{name}'
        if item['browser_download_url'] != url or not (item.get('digest') or '').startswith('sha256:'):
            raise ValueError(f'发布地址或摘要缺失：{name}')
    return {name: assets[name] for name in FILES}


def release_info(last, previous, day, allow_lag):
    assets = release_assets()
    updated = datetime.fromisoformat(assets[FILES[1]]['updated_at']).astimezone(BJ)
    # 发布时间只能排除不可能到达的交易日，实际末日要看校验过的原档。
    first = study.calendar.next_session(date.fromisoformat(last)) if allow_lag else day
    if first is None:
        raise ValueError(f'{last} 后的交易日历待核')
    if updated < datetime.fromisoformat(f'{first}T15:00:00+08:00'):
        if not allow_lag:
            raise ValueError(f'上游日线尚未更新到 {day}')
        return assets, updated, False
    if allow_lag and all(assets[k]['digest'] == previous[k].get('source', previous[k])['digest'] for k in FILES):
        return assets, updated, False
    return assets, updated, True


def fetch(folder, assets):
    import requests

    folder.mkdir()
    for name, item in assets.items():
        file = folder / name
        url = item['browser_download_url']
        with requests.get(url, stream=True, timeout=(15, 90)) as response, file.open('xb') as out:
            response.raise_for_status()
            for chunk in response.iter_content(1024 * 1024):
                out.write(chunk)
        receipt = {k: item[k] for k in ('name', 'updated_at', 'id', 'size', 'digest', 'browser_download_url')}
        save(file.with_suffix('.receipt.json'), dict(receipt, received=datetime.now(BJ).isoformat()))


def materialize(folder, parts):
    """按登记原档的类型拼接。isST 从 int8 变成 int64 也会改变已有历史哈希。"""
    import pyarrow as pa
    import pyarrow.parquet as pq

    columns = [*archive_identity.BAR_COLUMNS, 'isST', 'tradestatus']
    schema = pq.read_schema(SEED / FILES[1])
    schema = pa.schema([schema.field(k) for k in columns])
    folder.mkdir()
    shutil.copyfile(parts[-1] / FILES[0], folder / FILES[0])
    with pq.ParquetWriter(folder / FILES[1], schema) as writer:
        for source in parts:
            for batch in pq.ParquetFile(source / FILES[1]).iter_batches(columns=columns):
                writer.write_batch(batch.cast(schema))
    for name in FILES:
        file = folder / name
        save(file.with_suffix('.receipt.json'), dict(name=name, digest='sha256:' + digest(file)))


def increment(source, folder, last, day, *, release_time=None, allow_lag=False):
    """归档本次新增的交易日，完整上游快照仍须回算全部已封存的历史。"""
    import pyarrow.parquet as pq

    upstream = receipts(source)
    file = source / FILES[1]
    dates = pq.read_table(file, columns=['date']).column('date').unique().to_pylist()
    through = max(dates, default=None)
    if not through or through > day or through < last or (through != day and not allow_lag):
        raise ValueError(f'{day} 日线未到或含其他日期，来源截至 {through}')
    full = min(dates) <= study.START
    if release_time is not None:
        if not full:
            raise ValueError('上游发布缺登记历史日线')
        if release_time < datetime.fromisoformat(through + 'T15:00:00+08:00'):
            raise ValueError(f'上游发布早于 {through} 收盘')
    if through == last:
        return full, through
    if not full and min(dates) <= last:
        raise ValueError('增量与已封存日期重叠')
    folder.mkdir()
    shutil.copyfile(source / FILES[0], folder / FILES[0])
    pq.write_table(pq.read_table(file, filters=[('date', '>', last)]), folder / FILES[1])
    for name in FILES:
        path = folder / name
        save(path.with_suffix('.receipt.json'), dict(name=name, digest='sha256:' + digest(path),
                                                     source=upstream[name]))
    return full, through


def target_day(now):
    current = now.date() - timedelta(days=int(now.hour < 15))
    while study.calendar.is_session(current) is False:
        current -= timedelta(days=1)
    study.session_window(current.isoformat(), now)
    return current.isoformat()


def advance(frame, suspended, prior, previous, history, source_digest):
    px = Panel(frame, suspended)
    i = len(px.days) - 1
    day = px.days[i]
    picks = study.select(px, i)
    next_day, timely = study.session_window(day, datetime.now(BJ))
    last = px.days.index(prior[-1]['day']) + 1
    row = dict(day=day, next_day=next_day, timely=timely, previous=previous, history=history,
               source=source_digest, observed=i-px.days.index(study.START), skipped=px.days[last:i],
               tracked=study.track(px, prior), **picks)
    row['accounts'] = study.accounts(px, [*prior, row])
    row['at'] = datetime.now(BJ).isoformat()
    if study.session_window(day, datetime.fromisoformat(row['at']))[1] != timely:
        raise ValueError('计算跨越封存截止时间，请重新计算')
    row['digest'] = _digest(row)
    return row


def release_status(day, requested, updated):
    sessions = study.calendar.confirmed_sessions(date.fromisoformat(day) + timedelta(days=1),
                                                date.fromisoformat(requested))
    return dict(target_day=requested, pending_days=[str(d) for d in sessions],
                release_updated_at=updated.isoformat() if updated else None)


def sealed_chain(now):
    """等待和探测也要从固定首封核到末日。观察天数按交易日累计，包含跳过的决定日。"""
    files = sorted(FORWARD.glob('*.json'))
    if not files or files[0].stem != study.START:
        raise ValueError('缺首日封存')
    previous = VERSION
    start = date.fromisoformat(study.START)
    observed = -1  # 首封日计为第 0 天
    records = []
    for path in files:
        row = json.loads(path.read_bytes())
        stamp = row.pop('digest', None)
        if (row.get('day') != path.stem or row.get('previous') != previous or stamp != _digest(row)
                or (not records and stamp != FIRST)):
            raise ValueError(f'{path.name} 封存链不符')
        day = date.fromisoformat(path.stem)
        study.session_window(path.stem, now)
        sessions = [str(d) for d in study.calendar.confirmed_sessions(start, day)]
        observed += len(sessions)
        if (not sessions or sessions[-1] != path.stem or row.get('skipped') != sessions[:-1]
                or type(row.get('observed')) is not int or row['observed'] != observed):
            raise ValueError(f'{path.name} 封存观察天数或跳过日期不符')
        start = day + timedelta(days=1)
        previous = stamp
        records.append(row)
    return records, previous


def probe():
    """仅核对发布元数据，不下载原档，不把发布时间当作行情末日。"""
    now = datetime.now(BJ)
    requested = target_day(now)
    records, _ = sealed_chain(now)
    last = records[-1]['day']
    folder = SEED if last == study.START else DAILY / 'increments' / last
    previous = {name: json.loads((folder / name).with_suffix('.receipt.json').read_bytes()) for name in FILES}
    if last != study.START and _digest(previous) != records[-1]['source']:
        raise ValueError(f'{last} 增量回执变化')
    assets, updated, available = release_info(last, previous, requested, True)
    return dict(state='metadata', day=last, observed=records[-1]['observed'],
                download_needed=last < requested and available, checked_at=now.isoformat(),
                assets={k: {key: item[key] for key in ('updated_at', 'size', 'digest')} for k, item in assets.items()},
                **release_status(last, requested, updated))


def run(work, day, source=None, download=False, check=False, *, allow_lag=False):
    spec, _ = verify_registration()
    now = datetime.now(BJ)
    if now < datetime.fromisoformat(spec['at']):
        raise ValueError('系统时间早于事前登记')
    parts = [SEED]
    records, head = sealed_chain(now)
    previous = None
    for record in records[1:]:
        part = DAILY / 'increments' / record['day']
        previous = receipts(part)
        if _digest(previous) != record['source']:
            raise ValueError(f"{record['day']} 增量回执变化")
        parts.append(part)
    last = records[-1]['day']
    day = last if check else day
    study.session_window(day, now)
    if day < last:
        raise ValueError(f'目标日期早于末次封存 {last}')
    requested = day
    full = False
    pending = work / 'increment'
    release_time = None
    if previous is None and (download or source is not None):
        previous = {name: json.loads((SEED / name).with_suffix('.receipt.json').read_bytes()) for name in FILES}
    if day == last and source is not None:
        supplied = receipts(source)
        if any(supplied[k]['digest'] != previous[k].get('source', previous[k])['digest'] for k in FILES):
            raise ValueError(f'{day} 已封存，来源与原回执不符')
    if day > last:
        if download:
            assets, release_time, available = release_info(last, previous, day, allow_lag)
            if not available:
                return dict(state='waiting', day=last, observed=records[-1]['observed'],
                            **release_status(last, requested, release_time))
            source = work / 'release'
            fetch(source, assets)
        if source is None:
            raise ValueError(f'{day} 缺日线，需 --fetch 或 --source')
        full, day = increment(source, pending, last, day, release_time=release_time, allow_lag=allow_lag)
        if day > last:
            parts.append(pending)
    if full:
        market = source
    elif len(parts) == 1:
        market = SEED
    else:
        market = work / 'market'
        materialize(market, parts)
    frame, suspended = evo_history.load_bars(market)
    if frame.date.iat[-1] != day:
        raise ValueError(f'未取得 {day} 完整成交日线')
    study.market_check(frame, suspended, archive_identity._listing(market / FILES[0]), datetime.now(BJ))
    hashes = dict(study.history_hashes(frame, suspended))
    prior, previous = study.prior_records(FORWARD, hashes, VERSION)
    if prior[-1]['day'] != last or previous != head:
        raise ValueError('封存记录已更新，请重新核对')
    if day == last:
        row = prior[-1]
        if day < requested:
            return dict(state='waiting', day=last, observed=row['observed'],
                        **release_status(last, requested, release_time))
        state = 'verified' if check else 'existing'
    else:
        row = advance(frame, suspended, prior, previous, hashes[day], _digest(receipts(pending)))
        target = DAILY / 'increments' / day
        path = FORWARD / f'{day}.json'
        save(work / path.name, row)
        target.parent.mkdir(exist_ok=True)
        if target.exists():
            if _digest(receipts(target)) != row['source']:
                raise ValueError(f'{day} 存在未完成的不同增量，请核对')
        else:
            pending.rename(target)
        os.link(work / path.name, path)
        state = 'sealed' if row['timely'] else 'late'
    report = FORWARD / f'{day}.md'
    if not check and not report.exists():
        (work / report.name).write_text(study.describe(row), encoding='utf8')
        os.link(work / report.name, report)
    result = dict(state=state, day=day, timely=row['timely'], history=row['history'], skipped=row['skipped'],
                  observed=row['observed'], at=row['at'], next_day=row['next_day'], candidates=len(row['candidates']))
    if download:
        result.update(release_status(day, requested, release_time))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--manifest', action='store_true', help='仅列出需随程序迁移的相对路径')
    action.add_argument('--check', action='store_true', help='离线复核至最后一次封存')
    action.add_argument('--probe', action='store_true', help='只读查询原发布元数据，不下载日线、不写状态')
    action.add_argument('--source', type=Path, help='有回执的完整行情或本次新增行情目录')
    action.add_argument('--fetch', action='store_true', help='按原发布实际末日续接，指定 --day 时严格核对目标日')
    parser.add_argument('--day', type=date.fromisoformat, help='目标收盘日，默认北京时间最近已收盘交易日')
    args = parser.parse_args(argv)
    if args.day and (args.check or args.manifest or args.probe):
        parser.error('--day 仅与 --source 或 --fetch 配合使用')
    if args.manifest:
        print('\n'.join(manifest()))
        return 0
    if args.probe:
        try:
            result = probe()
        except Exception as exc:
            result = dict(state='failed', error=f'{type(exc).__name__}: {exc}')
        print(json.dumps(result, ensure_ascii=False))
        return int(result['state'] == 'failed')
    day = args.day.isoformat() if args.day else None
    DAILY.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=DAILY) as tmp:
        work = Path(tmp)
        try:
            if not args.check and day is None:
                day = target_day(datetime.now(BJ))
            from .resource_guard import heavy
            with heavy('forward'):
                result = run(work, day, args.source, args.fetch, args.check, allow_lag=args.fetch and not args.day)
        except Exception as exc:
            result = dict(state='failed', day=day, error=f'{type(exc).__name__}: {exc}')
        result['checked_at'] = datetime.now(BJ).isoformat()
        save(work / 'status.json', result)
        (work / 'status.json').replace(DAILY / 'status.json')
        print(json.dumps(result, ensure_ascii=False))
        return 2 if result.get('pending_days') else int(result['state'] == 'failed')


if __name__ == '__main__':
    raise SystemExit(main())
