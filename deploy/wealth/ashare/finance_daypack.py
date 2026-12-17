"""只读核对三份通达信日包筛选结果；日包不参与补值。"""
import argparse
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_EVEN, ROUND_HALF_UP
import gzip
import hashlib
import json
from pathlib import Path
import re

import duckdb
import pandas as pd

from . import archive_identity, board, finance_sessions


_DATA = Path(__file__).resolve().parents[3]
_PROBES = _DATA / 'review/p0-1217'
_BARS = _DATA / 'research/long-audit/identity/daily_bs.parquet'
_OBSERVED = date(2026, 12, 17)
_SHA = {
    '2022-01-04': 'bf268ec2d2339174c1d3b62993cfc2d84e7c2598f9fbc4aaa8a12307953609d4',
    '2026-12-15': 'aa9991826c5b26ea55d7b0a0d9e9ce6aac253983a1f1e9c4b7c4f326d32237d5',
    '2026-12-16': 'ddcd90578f4b03a32ae0d07a5ab13ca9d3ef1dffc24f07e3adc138de9d0b0feb',
}
_REVISIONS = {
    '2026-12-15': 'cd1d109289e6a79bfa7e02b63be575dc0b5ef246d6316949051eae45c6af40ae',
    '2026-12-16': '2d75f6c9a7ee8e0558b2bf91857881f310976c65435b927d58e42311dc141f53',
}
_OHLC = ('open', 'high', 'low', 'close')
_FIELDS = (*_OHLC, 'volume_shares', 'amount_yuan')


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError('日包 JSON 重复键')
    return obj


def _extract(text, day):
    # gzip 需顺序解压；只反序列化选定日包，保留十进制原报及重复键检查。
    key = 'tdx' + day.replace('-', '')
    matches = list(re.finditer(r'"' + key + r'"\s*:\s*', text))
    if len(matches) != 1:
        raise ValueError(f'{key} 缺失或重复')
    pack, _ = json.JSONDecoder(object_pairs_hook=_unique, parse_float=Decimal).raw_decode(text, matches[0].end())
    if pack['status'] != 200 or pack['sha'] != _SHA[day] or not pack['rows']:
        raise ValueError(f'{key} 状态、摘要或行数不符')
    start = datetime.fromisoformat(pack['start'])
    if (start.utcoffset() != timedelta(hours=8) or start.date() != _OBSERVED
            or not 0 <= pack['seconds'] < 86400):
        raise ValueError(f'{key} 观察批次不符')
    for code, row in pack['rows'].items():
        if (not re.fullmatch(r'(sh|sz|bj)[0-9]{6}', code) or not isinstance(row, list) or len(row) != 6
                or not all(type(v) in (int, Decimal) and v >= 0 for v in row) or type(row[4]) is not int):
            raise ValueError(f'{key} {code} 代码或量价字段异常')
        op, high, low, close, shares, amount = row
        if shares and not (0 < low <= min(op, close) <= max(op, close) <= high and amount > 0):
            raise ValueError(f'{key} {code} 有量记录价额异常')
    return pack


def _paired(day):
    packs = {}
    for host in ('pc', 'hk'):
        path = _PROBES / f'{host}-probe.json.gz'
        if path.resolve(strict=True) != path:
            raise ValueError('拒绝链接探针')
        with gzip.open(path, 'rt', encoding='utf8') as f:
            packs[host] = _extract(f.read(), day)
    pc, hk = packs['pc'], packs['hk']
    for field in ('sha', 'size', 'records', 'rows'):
        if pc[field] != hk[field]:
            raise ValueError(f'{day} 两端 {field} 不一致')
    meta = {k: pc[k] for k in ('sha', 'size', 'records')}
    meta.update(day=day, date_basis='probe_key', source='tdx_g4day', available_at=None,
                probes={host: {k: p[k] for k in ('start', 'seconds', 'status')} for host, p in packs.items()},
                unique_rows=len(pc['rows']))
    return meta, {c: r for c, r in pc['rows'].items() if board.is_main(c)}


def lookup(day: str, code: str, *, as_of: str) -> dict | None:
    """按北京时间日终查事后旁证；未观察、无量、无此日或非主板均无结果。"""
    cutoff = date.fromisoformat(as_of)
    if date.fromisoformat(day) > cutoff or cutoff < _OBSERVED or day not in _SHA or not board.is_main(code):
        return None
    meta, rows = _paired(day)
    for probe in meta['probes'].values():
        # start 只有秒精度；跨日时不把未结束的观察计入前一天。
        end_bound = datetime.fromisoformat(probe['start']) + timedelta(seconds=float(probe['seconds']) + 1)
        if end_bound.date() > cutoff:
            return None
    if code not in rows or not rows[code][4]:
        return None
    return dict(meta, code=code, **dict(zip(_FIELDS, rows[code])))


