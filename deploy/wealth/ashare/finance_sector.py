"""离线题材与池内行业证据。只按档案日期查询，不用当前行业补历史。"""
import argparse
import csv
import gzip
import hashlib
import json
import os
import re
from collections import Counter, defaultdict
from datetime import date, datetime
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import board, exchange_calendar


_TREE = Path(__file__).resolve().parents[1]
_SOURCE = _TREE.parents[2] / 'data'
_STORE = _TREE / 'data/sector-test'
_POOLS = ('zt', 'zb', 'dt', 'yzt')


def _day(text):
    day = date.fromisoformat(text)
    if day.isoformat() != text or not exchange_calendar.is_session(day):
        raise ValueError(f'非已核实交易日：{text}')
    return day


def _rows(raw, day, required, key, empty=False):
    reader = csv.DictReader(StringIO(raw.decode('utf-8-sig'), newline=''), strict=True)
    fields = reader.fieldnames or []
    if not set(required) <= set(fields) or len(fields) != len(set(fields)):
        raise ValueError('缺字段或重名列')
    records = {}
    for row in reader:
        if None in row or None in row.values():
            raise ValueError('行宽不符')
        if any(row[k] != day for k in ('day', 'date', 'trade_date') if k in row):
            raise ValueError('日期不符')
        code = row.pop(key)
        if not code or code in records:
            raise ValueError('缺代码或同日代码重复')
        if key == 'code' and (not board.is_main(code) or not board.tradable_name(row['name'])):
            raise ValueError('代码或名称不在主板样本范围')
        records[code] = row
    if not records and not empty:
        raise ValueError('无空表凭据')
    return records


def _groups(raw, day, stocks, empty):
    groups = _rows(raw, day, ('rank', 'block_code', 'block', 'main_codes', 'up_main', 'up_all'),
                   'block_code', empty)
    for group in groups.values():
        members = group.pop('main_codes').split()
        group['rank'] = int(group['rank'])
        group['members'] = members
        if (not group['block'].strip() or len(set(members)) != len(members)
                or len(members) != int(group['up_main']) or len(members) > int(group['up_all'])
                or not set(members) <= stocks.keys()):
            raise ValueError('概念名称、成员、数量或同日对应关系异常')
    if sorted(g['rank'] for g in groups.values()) != list(range(1, len(groups) + 1)):
        raise ValueError('概念排名重复或断档')
    return dict(sorted(groups.items(), key=lambda pair: pair[1]['rank']))


def _snapshot(day):
    _day(day)
    hashes, issues, pools = {}, {}, {}

    def get(relative):
        path = _SOURCE / relative
        if path.resolve() != path:
            raise ValueError('不经链接读取')
        if not path.is_file():
            return None
        raw = path.read_bytes()
        hashes[relative] = hashlib.sha256(raw).hexdigest()
        return raw

    stocks = groups = None
    raw = get(f'themes/{day}.csv')
    blocks = get(f'themes/{day}_blocks.csv')
    empty = get(f'themes/{day}_blocks.empty') is not None
    if raw is not None:
        try:
            stocks = _rows(raw, day, ('code', 'name', 'reason', 'high_days'), 'code')
        except (ValueError, csv.Error) as exc:
            issues['stocks'] = str(exc)
    else:
        issues['stocks'] = '缺涨停题材档'
    if blocks is None or stocks is None:
        issues['groups'] = '缺当日配对档'
    else:
        try:
            groups = _groups(blocks, day, stocks, empty)
        except (ValueError, csv.Error) as exc:
            issues['groups'] = str(exc)

    folder = f'daily/{day}/'
    summary = get(folder + 'summary.json')
    if summary is not None:
        s = json.loads(summary.decode('utf-8-sig'))
        if s.get('day') != day:
            raise ValueError(f'{day} 摘要日期不符')
        marker = get(folder + 'published.txt')
        if marker is not None and marker.decode('utf-8-sig').strip() not in ('已发布', '等盘中页'):
            issues['pools'] = '摘要待发布'
        else:
            rebuilt = get(folder + 'zt_rebuilt') is not None or bool(s.get('source'))
            for kind in _POOLS:
                raw = get(folder + kind + '.csv')
                empty = get(folder + kind + '.empty') is not None
                ths = get(folder + kind + '.ths') is not None
                if raw is None or kind in (s.get('pool_missing') or []):
                    issues[kind] = '缺池或摘要标缺'
                    continue
                try:
                    rows = _rows(raw, day, ('code', 'name'), 'code', empty)
                    # y_zt 来自去停牌、与前日交叉核对后的结果，不是 yzt 原档行数。
                    if kind != 'yzt' and s.get(kind) != len(rows):
                        raise ValueError('池大小与摘要不符')
                except (ValueError, csv.Error) as exc:
                    issues[kind] = str(exc)
                    continue
                source = (s.get('pool_source') or {}).get(kind)
                if kind == 'zt' and rebuilt:
                    source = '重建或推算'
                elif ths:
                    source = '同花顺'
                pools[kind] = {'source': source, 'rows': rows}
    else:
        issues['pools'] = '缺当日摘要'

    labels = defaultdict(dict)
    for kind, pool in pools.items():
        # 同花顺补池的行业来自 info，不是历史行业；重建涨停池可能来自下一日。
        if pool['source'] not in (None, '东财'):
            continue
        for code, row in pool['rows'].items():
            label = row.get('industry', '').strip()
            if label not in ('', '-'):
                labels[code][kind] = label
    industries = {}
    for code, evidence in labels.items():
        values = set(evidence.values())
        industries[code] = {'label': next(iter(values)) if len(values) == 1 else None,
                            'evidence': evidence}
    return dict(day=day, available_at=None, sha256=hashes, issues=issues, stocks=stocks,
                groups=groups, pools=pools, industries=industries)


