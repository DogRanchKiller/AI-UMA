"""14 日报告日线的事后精度核对。只追加独立证据，不回写原日线。"""
import csv
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from hashlib import file_digest
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb
import pandas as pd

from . import archive_identity, board, finance_bars


_TREE = Path(__file__).resolve().parents[1]
_DATA = _TREE.parents[2] / 'data'
_SEED = _DATA / 'raw/baostock_raw_v1'
_STUDY = _DATA.parent / archive_identity.ROOT / 'daily_bs.parquet'
_OUT = _TREE / 'data/precision-test'
DAYS = tuple('2026-' + day for day in (
    '11-16', '11-17', '11-18', '11-19', '11-20', '11-23', '11-24', '11-25',
    '11-26', '11-27', '11-30', '12-01', '12-02', '12-03'))
_OHLC = ('open', 'high', 'low', 'close')


def _reports():
    for day in DAYS:
        paths = list((finance_bars._STORE / day).glob('*.parquet'))
        if len(paths) != 1:
            raise ValueError(f'{day} 报告日线缺失或版本不唯一')
        revision = paths[0].stem
        frame = finance_bars.read_day(day, revision)
        if (frame.empty or not frame.code.is_unique or frame.isna().any().any()
                or not frame.code.map(board.is_main).all() or not frame.day.eq(day).all()
                or not frame.revision.eq(revision).all() or not frame.source.eq('bars.csv.gz').all()
                or not frame.price_basis.eq('unadjusted').all()):
            raise ValueError(f'{day} 报告键、版本或价格口径异常')
        yield from frame.to_dict('records')


def _research():
    if _STUDY.resolve(strict=True) != _STUDY:
        raise ValueError('拒绝经链接读研究档')
    with _STUDY.open('rb') as src:
        if file_digest(src, 'sha256').hexdigest() != archive_identity.RELEASE_SHA256:
            raise ValueError('研究档发布摘要不符')
    with duckdb.connect(':memory:', config={'threads': '1', 'temp_directory': '',
                         'memory_limit': '256MB', 'autoload_known_extensions': 'false',
                         'autoinstall_known_extensions': 'false'}) as db:
        rows = db.execute('''
            SELECT date, code, open, high, low, close, preclose, volume, amount, tradestatus
            FROM read_parquet(?) WHERE date IN (SELECT unnest(?))
        ''', [str(_STUDY), list(DAYS)]).fetchall()
    result = {}
    for day, symbol, *values in rows:
        code = symbol.replace('.', '')
        if not board.is_main(code):
            continue
        if symbol != code[:2] + '.' + code[2:] or (day, code) in result:
            raise ValueError(f'研究档代码异常或重复 {day} {symbol}')
        result[day, code] = dict(zip((*_OHLC, 'preclose', 'volume', 'amount', 'tradestatus'), values))
    return result


def _seed_rows(code):
    path = _SEED / f'{code}.csv'
    if path.resolve() != path:
        raise ValueError('拒绝经链接读逐股档')
    if not path.exists():
        return None
    # 起步档按日期升序；读到窗口前一条有成交记录，供首日折算昨收。
    with path.open('rb') as src:
        header = src.readline().decode('utf-8-sig').strip().split(',')
        start, size, span = src.tell(), path.stat().st_size, 4096
        while True:
            offset = max(start, size - span)
            src.seek(offset)
            if offset > start:
                src.readline()
            rows = list(csv.DictReader((line.decode('utf-8') for line in src), fieldnames=header))
            if offset == start or any(r['date'] < DAYS[0] and _positive(r['volume']) for r in rows):
                break
            span *= 2
    result, prior, last = {}, None, ''
    for row in rows:
        day = row['date']
        if day <= last or row['code'] != code:
            raise ValueError(f'逐股档日期乱序、重复或代码不符 {code} {day}')
        last = day
        if day in DAYS:
            result[day] = row, prior
        if _positive(row['volume']):
            prior = row
    return result


def _positive(value):
    try:
        number = Decimal(str(value))
    except InvalidOperation:
        return None
    return number if number.is_finite() and number > 0 else None


def _implied(close, prior_adj, adj):
    if close and prior_adj and adj:
        return round(close * prior_adj / adj, 2)


def _match(value, reported, digits):
    if not value:
        return 'invalid'
    if value == reported:
        return 'equal'
    # 重放历史浮点 %g 写出；绝不以百分比误差或“差不多一手”放行。
    if Decimal(format(float(value), f'.{digits}g')) == reported:
        return f'sig{digits}'
    return 'conflict'


