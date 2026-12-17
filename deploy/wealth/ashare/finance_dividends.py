"""只读通达信历史现金除息，提供昨收差异的事后旁证。"""
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
import gzip
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import board, dividend_archive, exchange_calendar, quality_study


_TREE = Path(__file__).resolve().parents[1]
_ROOT = _TREE.parents[2] / 'data/research/factor-study/dividends'
_PRECISION = _TREE / 'data/precision-test'
_OUT = _TREE / 'data/dividend-test'
_UNIT = 'CNY/share before tax'
_CSV_SHA = '592db90447e7fc79eec20ae788631f89b0886b835298f1e9522b272e9b93c8cc'


def _read(path):
    if path.resolve(strict=True) != path:
        raise ValueError('拒绝经链接读档')
    return path.read_bytes()


def _load():
    meta = json.loads(_read(_ROOT / 'coverage.json'))
    raw = gzip.decompress(_read(_ROOT / 'events.csv.gz'))
    if sha256(raw).hexdigest() != _CSV_SHA or meta['sha256_csv'] != _CSV_SHA:
        raise ValueError('分红 CSV 原文摘要不符')
    if (meta['unit'] != _UNIT or meta['missing'] != 'unknown' or
            (meta['start'], meta['end']) != (dividend_archive.START, dividend_archive.END)):
        raise ValueError('分红单位、缺失口径或覆盖区间不符')
    data = pd.read_csv(BytesIO(raw), dtype=str, keep_default_na=False)
    if list(data) != ['code', 'ex_date', 'cash'] or not data.code.str.fullmatch(
            r'(?:sh|sz|bj)[0-9]{6}').all() or data.duplicated(['code', 'ex_date']).any():
        raise ValueError('分红字段、代码异常或股票日重复')
    for day in data.ex_date.unique():
        parsed = date.fromisoformat(day)
        if (parsed.isoformat() != day or not meta['start'] <= day <= meta['end']
                or exchange_calendar.is_session(parsed) is False):
            raise ValueError(f'除息日异常 {day}')
    if (len(data), data.code.nunique(), data.ex_date.min(), data.ex_date.max()) != (
            meta['events'], meta['codes'], meta['first'], meta['last']):
        raise ValueError('分红档记录数或起止日期不符')
    data['cash_text'] = data.cash
    data['cash'] = data.cash.astype(float)
    if not (np.isfinite(data.cash) & data.cash.gt(0)).all():
        raise ValueError('每股税前现金须为有限正数')
    data.attrs.update(unit=_UNIT, missing='unknown', sha256_csv=_CSV_SHA,
                      source='通达信 gbbq 类别 1', available_at=None)
    return data


def events(code=None, start=dividend_archive.START, end=dividend_archive.END):
    """查主板闭区间内已观察到的除息记录；空表表示未知。cash 已是税前元/股。"""
    if code is not None and not board.is_main(code):
        raise ValueError('请用项目主板代码，如 sh600000')
    if (any(date.fromisoformat(d).isoformat() != d for d in (start, end)) or
            not dividend_archive.START <= start <= end <= dividend_archive.END):
        raise ValueError('查询日期无效或超出除息档覆盖范围')
    data = _load()
    selected = data.code.map(board.is_main) if code is None else data.code.eq(code)
    return data.loc[selected & data.ex_date.between(start, end)].reset_index(drop=True)


def _bars():
    files = list(_PRECISION.glob('*.parquet'))
    if len(files) != 1:
        raise ValueError('精度表缺失或版本不唯一')
    path, = files
    raw = _read(path)
    if sha256(raw).hexdigest() != path.stem:
        raise ValueError('精度表摘要不符')
    data = pd.read_parquet(BytesIO(raw), columns=[
        'day', 'code', 'revision', 'close', 'bars_prior_day', 'bars_prior_close',
        'preclose', 'study_preclose', 'price_basis', 'issues'])
    if (data.duplicated(['day', 'code']).any() or not data.code.map(board.is_main).all()
            or not data.price_basis.eq('unadjusted').all()):
        raise ValueError('精度表主键、主板范围或价格口径异常')
    data.attrs['sha256'] = path.stem
    return data


