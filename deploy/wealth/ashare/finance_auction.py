"""只对照公开收盘和下一交易日竞价，不读取简报名单或竞价标记文件内容。"""
from collections import Counter
from datetime import date
import json

from . import board, brief, exchange_calendar, finance_sessions as sessions, paths, sources


def _previous(market):
    return {r.code: r.close for r in market.itertuples()
            if board.is_main(r.code) and isinstance(r.name, str) and board.tradable_name(r.name)
            and brief._number(r.close) and r.close > 0 and brief._number(r.volume) and r.volume > 0}


def _following(day):
    start = date.fromisoformat(day)
    if start.isoformat() != day or not exchange_calendar.is_session(start):
        raise ValueError('前日不是已确认的交易日')
    target = exchange_calendar.next_session(start)
    if target is None:
        raise ValueError('无法确认下一交易日')
    return target.isoformat()


def read_auction(day: str, revision: str, target: str, auction_revision: str) -> dict:
    """指定相邻两日版本。rows 仅含有效代码与竞价原价、原涨幅，缺档不算零成交。"""
    if target != _following(day):
        raise ValueError('收盘和竞价必须是相邻交易日')
    previous = _previous(sessions.read_market(day, revision))
    _, meta = sessions._manifest(target, auction_revision)
    marker = sessions._DAILY / target / 'auction_picks.csv'
    marked = marker.resolve() == marker and marker.is_file()
    report = dict(day=day, target=target, revision=revision, auction_revision=auction_revision,
                  marker=marked, eligible=len(previous), rows={}, excluded={})
    if 'auction' not in meta['tables']:
        return dict(report, status='missing_auction', reason=meta['gaps']['auction'])
    if not marked:
        return dict(report, status='missing_marker')

    auction = sessions.read_session(target, auction_revision, 'auction')
    excluded = Counter()
    for r in auction.itertuples():
        if r.code not in previous:
            excluded['outside_previous'] += 1
        elif not isinstance(r.name, str) or not board.tradable_name(r.name):
            excluded['ineligible_name'] += 1
        elif not brief._number(r.amount) or r.amount <= 0:
            excluded['no_trade'] += 1
        elif not brief._number(r.close) or r.close <= 0 or not brief._number(r.pct):
            excluded['invalid_quote'] += 1
        elif abs((r.close / previous[r.code] - 1) * 100 - r.pct) > .011:
            # 无竞价昨收凭据，不能把价差直接判作除权，也不能借当天收盘档消除价差。
            excluded['price_mismatch'] += 1
        else:
            report['rows'][r.code] = {'price': r.close, 'pct': r.pct}
    return dict(report, status='ok', raw=len(auction), excluded=dict(excluded),
                missing_codes=len(previous.keys() - set(auction.code)),
                date_basis=meta['tables']['auction']['date_basis'])


def compare(revisions: dict[str, str]) -> dict:
    """与生产 brief._auction 对照。调用进程的 paths.DAILY 须指向相同的只读日档。"""
    if paths.DAILY != sessions._DAILY:
        raise ValueError('生产读取目录与公开日档不一致')
    reports = {}
    for day, revision in sorted(revisions.items()):
        target = _following(day)
        if target not in revisions:
            reports[target] = dict(day=day, target=target, status='no_target_version')
            continue
        item = read_auction(day, revision, target, revisions[target])
        new = item.pop('rows')
        market = sources.saved_table(paths.day_dir(day) / 'market.csv', require_date=True)
        if market is None:
            raise ValueError(f'{day} 原收盘档不可核')
        previous = _previous(market)
        old = brief._auction(target, previous)
        if item['status'] != 'ok':
            if old:
                raise ValueError(f'{target} 生产有竞价但版本或标记缺失')
            reports[target] = item
            continue
        raw = sources.saved_table(paths.day_dir(target) / 'auction.csv')
        if raw is None:
            raise ValueError(f'{target} 原竞价档不可核')
        # 生产只返回通过核验的涨幅；另核对整张原表，覆盖被剔除的价格和涨幅。
        original = raw.set_index('code')[['close', 'pct']]
        saved = sessions.read_session(target, revisions[target], 'auction').set_index('code')[['close', 'pct']]
        left, right = original.align(saved, join='inner', axis=0)
        changed = left.ne(right) & ~(left.isna() & right.isna())
        prices = original.close.to_dict()
        common = old.keys() & new.keys()
        archived = _previous(sessions.read_market(day, revision))
        item.update(old_valid=len(old), new_valid=len(new), old_excluded=len(raw) - len(old),
                    new_excluded=sum(item['excluded'].values()), common=len(common),
                    raw_code_diff=len(original.index.symmetric_difference(saved.index)),
                    raw_price_diff=int(changed.close.sum()), raw_pct_diff=int(changed.pct.sum()),
                    prior_diff=sum(previous.get(c) != archived.get(c) for c in previous.keys() | archived.keys()),
                    code_diff=len(old.keys() ^ new.keys()),
                    price_diff=sum(prices[c] != new[c]['price'] for c in common),
                    pct_diff=sum(old[c] != new[c]['pct'] for c in common))
        reports[target] = item
    return reports


if __name__ == '__main__':
    # 独立进程只给原函数绑定公开日档；多版本时必须明确选择，不能按文件时间猜版本。
    paths.DAILY = sessions._DAILY
    versions = {}
    for folder in sorted(sessions._STORE.glob('????-??-??')):
        ids = [path.parent.name for path in folder.glob('*/manifest.json')]
        if len(ids) != 1:
            raise ValueError(f'{folder.name} 请显式传入版本调用 compare')
        versions[folder.name] = ids[0]
    results = compare(versions)
    print(json.dumps(results, ensure_ascii=False, indent=2))
    checked = [row for row in results.values() if row['status'] == 'ok']
    if not checked or any(row['old_excluded'] != row['new_excluded'] or
                          any(v for k, v in row.items() if k.endswith('_diff')) for row in checked):
        raise SystemExit(1)
