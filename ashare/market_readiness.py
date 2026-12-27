"""每日公开行情档案检查。只读本机文件，输出 JSON，不采集、不发布。"""
import argparse
from contextlib import closing
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import sqlite3

import numpy as np
import pandas as pd

from . import (board, exchange_calendar as calendar, flow_audit, link_auction, link_flows, link_router,
               link_store, overseas, paths, sources)


BJ = link_store.BJ
BAD_DATA = (OSError, ValueError, TypeError, LookupError, AttributeError, OverflowError)


def _overseas(target, now):
    last = overseas._weekday_before(target)
    before = overseas._weekday_before(last)
    cutoff = min(now, datetime.combine(target, time(9, 30), BJ))
    rows = {}
    for symbol, (name, _, _) in overseas._MARKETS.items():
        if symbol == overseas._CN:
            continue
        ready = overseas._ready(symbol, last)
        try:
            bars = overseas._load(paths.DATA/'overseas'/f'{symbol}.csv', symbol, cutoff)
            gap = '' if last in bars and before in bars else '休市或缺相邻收盘'
        except overseas._DATA_ERRORS:
            bars, gap = {}, '缺档或日线无效'
        if ready > cutoff:
            gap = '尚未到当地收盘核验时点'
        latest = max(bars, default=None)
        rows[symbol] = dict(name=name, source='腾讯' if symbol in (*overseas._US, 'hkHSI') else 'Naver',
                            latest=str(latest) if latest else None,
                            ready_at=ready.isoformat(), gap=gap)
    return dict(target=str(target), required=[str(before), str(last)], sources=rows,
                comparable=sum(not r['gap'] for r in rows.values()), expected=len(rows),
                note='ready_at 是当地收盘加延迟后的北京时间，实际接收时间未知。缺档不计算单日变化。')


def _peers(day):
    # R9 的 signal 是确认日，asof 仅代表成员归属，不能据此提前使用当日收益。
    file = paths.DATA/'research/evo-r9/sector.csv'
    frame = pd.read_csv(file, usecols=['signal', 'asof', 'code', 'relative', 'peers'])
    signal = pd.to_datetime(frame.signal, errors='coerce', format='%Y-%m-%d')
    asof = pd.to_datetime(frame['asof'], errors='coerce', format='%Y-%m-%d')
    valid = (signal.le(day) & asof.lt(signal) & frame.code.fillna('').map(board.is_main)
             & np.isfinite(pd.to_numeric(frame.relative, errors='coerce'))
             & pd.to_numeric(frame.peers, errors='coerce').ge(10)
             & ~frame.duplicated(['signal', 'code'], keep=False))
    latest = signal[valid].max()
    same = valid & frame.signal.eq(day)
    return dict(latest=None if pd.isna(latest) else latest.date().isoformat(),
                latest_membership=frame.loc[valid & signal.eq(latest), 'asof'].max() if valid.any() else None,
                membership=frame.loc[same, 'asof'].max() if same.any() else None,
                matched=int(same.sum()), excluded=int((frame.signal.eq(day) & ~valid).sum()),
                note='仅统计同日候选同业观察，未覆盖项不计相对强度。')


def _daily(day, typical):
    folder = paths.day_dir(day)
    audit = flow_audit.inspect(day, typical)
    close, noon = audit.close, audit.noon
    frame = sources.saved_table(folder/'market.csv', require_date=True)
    pending = folder/'published.txt'
    gap = '' if close.quotes_ok else close.issue
    if pending.is_file() and pending.read_text(encoding='utf-8-sig').strip() not in ('已发布', '等盘中页'):
        gap = '收盘档待发布'
    quotes = None
    if frame is not None and not frame.empty and not gap:
        valid, rejected = link_router.check(link_router.records(frame), set(frame.code), day, None, 'close')
        quotes = len(valid)
        if rejected:
            gap = f'{len(rejected)} 只报价未通过量价核验'
    if not quotes and not gap:
        gap = '无有效收盘报价'
    noon_dated = 'trade_date' in noon.rows or (folder/'midday.sha256').is_file()
    if not noon_dated and not noon.rows.empty:
        noon.issue = '午间无日期凭据'
    paired = audit.split if not (gap or close.issue or noon.issue) else None
    return dict(day=day, close_gap=gap, quotes=quotes, reference_count=typical or None,
                midday_covered=noon.count if not noon.issue else None,
                midday_eligible=len(noon.rows) if noon_dated and not noon.rows.empty else None,
                quote_source=sources.saved_source(folder, frame) if quotes else None,
                close=close.detail, midday=noon.detail, split=paired,
                split_gap=gap or noon.issue or audit.reason,
                industry=int(close.rows.industry.replace(['-', ''], pd.NA).count())
                if not gap and 'industry' in close.rows else None,
                flow_covered=close.count if not gap and not close.issue else None,
                eligible=len(close.rows) if not gap else None)


