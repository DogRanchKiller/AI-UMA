"""按交易日和显式版本读取两层行情；锁定日线的事后研究另行调用。"""
import argparse
from datetime import date, timedelta
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re

import numpy as np
import pandas as pd

from . import bars, board, exchange_calendar, finance_bars, finance_history, sources


_KEY = ['date', 'code']
_PRICES = [*bars.PRICE, 'preclose']
_PRECISION_SHA256 = '55b65f8dce9a26ca3a615e08314b7cea9d983d1d2a47c2bdba546a14d97e0493'
_PRECISION = Path(__file__).resolve().parents[1] / 'data/precision-test' / f'{_PRECISION_SHA256}.parquet'


def _sessions(start, end):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last or first.isoformat() != start or last.isoformat() != end:
        raise ValueError('日期区间无效')
    days = []
    for offset in range((last - first).days + 1):
        day = first + timedelta(days=offset)
        session = exchange_calendar.is_session(day)
        if session is None:
            raise ValueError(f'交易日历未覆盖 {day}')
        if session:
            days.append(day.isoformat())
    if not days:
        raise ValueError('区间内无交易日')
    return days


def _versions(versions, expected=None):
    raw = versions.read_bytes()
    digest = sha256(raw).hexdigest()
    if expected is not None and digest != expected:
        raise ValueError('版本清单 SHA256 不符')
    if Path(os.path.abspath(versions)) == finance_history._LOCK.with_name('versions.json'):
        if digest != finance_history.batch_lock()['versions_sha256']:
            raise ValueError('历史批次版本清单 SHA256 不符')
    pins = json.loads(raw.decode('utf-8-sig'))
    if not isinstance(pins, list):
        raise ValueError('版本清单须为逐日数组')
    selected = {}
    for pin in pins:
        if not isinstance(pin, dict) or not all(isinstance(pin.get(k), str) for k in ('day', 'layer', 'revision')):
            raise ValueError('每条版本须指定日期、层和修订')
        day, layer, revision = pin['day'], pin['layer'], pin['revision']
        if day in selected:
            raise ValueError(f'{day} 同日重复或修订冲突')
        if layer not in ('market', 'bars') or not re.fullmatch('[0-9a-f]{64}', revision):
            raise ValueError(f'{day} 层或版本无效')
        selected[day] = layer, revision
    return selected


def read_range(start: str, end: str, versions: Path) -> pd.DataFrame:
    """闭区间；缺交易日、同日多版或档案身份不符时不返回部分结果。"""
    return _read_selected(_sessions(start, end), _versions(versions))


def _read_selected(days, selected):
    missing = set(days) - selected.keys()
    if missing:
        raise ValueError(f'缺交易日版本：{sorted(missing)}')

    parts = []
    for day in days:
        layer, revision = selected[day]
        reader = finance_history if layer == 'market' else finance_bars
        part = reader.read_day(day, revision)
        if (part.empty or not part.day.fillna('').eq(day).all()
                or not part.revision.fillna('').eq(revision).all()
                or not part.price_basis.fillna('').eq('unadjusted').all()
                or part.code.isna().any() or not part.code.is_unique):
            raise ValueError(f'{day} 行情日期、版本、价格口径或代码不符')
        if layer == 'market':
            if not part.source_day.fillna('').eq(day).all():
                raise ValueError(f'{day} 快照来源日期不符')
            part['eligible'] = part.eligible.astype('boolean').mask(part.name.fillna('').eq(''))
            part['source'] = 'market.csv'
            part['amount_precision'] = 'snapshot_as_recorded'
        else:
            if not part.source.fillna('').eq('bars.csv.gz').all():
                raise ValueError(f'{day} 日线来源不符')
            part['amount_precision'] = 'bars_limited'
        parts.append(part.assign(layer=layer))

    frame = pd.concat(parts, ignore_index=True).rename(columns={
        'day': 'date', 'volume_lots': 'volume', 'amount_yuan': 'amount', 'bars_adj': 'adj',
        'net_main_yuan': 'net_main', 'pct': 'snapshot_pct'})
    # 即使仅查单层，也提供相同的业务列；缺身份不能退化成 False 或 0。
    for name, dtype in {'industry': 'string', 'isST': 'boolean', 'name': 'string', 'eligible': 'boolean',
                        'quote_batch': 'string', 'flow_source': 'string', 'flow_status': 'string',
                        'adj': 'float64', 'net_main': 'float64', 'reported_net_yuan': 'float64',
                        'snapshot_pct': 'float64', 'available_at': 'datetime64[us, UTC]',
                        'observed_at': 'datetime64[us, UTC]', 'source_day': 'string',
                        'source_sha256': 'string', 'market_sha256': 'string'}.items():
        if name not in frame:
            frame[name] = pd.Series(index=frame.index, dtype=dtype)
    return frame.sort_values(['code', 'date'], ignore_index=True)