def _encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def _save(folder, payload, remaining):
    digest = hashlib.sha256(payload).hexdigest()
    directory = _STORE / folder
    path = directory / (digest + '.json.gz')
    if path.resolve() != path:
        raise ValueError('不经链接写入')
    if path.exists():
        if gzip.decompress(path.read_bytes()) != payload:
            raise ValueError('已有历史档损坏')
        return digest, remaining
    compressed = gzip.compress(payload, mtime=0)
    if len(compressed) >= remaining:
        raise ValueError('行业试验目录容量将达到 30 MB')
    directory.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=directory, delete_on_close=False) as tmp:
        tmp.write(compressed)
        tmp.close()
        Path(tmp.name).rename(path)
    return digest, remaining - len(compressed)


def _load(folder, digest):
    if not re.fullmatch('[0-9a-f]{64}', digest):
        raise ValueError('版本号无效')
    path = _STORE / folder / (digest + '.json.gz')
    if path.resolve() != path:
        raise ValueError('不经链接读取')
    payload = gzip.decompress(path.read_bytes())
    if hashlib.sha256(payload).hexdigest() != digest:
        raise ValueError('历史档校验失败')
    return json.loads(payload)


def build():
    """按日内容寻址，所有日期完成后才发布不可变版本索引。"""
    if _STORE.resolve() != _STORE or _SOURCE.resolve() != _SOURCE:
        raise ValueError('不使用链接目录')
    remaining = 30_000_000 - sum(p.stat().st_size for p in _STORE.rglob('*') if p.is_file())
    days = {p.name[:10] for p in (_SOURCE / 'themes').glob('????-??-??*.csv')
            if re.fullmatch(r'\d{4}-\d\d-\d\d(?:_blocks)?\.csv', p.name)}
    days.update(p.parent.name for p in (_SOURCE / 'daily').glob('????-??-??/summary.json'))
    if not days:
        raise ValueError('找不到公开题材或日摘要')
    entries, totals = {}, Counter()
    for day in sorted(days):
        data = _snapshot(day)
        entries[day], remaining = _save(day, _encode(data), remaining)
        groups = data['groups'] or {}
        totals.update(stocks=len(data['stocks'] or {}), groups=len(groups),
                      links=sum(len(g['members']) for g in groups.values()),
                      industries=len(data['industries']), issues=len(data['issues']))
        for kind, pool in data['pools'].items():
            totals[kind] += len(pool['rows'])
    revision, _ = _save('versions', _encode({'version': 1, 'days': entries}), remaining)
    return dict(revision=revision, days=len(entries), totals=dict(totals))


def read_day(day, revision, *, as_of=None):
    """缺日返回 None。as_of 要求来源可见证据，文件日期和封板时间不充当发布时间。"""
    return _read(day, _load('versions', revision)['days'], as_of)


def _read(day, index, as_of):
    _day(day)
    if day not in index:
        return None
    data = _load(day, index[day])
    if data['day'] != day:
        raise ValueError('索引与分日档日期不符')
    if as_of is not None:
        if as_of.utcoffset() is None:
            raise ValueError('可见时间必须带时区')
        stamp = data['available_at']
        if stamp is None or datetime.fromisoformat(stamp) > as_of:
            return None
    return data


