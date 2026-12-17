"""两套历史行业截面单独查询、核验。只读公开行业 CSV 及隔离行情。"""
import argparse
from datetime import date, timedelta
from hashlib import sha256
from io import BytesIO
import json

import pandas as pd

from . import board, finance_sector as storage
from .lab import archives


_ROOT = storage._SOURCE / 'research/model-lab/sources'
_NAMES = {'bao': 'BaoStock历史行业', 'csrc': '证监会季表'}


def _save(folder, data):
    remaining = 30_000_000 - sum(p.stat().st_size for p in storage._STORE.rglob('*') if p.is_file())
    revision, _ = storage._save(folder, storage._encode(data), remaining)
    return revision


def _parse(source, stamp, raw):
    table = pd.read_csv(BytesIO(raw), dtype=str, encoding='utf-8-sig')
    updated, names = None, {}
    if source == 'bao':
        updates = table['updateDate'].drop_duplicates()
        if len(updates) != 1 or not table['industryClassification'].eq('证监会行业分类').fillna(False).all():
            raise ValueError('更新日不唯一或行业标准不符')
        updated = updates.iloc[0]
        if not 0 <= (stamp - date.fromisoformat(updated)).days <= 365:
            raise ValueError('更新日在截面之后或已过期')
        table['code'] = table.code.str.replace('.', '', regex=False)
        labels = table.industry.str.extract(r'^[A-S](\d\d)(.*)$')
        table['industry'] = labels[0]
        for key, group in labels.groupby(0):
            if group[1].nunique() == 1 and group[1].iloc[0]:
                names[key] = group[1].iloc[0]
    if table.code.isna().any() or not table.code.is_unique:
        raise ValueError('代码缺失或重复')
    valid = table.industry.str.fullmatch(r'\d\d', na=False)
    if not valid.any():
        raise ValueError('无有效行业代码')
    return dict(updated=updated, names=names, codes=table.loc[valid].set_index('code').industry.to_dict(),
                blank=table.loc[~valid, 'code'].tolist())


def build():
    records = {source: [] for source in _NAMES}
    rejected = {}
    for source in _NAMES:
        for file in sorted((_ROOT / source).glob('????-??-??.csv')):
            if file.resolve() != file:
                raise ValueError('不经链接读取分类档')
            raw = file.read_bytes()
            path = file.relative_to(_ROOT).as_posix()
            try:
                stamp = date.fromisoformat(file.stem)
                entry = _parse(source, stamp, raw)
            except (ValueError, KeyError, TypeError) as exc:
                rejected[path] = str(exc)
                continue
            records[source].append(dict(path=path, sha256=sha256(raw).hexdigest(), stamp=str(stamp),
                                        expires=str(stamp + timedelta(days=365)), available_at=None, **entry))
    if not any(records.values()):
        raise ValueError('没有有效行业档')
    rev = _save('industry', dict(version=1, records=records, rejected=rejected))
    return dict(revision=rev, snapshots={s: len(rows) for s, rows in records.items()}, rejected=rejected)


def _select(records, day, source, as_of=None):
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError('日期须为 YYYY-MM-DD')
    if as_of is not None and as_of.utcoffset() is None:
        raise ValueError('时点须带时区')
    row = next((r for r in reversed(records[source]) if r['stamp'] < day), None)
    result = dict(day=day, source=source, status='no_prior', available_at=None, codes={}, names={}, blank=[])
    if row is None:
        return result
    if day > row['expires']:
        return dict(result, status='expired', stamp=row['stamp'], expires=row['expires'],
                    path=row['path'], sha256=row['sha256'])
    # 分类文件没有首次发布时间，不以文件名、updateDate 或本机时间代证。
    if as_of is not None:
        return dict(result, status='visibility_unknown')
    return dict(result, **row, status='ok')


def read_industry(day, revision, source, *, as_of=None):
    """返回独立来源的股票→两位行业码，以及本截面可证的代码→行业名。"""
    return _select(storage._load('industry', revision)['records'], day, source, as_of)


def _prices(market, day):
    if (market.empty or not market.trade_date.isin([day]).all() or not market.code.is_unique
            or not market.code.fillna('').map(board.is_main).all()):
        raise ValueError('行情缺失、错日、代码重复或非主板')
    eligible = (market.name.fillna('').map(board.tradable_name) & market.close.gt(0) & market.volume.gt(0))
    pct = pd.to_numeric(market.loc[eligible].set_index('code').pct, errors='coerce')
    return pct.replace([float('inf'), -float('inf')], float('nan'))


