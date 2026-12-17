"""12-16 历史分类与简报趋势的隔离对照。只返回汇总，不保存个股名单。"""
from datetime import date, timedelta
import gzip
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

from . import board, brief, exchange_calendar, finance_industry, finance_sessions, horizons


_TREE = Path(__file__).resolve().parents[1]
_ROOT_DATA = _TREE.parents[1]
_DAY = '2026-12-16'
_BARS = '71a25e51dc9fbaaf175b491e59abe3dc906eeb52adfb8655a029edeae581cac3'
_PRECISION = '55b65f8dce9a26ca3a615e08314b7cea9d983d1d2a47c2bdba546a14d97e0493'
_MARKET = '2d75f6c9a7ee8e0558b2bf91857881f310976c65435b927d58e42311dc141f53'
_INDUSTRY = 'e23082a1ce4fa260dddb051ac622e418a853a35c74cf116ca5627df1552f7525'
_METRICS = ('ma20', 'ma60', 'peer20', 'n20')


def _checked(path, digest):
    if path.resolve() != path:
        raise ValueError('拒绝链接文件')
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError(f'{path.name} 与锁定版本不符')
    return raw


def _preclose_evidence(days):
    raw = _checked(_TREE / 'data/precision-test' / f'{_PRECISION}.parquet', _PRECISION)
    data = pd.read_parquet(BytesIO(raw), columns=['day', 'code', 'preclose', 'study_preclose'])
    paired = data.loc[data.day.isin(days)].dropna(subset=['preclose', 'study_preclose'])
    conflicts = paired.loc[paired.preclose.ne(paired.study_preclose)]
    covered = sorted(paired.day.unique())
    return set(conflicts.code), dict(days=covered, sessions=len(covered), uncovered_sessions=len(days) - len(covered),
                                     paired_rows=len(paired), conflict_rows=len(conflicts))


def _history():
    days = []
    cursor = date.fromisoformat(_DAY)
    while len(days) < 60:
        if exchange_calendar.is_session(cursor):
            days.append(str(cursor))
        cursor -= timedelta(days=1)
    days.reverse()
    wanted = {d.encode() for d in days}
    raw = _checked(_TREE / 'data/reader-test' / _DAY / 'bars.csv.gz', _BARS)
    with gzip.GzipFile(fileobj=BytesIO(raw)) as stream:
        window = BytesIO(stream.readline() + b''.join(line for line in stream if line[:10] in wanted))
    bars = pd.read_csv(window, dtype={'code': str, 'date': str}, float_precision='round_trip',
                       usecols=['date', 'code', *horizons.FIELDS])
    return bars, days


def _measure(market, bars, days, mapping, excluded):
    if not market.trade_date.isin([days[-1]]).all() or not market.code.is_unique:
        raise ValueError('快照日期或代码不符')
    valid = (market.code.fillna('').map(board.is_main) & market.name.fillna('').map(board.tradable_name)
             & market.close.gt(0) & market.volume.gt(0) & np.isfinite(market.pct))
    live = market.loc[valid & ~market.code.isin(excluded), ['code', 'name', 'pct', 'close']]
    live = live.set_index('code').sort_index()
    live['industry'] = live.index.map(mapping).fillna('')
    codes = live.index.tolist()
    if not codes:
        raise ValueError('无可核快照')
    # 对齐 horizons.build 的格点与校验；不进入会加载其他历史档的 _older 分支。
    frame = bars.loc[~bars.duplicated(['date', 'code'], keep=False)].set_index(['date', 'code'])
    keys = pd.MultiIndex.from_product([days, codes])
    grid = frame[horizons.FIELDS].reindex(keys).to_numpy(float, copy=True)
    grid = grid.reshape(len(days), len(codes), -1).transpose(2, 0, 1)
    grid[~np.isfinite(grid) | (grid <= 0)] = np.nan
    grid[5][~np.isfinite(grid[3]) | ~np.isfinite(grid[4])] = np.nan
    mismatch = ~np.isclose(grid[3, -1], live.close, atol=.0001, rtol=0)
    grid[5, -1, mismatch] = np.nan
    grid[3, -1, mismatch] = np.nan
    rows = live[['name', 'industry', 'pct', 'close']].T.to_dict('list')
    metrics, _, _ = horizons._measure(grid, len(days)-1, codes, dict(rows=rows, lists={}, complete=False),
                                      {}, days, None, set())
    return live.assign(**{key: metrics[key] for key in _METRICS})


