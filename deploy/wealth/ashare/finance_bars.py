"""本地日线的独立价量层：仅为缺 market.csv 的已有日期目录建档。"""
import argparse
from datetime import date
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
import pandas as pd

from . import bars, board, finance_history


_STORE = Path(__file__).resolve().parents[1] / 'data/history-test/bars'
_PRICES = [*bars.PRICE, 'preclose']
_SHARED = [*_PRICES, 'volume', 'amount']


def _check(frame):
    if frame.empty or not frame.code.is_unique or not frame.code.fillna('').map(board.is_main).all():
        raise ValueError('行情为空、代码重复或不在主板范围')
    values = frame[_SHARED].to_numpy(dtype=float)
    if not np.isfinite(values).all() or (values <= 0).any():
        raise ValueError('价格、昨收或量额无效')
    if not (frame.low.le(frame[['open', 'close']].min(axis=1)) &
            frame.high.ge(frame[['open', 'close']].max(axis=1))).all():
        raise ValueError('高低开收不符')
    shares = frame.volume * 100
    if shares.round().le(0).any() or (shares - shares.round()).abs().gt(1e-6).any():
        raise ValueError('非整数股')
    return shares.round().astype('int64')


def _compare(frame, market):
    snap = pd.read_csv(market, usecols=['trade_date', 'code', *_SHARED], float_precision='round_trip')
    if not snap.trade_date.fillna('').eq(market.parent.name).all():
        raise ValueError('收盘档日期不符')
    _check(snap)
    left, right = frame.set_index('code'), snap.set_index('code')
    common = left.index.intersection(right.index)
    a, b = left.loc[common], right.loc[common]
    diff = (a.amount * 100).round().astype('int64') - (b.amount * 100).round().astype('int64')
    # 仅检验 8 位有效数字能否复现差异，不改原值，也不把复现算作原值一致。
    rounded = b.amount.map(lambda v: float(format(v, '.8g')))
    return dict(common=len(common), bars_only=left.index.difference(right.index).tolist(),
                market_only=right.index.difference(left.index).tolist(),
                differences={k: int(a[k].ne(b[k]).sum()) for k in _SHARED},
                amount_unexplained=int((a.amount.ne(b.amount) & a.amount.ne(rounded)).sum()),
                amount_delta_fen=int(diff.sum()), max_abs_delta_fen=int(diff.abs().max()) if len(diff) else None)


def _publish(day, frame, shares):
    # 按这一天的实际内容定版本；整库追加新日期不应触发历史重写。
    content = frame[bars.COLS].to_csv(index=False, float_format='%.17g', lineterminator='\n')
    revision = sha256(b'bars-v1\n' + content.encode()).hexdigest()
    path = _STORE / day / f'{revision}.parquet'
    if path.resolve() != path:
        raise ValueError('不经链接写入日线')
    if path.is_file():
        return {'revision': revision, 'status': 'existing'}
    out = frame[bars.COLS].rename(columns={'date': 'day', 'volume': 'volume_lots',
                                           'amount': 'amount_yuan', 'adj': 'bars_adj'}).assign(
        volume_shares=shares, price_basis='unadjusted', source='bars.csv.gz', revision=revision)
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        part = Path(tmp) / 'part'
        out.to_parquet(part, engine='pyarrow', compression='zstd', index=False)
        try:
            os.link(part, path)
        except FileExistsError:
            return {'revision': revision, 'status': 'existing'}
    return {'revision': revision, 'status': 'added'}


def read_day(day: str, revision: str) -> pd.DataFrame:
    return finance_history.read_partition(_STORE, 'bars', day, revision)


def build(data: Path, start: str, end: str) -> list[dict]:
    """只读 bars 和已有 market；有快照的日期仅作交集核对。"""
    data = data.resolve()
    file = data / 'bars.csv.gz'
    if not file.is_file() or file.resolve() != file:
        raise ValueError('日线文件缺失或为链接')
    table = bars.load(file)[bars.COLS].drop_duplicates().sort_values(['code', 'date'])
    # 前一条有记录的收盘与因子仅用于核对，不推断停牌或重建因子。
    prior = table[['close', 'adj']].where(~table.duplicated(['code', 'date'], keep=False), axis=0)
    prior = prior.groupby(table.code).shift()
    window = table.loc[table.date.between(start, end)]
    results = []
    for folder in sorted((data / 'daily').glob('????-??-??')):
        day = folder.name
        if not start <= day <= end or not folder.is_dir():
            continue
        market = folder / 'market.csv'
        if market.resolve() != market or date.fromisoformat(day).isoformat() != day:
            raise ValueError('不经链接或非法日期目录读取行情')
        frame = window.loc[window.date.eq(day)]
        result = {'day': day, 'rows': len(frame)}
        results.append(result)
        if frame.empty:
            result['status'] = 'missing_bars'
            continue
        try:
            shares = _check(frame)
            if not (np.isfinite(frame.adj) & frame.adj.gt(0)).all():
                raise ValueError('日线因子缺失或无效')
            prev = prior.loc[frame.index]
            implied = (prev.close * prev.adj / frame.adj).round(2)
            vwap = frame.amount / shares
            deviation = np.maximum(frame.low - vwap, vwap - frame.high).clip(lower=0)
            result.update(fractional_lots=int(frame.volume.mod(1).ne(0).sum()),
                          amount_sig6=int(frame.amount.map(lambda v: float(format(v, '.6g')) == v).sum()),
                          amount_sig8=int(frame.amount.map(lambda v: float(format(v, '.8g')) == v).sum()),
                          adj_changed=int((prev.adj.notna() & frame.adj.ne(prev.adj)).sum()),
                          preclose_unverified=int(implied.isna().sum()),
                          preclose_mismatch=int((implied.notna() & implied.ne(frame.preclose)).sum()),
                          vwap_outside=int(deviation.gt(1e-7).sum()),
                          outside_multi_price=int((deviation.gt(1e-7) & frame.low.ne(frame.high)).sum()),
                          max_deviation=float(deviation.max()))
            if market.is_file():
                result.update(status='compared', **_compare(frame, market))
            else:
                result.update(_publish(day, frame, shares))
        except ValueError as exc:
            result.update(status='rejected', reason=str(exc))
    return results


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('data', type=Path)
    parser.add_argument('start', type=date.fromisoformat)
    parser.add_argument('end', type=date.fromisoformat)
    args = parser.parse_args()
    report = build(args.data, args.start.isoformat(), args.end.isoformat())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not report or any(r['status'] in ('missing_bars', 'rejected') for r in report):
        raise SystemExit(1)
