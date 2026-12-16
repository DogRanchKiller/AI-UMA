"""离线整理 GitHub BaoStock 逐日标记，加 --extra-bars 生成整只缺失的主板日线。"""
import argparse
import csv
import gzip
import hashlib
import json
from datetime import date
from pathlib import Path

from . import board


ROOT = Path('data/research/long-audit/identity')
START = '2019-01-01'
END = '2026-12-11'
RELEASE_SHA256 = '420049a0be056491ce092b8587c429d584da0f86c1c430255dd3699fe3370165'
BAR_COLUMNS = ['date', 'code', 'open', 'high', 'low', 'close', 'volume', 'amount', 'preclose']


def _listing(file):
    listed = {}
    with file.open(encoding='utf-8-sig', newline='') as src:
        for r in csv.DictReader(src):
            raw = r['code']
            code = raw.replace('.', '')
            if raw != code[:2] + '.' + code[2:] or not board.is_main(code) or r['type'] != '1':
                continue
            if raw in listed:
                raise ValueError(f'名册代码重复 {raw}')
            first = date.fromisoformat(r['ipoDate']).isoformat()
            last = date.fromisoformat(r['outDate']).isoformat() if r['outDate'] else '9999-12-31'
            listed[raw] = first, last
    return listed


def build(root=ROOT):
    import pyarrow.parquet as pq

    listed = _listing(root / 'meta.csv')
    codes = sorted(listed)
    index = {code: i for i, code in enumerate(codes)}
    # 一个股票日一个字节。0 未知，1 非 ST，2 ST。跨批次重复也必须能检测。
    grid = {}
    source = pq.ParquetFile(root / 'daily_identity.parquet')
    skipped = 0
    for batch in source.iter_batches(columns=['date', 'code', 'tradestatus', 'isST']):
        for day, raw, trading, st in zip(*(col.to_pylist() for col in batch.columns)):
            if not day or not START <= day <= END or raw not in index:
                continue
            if trading != 1 or st not in (0, 1):
                skipped += 1
                continue
            first, last = listed[raw]
            if not first <= day < last:
                raise ValueError(f'超出上市区间 {raw} {day}')
            if day not in grid:
                if date.fromisoformat(day).isoformat() != day:
                    raise ValueError(day)
                grid[day] = bytearray(len(codes))
            i = index[raw]
            if grid[day][i]:
                raise ValueError(f'重复股票日 {day} {raw}')
            grid[day][i] = st + 1

    checks = {}
    for file in sorted(root.glob('bao-????-??-??.csv')):
        day = file.stem[4:]
        matched = 0
        with file.open(encoding='utf-8-sig', newline='') as src:
            for r in csv.DictReader(src):
                if r['code'] not in index or r['tradestatus'] != '1':
                    continue
                i = index[r['code']]
                if r['date'] != day or r['isST'] not in ('0', '1') or grid[day][i] != int(r['isST']) + 1:
                    raise ValueError(f"原始截面不一致 {day} {r['code']}")
                matched += 1
        checks[day] = matched

    output = root / 'identity.csv.gz'
    totals = [0] * len(codes)
    annual = {}
    names = [code.replace('.', '') for code in codes]
    with gzip.GzipFile(output, 'wb', compresslevel=4, mtime=0) as out:
        out.write(b'date,code,st\n')
        for day, flags in sorted(grid.items()):
            year = annual.setdefault(day[:4], dict(days=0, rows=0, st=0))
            year['days'] += 1
            year['rows'] += len(flags) - flags.count(0)
            year['st'] += flags.count(2)
            lines = []
            for i, flag in enumerate(flags):
                if flag:
                    totals[i] += 1
                    lines.append(f'{day},{names[i]},{flag - 1}\n')
            out.write(''.join(lines).encode('ascii'))
    retired = {names[i]: totals[i] for i, raw in enumerate(codes) if START <= listed[raw][1] <= END}
    with output.open('rb') as src:
        digest = hashlib.file_digest(src, 'sha256').hexdigest()
    stats = dict(start=min(grid), end=max(grid), days=len(grid), rows=sum(totals),
                 codes=sum(n > 0 for n in totals), st=sum(y['st'] for y in annual.values()),
                 skipped=skipped, delisted=len(retired), delisted_rows=sum(retired.values()),
                 missing_delisted=[c for c, n in retired.items() if not n],
                 annual=annual, bao_checks=checks, sha256=digest)
    (root / 'coverage.json').write_text(json.dumps(stats, indent=2), encoding='utf-8')
    return stats


