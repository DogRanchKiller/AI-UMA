"""单股原价时间线：多年档为主，截点之后仅取指定版本的当日快照。"""
import argparse
import json
import re
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from . import exchange_calendar, finance_long, finance_reader


_TREE = Path(__file__).resolve().parents[1]
_VERSIONS = _TREE / 'data/reader-test/versions.json'
_RECENT, _CUTOFF, _END = '2026-11-16', finance_long.END, '2026-12-16'
_PRICES = ['open', 'high', 'low', 'close', 'preclose']
_VALUES = [*_PRICES, 'volume', 'volume_shares', 'amount']


def _overlap(old, recent, days):
    checks = []
    for day in days:
        left = old.loc[day] if day in old.index else None
        right = recent.loc[day] if day in recent.index else None
        record = {'date': day, 'archive': left is not None, 'recent': right is not None}
        if right is not None:
            record.update(layer=right.layer, revision=right.revision, amount_precision=right.amount_precision)
        if left is not None and right is not None:
            record['delta'] = {k: None if pd.isna(left[k]) or pd.isna(right[k]) else float(right[k] - left[k])
                               for k in _VALUES}
            record['archive_st'] = int(left.isST)
            record['archive_trade'] = int(left.tradestatus)
            record['st_match'] = None if pd.isna(right.isST) else bool(right.isST == left.isST)
            record['trade_match'] = None  # 近期表没有交易状态字段，存在报价不等于状态一致。
        checks.append(record)
    return checks


def timeline(code, start='2018-01-01', end=_END):
    """返回单股交易日网格，attrs['overlap'] 为逐日对照。无记录不是停牌。"""
    match = re.fullmatch(r'(sh|sz|bj)\.?([0-9]{6})', code.lower())
    if (not match or date.fromisoformat(start).isoformat() != start or date.fromisoformat(end).isoformat() != end
            or not '2018-01-01' <= start <= end <= _END):
        raise ValueError('请指定交易所、六位代码及 2018-01-01 至 2026-12-16 内的有序日期区间')
    code = ''.join(match.groups())
    old, recent = pd.DataFrame(), pd.DataFrame()
    days, checks, hashes, missing_pins = [], [], {}, {}
    bounds = None
    if start <= _CUTOFF:
        bounds = finance_long.verified_listing().get(code[:2] + '.' + code[2:])
        old = finance_long.history(code, start, min(_CUTOFF, end), verified_calendar=True).set_index('date')
        if not old.index.is_unique or not old.identity_ok.all():
            raise ValueError('多年档股票日重复或身份不符')
        days = old.attrs['sessions'].copy()
        hashes = old.attrs['sha256']
        old = old.assign(layer='archive', source='daily_bs.parquet', revision=hashes['bars'],
                         source_day=old.index, price_basis='unadjusted', amount_precision='archive_as_recorded',
                         status=np.where(old.tradestatus.eq(0), 'suspended', 'traded'))

    first, last = date.fromisoformat(max(start, _RECENT)), date.fromisoformat(end)
    sessions = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)
                if exchange_calendar.is_session(first + timedelta(days=i))]
    if sessions:
        if _TREE.parts[-3:] != ('data', 'wt', 'finance-1217') or _VERSIONS.resolve(strict=True) != _VERSIONS:
            raise ValueError('仅允许独立树固定版本清单')
        frame = finance_reader.read_range(sessions[0], sessions[-1], _VERSIONS)
        recent = frame.loc[frame.code.eq(code)].set_index('date')
        if not recent.index.is_unique or set(frame.date.unique()) != set(sessions):
            raise ValueError('近期股票日重复或日档覆盖不符')
        if not np.allclose(recent.volume * 100, recent.volume_shares.to_numpy(dtype=float, na_value=np.nan),
                           rtol=0, atol=1e-5, equal_nan=True):
            raise ValueError('近期成交量股手口径不符')
        overlap = [d for d in sessions if d <= _CUTOFF]
        if not set(overlap).issubset(days):
            raise ValueError('多年档缺重叠交易日')
        checks = _overlap(old, recent, overlap)
        tail = frame.loc[frame.date.gt(_CUTOFF)]
        if not tail.layer.eq('market').all():
            raise ValueError('多年档之后只接受已核验日期的日快照')
        recent = recent.loc[recent.index > _CUTOFF].assign(status='snapshot')
        missing_pins = {d: version for d, version in tail.groupby('date').revision.first().items()
                        if d not in recent.index}
        days.extend(d for d in sessions if d > _CUTOFF)

    columns = [*_VALUES, 'source', 'layer', 'revision', 'price_basis', 'amount_precision', 'source_day',
               'observed_at', 'available_at', 'isST', 'tradestatus', 'identity_st', 'identity_trade',
               'identity_ok', 'eligible', 'status']
    parts = [p.reindex(columns=columns) for p in (old, recent) if not p.empty]
    result = pd.concat(parts, verify_integrity=True) if parts else pd.DataFrame(columns=columns)
    result = result.reindex(pd.Index(days, name='date')).reset_index()
    result.insert(1, 'code', code)
    result = result.astype({'isST': 'Int8', 'tradestatus': 'Int8', 'identity_st': 'Int8',
                            'identity_trade': 'Int8', 'eligible': 'boolean',
                            'identity_ok': 'boolean', 'volume_shares': 'Int64'})
    for column in ('available_at', 'observed_at'):
        result[column] = pd.to_datetime(result[column], utc=True)
    result['status'] = result.status.fillna('missing')
    # 退市日原档也可能留有停牌标记。仅改覆盖结论，原始两档标记和报价继续可查。
    historical = result.date.le(_CUTOFF)
    result['listing_status'] = 'unknown'
    if bounds is None:
        result.loc[historical, 'status'] = 'unknown_identity'
    else:
        ipo, out = bounds
        result.loc[historical, 'listing_status'] = 'listed'
        for mask, label in ((result.date.lt(ipo), 'pre_ipo'), (result.date.ge(out), 'delisted')):
            result.loc[historical & mask, ['listing_status', 'status']] = label
    result['trading_confirmed'] = result.status.eq('traded').astype('boolean').mask(
        result.status.isin(['unknown_identity', 'missing', 'snapshot']))
    result['seam'] = result.date.eq('2026-12-14')
    active = result.status.isin(['traded', 'snapshot']) & result[_VALUES].notna().all(axis=1)
    result['link_previous'] = active & active.shift(fill_value=False) & ~result.seam
    result.attrs = {'archive_sha256': hashes, 'overlap': checks, 'cutoff': _CUTOFF,
                    'missing_snapshot_revisions': missing_pins,
                    'meta_sha256': finance_long.META_SHA256 if start <= _CUTOFF else None,
                    'ipo_date': bounds[0] if bounds else None,
                    'out_date': bounds[1] if bounds and bounds[1] != '9999-12-31' else None}
    return result


