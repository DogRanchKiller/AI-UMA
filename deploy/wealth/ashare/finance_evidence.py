"""隔离树事后核对：历史收盘 → 个股资金分段、行情问答历史行。"""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

import pandas as pd

from . import dialogue, finance_history, flow_audit, paths, sources, web_stock


def read_market(day: str, revision: str) -> pd.DataFrame:
    """按代码索引的收盘投影；无可用版本时无行，不跨日回退。"""
    try:
        x = finance_history.read_day(day, revision, columns=[
            'day', 'source_day', 'revision', 'market_sha256', 'source_sha256', 'available_at',
            'code', 'eligible', 'name', 'close', 'pct', 'volume_lots', 'quote_batch', 'flow_source',
            'amount_yuan', 'net_main_yuan', 'reported_net_yuan', 'flow_status'])
    except FileNotFoundError:
        return pd.DataFrame()
    if (not x.day.eq(day).fillna(False).all() or not x.source_day.eq(day).fillna(False).all()
            or not x.revision.eq(revision).fillna(False).all()):
        return pd.DataFrame()
    if not x.code.is_unique:
        raise ValueError('同一收盘版本代码重复')
    rows = x.loc[x.eligible & x.close.gt(0) & x.volume_lots.gt(0) & x.pct.notna()].set_index('code')
    rows['quote'] = rows.quote_batch.map({'tencent': '腾讯', 'eastmoney': '东财', 'mixed': '混合'}).fillna('')
    rows['source'] = rows.flow_source.map({'sina': '新浪', 'eastmoney': '东财'}).fillna('')
    rows['net_main'] = rows.net_main_yuan.where(rows.flow_status.eq('ok') & rows.source.ne(''))
    return rows.rename(columns={'amount_yuan': 'amount', 'reported_net_yuan': 'reported_net',
                                'source_day': 'trade_date', 'volume_lots': 'volume'})


def _original(folder):
    batch = flow_audit.batch(folder, midday=False, typical=0)
    if batch.rows.empty:
        raise ValueError('收盘原档缺失、错日或内容无效')
    # 与 discover._snapshot 一样从原档往返精度读取报价，资金另走正式金额核验。
    quotes = pd.read_csv(folder / 'market.csv', float_precision='round_trip',
                         usecols=['code', 'name', 'close', 'pct', 'volume', 'net_main']).set_index('code')
    label = sources.saved_source(folder, quotes)
    rows = quotes.loc[batch.rows.index].rename(columns={'net_main': 'reported_net'})
    rows = rows.loc[rows.close.gt(0) & rows.volume.gt(0) & rows.pct.notna()].copy()
    rows['quote'] = '腾讯' if '腾讯' in label else '东财' if sources.source_kind(label) == '东财' else ''
    rows['source'] = batch.source if not batch.issue else ''
    rows['amount'] = batch.rows.amount
    rows['net_main'] = batch.rows.net_main if not batch.issue else None
    return rows


def _noon(folder, typical):
    # 老午间摘录没有日期列，仅凭目录名无法排除错日。
    if not (folder / 'midday.csv').is_file():
        return flow_audit.Batch('', pd.DataFrame(), '缺午间档')
    if not (folder / 'midday.sha256').is_file():
        return flow_audit.Batch('', pd.DataFrame(), '午间缺日期校验')
    return flow_audit.batch(folder, midday=True, typical=typical)


def _facts(day, rows, noon):
    # _history 附带行业查档；只允许隔离树缺档分支，且不采用该分支的行业结果。
    if paths.HOME != paths.ROOT or paths.day_dir(day).exists():
        raise ValueError('问答核对需要独立树空白日档目录')
    source, = rows.source.unique()
    quote, = rows.quote.unique()
    reason = noon.issue or ('午间与收盘异源' if noon.source != source else '')
    am = {} if reason else noon.rows.net_main.dropna().to_dict()
    amounts = {} if reason else noon.rows.amount.dropna().to_dict()
    history_rows, segments = {}, {}
    for r in rows.itertuples():
        code = r.Index
        net = None if pd.isna(r.net_main) else r.net_main
        # discover 的槽位依次为名称、行业、涨跌幅、收盘、量比、净额；未接字段留空。
        history_rows[code] = [r.name, None, r.pct, r.close, None, net]
        morning = am.get(code)
        flow = dict(source=source, amount=None if pd.isna(r.amount) else r.amount,
                    net=None if pd.isna(r.reported_net) else r.reported_net,
                    am=morning, amAmount=amounts.get(code), issue=reason,
                    pm=round(net - morning, 2) if net is not None and morning is not None else None)
        segments[code] = web_stock._segments(flow, source, net)
    market = {day: dict(rows=history_rows, quote=quote, flow=source)}
    history = dialogue._history({'market': market}, [day])[day]
    return dict(quote=history['quote'], source=history['source'], dialogue=history['rows'], web_stock=segments)


def compare_day(daily: Path, day: str, revision: str) -> dict:
    rows = read_market(day, revision)
    result = dict(day=day, revision=revision, match=False)
    if rows.empty:
        return dict(result, issue='历史版缺失、错日或无有效报价')
    folder = daily / day
    for filename, hashes in [('market.csv', rows.market_sha256), ('source.txt', rows.source_sha256)]:
        file = folder / filename
        digest = sha256(file.read_bytes()).hexdigest() if file.is_file() else 'missing'
        if not hashes.eq(digest).fillna(False).all():
            return dict(result, issue=f'{filename} 与历史修订不符')
    original = _original(folder)
    noon = _noon(folder, len(original))
    old, new = _facts(day, original, noon), _facts(day, rows, noon)
    changes = {}
    for field in ('dialogue', 'web_stock'):
        a, b = old[field], new[field]
        changes[field] = sorted(c for c in a.keys() | b.keys() if a.get(c) != b.get(c))
    example = {key: {field: side[field].get('sh600000') for field in changes}
               for key, side in [('csv', old), ('parquet', new)]}
    result.update(quote=new['quote'], source=new['source'], noon_source=noon.source,
                  noon_sha256=None if noon.issue else sha256((folder / 'midday.csv').read_bytes()).hexdigest(),
                  rows=len(rows), available_at=int(rows.available_at.count()),
                  net_count=sum(row[2] is not None for row in new['dialogue'].values()),
                  segments=Counter(issue or '可拆' for _, _, issue in new['web_stock'].values()),
                  different_codes=changes, example_sh600000=example, match=old == new)
    return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('daily', type=Path)
    args = parser.parse_args()
    manifest = paths.ROOT / 'data/history-test/run-3.json'
    days = json.loads(manifest.read_text(encoding='utf-8-sig'))['days']
    report = [compare_day(args.daily, d['day'], d['revision']) for d in days if 'revision' in d]
    print(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2))
    if not report or not all(item['match'] for item in report):
        raise SystemExit(1)