def read_posthoc(start: str, end: str, versions: Path, reference: Path, *,
                 versions_sha256: str, bars_sha256: str, include_gap: bool = False) -> pd.DataFrame:
    """事后研究专用：从已核日线锚点向后逐日核验，断链后不靠未来行情恢复。"""
    selected = _versions(versions, versions_sha256)
    if reference.name != 'bars.csv.gz' or reference.resolve() != Path(os.path.abspath(reference)):
        raise ValueError('需指定非链接的 bars.csv.gz')
    raw = reference.read_bytes()
    if sha256(raw).hexdigest() != bars_sha256:
        raise ValueError('日线 SHA256 不符')
    # 从清单起点核到请求结束，避免只查快照区间时丢掉接缝或用未来日期作锚。
    days = _sessions(start, end)
    first = min(start, min(selected, default=start))
    frame = _read_selected(_sessions(first, end), selected)
    identities = {(day, *pin) for day, pin in selected.items() if first <= day <= end}
    if set(zip(frame.date, frame.layer, frame.revision)) != identities:
        raise ValueError('日档与锁定清单不符')
    ref = pd.read_csv(BytesIO(raw), compression='gzip', usecols=bars.COLS,
                      dtype={'date': str, 'code': str}, float_precision='round_trip')
    ref = ref.loc[ref.date.between(first, end) & ref.code.fillna('').map(board.is_main)]
    ref = ref.loc[~ref.duplicated(_KEY, keep=False)].set_index(_KEY)
    gap = ('2026-12-14', 'sh600255')
    if (include_gap and first <= gap[0] <= end and gap in ref.index
            and frame.loc[frame.date.eq(gap[0]), 'layer'].eq('market').all()
            and not ((frame.date == gap[0]) & (frame.code == gap[1])).any()):
        row = ref.loc[[gap]].reset_index().drop(columns='adj')
        shares = row.volume * 100
        if (np.isfinite(row.amount) & row.amount.gt(0) & np.isfinite(shares)
                & shares.round().gt(0) & shares.sub(shares.round()).abs().le(1e-6)).all():
            row = row.assign(layer='research_bar', source='bars.csv.gz', revision=bars_sha256,
                             price_basis='unadjusted', amount_precision='bars_limited',
                             volume_shares=shares.round().astype('Int64'))
            frame = pd.concat([frame, row], ignore_index=True).sort_values(['code', 'date'], ignore_index=True)

    match = ref.reindex(pd.MultiIndex.from_frame(frame[_KEY])).reset_index(drop=True)
    fields = [*_PRICES, 'volume']
    aligned = (frame[fields].eq(match[fields]).all(axis=1) & np.isfinite(match[fields]).all(axis=1)
               & match[fields].gt(0).all(axis=1) & match.low.le(match[['open', 'close']].min(axis=1))
               & match.high.ge(match[['open', 'close']].max(axis=1))
               & (frame.volume_shares - match.volume * 100).abs().le(1e-6).fillna(False))
    factor = match.adj
    valid = aligned & np.isfinite(factor) & factor.gt(0)
    anchor = frame.layer.eq('bars')
    prev = match.groupby(frame.code, sort=False)[['close', 'adj']].shift()
    distance = frame.date.map({d: i for i, d in enumerate(_sessions(first, end))}).groupby(frame.code).diff()
    # 同价不允许换因子；除权折算按旧档有效数字容差核对，不据此生成新因子。
    seam = np.isclose(prev.close * prev.adj, match.preclose * factor, rtol=1e-7, atol=0)
    seam &= prev.close.eq(match.preclose).eq(prev.adj.eq(factor))
    local = valid & ((anchor & frame.adj.eq(factor)) | (~anchor & distance.eq(1) & seam))
    # 每条已锁日线是独立锚点；直到下一锚点前，任一环不通过就不再传递。
    trusted = local.groupby([frame.code, anchor.cumsum()], sort=False).cummin()
    extra = frame.layer.eq('research_bar')
    # 独立缺行还需核到下一交易日快照；若退出，其后的因子链也不能沿用。
    if extra.any():
        following = (trusted & frame.layer.eq('market') & factor.eq(prev.adj)).groupby(frame.code).shift(
            -1, fill_value=False)
        if not (following & factor.eq(prev.adj))[extra].all():
            trusted &= ~extra.groupby(frame.code).cummax()
    frame['adj'] = factor.where(trusted)
    frame['adj_status'] = np.select(
        [trusted & anchor, trusted, ~aligned, ~valid, anchor, ~distance.eq(1), ~seam],
        ['anchor', 'posthoc', 'unmatched', 'invalid_factor', 'anchor_mismatch', 'gap', 'bad_seam'],
        default='broken_chain')
    frame['posthoc_sha256'] = bars_sha256
    return frame.loc[frame.date.isin(days) & (~extra | trusted)].reset_index(drop=True)


