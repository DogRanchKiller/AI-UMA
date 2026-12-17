"""仅在隔离树积累收盘档；按输入版本读取，不推断历史可见时刻。"""
import argparse
from datetime import date, datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from time import perf_counter

import numpy as np
import pandas as pd

from . import board, flow_audit, sources


_STORE = Path(__file__).resolve().parents[1] / 'data/history-test/archive'
_LOCK = Path(__file__).resolve().parents[1] / 'data/reader-test/parquet-lock.json'
_LOCK_SHA256 = '3033dad9eb1dbb2d5846c1fc916b7199edba9d2f88e2a9035b6b86c9525e743f'
# 只用前缀排除无关修订，让新建临时档不依赖本批锁。命中仍须查完整修订和文件摘要。
_LOCK_PREFIXES = frozenset('''
5c0d2e9a25009c5f 71ebe5e76920ce8a 1ec787d9772c29fe 190abd178f96704d 82a08f2cc96bfe8d
8dcbf3c19e9a01db 62426bec70c1f377 71f21c8e826668d4 bc3bbb9917d0764d d7b2dbcd0b06562e
cf88959e6aa77fff b52463f45a96f269 e58e9badb62f6133 950dfa9febae8df0 fa8c2f7c264a0ec7
88ce0b6be81333bf 23dac0526ba0a8c2 fef709beb9addd42 8f119af41cf23b09 39a45c52d18aa071
2994114abbf8c8a7 5bad7362f8a0a4fa dad665e30084aa62
'''.split())
_VERSION = 'market-v1'
_FIELDS = ('code', 'name', 'trade_date', 'open', 'high', 'low', 'close', 'preclose',
           'pct', 'volume', 'amount', 'net_main')


def _normalize(raw, day, label):
    frame = pd.read_csv(BytesIO(raw), encoding='utf-8-sig', dtype={'code': str},
                        usecols=lambda col: col in _FIELDS)
    if frame.empty or not {'code', 'name', 'trade_date', 'close'} <= set(frame):
        raise ValueError('缺收盘行或必要列')
    if not frame.trade_date.fillna('').eq(day).all() or not frame.code.fillna('').map(board.is_main).all():
        raise ValueError('日期或主板代码不符')
    frame = frame.reindex(columns=_FIELDS).drop_duplicates()
    if not frame.code.is_unique:
        raise ValueError('同日同代码行情冲突')
    for col in _FIELDS[3:]:
        values = pd.to_numeric(frame[col], errors='coerce').astype(float)
        frame[col] = values.where(np.isfinite(values))

    # source.txt 是整批标签，腾讯补行情的股票没有逐行来源凭据。
    kind = sources.source_kind(label)
    if not kind:
        quote = 'unknown'
    elif '腾讯补' in label or label == sources.MIXED_SINA_SOURCE:
        quote = 'mixed'
    else:
        quote = 'tencent' if label in (sources.QQ_SOURCE, sources.SINA_SOURCE) else 'eastmoney'
    flow = {'东财': 'eastmoney', sources.SINA_SOURCE: 'sina'}.get(kind, 'unknown')
    if kind == sources.QQ_SOURCE and not frame.net_main.notna().any():
        flow = 'none'
    amount, net = frame.amount.where(frame.amount.gt(0)), frame.net_main
    status = pd.Series('ok', index=frame.index)
    status.loc[net.abs() > amount] = 'exceeds_amount'
    status.loc[amount.isna()] = 'missing_amount'
    if flow == 'unknown':
        status[:] = 'unknown_source'
    status.loc[net.isna()] = 'missing'

    shares = frame.volume * 100
    if (shares.lt(0) | (shares - shares.round()).abs().gt(1e-6)).any():
        raise ValueError('成交量不能换算为非负整数股')
    return frame.rename(columns={'trade_date': 'source_day', 'volume': 'volume_lots',
                                 'amount': 'amount_yuan', 'net_main': 'reported_net_yuan'}).assign(
        day=day, price_basis='unadjusted', volume_shares=shares.round().astype('Int64'),
        quote_batch=quote, flow_source=flow, flow_status=status, net_main_yuan=net.where(status.eq('ok')),
        eligible=frame.name.fillna('').map(board.tradable_name),
        available_at=pd.Series(pd.NaT, index=frame.index, dtype='datetime64[us, UTC]'))