def _brief(frame):
    fields = ['name', 'industry', 'close', 'ma20', 'ma60', 'peer20']
    stocks = frame[fields].astype(object).where(frame[fields].notna(), None).to_dict('index')
    packet = json.dumps(dict(day=_DAY, stocks=stocks), ensure_ascii=False, allow_nan=False)
    page = '<script type="application/json" id="stock-data">' + packet + '</script>'
    # 只把竞价目录指向隔离树内不存在的位置，简报仍走原始函数链。
    empty = _TREE / 'data/trend-test/no-daily'
    if empty.exists() or empty.resolve() != empty:
        raise ValueError('竞价隔离目录必须不存在')
    with patch.object(brief.paths, 'DAILY', empty):
        result = brief.build(_DAY, [], {}, page)
    return result['cover']['trend'], result['groups']['trend']


def _different(left, right):
    return int((~(left.eq(right) | (left.isna() & right.isna()))).sum())


def compare():
    bars, days = _history()
    excluded, evidence = _preclose_evidence(days)
    _, meta = finance_sessions._manifest(_DAY, _MARKET)
    digest = meta['identity']['inputs']['market.csv']
    raw = _checked(_ROOT_DATA / 'daily' / _DAY / 'market.csv', digest)
    old = pd.read_csv(BytesIO(raw), dtype={'code': str}, float_precision='round_trip')
    new = finance_sessions.read_market(_DAY, _MARKET)
    snapshot = finance_industry.read_industry(_DAY, _INDUSTRY, 'bao')
    if snapshot['status'] != 'ok':
        raise ValueError('行业截面不可用')
    mapping = snapshot['codes']
    csv = _measure(old, bars, days, mapping, excluded)
    parquet = _measure(new, bars, days, mapping, excluded)
    if not csv.index.equals(parquet.index):
        raise ValueError('两路可比代码集合不一致')
    old_count, old_groups = _brief(csv)
    new_count, new_groups = _brief(parquet)
    # 只量化旧同行分母的影响，不把未排除冲突的结果传给简报。
    baseline = _measure(new, bars, days, mapping, set())
    prior = baseline.loc[parquet.index]
    changed = prior.n20.ne(parquet.n20)
    return {
        'day': _DAY, 'bars_sha256': _BARS, 'precision_sha256': _PRECISION, 'market_sha256': digest,
        'preclose_evidence': evidence,
        'session_revision': _MARKET, 'industry_revision': _INDUSTRY, 'industry_stamp': snapshot['stamp'],
        'first_day': days[0], 'sessions': len(days), 'bar_rows': len(bars),
        'eligible': len(baseline), 'excluded': len(baseline) - len(parquet), 'remaining': len(parquet),
        'industry_missing': int(parquet.industry.eq('').sum()),
        'valid': {key: int(parquet[key].notna().sum()) for key in _METRICS[:3]},
        'affected_industries': int(parquet.loc[changed, 'industry'].nunique()),
        'peer_count_changed': int(changed.sum()),
        'peer20_changed': _different(prior.peer20, parquet.peer20),
        'lost_peer20': int((prior.peer20.notna() & parquet.peer20.isna()).sum()),
        'comparable': {'csv': old_count, 'parquet': new_count},
        'trend_groups': len(new_groups), 'trend_rows': sum(len(group['rows']) for group in new_groups),
        'differences': {key: _different(csv[key], parquet[key]) for key in ('industry', *_METRICS)},
        'groups_equal': old_groups == new_groups,
    }


if __name__ == '__main__':
    result = compare()
    print(json.dumps(result, ensure_ascii=False))
    if (any(result['differences'].values()) or not result['groups_equal']
            or len(set(result['comparable'].values())) != 1):
        raise SystemExit(1)
    path = _TREE / 'data/trend-test/summary.json'
    if path.resolve() != path:
        raise ValueError('拒绝链接输出')
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(result, indent=2), encoding='utf-8')