def _compare(bar, prior, seeds, study):
    day, code = bar['day'], bar['code']
    seed, prev = (seeds or {}).get(day, (None, None))
    issues = []
    lots, amount, adj = (_positive(bar[k]) for k in ('volume_lots', 'amount_yuan', 'bars_adj'))
    prices = [_positive(bar[k]) for k in _OHLC]
    pre = _positive(bar['preclose'])
    if not all([lots, amount, adj, pre, *prices]) or lots * 100 != bar['volume_shares']:
        raise ValueError(f'报告量价或因子无效 {day} {code}')
    prior = prior or {}
    implied = _implied(_positive(prior.get('close')), _positive(prior.get('bars_adj')), adj)
    if prior and implied != pre:
        issues.append('bars_chain')
    result = dict(bar, bars_prior_day=prior.get('day'), bars_prior_close=prior.get('close'),
                  bars_prior_adj=prior.get('bars_adj'), bars_implied_preclose=implied,
                  csv_gap=None if seed else ('missing_file' if seeds is None else 'missing_day'),
                  study_gap=study is None, study_sha256=archive_identity.RELEASE_SHA256,
                  available_at=None)
    if seed:
        prev = prev or {}
        factor = _positive(seed['adj_factor'])
        csv_pre = _implied(_positive(prev.get('close')), _positive(prev.get('adj_factor')), factor)
        adj_check = _match(factor, adj, 6)
        result.update(csv_path=f'raw/baostock_raw_v1/{code}.csv', csv_source=seed.get('source'),
                      csv_adj_factor=seed['adj_factor'], csv_adj_check=adj_check,
                      csv_prior_day=prev.get('date'), csv_prior_close=prev.get('close'),
                      csv_prior_adj=prev.get('adj_factor'), csv_implied_preclose=csv_pre)
        if seed.get('source', 'baostock') != 'baostock':
            issues.append('csv_source')
        if adj_check not in ('equal', 'sig6'):
            issues.append('csv_adj')
        if csv_pre != pre:
            issues.append('csv_preclose' if csv_pre else 'csv_no_anchor')
    if study:
        result.update(study_path='research/long-audit/identity/daily_bs.parquet',
                      study_preclose=study['preclose'], study_tradestatus=study['tradestatus'])
        if study['tradestatus'] != 1:
            issues.append('study_not_traded')
        if _positive(study['preclose']) != pre:
            issues.append('study_preclose')
        if not seed and not prior:
            issues.append('bars_no_anchor')
    candidates = {}
    # 两档重叠时，研究档逐值核原档；6 位报告不能再要求按 8 位写出。
    digits = 6 if seed else 8
    for name, raw in [('csv', seed), ('study', study)]:
        if not raw:
            continue
        for k, price in zip(_OHLC, prices):
            result[f'{name}_{k}'] = raw[k]
            if _positive(raw[k]) != price:
                issues.append(f'{name}_{k}')
        volume, yuan = _positive(raw['volume']), _positive(raw['amount'])
        result['csv_volume_lots' if name == 'csv' else 'study_volume_shares'] = raw['volume']
        result[f'{name}_amount_yuan'] = raw['amount']
        if not volume or not yuan:
            issues.append(f'{name}_invalid')
            continue
        shares = volume * 100 if name == 'csv' else volume
        fen = yuan * 100
        if shares != shares.to_integral_value() or fen != fen.to_integral_value():
            issues.append(f'{name}_units')
        if not prices[2] * shares <= yuan <= prices[1] * shares:
            issues.append(f'{name}_vwap')
        v = _match(shares / 100, lots, digits)
        a = _match(yuan, amount, digits)
        if v == 'conflict' and (shares / 100).quantize(Decimal(1), ROUND_HALF_UP) == lots:
            v = 'whole_lot_only'
        result[f'{name}_volume_check'] = v
        result[f'{name}_amount_check'] = a
        candidates[name] = shares, fen
        if name == 'csv' or not seed:
            if v in ('conflict', 'whole_lot_only'):
                issues.append(f'{name}_volume' if v == 'conflict' else f'{name}_{v}')
            if a == 'conflict':
                issues.append(f'{name}_amount')
    if seed and study and candidates.get('csv') != candidates.get('study'):
        issues.append('sources_disagree')
    if not seed and not study:
        issues.append('no_original')
    source = 'csv' if seed else 'study'
    shares, fen = candidates[source] if not issues else (None, None)
    return dict(result, issues='|'.join(issues), verified_by=None if issues else source,
                exact_shares=int(shares) if shares else None, exact_fen=int(fen) if fen else None)


def audit() -> pd.DataFrame:
    """返回每个原报告键一行；精确列只能成对使用，缺失或冲突不填。"""
    research = _research()
    reports = sorted(_reports(), key=lambda r: (r['code'], r['day']))
    rows, prior = [], None
    for bar in reports:
        if prior is None or prior['code'] != bar['code']:
            prior = None
            seeds = _seed_rows(bar['code'])
        rows.append(_compare(bar, prior, seeds, research.get((bar['day'], bar['code']))))
        prior = bar
    frame = pd.DataFrame(rows)
    for k in ('exact_shares', 'exact_fen'):
        frame[k] = pd.array([r[k] for r in rows], dtype='Int64')
    return frame


def save(frame: pd.DataFrame) -> Path:
    """内容寻址的补充表，只写本树 precision-test。"""
    if _OUT.resolve() != _OUT:
        raise ValueError('拒绝经链接写入')
    _OUT.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=_OUT) as tmp:
        part = Path(tmp) / 'precision.parquet'
        frame.to_parquet(part, engine='pyarrow', compression='zstd', index=False)
        with part.open('rb') as src:
            digest = file_digest(src, 'sha256').hexdigest()
        dest = _OUT / f'{digest}.parquet'
        if not dest.exists():
            os.link(part, dest)
    return dest


if __name__ == '__main__':
    frame = audit()
    print(save(frame))
    print(pd.crosstab(frame.day, frame.verified_by.fillna('unresolved'), margins=True))
    print(frame.loc[frame.issues.ne(''), 'issues'].value_counts().to_string())