def extra_bars(data=Path('data'), root=ROOT):
    import numpy as np
    import pandas as pd
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq

    present = {p.stem for p in (data / 'raw' / 'baostock_raw_v1').glob('*.csv')}
    with gzip.open(data / 'bars.csv.gz', 'rt', encoding='utf-8-sig') as src:
        present.update(r['code'] for r in csv.DictReader(src))
    missing = {code: dates for code, dates in _listing(root / 'meta.csv').items()
               if code.replace('.', '') not in present and dates[0] <= END and dates[1] >= START}
    archive = root / 'daily_bs.parquet'
    with archive.open('rb') as src:
        if hashlib.file_digest(src, 'sha256').hexdigest() != RELEASE_SHA256:
            raise ValueError('日线原档与预期的 GitHub 发布摘要不符')
    source = pq.ParquetFile(archive)
    selected = pa.array(list(missing), type=source.schema_arrow.field('code').type)
    pieces = []
    for batch in source.iter_batches(columns=BAR_COLUMNS + ['tradestatus']):
        part = batch.filter(pc.is_in(batch.column('code'), value_set=selected))
        if len(part):
            pieces.append(part.to_pandas())
    frame = pd.concat(pieces, ignore_index=True)
    frame = frame[frame.date.between(START, END)].sort_values(['code', 'date'])
    if frame.duplicated(['code', 'date']).any():
        raise ValueError('补充日线股票日重复')
    traded = frame.loc[frame.tradestatus.eq(1), BAR_COLUMNS].copy()
    if ((traded.date < traded.code.map({c: d[0] for c, d in missing.items()})) |
            (traded.date >= traded.code.map({c: d[1] for c, d in missing.items()}))).any():
        raise ValueError('补充日线超出上市区间')
    values = traded[BAR_COLUMNS[2:]].to_numpy()
    valid = (np.isfinite(values).all(axis=1) & (values > 0).all(axis=1)
             & (traded.low <= traded.open) & (traded.low <= traded.close)
             & (traded.high >= traded.open) & (traded.high >= traded.close))
    bars = traded.loc[valid].copy()
    bars['volume'] /= 100
    bars['code'] = bars.code.str.replace('.', '', regex=False)
    # 每只股以首个有效交易日为基点。除权当日的参考价是原始昨收。
    previous = bars.groupby('code', sort=False).close.shift()
    ratios = (previous / bars.preclose).fillna(1.)
    bars['adj'] = ratios.groupby(bars.code, sort=False).cumprod()
    output = root / 'extra_bars.csv.gz'
    temp = root / 'extra_bars.tmp.gz'
    bars.to_csv(temp, index=False, compression={'method': 'gzip', 'mtime': 0}, float_format='%.17g')
    temp.replace(output)
    retired = {c.replace('.', '') for c, (_, end) in missing.items() if end <= END}
    codes = set(bars.code)
    stats = dict(candidates=len(missing), codes=len(codes), rows=len(bars),
                 start=bars.date.min(), end=bars.date.max(), delisted=len(codes & retired),
                 delisted_rows=int(bars.code.isin(retired).sum()),
                 no_bars=sorted({c.replace('.', '') for c in missing} - codes),
                 suspended=len(frame) - len(traded), invalid=len(traded) - len(bars),
                 adjustments=int(ratios.ne(1.).sum()))
    (root / 'extra_bars.json').write_text(json.dumps(stats, indent=2), encoding='utf-8')
    return stats


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--extra-bars', action='store_true')
    print(extra_bars() if parser.parse_args().extra_bars else build())
