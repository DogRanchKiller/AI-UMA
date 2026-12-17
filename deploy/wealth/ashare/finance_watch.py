"""金融中心两日隔离验收，只写本树的分段回执。"""
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import re
import sys

from . import exchange_calendar


TREE = Path(__file__).resolve().parents[1]
DAILY = TREE.parents[1] / 'daily'
BEIJING = timezone(timedelta(hours=8))
DAYS = ('2026-12-17', '2026-12-18')
STAGES = {'am': ('0946', '0939'), 'noon': ('1236', '1130'),
          'close': ('1626', '1500'), 'final': ('1936', '1500')}
CLOSE_FILES = ('market.csv', 'source.txt', 'summary.json')


def _previous(day):
    current = date.fromisoformat(day)
    if current.isoformat() != day or not exchange_calendar.is_session(current):
        raise ValueError('非已确认交易日')
    current -= timedelta(days=1)
    while exchange_calendar.is_session(current) is False:
        current -= timedelta(days=1)
    if not exchange_calendar.is_session(current):
        raise ValueError('前交易日不明')
    return current.isoformat()


def _market(day, issues):
    path = DAILY / day / 'market.csv'
    if path.resolve() != path or not path.is_file():
        issues.append('MARKET_MISSING:' + day)
        return None
    return sha256(path.read_bytes()).hexdigest()


def _receipt(folder, stage, issues):
    paths = list(folder.glob(stage + '-*.json'))
    if len(paths) != 1:
        issues.append(('REVISION:' if paths else 'MISSING:') + folder.name + ':' + stage)
        return None
    path, = paths
    try:
        raw = path.read_bytes()
        item = json.loads(raw)
        if (path.stem != stage + '-' + sha256(raw).hexdigest() or item['day'] != folder.name
                or item['stage'] != stage or item['mode'] != folder.parent.name):
            raise ValueError
        return item
    except (OSError, KeyError, TypeError, ValueError):
        issues.append('INVALID:' + folder.name + ':' + stage)
        return None


def _inspect(day, stage, previous, issues):
    results = {}
    for label in ('minutes', 'daily'):
        try:
            if label == 'minutes':
                from .finance_window import inspect_minutes
                report = inspect_minutes(day, STAGES[stage][1])
            else:
                from .finance_daily_check import inspect_daily
                report = inspect_daily(day, 'close' if stage == 'final' else stage, previous)
            files = report['files']
            if not files or not all(re.fullmatch('[0-9a-f]{64}', v) for v in files.values()):
                issues.append(label.upper() + '_FILES')
            for problem in report['issues']:
                code = re.sub('[.:]', '_', problem).upper() if re.fullmatch(r'[a-z0-9_:.]+', problem) else 'ISSUE'
                issues.append(label.upper() + '_' + code)
            results[label] = report
        except Exception as exc:
            issues.append(label.upper() + '_ERROR:' + type(exc).__name__)
            results[label] = {'files': {}, 'issues': [str(exc)]}
    return results


def _check(folder, stage, previous, now, issues, revisions):
    day = folder.name
    prior = _market(previous, issues)
    results = _inspect(day, stage, previous, issues)
    daily = results['daily']['files']
    if previous == DAYS[0]:
        final = _receipt(folder.parent / previous, 'final', issues)
        expected = final['market'] if final else None
        if final:
            if final['issues']:
                issues.append('PRIOR_ALERT:' + previous + ':final')
            for filename in CLOSE_FILES:
                key = f'{previous}/{filename}'
                if key not in daily or daily[key] != final['daily']['files'].get(key):
                    issues.append('PREVIOUS_CHANGED:' + filename)
    else:
        try:
            baseline = json.loads((TREE / 'data/accept-2/before.json').read_bytes())
            expected = baseline[f'data/daily/{previous}/market.csv']
        except (OSError, KeyError, TypeError, ValueError):
            expected = None
            issues.append('BASELINE_ERROR')
    if not expected or prior != expected:
        issues.append('PREVIOUS_UNVERIFIED')

    market = _market(day, issues) if stage in ('close', 'final') else None
    if market and daily.get(f'{day}/market.csv') != market:
        issues.append('MARKET_UNVERIFIED')
    if prior and daily.get(f'{previous}/market.csv') != prior:
        issues.append('PREVIOUS_UNVERIFIED')
    for earlier in STAGES:
        if earlier == stage:
            break
        old = _receipt(folder, earlier, issues)
        if not old:
            continue
        if old['issues']:
            issues.append('PRIOR_ALERT:' + day + ':' + earlier)
        if old['previous_market'] != prior:
            issues.append('PREVIOUS_CHANGED')
        for label, report in results.items():
            for name, digest in old[label]['files'].items():
                current = report['files'].get(name)
                if current == digest:
                    continue
                # 18:00 可能升级收盘快照；只有两次都有摘要的当日收盘档才可作修订。
                if (earlier == 'close' and label == 'daily' and current
                        and name in {f'{day}/{filename}' for filename in CLOSE_FILES}):
                    revisions[name] = dict(close=digest, final=current)
                else:
                    issues.append('FILE_CHANGED:' + label + ':' + name)

    item = dict(day=day, stage=stage, mode=folder.parent.name, until=STAGES[stage][1],
                previous=previous, previous_market=prior, expected_market=expected,
                market=market, close_revisions=revisions, **results)
    issues[:] = sorted(set(issues))
    if any(folder.glob(stage + '-*.json')):
        old = _receipt(folder, stage, issues)
        if not old:
            return folder
        if (all(old[k] == v for k, v in item.items())
                and set(old['issues']) - {'LATE'} == set(issues) - {'LATE'}):
            issues.extend(old['issues'])
            return next(folder.glob(stage + '-*.json'))
        issues.append('REVISION:' + day + ':' + stage)
    item.update(checked_at=now.isoformat(), issues=issues)
    raw = json.dumps(item, sort_keys=True, ensure_ascii=False, allow_nan=False, indent=2).encode()
    path = folder / f'{stage}-{sha256(raw).hexdigest()}.json'
    folder.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as out:
        out.write(raw)
    return path


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    replay = args[-1:] == ['--replay']
    mode = 'replay' if replay else 'live'
    if len(args) != 2 + replay or args[1] not in STAGES or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', args[0]):
        print('ALERT - -', mode, 'ARGUMENTS -')
        return 2
    day, stage = args[:2]
    now = datetime.now(BEIJING)
    minute = now.strftime('%H%M')
    start = STAGES[stage][0]
    if not replay and (day not in DAYS or day != now.date().isoformat() or minute < start):
        print('ALERT', day, stage, mode, 'OUT_OF_WINDOW -')
        return 2
    try:
        previous = _previous(day)
    except ValueError:
        print('ALERT', day, stage, mode, 'CALENDAR -')
        return 2
    issues = ['LATE'] if not replay and minute > start else []
    revisions = {}
    try:
        folder = TREE / 'data/watch-test' / mode / day
        if folder.resolve() != folder:
            raise ValueError('拒绝链接目录')
        path = _check(folder, stage, previous, now, issues, revisions).relative_to(TREE).as_posix()
    except (OSError, KeyError, TypeError, ValueError) as exc:
        print('ALERT', day, stage, mode, 'RECEIPT_ERROR:' + type(exc).__name__, '-')
        return 2
    codes = {issue.partition(':')[0] for issue in issues}
    if revisions:
        codes.add('CLOSE_REVISED')
    print('ALERT' if issues else 'OK', day, stage, mode, '+'.join(sorted(codes)) or '-', path)
    return int(bool(issues))


if __name__ == '__main__':
    sys.exit(main())
