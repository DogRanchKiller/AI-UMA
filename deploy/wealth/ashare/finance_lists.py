"""隔离树：公开四榜的事后核对。榜单独立留档，不反填历史快照。"""
import csv
import gzip
import json
import math
from collections import Counter
from datetime import date
from hashlib import sha256
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch

import pandas as pd

from . import board, brief, daily, finance_reader, finance_sessions


TREE = Path(__file__).resolve().parents[1]
OUTPUT = TREE / 'data/lists-test'
VERSIONS = TREE / 'data/reader-test/versions.json'
PINS_SHA = 'd3a36a6a983250b60ee2b3e706cd3bf7b45839cc3573a4607ac0d17c632c62a1'
SESSIONS = {
    '2026-12-04': '4ce91a38d536bdbef7263c63fbbda611252a86b3e7070b1aa86ca7b27486cf2b',
    '2026-12-07': 'c88066dd63243bda52e70c9ad422a605ef076442cf63d68d2dfff1a2eb64b946',
    '2026-12-08': 'b74b6aa81bf67f6842bca9f15a59d0e16f8d509f6f14d58a599fcfa4b394c4ec',
    '2026-12-09': 'ee73251fada0d477e62f648af036ec98d2fb6af2d013597792ab7ec8fc0d7195',
    '2026-12-10': 'e4f77dff42c2048484815fd85956808d71e6e94144204d441e63452e21436d23',
    '2026-12-11': 'a2462254eccee2d6620466c99b57ea62bc98ab47f5b67648640f424be8302e69',
    '2026-12-14': '11478bbe8a972988b2bca919b8a1d2e8a45b9242a0224e7f464eb6255f35e7a5',
    '2026-12-15': 'cd1d109289e6a79bfa7e02b63be575dc0b5ef246d6316949051eae45c6af40ae',
    '2026-12-16': '2d75f6c9a7ee8e0558b2bf91857881f310976c65435b927d58e42311dc141f53',
}
KINDS = ('ladder', 'first', 'pullback', 'breakout')
TEXT = ('list', 'code', 'name', 'industry', 'first_seal')
NUMBERS = ('boards', 'breaks', 'seal_fund', 'pct', 'close', 'amount', 'turnover', 'net_main',
           'net_am', 'net_pm', 'since_zt', 'drawdown', 'vol_x', 'ma10_gap')
POOLS = ('zt', 'zb', 'dt', 'yzt')


def _number(value):
    if value is None or pd.isna(value) or value == '':
        return None
    number = float(value)
    if not math.isfinite(number):
        raise ValueError('非有限数值')
    return number


def _same(a, b):
    a, b = _number(a), _number(b)
    return a == b or (a is not None and b is not None and abs(a-b) < 1e-6)


def _parse(raw):
    reader = csv.DictReader(StringIO(raw.decode('utf-8-sig'), newline=''))
    if not set(TEXT + NUMBERS) <= set(reader.fieldnames or []) or len(set(reader.fieldnames)) != len(reader.fieldnames):
        raise ValueError('四榜缺列或重列')
    rows, seen = [], set()
    for item in reader:
        kind, code = item['list'], item['code']
        if (kind not in KINDS or not code or not board.is_main(code) or not item['name'] or (kind, code) in seen
                or None in item or None in item.values()):
            raise ValueError('四榜记录无效或同榜重码')
        seen.add((kind, code))
        row = {k: item[k] or None for k in TEXT}
        row.update({k: _number(item[k]) for k in NUMBERS})
        if row['boards'] is not None and (not row['boards'].is_integer() or row['boards'] < 0):
            raise ValueError('板数无效')
        rows.append(row)
    return rows


def read_lists(day, revision):
    """按汇总中 list_revision 回读原榜字段和凭据。未给出的原价、净额保持 None。"""
    if date.fromisoformat(day).isoformat() != day or len(revision) != 64 or not set(revision) <= set('0123456789abcdef'):
        raise ValueError('日期或版本无效')
    path = OUTPUT / f'{day}-{revision}.json.gz'
    if path.resolve() != path:
        raise ValueError('拒绝链接')
    raw = gzip.decompress(path.read_bytes())
    if sha256(raw).hexdigest() != revision:
        raise ValueError('四榜版本摘要不符')
    record = json.loads(raw)
    if record['day'] != day:
        raise ValueError('四榜日期不符')
    return record