def _stats(pct, snapshot):
    result = {k: v for k, v in snapshot.items() if k not in ('codes', 'names', 'blank')}
    result.update(eligible=len(pct), matched=None, unmatched=None, sectors=None)
    if snapshot['status'] != 'ok':
        return result
    labels = pct.index.to_series().map(snapshot['codes'])
    missing = labels.index[labels.isna()]
    blank = missing.isin(snapshot['blank'])
    groups = {}
    for code, values in pct.groupby(labels):
        moves = values.dropna()
        groups[code] = dict(n=len(values), priced=len(moves), up=int(moves.gt(0).sum()) if len(moves) else None,
                            down=int(moves.lt(0).sum()) if len(moves) else None,
                            median=float(moves.median()) if len(moves) else None)
    return dict(result, matched=len(pct) - len(missing), unmatched=len(missing), blank=missing[blank].tolist(),
                absent=missing[~blank].tolist(), sectors=groups)


def industry_stats(market, day, revision, source, *, as_of=None):
    """当日可交易主板样本的涨幅统计，不读取或填充 market.industry。"""
    return _stats(_prices(market, day), read_industry(day, revision, source, as_of=as_of))


def audit(revision):
    """旧侧原函数直接读两组 CSV；新侧只读锁定版本，双方共用同一份行情样本。"""
    from . import finance_sessions, flow_audit

    records = storage._load('industry', revision)['records']
    dates = set()
    for rows in records.values():
        for row in rows:
            for offset in (0, 1, 365, 366):
                dates.add(str(date.fromisoformat(row['stamp']) + timedelta(days=offset)))
    sessions = {}
    for folder in sorted(finance_sessions._STORE.glob('????-??-??')):
        versions = [p.parent.name for p in folder.glob('*/market.parquet')]
        if len(versions) > 1:
            raise ValueError(f'{folder.name} 存在多个行情版本，不能自动择一')
        if versions:
            sessions[folder.name] = versions[0]
    if not sessions:
        raise ValueError('无可对照的隔离行情')
    dates.update(sessions)
    legacy = archives.industries(_ROOT, dates)
    for day in sorted(dates):
        for source, name in _NAMES.items():
            old = legacy.get(day, {}).get(name)
            if _select(records, day, source)['codes'] != (old.to_dict() if old is not None else {}):
                raise ValueError(f'{day} {source} 分类与原函数不符')

    days = {}
    checked = 0
    for day, market_rev in sessions.items():
        market = finance_sessions.read_market(day, market_rev)
        pct = _prices(market, day)
        # 仅核行情，明确切断资金分支；不带东财行业列，让旧函数使用传入分类。
        close = flow_audit.Batch('', pct.to_frame(), issue='仅核涨幅', quotes_ok=True)
        context = flow_audit.Result(day, flow_audit.Batch('', pd.DataFrame()), close, '', 0, '')
        daily = days[day] = {'market_revision': market_rev, 'rows': len(market)}
        for source, name in _NAMES.items():
            snapshot = _select(records, day, source)
            stats = daily[source] = _stats(pct, snapshot)
            if stats['status'] != 'ok':
                continue
            old = flow_audit.industry_day(context, legacy[day][name])
            expected = {k: {field: row[field] for field in ('n', 'priced', 'up', 'down', 'median')}
                        for k, row in old['sectors'].items()}
            if expected != stats['sectors'] or old['unmapped'] != stats['unmatched']:
                raise ValueError(f'{day} {source} 行业涨幅统计与原函数不符')
            checked += len(expected)
    proof = _save('industry-audit', dict(revision=revision, dates=sorted(dates), days=days))
    return dict(evidence=proof, classification_checks=len(dates) * len(_NAMES), sector_checks=checked,
                coverage={d: {s: [r[s]['status'], r[s]['matched'], r[s]['unmatched']] for s in _NAMES}
                          for d, r in days.items()})


def read_audit(evidence):
    return storage._load('industry-audit', evidence)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('build', 'audit'))
    parser.add_argument('--revision')
    args = parser.parse_args()
    if args.action == 'audit' and not args.revision:
        parser.error('核验须指定 --revision')
    print(json.dumps(build() if args.action == 'build' else audit(args.revision), ensure_ascii=False))