def import_day(folder: Path) -> dict:
    """仅接收 YYYY-MM-DD 日目录；同一版本重复导入不重写。"""
    folder = Path(os.path.abspath(folder))
    day = folder.name
    if date.fromisoformat(day).isoformat() != day:
        raise ValueError('日期格式应为 YYYY-MM-DD')
    market, source = folder / 'market.csv', folder / 'source.txt'
    if any(p.resolve() != p for p in (market, source)):
        raise ValueError('不经链接读取行情档')
    if not market.is_file():
        return {'day': day, 'status': 'missing_market'}
    raw = market.read_bytes()
    tag = source.read_bytes() if source.is_file() else None
    market_hash = sha256(raw).hexdigest()
    tag_hash = sha256(tag).hexdigest() if tag is not None else 'missing'
    revision = sha256(f'{_VERSION}:{day}:{market_hash}:{tag_hash}'.encode()).hexdigest()
    directory = _STORE / day
    if directory.resolve() != directory:
        raise ValueError('不经链接写入历史档')
    path = directory / f'{revision}.parquet'
    result = {'day': day, 'revision': revision, 'status': 'existing'}
    if path.is_file():
        return result
    label = tag.decode('utf-8-sig').strip() if tag else ''
    frame = _normalize(raw, day, label).assign(
        revision=revision, market_sha256=market_hash, source_sha256=tag_hash,
        observed_at=datetime.now(timezone.utc))
    directory.mkdir(parents=True, exist_ok=True)
    # 完整写完才发布；硬链接在目标已存在时拒绝覆盖。
    with TemporaryDirectory(dir=directory) as tmp:
        staged = Path(tmp) / 'part'
        frame.to_parquet(staged, engine='pyarrow', index=False, compression='zstd')
        try:
            os.link(staged, path)
        except FileExistsError:
            return result
    return {**result, 'status': 'added'}


def batch_lock():
    try:
        raw = _LOCK.read_bytes()
    except FileNotFoundError as exc:
        # 上层允许缺行情降级，但锁丢失不能被解释成当日无行情。
        raise ValueError('历史批次摘要锁缺失') from exc
    if sha256(raw).hexdigest() != _LOCK_SHA256:
        raise ValueError('历史批次摘要锁 SHA256 不符')
    return json.loads(raw)


def read_partition(store: Path, layer: str, day: str, revision: str, columns=None) -> pd.DataFrame:
    """修订号是输入身份，不是 Parquet 摘要。两层按修订识别锁定批次，含列投影。"""
    if date.fromisoformat(day).isoformat() != day or not re.fullmatch('[0-9a-f]{64}', revision):
        raise ValueError('日期或版本无效')
    path = store / day / f'{revision}.parquet'
    if path.resolve() != path:
        raise ValueError('不经链接读取历史档')
    raw = path.read_bytes()
    if revision[:16] in _LOCK_PREFIXES:
        pin = next((r for r in batch_lock()['files'] if r['revision'] == revision), None)
        if pin is not None and (pin['day'] != day or pin['layer'] != layer or sha256(raw).hexdigest() != pin['sha256']):
            raise ValueError(f'{day} {layer} Parquet 批次或 SHA256 不符')
    return pd.read_parquet(BytesIO(raw), engine='pyarrow', columns=columns)


def read_day(day: str, revision: str, columns=None) -> pd.DataFrame:
    """指定唯一修订；不把多个修订拼成一个交易日。"""
    return read_partition(_STORE, 'market', day, revision, columns)


def _metrics(amount, net, source):
    # 逐股转分后求和，避免万亿元级浮点加总尾差。
    total = (amount.where(amount.gt(0)) * 100).round().sum(min_count=1)
    return dict(rows=len(amount), amount_fen=int(total) if pd.notna(total) else None,
                flow_source=source, coverage=int(net.count()))


def compare(daily: Path, start: str, end: str) -> dict:
    """收集已有日期目录，并行口径核对；只读正式消费者的收盘分支。"""
    daily = daily.resolve()
    days = sorted(p for p in daily.glob('????-??-??') if start <= p.name <= end and p.is_dir())
    results = []
    elapsed = dict(ingest=0., csv=0., parquet=0.)
    for folder in days:
        t = perf_counter()
        try:
            item = import_day(folder)
        except ValueError as exc:
            item = {'day': folder.name, 'status': 'rejected', 'reason': str(exc)}
        elapsed['ingest'] += perf_counter() - t
        results.append(item)
        if 'revision' not in item:
            continue
        t = perf_counter()
        batch = flow_audit.batch(folder, midday=False, typical=0)
        old = None if batch.rows.empty else _metrics(batch.rows.amount, batch.rows.net_main, batch.source)
        elapsed['csv'] += perf_counter() - t
        t = perf_counter()
        rows = read_day(folder.name, item['revision'], columns=[
            'eligible', 'amount_yuan', 'flow_source', 'flow_status', 'net_main_yuan'])
        eligible = rows.loc[rows.eligible]
        source = {'sina': '新浪', 'eastmoney': '东财'}.get(rows.flow_source.iloc[0], '—')
        new = _metrics(eligible.amount_yuan, eligible.net_main_yuan, source)
        elapsed['parquet'] += perf_counter() - t
        item.update(raw_rows=len(rows), statuses=eligible.flow_status.value_counts().to_dict(),
                    csv=old, parquet=new, match=old == new)
    return {'days': results, 'seconds': elapsed}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('daily', type=Path)
    parser.add_argument('start', type=date.fromisoformat)
    parser.add_argument('end', type=date.fromisoformat)
    args = parser.parse_args()
    report = compare(args.daily, args.start.isoformat(), args.end.isoformat())
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if not any('match' in r for r in report['days']) or any(
            r['status'] == 'rejected' or r.get('match') is False for r in report['days']):
        raise SystemExit(1)