def _reference(day):
    if day in _REVISIONS:
        revision = _REVISIONS[day]
        frame = finance_sessions.read_market(day, revision)
        frame = frame[['trade_date', 'code', *_OHLC, 'volume', 'amount']]
        source, scale = 'finance_sessions.read_market', 100
    else:
        if _BARS.resolve(strict=True) != _BARS:
            raise ValueError('拒绝链接长档')
        with _BARS.open('rb') as f:
            revision = hashlib.file_digest(f, 'sha256').hexdigest()
        if revision != archive_identity.RELEASE_SHA256:
            raise ValueError('长档摘要不符')
        with duckdb.connect(':memory:', config={'threads': '1', 'temp_directory': '', 'memory_limit': '256MB',
                            'autoload_known_extensions': 'false', 'autoinstall_known_extensions': 'false'}) as db:
            frame = db.execute('''SELECT date AS trade_date, code, open, high, low, close, volume, amount
                                  FROM read_parquet(?) WHERE date=?''', [str(_BARS), day]).df()
        if not frame.code.str.fullmatch(r'(sh|sz|bj)\.[0-9]{6}').all():
            raise ValueError('长档代码格式异常')
        frame['code'] = frame.code.str.replace('.', '', regex=False)
        source, scale = 'daily_bs.parquet', 1
    if (frame.empty or not frame.trade_date.isin([day]).all() or frame.code.isna().any()
            or not frame.code.is_unique or not frame.code.map(board.is_main).all()):
        raise ValueError(f'{day} 对照档日期或代码异常')
    rows, excluded = {}, []
    for _, code, *values in frame.itertuples(index=False, name=None):
        row = [None if pd.isna(v) else Decimal(str(v)) for v in values]
        if row[4] is None or row[4] <= 0:
            excluded.append(code)
            continue
        row[4] *= scale
        if row[4] != row[4].to_integral_value():
            raise ValueError(f'{day} {code} 无法换算整数股')
        rows[code] = row
    return dict(source=source, revision=revision, shares_per_unit=scale, excluded=sorted(excluded)), rows


def _rounding(day, code, field, tdx, ref):
    if field == 'volume_shares':
        if day in _REVISIONS:
            if Decimal(tdx).quantize(Decimal('1E2'), rounding=ROUND_HALF_UP) == ref:
                return 'tdx_to_100_half_up'
        elif ((tdx + 8) // 16) * 16 == ref:
            # 仅为这批差异的事后数值特征，不能推广到未出现差异的行。
            return 'tdx_to_16_half_up_pattern'
    elif field == 'amount_yuan':
        if day == '2022-01-04' and code.startswith('sh'):
            if ref.quantize(Decimal(1), rounding=ROUND_HALF_UP) == tdx:
                return 'reference_to_yuan_half_up'
        if day == '2026-12-16' and Decimal(tdx).quantize(Decimal(1), rounding=ROUND_HALF_EVEN) == ref:
            return 'tdx_to_yuan_half_even'
    return 'unexplained'


def _compare(day, main, ref):
    positive = {c: r for c, r in main.items() if r[4] > 0}
    paired = sorted(positive.keys() & ref.keys())
    summary = dict(main=len(main), positive=len(positive), zero=sorted(main.keys() - positive.keys()),
                   reference_positive=len(ref), paired=len(paired), only_tdx=sorted(positive.keys() - ref.keys()),
                   only_reference=sorted(ref.keys() - positive.keys()), fields={})
    for i, field in enumerate(_FIELDS):
        diffs, missing, rules = {}, [], {}
        largest = None
        for code in paired:
            a, b = positive[code][i], ref[code][i]
            if b is None or not b.is_finite() or b <= 0:
                missing.append(code)
            elif a != b:
                rule = _rounding(day, code, field, a, b)
                rules[rule] = rules.get(rule, 0) + 1
                diffs[code] = [a, b, rule]
                largest = max(largest or 0, abs(a - b))
        summary['fields'][field] = dict(equal=len(paired) - len(diffs) - len(missing), missing=missing,
                                        different=len(diffs), max_abs_diff=largest, rules=rules, differences=diffs)
    if day == '2022-01-04':
        summary['equal_but_not_multiple_of_16'] = sum(
            positive[c][4] == ref[c][4] and positive[c][4] % 16 != 0 for c in paired)
    summary['fractional_yuan'] = sum(r[5] % 1 != 0 for r in positive.values())
    summary['amount_outside_price_range'] = {
        c: max(low*n-amount, amount-high*n) for c, (_, high, low, _, n, amount) in positive.items()
        if not low*n <= amount <= high*n}
    return summary


def audit() -> dict:
    """事后核验；不把休市探针视作交易日当时可见的信息。"""
    result = {}
    for day in _SHA:
        meta, main = _paired(day)
        reference, ref = _reference(day)
        result[day] = dict(meta, reference=reference, comparison=_compare(day, main, ref))
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--query', nargs=3, metavar=('DAY', 'CODE', 'AS_OF'))
    args = parser.parse_args()
    if args.query:
        day, code, as_of = args.query
        report = lookup(day, code, as_of=as_of)
    else:
        report = audit()
    print(json.dumps(report, default=str, ensure_ascii=False, separators=(',', ':')))