def read_cross_source(start: str, end: str, versions: Path, reference: Path, *,
                      versions_sha256: str, bars_sha256: str) -> pd.DataFrame:
    """事后跨档研究：按冲突首次出现日阻断该股因子，不从后续本机锚点恢复。"""
    from .archive_identity import RELEASE_SHA256

    days = _sessions(start, end)
    if _PRECISION.resolve() != _PRECISION:
        raise ValueError('不经链接读取精度档')
    raw = _PRECISION.read_bytes()
    if sha256(raw).hexdigest() != _PRECISION_SHA256:
        raise ValueError('精度档 SHA256 不符')
    proof = pd.read_parquet(BytesIO(raw), columns=[
        'day', 'code', 'revision', 'preclose', 'study_sha256', 'study_preclose',
        'study_gap', 'study_tradestatus', *bars.PRICE, *['study_' + k for k in bars.PRICE]])
    proof = proof.loc[proof.day.le(end)].rename(columns={'day': 'date'}).set_index(_KEY)
    # 短区间也要承接此前已经发生的冲突；不核对结束日以后的记录，不借次日补缺行。
    first = min(start, proof.index.get_level_values('date').min()) if len(proof) else start
    frame = read_posthoc(first, end, versions, reference, versions_sha256=versions_sha256,
                          bars_sha256=bars_sha256).set_index(_KEY)
    local = frame.loc[frame.layer.eq('bars')]
    if not proof.index.is_unique or not proof.index.sort_values().equals(local.index.sort_values()):
        raise ValueError('精度档日期或证券键不符')
    proof = proof.reindex(local.index)
    if (not proof.revision.eq(local.revision).all() or not proof.study_sha256.eq(RELEASE_SHA256).all()
            or not proof[_PRICES].eq(local[_PRICES]).all().all()):
        raise ValueError('精度档版本或本机原报价格不符')
    if (proof.study_gap.any() or not proof.study_tradestatus.eq(1).all()
            or not (np.isfinite(proof.study_preclose) & proof.study_preclose.gt(0)).all()
            or not all(proof['study_' + k].eq(local[k]).all() for k in bars.PRICE)):
        raise ValueError('研究档交易状态、原报昨收或 OHLC 无效')

    frame['study_preclose'] = proof.study_preclose
    frame['study_sha256'] = proof.study_sha256
    frame['local_adj'] = frame.adj
    frame['local_adj_status'] = frame.adj_status
    frame = frame.reset_index()
    conflict = frame.study_preclose.notna() & frame.study_preclose.ne(frame.preclose)
    frame['study_status'] = np.select([conflict, frame.study_preclose.isna()],
                                      ['preclose_conflict', 'not_covered'], default='matched')
    first_hit = conflict & conflict.groupby(frame.code).cumsum().eq(1)
    frame['blocked_since'] = frame.date.where(first_hit).groupby(frame.code).ffill()
    frame.loc[frame.blocked_since.notna(), 'adj'] = np.nan
    frame.loc[frame.blocked_since.notna(), 'adj_status'] = 'preclose_chain_blocked'
    return frame.loc[frame.date.isin(days)].reset_index(drop=True)