def _archive(day, inputs, note):
    record = dict(day=day, available_at=None, pool_note=note, inputs={k: sha256(v).hexdigest() for k, v in inputs.items()},
                  rows=_parse(inputs['picks.csv']))
    raw = json.dumps(record, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()
    revision = sha256(raw).hexdigest()
    path = OUTPUT / f'{day}-{revision}.json.gz'
    if not path.exists():
        with path.open('xb') as f:
            f.write(gzip.compress(raw, mtime=0))
    return revision, read_lists(day, revision)['rows']


def _groups(day, summary, rows):
    # build 会查看次日竞价；限定到不存在的隔离目录，只核四榜自身的分组。
    empty = OUTPUT / 'no-daily'
    if empty.exists() or empty.resolve() != empty:
        raise ValueError('竞价隔离目录异常')
    values = [dict(code=r['code'], name=r['name'], list=r['list'], boards=int(r['boards'] or 0),
                   industry=r['industry'] or '', close=None if r['close'] is None else round(r['close'], 2))
              for r in rows]
    with patch.object(brief.paths, 'DAILY', empty):
        result = brief.build(day, values, summary, '')
    return {k: result['groups'][k] for k in ('short', 'pull')}


def _pool_check(summary, inputs, rows, prices, previous):
    result = {}
    for name in POOLS:
        table = csv.DictReader(StringIO(inputs[name + '.csv'].decode('utf-8-sig')))
        pool = {}
        for r in table:
            code = r['code']
            if code in pool or not board.is_main(code):
                raise ValueError('池代码无效或重复')
            pool[code] = r
        expected = summary['y_zt' if name == 'yzt' else name]
        if name != 'yzt' and expected != len(pool):
            raise ValueError(f'{name} 数量与摘要冲突')
        check = dict(rows=len(pool), summary=expected, close=Counter())
        for code, r in pool.items():
            status = _price_status(_number(r['close']), prices.get(code))
            check['close'][status] += 1
            if status != 'matched':
                check.setdefault('exceptions', []).append(dict(code=code, issue=status,
                                                              original=_number(r['close']), reference=prices.get(code)))
        if name == 'zt':
            levels = {c: _number(r['boards']) for c, r in pool.items()}
            if any(not n or n < 1 or not n.is_integer() for n in levels.values()):
                raise ValueError('涨停池板数无效')
            if Counter(str(int(n)) for n in levels.values()) != summary['ladder']:
                raise ValueError('梯队与摘要冲突')
            members = {(r['code'], r['list']): r for r in rows if r['list'] in ('first', 'ladder')}
            if members.keys() != {(c, 'first' if n == 1 else 'ladder') for c, n in levels.items()}:
                raise ValueError('首板、连板代码与涨停池不符')
            changes = Counter()
            check['industry_prefix'] = 0
            for (code, _), pick in members.items():
                original = pool[code]
                for field in ('boards', 'close', 'amount', 'pct', 'turnover', 'breaks', 'seal_fund'):
                    if field in original and not _same(original[field], pick[field]):
                        changes[field] += 1
                for field in ('industry', 'name', 'first_seal'):
                    if field in original and (original[field] or None) != pick[field]:
                        changes[field] += 1
                if (original['industry'] and original['industry'] != pick['industry']
                        and (pick['industry'] or '').startswith(original['industry'])):
                    check['industry_prefix'] += 1
            check['differences'] = changes
        if name == 'yzt' and previous is not None:
            check.update(extra=sorted(pool.keys() - previous.keys()), missing=sorted(previous.keys() - pool.keys()),
                         boards_diff=sum(not _same(pool[c]['y_boards'], previous[c]) for c in pool.keys() & previous.keys()))
        result[name] = check
    return result, levels


def _price_status(original, reference):
    if original is None:
        return 'missing_original'
    if reference is None or pd.isna(reference):
        return 'missing_reference'
    return 'matched' if reference > 0 and _same(original, reference) else 'different'


def _session(day, quotes):
    revision = SESSIONS[day]
    market = finance_sessions.read_session(day, revision, 'market').set_index('code')
    if (set(quotes.market_sha256) != set(market.csv_sha256) or not quotes.index.sort_values().equals(market.index.sort_values())
            or not market.close.reindex(quotes.index).eq(quotes.close).all()):
        raise ValueError(f'{day} 两层市场原件、代码或收盘价不一致')
    provider = {'sina': '新浪', 'eastmoney': '东财'}.get(quotes.flow_source.iloc[0])
    if not provider or set(market.flow_source) != {provider} or quotes.flow_source.nunique(dropna=False) != 1:
        raise ValueError('两层资金来源冲突')
    return provider, market, finance_sessions.read_splits(day, revision)


def _check_day(day, quotes, previous):
    folder = finance_sessions._DAILY / day
    inputs = {}
    for name in ('picks.csv', 'summary.json', *(k + '.csv' for k in POOLS)):
        path = folder / name
        if path.resolve() != path:
            raise ValueError('拒绝链接输入')
        inputs[name] = path.read_bytes()
    summary = json.loads(inputs['summary.json'])
    if summary['day'] != day or summary.get('pool_missing'):
        raise ValueError('摘要日期不符或池子缺失')
    note = summary.get('source')
    revision, rows = _archive(day, inputs, note)
    old = pd.read_csv(BytesIO(inputs['picks.csv']), encoding='utf-8-sig', dtype={'code': str}, usecols=TEXT+NUMBERS)
    original = old.astype(object).where(old.notna(), None).to_dict('records')
    for before, after in zip(original, rows, strict=True):
        if any(before[k] != after[k] for k in TEXT) or any(not _same(before[k], after[k]) for k in NUMBERS):
            raise ValueError(f'{day} 四榜回读字段不符')
    prices = quotes.close.to_dict()
    pools, levels = _pool_check(summary, inputs, rows, prices, previous)
    layers = set(quotes.layer)
    if layers != ({'market'} if day in SESSIONS else {'bars'}):
        raise ValueError('行情层不符')
    provider, market, split = _session(day, quotes) if day in SESSIONS else (None, None, None)
    result = dict(day=day, list_revision=revision, price_revision=quotes.revision.iloc[0],
                  session_revision=SESSIONS.get(day), layer=quotes.layer.iloc[0], provider=provider,
                  rows=len(rows), symbols=len({r['code'] for r in rows}), lists={k: 0 for k in KINDS},
                  rebuilt=note == daily.ZT_REBUILT, pools=pools, close=Counter(), net=Counter(),
                  segments=Counter(), original_only_segments=0, split_exceptions={}, exceptions=[])
    projected = []
    for row in rows:
        code = row['code']
        result['lists'][row['list']] += 1
        ref = prices.get(code)
        status = _price_status(row['close'], ref)
        result['close'][status] += 1
        if status != 'matched':
            result['exceptions'].append(dict(code=code, issue=status, original=row['close'], reference=ref))
        projected.append({**row, 'close': ref if status == 'matched' else row['close']})
        if market is None:
            result['net']['no_snapshot'] += 1
            result['segments']['no_snapshot'] += 1
            continue
        if code not in market.index or code not in split.index:
            raise ValueError('名单代码不在可核市场范围')
        if not _same(row['net_main'], market.at[code, 'net_main']):
            raise ValueError(f'{day} 原报净额与跨时段市场不符')
        reason = quotes.at[code, 'flow_status']
        if reason == 'ok':
            if row['net_main'] is None or not _same(row['net_main'], quotes.at[code, 'net_main']):
                raise ValueError('可核净额不符')
        else:
            result['exceptions'].append(dict(code=code, issue=reason))
        result['net'][reason] += 1
        reason = split.at[code, 'status']
        result['segments'][reason] += 1
        if reason == 'ok':
            if any(row[k] is None or not _same(row[k], split.at[code, k]) for k in ('net_am', 'net_pm')):
                raise ValueError('可核分段净额不符')
        elif row['net_am'] is not None or row['net_pm'] is not None:
            result['original_only_segments'] += 1
        if reason not in ('ok', 'source_conflict', 'missing_midday'):
            result['split_exceptions'][code] = reason
    groups = _groups(day, summary, original)
    if groups != _groups(day, summary, projected):
        raise ValueError(f'{day} 行业、成员、顺序或分组值不符')
    result['groups'] = {key: len(group) for key, group in groups.items()}
    return result, levels, {r['code'] for r in rows}


def audit():
    """按固定 23 日版本回放；写入隔离历史，返回每日证据和汇总。"""
    if TREE.parts[-3:] != ('data', 'wt', 'finance-1217') or OUTPUT.resolve() != OUTPUT:
        raise ValueError('仅允许隔离树回放')
    if VERSIONS.resolve() != VERSIONS or sha256(VERSIONS.read_bytes()).hexdigest() != PINS_SHA:
        raise ValueError('23 日版本清单不符')
    OUTPUT.mkdir(exist_ok=True)
    quotes = finance_reader.read_range('2026-11-16', '2026-12-16', VERSIONS)
    days, previous, codes = [], None, set()
    for day, group in quotes.groupby('date', sort=True):
        result, previous, symbols = _check_day(day, group.set_index('code'), previous)
        codes.update(symbols)
        if days and days[-1]['rebuilt']:
            check = result['pools']['yzt']
            days[-1]['rebuilt_from'] = day
            if check['extra'] or check['missing'] or check['boards_diff']:
                raise ValueError('重建涨停池与次日昨日涨停代码或板数冲突')
        days.append(result)
    totals = {key: sum((Counter(d[key]) for d in days), Counter())
              for key in ('lists', 'close', 'net', 'segments', 'groups')}
    totals.update(rows=sum(d['rows'] for d in days), unique_codes=len(codes),
                  original_only_segments=sum(d['original_only_segments'] for d in days))
    return dict(versions_sha256=PINS_SHA, days=days, totals=totals)


if __name__ == '__main__':
    import pyarrow as pa

    pa.set_cpu_count(1)
    pa.set_io_thread_count(1)
    report = audit()
    target = OUTPUT / 'quality.json'
    if target.resolve() != target:
        raise ValueError('拒绝链接输出')
    target.write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2), encoding='utf-8')
    print(json.dumps(report['totals'], ensure_ascii=False))