def _explain(bars, payouts):
    diff = bars.loc[bars.study_preclose.notna() & bars.preclose.notna()
                    & bars.study_preclose.ne(bars.preclose)]
    evidence = diff.merge(payouts, left_on=['code', 'day'], right_on=['code', 'ex_date'],
                          how='left', validate='one_to_one').sort_values(['day', 'code'])
    implied, matches_study, matches_report = [], [], []
    for r in evidence.itertuples():
        if (pd.isna(r.cash_text) or pd.isna(r.bars_prior_day) or r.bars_prior_day >= r.day
                or pd.isna(r.bars_prior_close)):
            implied.append(None)
            matches_study.append(None)
            matches_report.append(None)
            continue
        # 只试算现金，不假定同日没有送转、配股或差异化分红。
        price = (Decimal(str(r.bars_prior_close)) - Decimal(r.cash_text)).quantize(
            Decimal('0.01'), rounding=ROUND_HALF_UP)
        implied.append(str(price))
        matches_study.append(price == Decimal(str(r.study_preclose)))
        matches_report.append(price == Decimal(str(r.preclose)))
    return evidence.assign(cash_implied_preclose=implied,
                           matches_study=pd.array(matches_study, dtype='boolean'),
                           matches_report=pd.array(matches_report, dtype='boolean'))


def conflicts():
    """保留两边昨收、前次收盘、除息原文和现金试算；缺少旁证时匹配结果为空。"""
    return _explain(_bars(), events())


def _compare_yield(bars, payouts, original):
    signals = bars.rename(columns={'day': 'date', 'close': 'price'}).set_index(
        ['date', 'code'])[['price']].sort_index()
    reference = quality_study.yield_ttm(signals, original).reindex(signals.index)
    actual = quality_study.yield_ttm(signals, payouts).reindex(signals.index)
    # 独立逐日截窗复算，不复用消费者的累计金额差分逻辑。
    direct = []
    for day, rows in signals.groupby(level='date'):
        lower = (pd.Timestamp(day) - pd.Timedelta(days=365)).date().isoformat()
        window = payouts.loc[payouts.ex_date.between(lower, day, inclusive='right')]
        cash = window.groupby('code').cash.sum()
        direct.append(rows.index.get_level_values('code').map(cash).to_numpy() / rows.price.to_numpy())
    expected = np.concatenate(direct)
    equal = actual.eq(reference) | (actual.isna() & reference.isna())
    return dict(rows=len(signals), observed=int(actual.notna().sum()), unknown=int(actual.isna().sum()),
                consumer_differences=int((~equal).sum()),
                window_differences=int((~np.isclose(actual, expected, rtol=0, atol=1e-12, equal_nan=True)).sum()),
                max_abs_error=float((actual - expected).abs().max()) if actual.notna().any() else None)


def audit():
    bars = _bars()
    payouts = events()
    original = pd.read_csv(_ROOT / 'events.csv.gz')
    evidence = _explain(bars, payouts)
    return dict(sha256_csv=_CSV_SHA, precision_sha256=bars.attrs['sha256'], unit=_UNIT,
                missing='unknown', available_at=None, events=len(payouts), codes=payouts.code.nunique(),
                first=payouts.ex_date.min(), last=payouts.ex_date.max(), conflicts=len(evidence),
                cash_events=int(evidence.cash.notna().sum()), matches_study=int(evidence.matches_study.sum()),
                matches_report=int(evidence.matches_report.sum()),
                yield_ttm=_compare_yield(bars, payouts, original),
                evidence=json.loads(evidence.to_json(orient='records', double_precision=15)))


if __name__ == '__main__':
    result = audit()
    if _OUT.resolve() != _OUT:
        raise ValueError('拒绝经链接写入')
    _OUT.mkdir(exist_ok=True)
    content = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False).encode()
    output = _OUT / f'{sha256(content).hexdigest()}.json'
    if not output.exists():
        with output.open('xb') as out:
            out.write(content)
    print(output)
    print({k: v for k, v in result.items() if k != 'evidence'})
