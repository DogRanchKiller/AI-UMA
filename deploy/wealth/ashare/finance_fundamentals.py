"""BaoStock 公开财务快照。披露和本地观察均按北京时间日粒度，次日才可用。"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import board, quality_archive, quality_study


OUT = Path(__file__).resolve().parents[1] / 'data' / 'fundamentals-test'
HISTORY = OUT / 'versions.parquet'
KEY = ['code', 'period', 'published']
VALUES = list((quality_archive.PROFIT | quality_archive.CASH | quality_archive.BALANCE).values())
BJ = timezone(timedelta(hours=8))


def _normalize(raw, fields):
    rows = raw[['code', 'statDate', 'pubDate', *fields]].rename(
        columns={'statDate': 'period', 'pubDate': 'published', **fields})
    if not rows.code.str.fullmatch(r'(?:sh|sz)\.[0-9]{6}', na=False).all():
        raise ValueError('BaoStock 财报代码格式错误')
    rows['code'] = rows.code.str.replace('.', '', regex=False)
    if not rows.code.map(board.is_main).all():
        raise ValueError('财报代码不属于沪深主板')
    for key in ('period', 'published'):
        rows[key] = pd.to_datetime(rows[key], format='%Y-%m-%d')
    if not (rows.period.dt.is_quarter_end & (rows.published > rows.period)).all():
        raise ValueError('报告期或披露日无效')
    for field in fields.values():
        rows[field] = pd.to_numeric(rows[field].replace('', np.nan)).astype(float)
    if np.isinf(rows[list(fields.values())].to_numpy()).any():
        raise ValueError('财务字段非有限值')
    rows = rows.drop_duplicates()
    if rows.duplicated(KEY).any():
        raise ValueError('同一快照同股同报告期同披露日冲突')
    return rows


def snapshot(profit, cash, balance):
    """三个参数分别为 BaoStock 利润、现金流和负债原表；利润为主表。"""
    rows = _normalize(profit, quality_archive.PROFIT)
    for name, raw, fields in (('cash', cash, quality_archive.CASH), ('balance', balance, quality_archive.BALANCE)):
        sample = _normalize(raw, fields).assign(**{f'{name}_matched': True})
        rows = rows.merge(sample, on=KEY, how='left', validate='one_to_one')
        rows[f'{name}_matched'] = rows[f'{name}_matched'].notna()
    return rows.sort_values(KEY, ignore_index=True)


def append_snapshot(history, rows, observed_on, snapshot_id):
    """仅追加新披露和数值变化。observed_on 必须是实际见到该版的日期。"""
    observed = pd.Timestamp(observed_on).normalize()
    if pd.isna(observed) or rows.empty or (rows.published > observed).any():
        raise ValueError('快照为空或观察日早于披露日')
    incoming = rows.assign(observed_on=observed, snapshot_id=snapshot_id)
    if history is not None and not history.empty:
        if observed < history.observed_on.max():
            raise ValueError('不能倒填观察日')
        last = history.drop_duplicates(KEY, keep='last').set_index(KEY)
        current = incoming.set_index(KEY)
        previous = last.reindex(current.index)
        fields = [*VALUES, 'cash_matched', 'balance_matched']
        same = (previous[fields].eq(current[fields]) |
                (previous[fields].isna() & current[fields].isna())).all(axis=1)
        changed = ~same | previous.observed_on.isna()
        if (changed & previous.observed_on.eq(observed)).any():
            raise ValueError('同一观察日同一披露版本冲突，无法确定顺序')
        incoming = pd.concat([history, current.loc[changed].reset_index()], ignore_index=True)
    # 版号只描述本地观察次序，不是发行人的公告序号。
    incoming = incoming.sort_values(['code', 'period', 'observed_on', 'published'], ignore_index=True)
    incoming['revision'] = incoming.groupby(['code', 'period']).cumcount() + 1
    return incoming


def history_as_of(history, day):
    """研究日开始前可见的每股每期最新版本。未观测到的历史原版不推定可见。"""
    cutoff = pd.Timestamp(date.fromisoformat(str(day)))
    known = history[(history.published < cutoff) & (history.observed_on < cutoff)]
    return (known.sort_values([*KEY, 'observed_on'])
            .drop_duplicates(['code', 'period'], keep='last').reset_index(drop=True))


def as_of(history, day, *, annual=False):
    """每股最新报告期，沿用 quality_study 的披露后 365 天时限。"""
    reports = history_as_of(history, day)
    if annual:
        reports = reports[reports.period.dt.month == 12]
    latest = reports.drop_duplicates('code', keep='last')
    return latest[latest.published >= pd.Timestamp(day) - pd.Timedelta(days=365)].reset_index(drop=True)


def compare_annual(history, legacy, day):
    """在同一证券集合调用原年报 ROE 研究，分开报告覆盖差异和同键数值差异。"""
    index = pd.MultiIndex.from_product([[str(day)], legacy.code.unique()], names=['date', 'code'])
    old = quality_study.visible(pd.DataFrame(index=index), legacy[legacy.period.str.endswith('-12-31')])
    old = old.droplevel('date').dropna(subset=['period'])
    new = as_of(history, day, annual=True).set_index('code')
    joined = old.join(new[['period', 'published', 'roe']], how='inner', rsuffix='_new')
    aligned = joined[(joined.period == joined.period_new) & (joined.published == joined.published_new)]
    equal = np.isclose(aligned.roe, aligned.roe_new, rtol=0, atol=1e-12, equal_nan=True)
    return dict(day=str(day), legacy=len(old), strict=len(new), legacy_only=len(old.index.difference(new.index)),
                strict_only=len(new.index.difference(old.index)), different_report=len(joined)-len(aligned),
                same_report=len(aligned), paired_roe=int(aligned[['roe', 'roe_new']].notna().all(axis=1).sum()),
                roe_mismatch=int((~equal).sum()))


def build(source):
    """仅从指定的公开财报目录读取；输出限于本工作树的隔离目录。"""
    files = {name: (Path(source) / name).read_bytes()
             for name in ('fin_bs.parquet', 'cash.csv', 'balance.csv', 'visible.csv.gz')}
    observed = datetime.now(BJ).date()
    hashes = {name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()}
    identity = {name: digest for name, digest in hashes.items() if name != 'visible.csv.gz'}
    snapshot_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    profit = pd.read_parquet(io.BytesIO(files['fin_bs.parquet']))
    cash, balance = (pd.read_csv(io.BytesIO(files[name]), dtype=str) for name in ('cash.csv', 'balance.csv'))
    rows = snapshot(profit, cash, balance)
    old = pd.read_parquet(HISTORY) if HISTORY.exists() else None
    history = append_snapshot(old, rows, observed, snapshot_id)
    legacy = pd.read_csv(io.BytesIO(files['visible.csv.gz']), compression='gzip',
                         usecols=[*KEY, 'roe'], float_precision='round_trip')
    summary = dict(source='BaoStock', observed_on=str(observed), snapshot_id=snapshot_id, sha256=hashes,
                   original_versions_known=False, raw_rows=len(profit), rows=len(rows), codes=rows.code.nunique(),
                   periods=rows.period.nunique(), first_period=str(rows.period.min().date()),
                   last_period=str(rows.period.max().date()), first_publication=str(rows.published.min().date()),
                   last_publication=str(rows.published.max().date()), non_null=rows[VALUES].count().to_dict(),
                   cash_rows=len(cash), balance_rows=len(balance),
                   cash_matched=int(rows.cash_matched.sum()), balance_matched=int(rows.balance_matched.sum()),
                   versions=len(history), additional_versions=int((history.revision > 1).sum()),
                   annual_comparison=[compare_annual(history, legacy, observed + timedelta(days=n)) for n in (0, 1)])
    OUT.mkdir(parents=True, exist_ok=True)
    if old is None or len(history) != len(old):
        temp = HISTORY.with_suffix('.tmp')
        history.to_parquet(temp, index=False, compression='zstd')
        temp.replace(HISTORY)
    (OUT / 'coverage.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return summary


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True, help='包含 fin_bs.parquet 的公开财报目录')
    print(json.dumps(build(parser.parse_args().source), ensure_ascii=False))
