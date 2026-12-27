"""离线读取留存的独立资金序列和腾讯报价快照。命令行只输出覆盖统计。"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import board, minute
from .lab import flow_events


TREE = Path(__file__).resolve().parents[1]
DATA = TREE.parents[1] if TREE.parts[-3:] == ('data', 'wt', 'finance-1217') else TREE / 'data'
FLOW = DATA / 'research/flow_257'
MINUTES = DATA / 'minute'
_BID_FIELDS = ('bid', 'bid_volume', 'limit_down')
_FIELDS = {'collected_at', 'issues', 'quote_at', 'price', 'volume', 'amount', 'name', 'preclose',
           'ask', 'ask_volume', 'limit_up', 'low', 'reply_count', 'stamps', 'error', 'suspended', *_BID_FIELDS}
_ISSUES = {'缺报价', '回包重码', '截断或错码', '名称不适用', '时间无效', '未来报价', '过期报价',
           '跨分钟回包', '停牌', '价量额无效', '断连', '回包无效'}


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('JSON 重键')
    return obj


def _ft_rows(path, day, at, partial=False):
    raw = path.read_bytes()
    data = json.loads(gzip.decompress(raw), object_pairs_hook=_unique)
    stamp = datetime.strptime(day + at, '%Y-%m-%d%H%M').replace(tzinfo=minute.BJ)
    nanos = int(stamp.timestamp()) * 10**9
    if partial:
        page = int(path.name.split('-p')[1].split('.')[0])
        records = data['records']
        if ((data['pageNum'], data['pageSize'], data['pages'], data['total']) != (page, 200, 26, 5179)
                or len(records) != 200 or any(r['ts_nanos'] != nanos for r in records)):
            raise ValueError('分页或时间不符')
        rows = _unique([(r['symbol'], [r['net_inflow_main'], r['net_inflow_extra_large'],
                                      r['net_inflow_large']]) for r in records])
        scope = 'partial'
    else:
        query, rows, total = data['query'], data['rows'], data['total']
        if (query['date'] != day.replace('-', '') or query['time'] != at or data['ts_nanos'] != nanos or data['flags']
                or not isinstance(rows, dict) or type(total) is not int or not 0 <= len(rows) <= total
                or bool(rows) != bool(total)):
            raise ValueError('FTShare 时间或行数不符')
        scope = 'empty' if not total else 'full' if len(rows) == total else 'excerpt'
    values, rejected = {}, 0
    for symbol, triple in rows.items():
        if not re.fullmatch(r'[0-9]{6}\.(SH|SZ)', symbol):
            continue
        code = symbol[7:].lower() + symbol[:6]
        if not board.is_main(code):
            continue
        try:
            if not isinstance(triple, list) or len(triple) != 3:
                raise ValueError
            net, extra, large = (Decimal(str(x)) for x in triple)
            if not all(math.isfinite(x) for x in (net, extra, large)) or abs(net-extra-large) > Decimal('.01'):
                raise ValueError
            values[code] = float(net)
        except (ValueError, InvalidOperation):
            rejected += 1
    return scope, values, rejected, hashlib.sha256(raw).hexdigest()


def _archives():
    """每个档独立标明范围；残页只认本批已核过的日期和页号。"""
    folder = FLOW / 'ftshare'
    for path in sorted(folder.glob('*.json.gz')):
        match = re.fullmatch(r'(\d{4}-\d\d-\d\d)-(1130|1530)\.json\.gz', path.name)
        if match:
            day, at = match.groups()
        elif re.fullmatch(r'20260202-1530-p(?:[1-9]|10)\.json\.gz', path.name):
            day, at = '2026-02-02', '1530'
        else:
            continue
        try:
            scope, values, rejected, digest = _ft_rows(path, day, at, not match)
        except (OSError, EOFError, ValueError, KeyError, TypeError, IndexError):
            scope, values, rejected, digest = 'invalid', {}, 0, None
        yield dict(day=day, at=at, scope=scope, file=path.name, sha256=digest,
                   rejected=rejected, values=values)


def _local():
    path = FLOW / 'local-snapshots.csv.gz'
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    rows = csv.DictReader(gzip.decompress(raw).decode('utf-8-sig').splitlines())
    if rows.fieldnames != ['code', 'am', 'full', 'date', 'mid_source', 'end_source']:
        raise ValueError('本地历史快照列不符')
    seen = set()
    for line, row in enumerate(rows, 2):
        day, code = row['date'], row['code']
        if not board.is_main(code) or date.fromisoformat(day).isoformat() != day or (day, code) in seen:
            raise ValueError('本地历史快照日期、代码或唯一性不符')
        seen.add((day, code))
        for at, column, source in [('am', 'am', 'mid_source'), ('end', 'full', 'end_source')]:
            value = float(row[column]) if row[column] else None
            if row[source] not in ('新浪', '东财') or (value is not None and not math.isfinite(value)):
                raise ValueError('本地来源或净额不符')
            yield dict(day=day, code=code, provider=row[source], at=at, scope='local', net_cny=value,
                       file=path.name, line=line, sha256=digest, available_at=None)


def flow_series(provider, at, scope, *, code=None):
    """严格指定来源、时点和档案范围。仅返回原观测，不插值；本地空单元格保留 None。"""
    if scope == 'local' and provider in ('新浪', '东财') and at in ('am', 'end'):
        return [r for r in _local() if r['provider'] == provider and r['at'] == at
                and (code is None or r['code'] == code)]
    if provider != 'FTShare' or at not in ('1130', '1530') or scope not in ('full', 'excerpt', 'partial'):
        raise ValueError('必须指定独立的来源、时点和档案范围')
    result = {}
    for archive in _archives():
        if archive['scope'] != scope or archive['at'] != at:
            continue
        for symbol, net in archive.pop('values').items():
            if code is not None and symbol != code:
                continue
            key = archive['day'], symbol
            if key in result:
                raise ValueError('同日同股重码，拒绝合并')
            result[key] = dict(archive, code=symbol, provider=provider, net_cny=net, available_at=None)
    return list(result.values())


def flow_quality():
    signals = defaultdict(set)
    with (FLOW / 'signals.csv').open(encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            signals[row['date']].add(row['code'])
    scopes, amounts, matched, paired = Counter(), Counter(), defaultdict(set), set()
    archived_days, empty_days, ft_end, partial = set(), set(), {}, set()
    problems, checked = [], 0
    for archive in _archives():
        day, at, scope, values = (archive[k] for k in ('day', 'at', 'scope', 'values'))
        scopes[scope] += 1
        amounts[f'{scope}/{at}'] += len(values)
        archived_days.add(day)
        if scope == 'empty':
            empty_days.add(day)
        if scope == 'partial':
            if partial.intersection(values):
                raise ValueError('分页重码')
            partial.update(values)
        if scope == 'full' and at == '1530':
            ft_end.update({(day, c): v for c, v in values.items()})
        if scope == 'invalid' or archive['rejected']:
            problems.append(archive['file'])
        if scope in ('full', 'excerpt'):
            label, series = flow_events._ft(FLOW / 'ftshare', day, at)
            actual = {c: x for c, x in series.items() if board.is_main(c)}
            if label != {'full': 'FT全档', 'excerpt': 'FT摘录'}[scope] or actual != values:
                raise ValueError(f"现有消费者核对不符：{archive['file']}")
            checked += len(actual)
        common = signals.get(day, set()) & values.keys()
        matched[day, scope, at].update(common)
    for day in signals:
        for scope in ('full', 'excerpt'):
            paired.update((day, c) for c in matched[day, scope, '1130'] & matched[day, scope, '1530'])
    local, missing, by_key, comparison = Counter(), Counter(), defaultdict(dict), Counter()
    for row in _local():
        name = row['provider'] + '/' + row['at']
        if row['net_cny'] is None:
            missing[name] += 1
        else:
            local[name] += 1
        key = row['day'], row['code']
        by_key[key][row['at']] = row['provider']
        if name == '新浪/end' and row['net_cny'] is not None and key in ft_end:
            product = row['net_cny'] * ft_end[key]
            comparison['same' if product > 0 else 'opposite' if product < 0 else 'zero'] += 1
    return dict(signal_days=len(signals), signal_rows=sum(map(len, signals.values())),
                paired_days=len({d for d, _ in paired}), paired_signals=len(paired),
                no_archive_days=len(signals.keys() - archived_days), empty_days=len(empty_days),
                ft_files=scopes, ft_main=amounts, ft_problems=problems, consumer_checked=checked,
                partial_signals=sum(len(v) for (_, scope, _), v in matched.items() if scope == 'partial'),
                local_valid=local, local_missing=missing, ft_vs_sina_direction=comparison,
                mixed_origin=sum(x['am'] != x['end'] for x in by_key.values()))


def _quote(row, scheduled):
    if not isinstance(row, dict) or not row.keys() <= _FIELDS:
        return None
    issues = row.get('issues')
    if not isinstance(issues, list) or not all(isinstance(x, str) and x in _ISSUES for x in issues):
        return None
    if issues:
        return {'issues': issues}
    if 'suspended' in row:
        if type(row['suspended']) is not bool:
            return {'issues': ['字段无效']}
        if row['suspended']:
            return {'issues': ['停牌']}
    for key in _BID_FIELDS:
        if key in row:
            v = row[key]
            if type(v) not in (int, float) or not math.isfinite(v) or v < 0:
                return {'issues': ['字段无效']}
    try:
        received = datetime.fromisoformat(row['collected_at'])
        stamp = datetime.strptime(row['quote_at'], '%Y%m%d%H%M%S').replace(tzinfo=minute.BJ)
        if (received.tzinfo != minute.BJ or received.replace(second=0, microsecond=0) != scheduled
                or not scheduled <= stamp <= received or len(row['quote_at']) != 14):
            return {'issues': ['时点不符']}
        for key in ('price', 'volume', 'amount'):
            v = row[key]
            if type(v) not in (int, float) or not math.isfinite(v) or v <= 0:
                return {'issues': ['价量额无效']}
    except (KeyError, TypeError, ValueError):
        return {'issues': ['字段无效']}
    return {k: row[k] for k in ('quote_at', 'collected_at', 'price', 'volume', 'amount', 'issues')}


def minute_quality(day, channel, *, code=None):
    """分通道统计留档、至少一次有效和仅无效的代码数。指定代码时附该股留档点。"""
    if date.fromisoformat(day).isoformat() != day or channel not in ('slots', 'radar'):
        raise ValueError('需要规范日期和公开行情通道')
    folder = MINUTES / day / channel
    missing, invalid, points, last = [], [], [], {}
    counts, issues, symbols = Counter(), Counter(), set()
    invalid_by_code = defaultdict(Counter)
    for i, hm in enumerate(minute.SLOTS):
        path = folder / (hm.replace(':', '') + '.json')
        if not path.is_file():
            missing.append(hm)
            continue
        try:
            raw = path.read_bytes()
            slot = json.loads(raw, object_pairs_hook=_unique)
            if (not isinstance(slot, dict) or slot.keys() != {'day', 'minute', 'source', 'rows'}
                    or (slot['day'], slot['minute'], slot['source']) != (day, hm, '腾讯')
                    or not isinstance(slot['rows'], dict) or not slot['rows']):
                raise ValueError
        except (OSError, ValueError):
            invalid.append(hm)
            continue
        scheduled = datetime.fromisoformat(day + 'T' + hm).replace(tzinfo=minute.BJ)
        for symbol, sample in slot['rows'].items():
            row = _quote(sample, scheduled) if board.is_main(symbol) else None
            if row is None:
                counts['skipped'] += 1
                continue
            symbols.add(symbol)
            counts['observed'] += 1
            prior, prev = last.get(symbol, (-2, None))
            minute._compare(row, prev, hm, channel == 'slots' and prior == i - 1)
            if row['issues']:
                issues.update(row['issues'])
                if symbol not in last:
                    invalid_by_code[symbol].update(row['issues'])
                row = {'issues': row['issues']}
            else:
                counts['valid'] += 1
                counts['intervals'] += 'delta_amount' in row
                last[symbol] = (i, row)
                invalid_by_code.pop(symbol, None)
            if symbol == code:
                points.append(dict(row, minute=hm, file=path.name, sha256=hashlib.sha256(raw).hexdigest()))
    return dict(day=day, channel=channel, provider='腾讯', slots=len(minute.SLOTS)-len(missing)-len(invalid),
                missing=missing, invalid=invalid, symbols=len(symbols), valid_symbols=len(last),
                invalid_only_symbols=len(invalid_by_code), invalid_only_issues=sum(invalid_by_code.values(), Counter()),
                observed=counts['observed'],
                valid=counts['valid'], skipped=counts['skipped'], intervals=counts['intervals'],
                issues=issues, code=code, points=points)


def audit():
    """汇总到内存，不输出个股清单。"""
    result = {'flows': flow_quality(), 'minutes': []}
    for folder in sorted(MINUTES.glob('????-??-??')):
        for channel in ('slots', 'radar'):
            if (folder / channel).is_dir():
                info = minute_quality(folder.name, channel)
                result['minutes'].append(info)
    return result


if __name__ == '__main__':
    print(json.dumps(audit(), ensure_ascii=False, allow_nan=False))