def _supplement(day, now):
    from .recovered_recap import snapshot
    frame, source, _ = snapshot(day)
    received = datetime.fromisoformat(source['retrieved_at_range'][-1])
    stamp = datetime.strptime(source['quote_time_range'][-1], '%Y%m%d%H%M%S').replace(tzinfo=BJ)
    if str(stamp.date()) != day or not stamp <= received <= now:
        raise ValueError('补取时点不符')
    return dict(day=day, quote_at=stamp.isoformat(), received_at=received.isoformat(),
                received=len(frame), expected=source['requested'], matched_flow=int(frame.net_main.count()),
                use='腾讯事后补取，新浪资金仅按价额匹配，不能补正式收盘或推算午后净额')


def _comparison(day, now):
    data = link_flows.run(day, online=False)
    rows = []
    for name, pair in data['comparison'].items():
        if name == 'raw_rank':  # 含 ST 及未通过价额核对的行
            continue
        stamp = datetime.fromisoformat(data['sources'][name]['collected_at'])
        if stamp <= now and pair['pairs']:
            rows.append(dict(pair, probe_started=stamp.isoformat()))
    return rows


def _links(file, now, typical):
    # link_store.database 会建表，不适用于正在隔离试跑的只读目录。
    result = {}
    with closing(sqlite3.connect(file.resolve().as_uri()+'?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        # link_store.now 统一以北京时间整秒写入。先截断再取末批，避免晚到回执遮住历史。
        cutoff = now.astimezone(BJ).isoformat(timespec='seconds')
        for mode in ('live', 'replay'):
            row = db.execute('SELECT * FROM reports WHERE mode=? AND published<=? ORDER BY day DESC,id DESC LIMIT 1',
                             (mode, cutoff)).fetchone()
            if row is None:
                continue
            try:
                report = link_store.read(db, row['digest'])
                published = datetime.fromisoformat(row['published'])
                day = date.fromisoformat(row['day'])
                if (day > now.date() or published > now or published.astimezone(BJ).date() < day
                        or any(row[k] != report[k] for k in ('day', 'mode', 'slot'))):
                    raise ValueError('回执日期或模式不符')
                snap = report['snapshot']
                if (not snap['expected'] or len(snap['quotes']) != snap['received']
                        or snap['received'] + len(snap['missing']) != snap['expected']):
                    raise ValueError('覆盖计数不符')
                stamps = [q['quote_time'] for q in snap['quotes'].values() if q.get('quote_time')]
                if mode == 'live':
                    if len(stamps) != len(snap['quotes']):
                        raise ValueError('缺报价时点')
                    for stamp in set(stamps):
                        link_router.quote_lag(row['day'], stamp, published.astimezone(BJ), row['slot'])
                result[mode] = dict(day=row['day'], slot=row['slot'], published=row['published'],
                                    earliest_quote=min(stamps, default=None), latest_quote=max(stamps, default=None),
                                    expected=snap['expected'],
                                    limited=not typical or snap['expected'] < typical,
                                    received=snap['received'], missing=len(snap['missing']),
                                    differences=len(snap['conflicts']), issues=report['issues'],
                                    sources=[{k:e[k] for k in ('endpoint', 'completed', 'outcome',
                                                              'requested', 'received')} for e in report['events']])
            except BAD_DATA as exc:
                result[mode] = dict(gap=f'批次或原件未通过核验（{type(exc).__name__}）')
        # 续采可能没有发出任何请求，另列各接口最后一次尝试，不能视作已发布行情。
        last = db.execute('''SELECT day,endpoint,completed,requested,received,outcome FROM attempts
                             WHERE id IN (SELECT MAX(id) FROM attempts WHERE completed<=? GROUP BY endpoint)
                             ORDER BY endpoint''', (cutoff,))
        result['latest_attempts'] = [dict(r) for r in last if datetime.fromisoformat(r['completed']) <= now]
    result['use'] = '各模式最近交易日末批，仅核验该批范围。隔离试采及事后回放均不补正式档。'
    return result


def build(*, links_db=None):
    """检查当前已收盘的最近三个沪深交易日和对应的下一早盘。"""
    now = datetime.now(BJ)
    gaps = []
    result = dict(checked_at=now.isoformat(), gaps=gaps, status='degraded',
                  note='当前档案盘点。日档日期不证明当时已收到，历史缺档不作零值。')
    end = now.date() if now.time() >= time(15) else now.date()-timedelta(days=1)
    days = list(calendar.confirmed_sessions(end-timedelta(days=15), end))[-3:]
    if not days or end.year not in calendar.HOLIDAYS:
        gaps.append('交易日历未覆盖，无法确定应有收盘档')
        return result
    day = str(days[-1])
    target = calendar.next_session(days[-1])
    result['close_day'] = day
    info = sources.saved_table(paths.DATA/'info.csv')
    typical = len(info) if info is not None else 0
    if not typical:
        gaps.append('缺主板代码对照表，全市场覆盖未知')
    daily, comparisons = [], {}
    for d in reversed(days):
        key = str(d)
        try:
            row = _daily(key, typical)
        except BAD_DATA as exc:
            row = dict(day=key, close_gap=f'日档异常（{type(exc).__name__}）')
        daily.append(row)
        if row['close_gap']:
            gaps.append(f"{key} {row['close_gap']}，依赖该日的收盘及连续资金研究缺档")
        elif row['flow_covered']:
            try:
                pairs = _comparison(key, now)
                if pairs:
                    comparisons[key] = pairs
            except BAD_DATA as exc:
                gaps.append(f'{key} 资金探针无法核验（{type(exc).__name__}）')
    result.update(daily=daily, latest_close=next((r['day'] for r in daily if not r['close_gap']), None),
                  flow_comparisons=comparisons,
                  flow_note='同股价额核对后分源比较，腾讯榜单无逐行时标，仅作回看。空缺表示无法比较。')
    try:
        auction = sources.saved_table(paths.day_dir(day)/'auction.csv')
        if auction is None or auction.empty:
            raise ValueError('无有效竞价档')
        final = link_auction.run(day)['coverage']['final']
        result['auction'] = dict(day=day, rows=len(auction), eligible=final,
                                 note='竞价日档仅核撮合结果，缺逐行时标，不能重建竞价过程。')
        if not final:
            gaps.append('竞价结果没有有效主板样本')
    except BAD_DATA as exc:
        gaps.append(f'缺有效竞价日档，无法核对撮合结果（{type(exc).__name__}）')
    if not daily[0].get('split'):
        gaps.append('无法核实同源午后净额，不拆分资金')
    elif daily[0]['split'] < daily[0]['eligible']:
        gaps.append('部分个股缺同源有效午后净额，仅核对有效样本')
    if not daily[0].get('industry'):
        gaps.append('缺当日行业截面，不能证明同行覆盖')
    if not comparisons.get(day):
        gaps.append('最近收盘缺同日资金对照，跨源方向未知')
    for key, pairs in comparisons.items():
        if any(pair['opposite'] for pair in pairs):
            gaps.append(f'{key} 同股资金方向存在冲突，不能合并为一致信号')
    if (paths.DATA/'supplement-close'/f'{day}-sources').is_dir():
        try:
            result['supplement'] = _supplement(day, now)
        except BAD_DATA as exc:
            gaps.append(f'事后补取材料未通过核验（{type(exc).__name__}）')
    if target:
        result['overseas'] = _overseas(target, now)
        if result['overseas']['comparable'] < result['overseas']['expected']:
            gaps.append('海外收盘未齐，盘前仅列可比市场')
    else:
        gaps.append('下个早盘交易日未确认，暂停海外配对')
    try:
        result['peers'] = _peers(day)
    except BAD_DATA as exc:
        result['peers'] = dict(gap=f'同业观察缺失或无效（{type(exc).__name__}）')
    if not result['peers'].get('matched'):
        gaps.append('缺同日同业相对强度，不沿用旧观察')
    try:
        file = Path(links_db) if links_db else paths.DATA/'market-links/links.sqlite'
        result['links'] = _links(file, now, typical)
    except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
        result['links'] = dict(gap=f'试采库缺失或不可读（{type(exc).__name__}）')
    live = result['links'].get('live', {})
    trading = target == now.date() and now.time() >= time(9, 25)
    required_day = str(target) if trading else day
    slot = link_router.slot_at(now) if trading else 'close'
    if live.get('day') != required_day or live.get('slot') != slot:
        gaps.append(f'未核到 {required_day} {slot} 隔离试采，本档多源覆盖未知')
    elif live['limited'] or live['issues'] or live['missing'] or live['differences']:
        gaps.append('隔离试采仅覆盖部分样本或有差异，无法确认完整覆盖')
    elif slot == 'intraday':
        stamp = datetime.fromisoformat(required_day+'T'+live['earliest_quote']).replace(tzinfo=BJ)
        if now.replace(microsecond=0)-stamp > timedelta(seconds=60):
            gaps.append('盘中有报价已超过 60 秒，仅可回看')
    result['status'] = 'degraded' if gaps else 'ok'
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--links-db', type=Path, help='已存在的隔离试采 links.sqlite')
    args = parser.parse_args(argv)
    print(json.dumps(build(links_db=args.links_db), ensure_ascii=False, allow_nan=False, indent=2))


if __name__ == '__main__':
    main()
