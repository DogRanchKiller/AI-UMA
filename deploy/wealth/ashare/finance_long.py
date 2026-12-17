"""多年归档只读接口。按原始股票日查价量和身份，不拼接近期快照。"""
import argparse
import hashlib
import json
import re
from bisect import bisect_left
from datetime import date
from pathlib import Path

import duckdb

from .archive_identity import END, RELEASE_SHA256, _listing


_TREE = Path(__file__).resolve().parents[1]
_ROOT = _TREE.parents[2] / 'data/research/long-audit/identity'
_FILES = {'bars': 'daily_bs.parquet', 'identity': 'daily_identity.parquet'}
_SHA256 = {'bars': RELEASE_SHA256,
           'identity': '2ee11c11ba4d9cd1f896a5928843061350051c8b53ebe1d6d6b0635041b5bb71'}
META_SHA256 = '7cdd2d4818b1e1a2975f518c33ed04eb3b035deca2b62fca25de72c295f86012'


def verified_listing():
    """仅用于截点内的事后覆盖核对，沿用项目主板名册和 [ipoDate, outDate) 口径。"""
    path = _ROOT / 'meta.csv'
    if _TREE.parts[-3:] != ('data', 'wt', 'finance-1217') or path.resolve(strict=True) != path:
        raise ValueError('只允许独立树核对指定名册')
    if hashlib.sha256(path.read_bytes()).hexdigest() != META_SHA256:
        raise ValueError('meta.csv 名册摘要不符')
    return _listing(path)


def _connect():
    if _TREE.parts[-3:] != ('data', 'wt', 'finance-1217'):
        raise ValueError('仅供独立树使用')
    db = duckdb.connect(':memory:', config={'threads': '1', 'memory_limit': '256MB',
                        'temp_directory': '', 'autoinstall_known_extensions': 'false',
                        'autoload_known_extensions': 'false'})
    for name, filename in _FILES.items():
        path = _ROOT / filename
        if path.resolve(strict=True) != path:
            raise ValueError('拒绝经链接读归档')
        db.read_parquet(str(path), hive_partitioning=False).create_view(name)
    return db


def history(code, start, end, *, verified_calendar=False):
    """取单股闭区间；可同时核对两档摘要并返回档内市场日历。"""
    match = re.fullmatch(r'(sh|sz|bj)\.?([0-9]{6})', code.lower())
    start, end = date.fromisoformat(start).isoformat(), date.fromisoformat(end).isoformat()
    if not match or start > end:
        raise ValueError('请指定交易所、六位代码和有序日期区间')
    symbol = '.'.join(match.groups())
    with _connect() as db:
        if verified_calendar:
            for name, filename in _FILES.items():
                with (_ROOT / filename).open('rb') as f:
                    if hashlib.file_digest(f, 'sha256').hexdigest() != _SHA256[name]:
                        raise ValueError(f'{filename} 归档摘要不符')
        frame = db.execute('''
            SELECT date, replace(code, '.', '') AS code, b.open, b.high, b.low, b.close, b.preclose,
                   b.volume AS volume_shares, b.volume / 100 AS volume, b.amount, b.turn, b.pctChg,
                   b.tradestatus, b.isST, i.tradestatus AS identity_trade, i.isST AS identity_st,
                   coalesce(b.tradestatus = i.tradestatus AND b.isST = i.isST
                       AND b.tradestatus IN (0, 1) AND b.isST IN (0, 1), false) AS identity_ok
            FROM (SELECT * FROM bars WHERE code=? AND date BETWEEN ? AND ?) b
            FULL JOIN (SELECT * FROM identity WHERE code=? AND date BETWEEN ? AND ?) i
            USING (code, date) ORDER BY date
        ''', [symbol, start, end] * 2).df()
        if verified_calendar:
            days = db.execute('SELECT DISTINCT date FROM bars WHERE date BETWEEN ? AND ? ORDER BY date',
                              [start, end]).fetchall()
            frame.attrs.update(sessions=[d for d, in days], sha256=_SHA256.copy())
    if frame.date.duplicated().any():
        raise ValueError('归档股票日重复')
    return frame