def decision_rows(frame, as_of):
    """单股时间线的事前截面。整行版本须已可见且已采集，不携带事后名册或对照资料。"""
    cutoff = pd.Timestamp(as_of)
    if cutoff.tzinfo is None:
        raise ValueError('决策时刻须带时区')
    local = cutoff.tz_convert('Asia/Shanghai')
    day = local.date().isoformat()
    # 这里是完整日线，即使上游可见时间早报，也不能在收盘前看当天高低收。
    finished = frame.date.lt(day) | (frame.date.eq(day) & (local.hour >= 15))
    known = (finished & frame.available_at.le(cutoff) & frame.observed_at.le(cutoff)
             & frame.listing_status.eq('listed') & frame.identity_ok & frame.isST.eq(0)
             & frame.trading_confirmed & frame.price_basis.eq('unadjusted')).fillna(False)
    selected = frame.loc[known].copy()
    selected.attrs = {}
    # 不跳过不可见、停牌、ST 或跨源接缝日，也不把除权后的原价直接串在昨收上。
    link = frame.link_previous & known.shift(fill_value=False) & frame.preclose.eq(frame.close.shift())
    selected['link_previous'] = link.loc[known]
    return selected


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('code')
    parser.add_argument('start')
    parser.add_argument('end')
    args = parser.parse_args()
    result = timeline(**vars(args))
    print(json.dumps({**result.attrs, 'rows': json.loads(result.to_json(orient='records', date_format='iso',
                                                                      date_unit='us'))}, ensure_ascii=False))
