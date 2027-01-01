"""隔离树的主板跨时段档案。按日、输入版本读取，不推断竞价来源或可见时刻。"""
from datetime import date
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

import pandas as pd

from . import board, exchange_calendar, flow_audit, recap, sources


_TREE = Path(__file__).resolve().parents[1]
_DAILY = _TREE.parents[1] / 'daily'
_STORE = _TREE / 'data/sessions-test/archive'
_FIELDS = {
    'market': 'code name close preclose open volume high low pct amount turnover vol_ratio trade_date net_main industry',
    'midday': 'code name pct amount net_main',
    'auction': 'code name pct close amount',
}
_LABELS = {'market': 'source.txt', 'midday': 'midday_source.txt'}
_QUOTE_FIELDS = {'quote_source', 'available_at', 'collected_at', 'pe', 'pb'}


def _revision(identity):
    return sha256(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _inputs(folder):
    names = [f'{slot}.csv' for slot in _FIELDS] + [*_LABELS.values(), 'midday.sha256', 'summary.json']
    files = {}
    for name in names:
        path = folder / name
        if path.resolve() != path:
            raise ValueError('拒绝链接输入')
        if path.is_file():
            files[name] = path.read_bytes()
    summary = json.loads(files.pop('summary.json', b'{}'))
    if not isinstance(summary, dict):
        raise ValueError('摘要无效')
    evidence = {k: summary[k] for k in ('day', 'flow_source', 'flow_count', 'flow_total') if k in summary}
    if evidence.get('day') != folder.name or summary.get('partial_snapshot') or '快照只取到' in (summary.get('source') or ''):
        raise ValueError('摘要日期缺失、不符或收盘快照不全')
    if (folder / 'rebuild_snapshot.pending').exists():
        raise ValueError('收盘快照重算待核')
    identity = {'version': 1, 'day': folder.name, 'summary': evidence,
                'inputs': {name: sha256(data).hexdigest() for name, data in files.items()}}
    return files, identity


def _snapshot(slot, files, identity, revision):
    day = identity['day']
    name = f'{slot}.csv'
    digest = identity['inputs'][name]
    basis = 'directory'
    if slot == 'midday' and 'midday.sha256' in files:
        if files['midday.sha256'].decode('utf-8-sig').strip() != f'{day} {digest}':
            raise ValueError('午间日期或摘要不符')
        basis = 'midday.sha256'
    frame = pd.read_csv(BytesIO(files[name]), dtype={'code': str}, encoding='utf-8-sig')
    expected = set(_FIELDS[slot].split())
    optional = _QUOTE_FIELDS if slot == 'market' else {'trade_date'}
    if frame.empty or not expected <= set(frame) <= expected | optional:
        raise ValueError('快照为空或列不符')
    if not frame.code.is_unique or not frame.code.fillna('').map(board.is_main).all():
        raise ValueError('主板代码无效或重复')
    if 'trade_date' in frame:
        if not frame.trade_date.isin([day]).all():
            raise ValueError('快照交易日不符')
        basis = 'trade_date'
    columns = list(frame)
    label = files.get(_LABELS.get(slot), b'').decode('utf-8-sig').strip()
    kind = sources.source_kind(label)
    flow = sources.FLOW_NAMES.get(kind)
    if kind == sources.QQ_SOURCE and frame.net_main.notna().any():
        raise ValueError('纯行情标签与资金列冲突')
    if slot == 'market':
        summary = identity['summary']
        if 'flow_source' in summary and summary['flow_source'] != flow:
            raise ValueError('收盘资金来源与摘要冲突')
        eligible = frame.loc[frame.name.fillna('').map(board.tradable_name)]
        # 与 recap.build 的收盘摘要同口径。保留原始列，供逐字段核对和超额异常统计。
        net = sources.flow_values(eligible, kind)
        if kind == sources.SINA_SOURCE:
            net = recap.checked_flow(net, eligible.amount)
        covered = net.count()
        if (summary.get('flow_total', len(eligible)) != len(eligible) or
                summary.get('flow_count', covered) != covered):
            raise ValueError('收盘覆盖与摘要不符')
        shares = pd.to_numeric(frame.volume) * 100
        if (shares.lt(0) | (shares - shares.round()).abs().gt(1e-6) | shares.eq(float('inf'))).any():
            raise ValueError('成交量无法换算为非负整数股')
        frame['volume_lots'] = frame.volume
        frame['volume_shares'] = shares.round().astype('Int64')
    frame = frame.assign(day=day, revision=revision, session=slot, date_basis=basis,
                         source_label=label if kind else None, flow_source=flow, csv_sha256=digest)
    return frame, {'columns': columns, 'rows': len(frame), 'date_basis': basis,
                   'source_label': label if kind else None, 'flow_source': flow}


def _manifest(day, revision):
    if date.fromisoformat(day).isoformat() != day or not re.fullmatch('[0-9a-f]{64}', revision):
        raise ValueError('日期或版本无效')
    root = _STORE / day / revision
    path = root / 'manifest.json'
    if path.resolve() != path:
        raise ValueError('拒绝链接归档')
    meta = json.loads(path.read_bytes())
    if meta['identity']['day'] != day or _revision(meta['identity']) != revision:
        raise ValueError('归档日期或版本不符')
    return root, meta


def read_session(day: str, revision: str, slot: str) -> pd.DataFrame:
    """读含溯源列的单个时段；缺档与空表不同。"""
    if slot not in _FIELDS:
        raise ValueError('未知时段')
    root, meta = _manifest(day, revision)
    path = root / f'{slot}.parquet'
    if slot not in meta['tables']:
        raise FileNotFoundError(meta['gaps'][slot])
    if path.resolve() != path:
        raise ValueError('拒绝链接表')
    data = path.read_bytes()
    record = meta['tables'][slot]
    if sha256(data).hexdigest() != record['sha256']:
        raise ValueError('Parquet 摘要不符')
    frame = pd.read_parquet(BytesIO(data), engine='pyarrow')
    if (len(frame) != record['rows'] or not frame.day.isin([day]).all()
            or not frame.revision.isin([revision]).all() or not frame.session.isin([slot]).all()
            or ('trade_date' in frame and not frame.trade_date.isin([day]).all())):
        raise ValueError('表内日期、时段或版本不符')
    return frame


def read_market(day: str, revision: str) -> pd.DataFrame:
    """还原 CSV 的列、顺序和原值；保留 ST、缺失值、手数及未清洗资金。"""
    frame = read_session(day, revision, 'market')
    return frame.loc[:, frame.columns.isin(set(_FIELDS['market'].split()) | _QUOTE_FIELDS)]


def _splits(close, noon):
    # 与 flow_audit.batch 一样，先按各自时段剔除 ST 等，再核两侧累计值与午后差值。
    end = close.loc[close.name.fillna('').map(board.tradable_name)].set_index('code')
    result = pd.DataFrame(index=end.index, columns=['net_am', 'net_pm', 'pm_per_minute', 'pm_share',
                                                  'pm_price_pct'], dtype=float)
    result['status'] = 'missing_midday'
    if noon is None:
        return result
    first = noon.loc[noon.name.fillna('').map(board.tradable_name)].set_index('code')
    kinds = [sources.source_kind(label) if pd.notna(label) else ''
             for label in (close.source_label.iloc[0], noon.source_label.iloc[0])]
    if not all(k in sources.FLOW_NAMES for k in kinds):
        result['status'] = 'unknown_source'
    elif kinds[0] != kinds[1]:
        result['status'] = 'source_conflict'
    elif not noon.date_basis.isin(['trade_date', 'midday.sha256']).all():
        result['status'] = 'unverified_midday_date'
    elif not exchange_calendar.is_session(date.fromisoformat(close.day.iloc[0])):
        result['status'] = 'unconfirmed_session'
    else:
        paired = end.index.intersection(first.index)
        end, first = end.loc[paired].copy(), first.loc[paired].copy()
        for frame in (end, first):
            frame['net_main'] = sources.flow_values(frame, kinds[0])
            frame['amount'] = pd.to_numeric(frame.amount, errors='coerce').replace(float('inf'), float('nan'))
        issues = sources.invalid_splits(end, first)
        result.loc[paired, 'status'] = 'ok'
        for frame in (end, first):
            result.loc[frame.index[frame.net_main.isna()], 'status'] = 'missing_net'
            invalid = ~frame.amount.gt(0) | frame.net_main.abs().gt(frame.amount)
            result.loc[frame.index[invalid], 'status'] = 'invalid_amount'
        result.loc[paired[end.amount.eq(first.amount)], 'status'] = 'invalid_amount'
        for code, reason in issues.items():
            result.at[code, 'status'] = reason
        valid = result.index[result.status.eq('ok')]
        result.loc[valid, 'net_am'] = first.loc[valid, 'net_main']
        result.loc[valid, 'net_pm'] = end.loc[valid, 'net_main'] - first.loc[valid, 'net_main']
        metrics = flow_audit.afternoon(end, first, close.source_label.iloc[0], noon.source_label.iloc[0])
        result.loc[valid, metrics.columns] = metrics.loc[valid]
    return result


def read_splits(day: str, revision: str) -> pd.DataFrame:
    """按收盘可核主板代码返回同源上午、午后净额（元）和不可拆原因。"""
    _, meta = _manifest(day, revision)
    close = read_session(day, revision, 'market')
    noon = read_session(day, revision, 'midday') if 'midday' in meta['tables'] else None
    return _splits(close, noon)


def _import_day(folder):
    day = folder.name
    files, identity = _inputs(folder)
    revision = _revision(identity)
    parent = _STORE / day
    if parent.resolve() != parent:
        raise ValueError('拒绝链接输出')
    target = parent / revision
    if not target.exists():
        parent.mkdir(parents=True, exist_ok=True)
        meta = {'identity': identity, 'tables': {}, 'gaps': {}}
        with TemporaryDirectory(dir=parent) as tmp:
            stage = Path(tmp)
            for slot in _FIELDS:
                if f'{slot}.csv' not in files:
                    meta['gaps'][slot] = 'missing'
                    continue
                try:
                    frame, record = _snapshot(slot, files, identity, revision)
                except ValueError as exc:
                    if slot == 'market':
                        raise
                    meta['gaps'][slot] = str(exc)
                    continue
                path = stage / f'{slot}.parquet'
                frame.to_parquet(path, index=False, engine='pyarrow', compression='zstd')
                record['sha256'] = sha256(path.read_bytes()).hexdigest()
                meta['tables'][slot] = record
            (stage / 'manifest.json').write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding='utf-8')
            stage.rename(target)
    _, meta = _manifest(day, revision)
    frames = {slot: read_session(day, revision, slot) for slot in meta['tables']}
    splits = _splits(frames['market'], frames.get('midday'))
    return {'status': 'ok', 'revision': revision, 'gaps': meta['gaps'],
            'rows': {k: len(v) for k, v in frames.items()},
            'sources': {k: v['source_label'] for k, v in meta['tables'].items()},
            'splits': splits.status.value_counts().to_dict()}


def import_sessions() -> dict:
    """扫描现有日期目录；返回 {交易日: 版本与覆盖统计或缺口}，不指定“最新”版本。"""
    report = {}
    for folder in sorted(_DAILY.glob('????-??-??')):
        if not folder.is_dir():
            continue
        try:
            day = folder.name
            date.fromisoformat(day)
            if not (folder / 'market.csv').is_file():
                report[day] = {'status': 'missing_market'}
            else:
                report[day] = _import_day(folder)
        except (OSError, ValueError) as exc:
            report[day] = {'status': 'rejected', 'reason': str(exc)}
    return report


if __name__ == '__main__':
    print(json.dumps(import_sessions(), ensure_ascii=False, indent=2))