def _listing_coverage(db):
    import pandas as pd

    listing = verified_listing()
    days = [d for d, in db.execute('SELECT DISTINCT date FROM bars WHERE date<=? ORDER BY date', [END]).fetchall()]
    # 每股在档内市场日历中的左右插入点之差，免建数百万行的股票 × 日期网格。
    expected = sum(bisect_left(days, out) - bisect_left(days, ipo) for ipo, out in listing.values())
    bounds = pd.DataFrame.from_dict(listing, orient='index', columns=['ipo', 'out_day'])
    db.register('roster', bounds.rename_axis('code').reset_index())
    result = db.execute('''
        SELECT count(distinct r.code) AS matched_codes, countif(r.code IS NULL) AS unknown_rows,
               countif(date < ipo) AS before_ipo, countif(date = out_day) AS on_out_date,
               countif(date > out_day) AS after_out_date,
               countif(date = out_day AND tradestatus=0) AS out_date_raw_suspended,
               countif(date >= ipo AND date < out_day) AS present,
               countif(date >= ipo AND date < out_day AND tradestatus=0) AS suspended,
               countif(date >= ipo AND date < out_day AND tradestatus=1) AS traded
        FROM bars LEFT JOIN roster r USING(code) WHERE date<=?''', [END])
    stats = dict(zip([col[0] for col in result.description], result.fetchone()))
    return {**stats, 'codes': len(listing), 'expected': expected, 'missing': expected - stats['present'],
            'cutoff': END, 'meta_sha256': META_SHA256}


def audit(as_of):
    """两档全量统计，逐年按股票日检查是否各一条且身份相同。"""
    as_of = date.fromisoformat(as_of)
    files = {}
    with _connect() as db:
        for name, filename in _FILES.items():
            with (_ROOT / filename).open('rb') as source:
                digest = hashlib.file_digest(source, 'sha256').hexdigest()
            result = db.execute(f'''
                SELECT count(*) AS rows, min(date) AS first_day, max(date) AS last_day,
                       count(distinct date) AS days, count(distinct code) AS codes,
                       countif(date IS NULL OR code IS NULL) AS missing_keys,
                       countif(isST=1) AS st, countif(tradestatus=1) AS traded,
                       countif(tradestatus=0) AS suspended,
                       countif(isST IS NULL OR isST NOT IN (0,1) OR tradestatus IS NULL
                               OR tradestatus NOT IN (0,1)) AS unknown
                FROM {name}''')
            files[name] = dict(zip([c[0] for c in result.description], result.fetchone()), sha256=digest)
        if any(files[k]['sha256'] != v for k, v in _SHA256.items()):
            raise ValueError('多年档摘要不符')
        fields = ('open', 'high', 'low', 'close', 'preclose', 'volume', 'amount', 'turn', 'pctChg')
        missing = ', '.join(f'count(*) - count({col}) AS {col}' for col in fields)
        result = db.execute(f'SELECT tradestatus, {missing} FROM bars GROUP BY 1 ORDER BY 1')
        nulls = {str(r[0]): dict(zip(fields, r[1:])) for r in result.fetchall()}
        units = db.execute('''SELECT count(*), countif(amount / nullif(volume,0)
                              BETWEEN low - 0.01 AND high + 0.01)
                              FROM bars WHERE tradestatus=1''').fetchone()
        annual = {}
        years = db.execute('''SELECT left(date,4) FROM bars UNION SELECT left(date,4) FROM identity
                              ORDER BY 1''').fetchall()
        for year, in years:
            bounds = [year + '-01-01', year + '-12-31']
            result = db.execute('''
                WITH pairs AS (
                    SELECT code, date, countif(src=1) n1, countif(src=2) n2,
                           min(tradestatus) t1, max(tradestatus) t2, min(isST) s1, max(isST) s2,
                           count(tradestatus) nt, count(isST) ns
                    FROM (SELECT code,date,isST,tradestatus,1 src FROM bars WHERE date BETWEEN ? AND ?
                          UNION ALL SELECT code,date,isST,tradestatus,2 src FROM identity WHERE date BETWEEN ? AND ?)
                    GROUP BY code, date)
                SELECT count(*) AS keys, count(distinct code) AS codes, count(distinct date) AS days,
                       countif(n1<>1 OR n2<>1) AS unmatched_or_duplicate,
                       countif(n1=1 AND n2=1 AND (t1<>t2 OR s1<>s2 OR nt<>2 OR ns<>2)) AS disagreement
                FROM pairs''', bounds * 2)
            annual[year] = dict(zip([c[0] for c in result.description], result.fetchone()))
        if any(year['unmatched_or_duplicate'] for year in annual.values()):
            raise ValueError('股票日不唯一或两档未配对，不能按行数核算覆盖')
        coverage = _listing_coverage(db)
    latest = min(item['last_day'] for item in files.values())
    return {'files': files, 'years': annual, 'listing': coverage, 'nulls_by_trade': nulls,
            'traded_vwap_in_range': units[1], 'traded_vwap_total': units[0],
            'as_of': as_of.isoformat(), 'calendar_days_since_end': (as_of - date.fromisoformat(latest)).days,
            'available_at': None}


