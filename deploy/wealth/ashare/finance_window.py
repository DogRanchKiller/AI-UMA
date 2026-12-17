"""只读当日已完成的腾讯分钟档，按通道核验，不读取计划或后续档。"""
import hashlib
import json
from collections import Counter
from datetime import date, datetime

from . import board, finance_intraday as intraday, minute


def _rows(path, day, hm, files):
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return {}, 'missing'
    except OSError:
        return {}, 'unreadable'
    files[path.relative_to(intraday.MINUTES).as_posix()] = hashlib.sha256(raw).hexdigest()
    try:
        slot = json.loads(raw, object_pairs_hook=intraday._unique)
    except ValueError:
        return {}, 'corrupt'
    if not isinstance(slot, dict) or slot.keys() != {'day', 'minute', 'source', 'rows'}:
        return {}, 'corrupt'
    if slot['day'] != day:
        return {}, 'day_mismatch'
    if slot['minute'] != hm:
        return {}, 'minute_mismatch'
    if slot['source'] != '腾讯' or not isinstance(slot['rows'], dict) or not slot['rows']:
        return {}, 'corrupt'
    return slot['rows'], None


def _time_issue(sample, scheduled):
    # 原核验将未标记的错时统一为「时点不符」，这里细分串日与未来报价。
    try:
        received = datetime.fromisoformat(sample['collected_at'])
        quoted = datetime.strptime(sample['quote_at'], '%Y%m%d%H%M%S').replace(tzinfo=minute.BJ)
    except (KeyError, TypeError, ValueError):
        return None
    if received.date() != scheduled.date() or quoted.date() != scheduled.date():
        return '日期不符'
    if received.tzinfo == minute.BJ and quoted > received:
        return '未来报价'
    return None


def _channel(day, channel, times):
    files = {}
    missing, invalid, empty = [], {}, []
    reasons, last = Counter(), {}
    latest = latest_quote = None
    valid = gap = longest = 0
    for i, hm in enumerate(times):
        path = intraday.MINUTES / day / channel / (hm.replace(':', '') + '.json')
        rows, problem = _rows(path, day, hm, files)
        if problem == 'missing':
            missing.append(hm)
        elif problem:
            invalid[hm] = problem
        scheduled = datetime.fromisoformat(day + 'T' + hm).replace(tzinfo=minute.BJ)
        before = valid
        for code, sample in rows.items():
            row = intraday._quote(sample, scheduled) if code.isascii() and board.is_main(code) else None
            if row is None:
                reasons['非白名单行'] += 1
                continue
            prior, prev = last.get(code, (-2, None))
            minute._compare(row, prev, hm, channel == 'slots' and prior == i - 1)
            if row['issues']:
                labels = set(row['issues'])
                detail = _time_issue(sample, scheduled)
                if detail:
                    labels.discard('时点不符')
                    labels.add(detail)
                reasons.update(sorted(labels))
                continue
            valid += 1
            last[code] = (i, row)
            latest_quote = max(latest_quote or '', row['quote_at'])
        if valid > before:
            latest, gap = hm, 0
        else:
            if not problem:
                empty.append(hm)
            gap = 1 if hm == '13:00' else gap + 1
            longest = max(longest, gap)

    issues = set(invalid.values())
    if missing:
        issues.add('missing')
    if reasons['未来报价']:
        issues.add('future_quote')
    if reasons['日期不符']:
        issues.add('day_mismatch')
    if reasons['字段无效'] or reasons['非白名单行'] or reasons['时点不符']:
        issues.add('invalid_row')
    if not valid:
        issues.add('no_valid')
    if longest >= 3:
        issues.add('interrupted')
    present = len(times) - len(missing)
    manifest = json.dumps(files, sort_keys=True, separators=(',', ':')).encode()
    return dict(expected=len(times), present=present, valid_slots=present - len(invalid) - len(empty),
                missing=missing, invalid=invalid, no_valid_slots=empty, longest_gap=longest,
                latest=latest, latest_quote=latest_quote, valid=valid, valid_symbols=len(last),
                reasons=dict(reasons), stale=reasons['过期报价'], issues=sorted(issues),
                sha256=hashlib.sha256(manifest).hexdigest()), files


def inspect_minutes(day: str, until: str) -> dict:
    """截至 HHMM（含）。缺文件计 missing；坏档计 invalid；可解析但无有效行计 no_valid_slots。

    valid 为有效行数，valid_slots 为至少一行有效的档数。同一交易时段连续三档无有效行报中断。
    files 键相对 data/minute，含读到的坏档；输入摘要按文件名排序后对紧凑 JSON 求 SHA-256。
    """
    minutes = tuple(hm.replace(':', '') for hm in minute.SLOTS)
    if date.fromisoformat(day).isoformat() != day or until not in minutes:
        raise ValueError('需要 ISO 日期和交易时段内的 HHMM')
    times = minute.SLOTS[:minutes.index(until) + 1]
    files, channels = {}, {}
    for name in ('slots', 'radar'):
        channels[name], inputs = _channel(day, name, times)
        files.update(inputs)
    issues = [f'{name}_{code}' for name, stats in channels.items() for code in stats['issues']]
    return dict(day=day, until=until, channels=channels, issues=issues, files=files)