def search(revision, start, end, *, code=None, block=None, industry=None, as_of=None):
    """返回日期区间内命中的逐股证据；无记录不代表未入行业或无此概念。"""
    if date.fromisoformat(start).isoformat() != start or date.fromisoformat(end).isoformat() != end:
        raise ValueError('日期须为 YYYY-MM-DD')
    if start > end or not (code or block or industry):
        raise ValueError('需要有效范围及股票、概念或池内行业条件')
    index = _load('versions', revision)['days']
    for day in index:
        if not start <= day <= end:
            continue
        data = _read(day, index, as_of)
        if not data:
            continue
        concepts = defaultdict(list)
        for key, group in (data['groups'] or {}).items():
            for member in group['members']:
                concepts[member].append((key, group['block']))
        stocks = data['stocks'] or {}
        for symbol in sorted(stocks.keys() | data['industries'].keys()):
            if code and symbol != code:
                continue
            sector = data['industries'].get(symbol, {})
            if industry and sector.get('label') != industry:
                continue
            if block and not any(block in pair for pair in concepts[symbol]):
                continue
            yield dict(day=day, code=symbol, available_at=data['available_at'],
                       reason=stocks.get(symbol, {}).get('reason'),
                       concepts=concepts[symbol] if data['groups'] is not None else None,
                       industry=sector.get('label'), evidence=sector.get('evidence'),
                       sources={k: data['pools'][k]['source'] for k in sector.get('evidence', {})},
                       revision=revision)


def market_evidence(market, day, revision, *, as_of=None):
    """对接日行情的旁证列，保留原行序与行业原值，不推算同业分母。"""
    if (market.empty or not market['trade_date'].astype(str).eq(day).fillna(False).all()
            or not market['code'].is_unique or not market['code'].fillna('').map(board.is_main).all()):
        raise ValueError('需要同日、非空、唯一主板代码的行情')
    data = read_day(day, revision, as_of=as_of)
    if data is None:
        return None
    labels = {code: r['label'] for code, r in data['industries'].items()}
    origins = {code: {k: data['pools'][k]['source'] for k in row['evidence']}
               for code, row in data['industries'].items()}
    concepts = defaultdict(list)
    for key, group in (data['groups'] or {}).items():
        for code in group['members']:
            concepts[code].append(key)
    return market.assign(pool_industry=market['code'].map(labels),
                         pool_sources=market['code'].map(origins),
                         limit_concepts=market['code'].map(dict(concepts)), sector_revision=revision)


def stock_themes(days, revision, *, as_of=None):
    """只从分日历史层生成个股页最近上榜题材与逐日主板涨停成员数。"""
    days = list(days)
    if days != sorted(set(days)):
        raise ValueError('窗口日期须严格递增')
    index = _load('versions', revision)['days']
    result, counts = {}, []
    for day in days:
        data = _read(day, index, as_of)
        current = {}
        counts.append(current)
        if not data or not data['groups'] or not any(s['reason'].strip() for s in data['stocks'].values()):
            continue
        first = {}
        for key, group in data['groups'].items():
            current[key] = len(group['members'])
            for code in group['members']:
                first.setdefault(code, (key, group['block']))
        for code, row in data['stocks'].items():
            item = dict(day=day, reason=row['reason'], board=row['high_days'])
            if code in first:
                key, name = first[code]
                item.update(group=key, name=name)
            result[code] = item
    # 个股原话取最后一次涨停日；所属概念家数是截至窗口末日的整段序列。
    for item in result.values():
        if 'group' in item:
            item['counts'] = [past.get(item['group']) for past in counts]
    return result


def _compare(revision):
    # 仅由独立 CLI 进程调用。生产函数固定从 paths.DATA/themes 读旧档。
    os.environ['ASHARE_HOME'] = str(_SOURCE.parent)
    from . import paths, web_stock
    if paths.DATA != _SOURCE:
        raise ValueError('生产题材读取根不符')
    days = list(_load('versions', revision)['days'])
    rows, differences = 0, []
    for offset in range(0, len(days), 5):
        window = days[offset:offset + 5]
        old = web_stock._themes(window)
        new = stock_themes(window, revision)
        rows += len(old)
        for code in sorted(old.keys() | new.keys()):
            if old.get(code) != new.get(code):
                differences.append((window[-1], code))
    return dict(windows=(len(days) + 4) // 5, rows=rows, differences=len(differences), first=differences[:5])


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['build', 'compare', 'search'])
    parser.add_argument('--revision')
    parser.add_argument('--start')
    parser.add_argument('--end')
    parser.add_argument('--code')
    parser.add_argument('--block')
    parser.add_argument('--industry')
    args = parser.parse_args()
    if args.action != 'build' and not args.revision:
        parser.error('需要 --revision')
    if args.action == 'build':
        result = build()
    elif args.action == 'compare':
        result = _compare(args.revision)
    else:
        if not args.start or not args.end:
            parser.error('检索需要 --start 和 --end')
        result = list(search(args.revision, args.start, args.end, code=args.code,
                             block=args.block, industry=args.industry))
    print(json.dumps(result, ensure_ascii=False))
    if args.action == 'compare' and result['differences']:
        raise SystemExit(1)