def compare(code, start, end):
    """单股完整交易区间：旧 PyArrow + factor_panel 与新 DuckDB 日线的独立公式对照。"""
    import numpy as np
    import pandas as pd
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    from .factor_panel import observations

    data = history(code, start, end).set_index('date')
    if len(data) < 21 or not data.identity_ok.all() or not data.tradestatus.eq(1).all():
        raise ValueError('对照要求至少 21 日且身份匹配、无停牌')
    code = data.code.iat[0]
    start, end = data.index[0], data.index[-1]
    with _connect() as db:
        days = db.execute('''SELECT DISTINCT date FROM bars WHERE date BETWEEN ? AND ?
                             AND tradestatus=1 ORDER BY date''', [start, end]).fetchall()
    if list(data.index) != [d for d, in days]:
        raise ValueError('个股未覆盖完整市场日历')
    fields = ['open', 'high', 'low', 'close', 'preclose', 'volume', 'amount', 'turn', 'isST']
    pieces = []
    with pq.ParquetFile(_ROOT / _FILES['bars']) as file:
        for batch in file.iter_batches(batch_size=32768, columns=['date', 'code', *fields], use_threads=False):
            keep = pc.equal(batch.column('code'), code[:2] + '.' + code[2:])
            if pc.any(keep).as_py():
                pieces.append(batch.filter(keep).to_pandas(use_threads=False))
    old = pd.concat(pieces).set_index('date').sort_index().loc[start:end]
    market = {k: old[[k]].rename(columns={k: code}) for k in fields}
    reference = observations(market, np.arange(20, len(old))).droplevel('code')
    # 完整窗口内，20 天日收益连乘等于两端复权收盘之比。
    current = pd.DataFrame({
        'reverse20': 1 - (data.close / data.preclose).rolling(20).apply(np.prod, raw=True),
        'burst': data.amount / data.amount.shift().rolling(20).mean(),
    }).iloc[20:]
    if not reference.index.equals(current.index):
        raise ValueError('新旧股票日错位')
    metrics = {}
    for key, series in current.items():
        baseline = reference[key]
        valid = series.notna() & baseline.notna()
        metrics[key] = {'paired': int(valid.sum()), 'old_missing': int(baseline.isna().sum()),
                        'new_missing': int(series.isna().sum()),
                        'max_abs_error': float((series - baseline).abs().max()),
                        'mismatch': int((~np.isclose(series, baseline, rtol=0, atol=1e-10, equal_nan=True)).sum()),
                        'old_last': float(baseline.iloc[-1]), 'new_last': float(series.iloc[-1])}
    return {'code': code, 'start': start, 'end': end, 'days': len(data), 'metrics': metrics}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(required=True)
    audit_cmd = actions.add_parser('audit')
    audit_cmd.add_argument('as_of')
    audit_cmd.set_defaults(run=audit)
    for method in (history, compare):
        command = actions.add_parser(method.__name__)
        for name in ('code', 'start', 'end'):
            command.add_argument(name)
        command.set_defaults(run=method)
    args = vars(parser.parse_args())
    run = args.pop('run')
    output = run(**args)
    print(output.to_json(orient='records') if run is history else json.dumps(output, ensure_ascii=False))
