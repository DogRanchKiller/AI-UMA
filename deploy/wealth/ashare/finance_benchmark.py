"""中证指数和 ETF 离线原档：按交易日、代码和口径检索，复核长期研究。"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from datetime import date
from pathlib import Path

import pandas as pd

from . import allocation, long_audit


ETF_FIELDS = ['open', 'close', 'high', 'low', 'volume_raw']
ETF_START = {'sh510300': '2014-01-02', 'sh510880': '2014-01-02', 'sh515180': '2019-12-20'}
BASES = {'price': '价格指数（点）', 'tri': '全收益指数（点）',
         'raw': '不复权（元/份）', 'hfq': '后复权（折算元/份）'}


def _positive(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) and n > 0 else None


class Benchmarks:
    """as_of 为日终上限，适用于这批事后归档的行情，不代表当时已发布。"""

    def __init__(self, root: Path, as_of: str):
        self.as_of = date.fromisoformat(as_of).isoformat()
        self.cutoff = min(self.as_of, long_audit.END)
        self.issues = []
        if self.as_of > long_audit.END:
            self.issues.append(f'研究原档仅至 {long_audit.END}，此后交易日历及行情未知')
        self.verified = {}
        self._frames = {}
        hashes = {}
        manifest = root / 'sha256.txt'
        if manifest.is_file():
            for line in manifest.read_text(encoding='utf8').splitlines():
                digest, name = line.split()
                if name in hashes:
                    raise ValueError(f'重复清单项：{name}')
                hashes[name] = digest

        def rows(name):
            path = root / name
            if not path.is_file():
                self.issues.append(f'{name} 缺档')
                return []
            raw = path.read_bytes()
            digest = hashlib.sha256(raw).hexdigest()
            if digest != hashes.get(name):
                self.issues.append(f'{name} 缺少或不符 SHA-256')
                return []
            self.verified[name] = digest
            return json.loads(raw)

        for code in ('000001', *long_audit.INDEX):
            values = {}
            for row in rows(f'{code}.json'):
                day = date.fromisoformat(row['tradeDate'])
                key = day.isoformat()
                if key > self.cutoff:
                    continue
                if code == '000001' and (day.weekday() >= 5 or not _positive(row.get('tradingVol'))):
                    continue
                if row.get('indexCode') != code or key in values:
                    self.issues.append(f'{code} {day} 指数代码错配或重复日期')
                    if code == '000001' and row.get('indexCode') != code:
                        continue
                    values[key] = None
                else:
                    values[key] = _positive(row.get('close'))
            series = pd.Series(list(values.values()), index=pd.to_datetime(list(values)), dtype=float).sort_index()
            if code == '000001':
                self.calendar = series.index
            basis = 'price' if code == '000001' else 'tri'
            self._frames[code, basis] = series.reindex(self.calendar).to_frame('close')

        for code, first in ETF_START.items():
            for basis in ('raw', 'hfq'):
                if basis == 'hfq' and code not in long_audit.FUNDS:
                    continue
                values = {}
                prefix = code if basis == 'raw' else code + '-hfq'
                year = int(first[:4])
                while year <= int(self.cutoff[:4]):
                    next_year = year + (1 if year == 2019 else 2)
                    name = f'{prefix}-{year}.json'
                    for row in rows(name):
                        day = date.fromisoformat(row[0])
                        key = day.isoformat()
                        if key > self.cutoff:
                            continue
                        if not year <= day.year < next_year or key < first:
                            self.issues.append(f'{name} {day} 分片错配')
                            continue
                        quote = tuple(map(_positive, row[1:6]))
                        if key in values or len(quote) != 5 or None in quote or not (
                                quote[3] <= min(quote[:2]) <= max(quote[:2]) <= quote[2]):
                            self.issues.append(f'{name} {day} 重复或无效行情')
                            quote = (None,) * 5
                        values[key] = quote
                    year = next_year
                frame = pd.DataFrame(list(values.values()), columns=ETF_FIELDS,
                                     index=pd.to_datetime(list(values)), dtype=float)
                self._frames[code, basis] = frame.reindex(self.calendar)

    def history(self, code: str, basis: str, start: str, end: str | None = None) -> pd.DataFrame:
        """闭区间，超出截止日的部分截断。只对齐日历，不跨日、跨口径回填。"""
        start = date.fromisoformat(start).isoformat()
        stop = min(date.fromisoformat(end).isoformat(), self.as_of) if end else self.as_of
        if (code, basis) not in self._frames:
            if code not in (*ETF_START, *long_audit.INDEX, '000001') or basis not in BASES:
                raise ValueError(f'未知代码或口径：{code} {basis}')
            fields = ETF_FIELDS if code in ETF_START else ['close']
            return pd.DataFrame(index=self.calendar, columns=fields, dtype=float).loc[start:stop]
        return self._frames[code, basis].loc[start:stop].copy()

    def close(self, code: str, basis: str, day: str) -> float | None:
        frame = self.history(code, basis, day, day)
        return None if frame.empty or pd.isna(frame.iloc[0].close) else float(frame.iloc[0].close)

    def dividends(self, code: str) -> list[tuple]:
        """项目研究采用的现金分红：登记、除息、已到约定发放日、每份元。"""
        events = list(long_audit.EARLY[code])
        for fund in allocation.build(self.cutoff)['funds']:
            if fund['code'] == code:
                events.extend(fund['dividends'])
        return [(record, ex, pay if pay <= self.cutoff else None, amount)
                for record, ex, pay, amount in events if ex <= self.cutoff]

    def coverage(self):
        result = {}
        for (code, basis), frame in self._frames.items():
            close = frame.loc[ETF_START.get(code, '2005-01-04'):, 'close']
            valid = close.dropna()
            gaps = len(close)-len(valid) if '000001.json' in self.verified else None
            result[f'{code}:{basis}'] = dict(unit=BASES[basis], rows=len(valid), gaps=gaps,
                                            first=str(valid.index[0].date()) if len(valid) else None,
                                            last=str(valid.index[-1].date()) if len(valid) else None)
        return result


def compare(data: Benchmarks, legacy: tuple) -> dict:
    """同一完整原档两条读取路径，比较 long_audit.load 的输入与 signals 的输出。"""
    if data.as_of != long_audit.END or data.issues or any(r['gaps'] for r in data.coverage().values()):
        raise ValueError('只可用完整且截止日一致的原档核对')
    old_tri, old_open, old_close, payouts, old_extra, dist = legacy
    tri = pd.DataFrame({name: data.history(code, 'tri', '2005-01-04').close
                        for code, name in long_audit.INDEX.items()})
    pd.testing.assert_frame_equal(tri, old_tri, check_exact=True)
    for field, expected in [('open', old_open), ('close', old_close)]:
        actual = pd.DataFrame({code: data.history(code, 'raw', ETF_START[code])[field]
                               for code in long_audit.FUNDS})
        pd.testing.assert_frame_equal(actual, expected, check_exact=True)
    extra = data.history('sh515180', 'raw', '2019-12-31')[['open', 'close']]
    extra.columns = [0, 1]
    pd.testing.assert_frame_equal(extra, old_extra, check_exact=True)
    for code in long_audit.FUNDS:
        raw = data.history(code, 'raw', ETF_START[code])
        hfq = data.history(code, 'hfq', ETF_START[code])
        pd.testing.assert_series_equal(raw.volume_raw, hfq.volume_raw, check_exact=True)
    events = 0
    for code in ETF_START:
        source, pos = (payouts, long_audit.FUNDS.index(code)) if code in long_audit.FUNDS else (dist, 0)
        old = [(str(day.date()), str(pay.date()), amount) for day, items in source.items()
               for k, pay, amount in items if k == pos]
        current = [(ex, pay, amount) for _, ex, pay, amount in data.dividends(code)]
        if sorted(current) != sorted(old):
            raise ValueError(f'{code} 分红错配')
        events += len(current)
    old_rules, new_rules = long_audit.signals(old_tri), long_audit.signals(tri)
    for name, weights in new_rules.items():
        # 末月未完，只核对已有后续月份作证的月末。
        pd.testing.assert_frame_equal(weights.iloc[:-1], old_rules[name].iloc[:-1], check_exact=True)
    return dict(index_days=len(tri), etf_days=len(old_open), extra_days=len(extra), dividends=events,
                rules=len(new_rules), complete_months=len(new_rules['各半']) - 1)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('root', type=Path)
    parser.add_argument('--as-of', required=True)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='同批次复核长期研究，仅完整原档')
    mode.add_argument('--query', nargs=3, metavar=('CODE', 'BASIS', 'START'))
    args = parser.parse_args()
    data = Benchmarks(args.root, args.as_of)
    result = dict(as_of=data.as_of, verified=len(data.verified), issues=data.issues, coverage=data.coverage())
    if args.check:
        if data.as_of != long_audit.END or data.issues:
            parser.error(f'核对需要截至 {long_audit.END} 的完整原档：{data.issues}')
        long_audit.ROOT = args.root
        result['manifest_sha256'] = hashlib.sha256((args.root / 'sha256.txt').read_bytes()).hexdigest()
        result['comparison'] = compare(data, long_audit.load())
    elif args.query:
        frame = data.history(*args.query)
        frame.index = frame.index.strftime('%Y-%m-%d')
        result['rows'] = json.loads(frame.to_json(orient='index'))
    print(json.dumps(result, ensure_ascii=False, indent=2))