def research_ma(frame: pd.DataFrame, *, adjusted: bool) -> pd.DataFrame:
    """复用因子研究均线；以实际交易日补空格，缺日或缺因子不能跨越。"""
    from . import factor_data

    days = _sessions(frame.date.min(), frame.date.max())
    grid = pd.MultiIndex.from_product([sorted(frame.code.unique()), days], names=['code', 'date'])
    close = frame.close * frame.adj if adjusted else frame.close
    prices = frame[_KEY].assign(c=close).set_index(['code', 'date']).reindex(grid).reset_index()
    result = factor_data._prices(prices).set_index(_KEY)
    return result.loc[pd.MultiIndex.from_frame(frame[_KEY]), ['ma5', 'ma20']]


def price_checks(frame: pd.DataFrame) -> pd.Series:
    """只校验五个市场价格，不取账户、订单或运行模拟。"""
    from . import paper

    valid = []
    for row in frame[_PRICES].itertuples(index=False, name=None):
        try:
            sources.check_prices(*row)
        except (TypeError, ValueError):
            valid.append(False)
        else:
            valid.append(all(paper._valid_price(x) for x in row))
    return pd.Series(valid, index=pd.MultiIndex.from_frame(frame[_KEY]), name='prices_ok')


def compare(frame: pd.DataFrame, reference: Path) -> dict:
    """基准仅参与输出比对，绝不回写读入表。"""
    old = bars.load(reference)
    days = sorted(frame.date.unique())
    old = old.loc[old.date.isin(days)].set_index(_KEY)
    new = frame.set_index(_KEY)
    common = new.index.intersection(old.index)
    if not old.index.is_unique or common.empty:
        raise ValueError('基准重复或无交集')
    checks = price_checks(frame)
    previous = price_checks(old.reset_index())
    report = dict(days=len(days), rows=len(frame), codes=int(frame.code.nunique()),
                  layers=frame.layer.value_counts().to_dict(), common=len(common),
                  only_old=old.index.difference(new.index).tolist(), only_new=new.index.difference(old.index).tolist(),
                  missing=frame[['name', 'eligible', 'industry', 'isST', 'net_main', 'flow_source',
                                 'adj', 'available_at']].isna().sum().to_dict(),
                  differences={col: int(new.loc[common, col].ne(old.loc[common, col]).sum())
                               for col in [*_PRICES, 'volume', 'amount']},
                  prices_ok=int(checks.sum()), old_prices_ok=int(previous.sum()),
                  price_check_disagreements=int(checks.loc[common].ne(previous.loc[common]).sum()))
    for adjusted in (False, True):
        actual = research_ma(frame, adjusted=adjusted).loc[common]
        base = (old.close * old.adj if adjusted else old.close).unstack().reindex(days)
        for period in (5, 20):
            key = f'ma{period}'
            # 旧库独立按交易日宽表计算，包含旧库独有的行情；单列窗口覆盖差异。
            expected = base.rolling(period).mean().stack().reindex(common)
            values = actual[key]
            paired = expected.notna() & values.notna()
            report[('adjusted_' if adjusted else 'raw_') + key] = dict(
                paired=int(paired.sum()), only_old=int((expected.notna() & values.isna()).sum()),
                only_new=int((expected.isna() & values.notna()).sum()),
                mismatched=int((~np.isclose(expected[paired], values[paired], rtol=0, atol=1e-10)).sum()))
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('start')
    parser.add_argument('end')
    parser.add_argument('versions', type=Path)
    parser.add_argument('reference', type=Path)
    parser.add_argument('--posthoc', type=Path, help='显式启用事后补充，指定双摘要 JSON')
    parser.add_argument('--include-gap', action='store_true', help='事后研究单独核验 12-14 sh600255')
    args = parser.parse_args()
    if args.posthoc:
        lock = json.loads(args.posthoc.read_text(encoding='utf-8-sig'))
        data = read_posthoc(args.start, args.end, args.versions, args.reference,
                            include_gap=args.include_gap, **lock)
        report = compare(data, args.reference)
        report['posthoc'] = dict(**lock, include_gap=args.include_gap,
                                  status=data.adj_status.value_counts().to_dict())
    else:
        if args.include_gap:
            parser.error('--include-gap 仅用于 --posthoc')
        data = read_range(args.start, args.end, args.versions)
        report = compare(data, args.reference)
    print(json.dumps(report, ensure_ascii=False, indent=2))
