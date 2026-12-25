"""主动选股的收盘程序初筛。只读研究日及以前的本机档案。"""
from datetime import date
from itertools import islice

import numpy as np
import pandas as pd

from . import board, brief_changes, exchange_calendar, flow_audit, horizons, paths, patterns, sources


def _industries(rows, prior, gaps):
    # info.csv 会随时间覆盖，历史筛选只能借用此前留有日期的行业截面。
    sector = rows.reindex(columns=['industry']).industry.replace(['', '-'], pd.NA)
    if sector.isna().any():
        for day in prior:
            folder = paths.day_dir(day)
            if not (folder/'market.csv').is_file():
                continue
            summary = brief_changes._read(folder/'summary.json', day)
            if not summary or summary.get('partial_snapshot') or (folder/'rebuild_snapshot.pending').exists():
                continue
            old = sources.saved_table(folder/'market.csv', require_date=True)
            if old is None or 'industry' not in old:
                continue
            labels = old.set_index('code').industry.replace(['', '-'], pd.NA).reindex(rows.index)
            count = (sector.isna() & labels.notna()).sum()
            if count:
                sector = sector.fillna(labels)
                gaps.append(f'{count} 只沿用 {day} 收盘行业，分类变动待核。')
                break
    if sector.isna().any():
        gaps.append(f'{sector.isna().sum()} 只缺行业，不参与同行比较。')
    return sector.fillna('')


def _history(rows, days, gaps):
    """交易日历留空停牌与整日缺档，均线还原到研究日价格口径。"""
    fields = ['close', 'volume', 'adj']
    try:
        bars = pd.read_csv(paths.DATA/'bars.csv.gz', usecols=['date', 'code', *fields],
                           float_precision='round_trip')
    except (OSError, EOFError, ValueError):
        gaps.append('日线缺档或不可读，无法核对趋势和收盘新高。')
        return
    bars = bars.loc[bars.date.isin(days) & bars.code.isin(rows.index)].copy()
    bars[fields] = bars[fields].apply(pd.to_numeric, errors='coerce')
    valid = np.isfinite(bars[fields]).all(axis=1) & bars[fields].gt(0).all(axis=1)
    bars = bars.loc[valid & ~bars.duplicated(['code', 'date'], keep=False)]
    raw = bars.loc[bars.date == days[-1]].set_index('code').reindex(rows.index)
    matched = np.isclose(raw.close, rows.close, rtol=0, atol=.0001)
    rows['bar_ok'] = matched
    if not matched.all():
        gaps.append(f'{(~matched).sum()} 只当日日线缺失或收盘价不符，未计算对应走势。')
    prices = (bars.close * bars.adj).groupby([bars.code, bars.date]).first().unstack()
    prices = prices.reindex(index=rows.index, columns=days).div(raw.adj.where(matched), axis=0)
    if len(days) >= 21:
        rows['ma20'] = prices.iloc[:, -20:].mean(axis=1, skipna=False)
        change = (prices.iloc[:, -1] / prices.iloc[:, -21] - 1) * 100
        rows['r20'] = change.where(prices.iloc[:, -21:].notna().all(axis=1))
        rows['peer'], rows['peers'] = horizons._relative(rows.r20.to_numpy(float), rows.sector.to_numpy(str))
    if len(days) == 61:
        rows['ma60'] = prices.iloc[:, -60:].mean(axis=1, skipna=False)
        rows['top'] = prices.iloc[:, :-1].max(axis=1, skipna=False)


def _lists(day, rows, gaps):
    folder = paths.day_dir(day)
    summary = brief_changes._read(folder/'summary.json', day)
    try:
        picks = pd.read_csv(folder/'picks.csv', dtype={'code': str})
    except (OSError, ValueError):
        gaps.append('四榜缺档或不可读，无法判断榜外。')
        return {}, False
    if (not {'code', 'list', 'close'} <= set(picks) or not picks['list'].isin(patterns.PATTERNS).all()
            or ('trade_date' in picks and not picks.trade_date.eq(day).all())):
        gaps.append('四榜日期或字段待核，无法判断榜外。')
        return {}, False
    prices = pd.to_numeric(picks.close, errors='coerce')
    match = np.isclose(prices, picks.code.map(rows.close), rtol=0, atol=.0001)
    if 'name' in picks:
        match &= picks.name.eq(picks.code.map(rows.name)).to_numpy()
    selected = {}
    for code, kind in zip(picks.code[match], picks['list'][match]):
        selected.setdefault(code, set()).add(patterns.PATTERNS[kind])
    pool = sources.saved_table(folder/'zt.csv')
    sealed = {c for c, groups in selected.items() if groups & {'首板', '连板'}}
    complete = (match.all() and pool is not None and 'zt' not in (summary.get('pool_missing') or [])
                and len(pool) == summary.get('zt') and set(pool.code) == sealed
                and (len(pool) > 0 or (folder/'zt.empty').is_file()))
    if not complete:
        gaps.append('四榜与收盘行情或涨停池未完整核对，仅列可匹配记录，不判定榜外。')
    return selected, bool(complete)


def _sectors(rows):
    result = []
    for name, group in rows[rows.sector.ne('')].groupby('sector'):
        mid = group.pct.median()
        detail = [f'当日涨幅中位数 {mid:+.2f}%', f'上涨 {group.pct.gt(0).sum()}/{len(group)} 家']
        moves = group.r20.dropna()
        if len(moves):
            detail.append(f'近20日中位数 {moves.median():+.2f}%（{len(moves)} 家）')
        for label, values in [('全天', group.net), ('午后', group.pm)]:
            n = values.count()
            detail.append(f'{label}净流入 {values.gt(0).sum()}/{n} 家' if n else f'{label}资金待核')
        result.append(dict(name=name, detail='，'.join(detail), median=float(mid), size=len(group)))
    return sorted(result, key=lambda r: (-r['median'], -r['size'], r['name']))


def _candidates(rows, lists, complete, values, source):
    result = []
    for q in rows.sort_values('peer', ascending=False, kind='stable').itertuples():
        code = q.Index
        original = lists.get(code, set())
        groups = {}
        if q.close > q.ma20 > q.ma60 > 0 and q.peer > 0:
            groups['趋势波段'] = f'收盘 {q.close:.2f} 高于20日线 {q.ma20:.2f}，20日线高于60日线 {q.ma60:.2f}'
        if q.close > q.top * (1 + horizons.EPS):
            groups['收盘新高'] = f'收盘 {q.close:.2f} 超过此前60日最高收盘 {q.top:.2f}'
        for label in patterns.PATTERNS.values():
            if label in original:
                groups[label] = f'当日{label}榜，收盘 {q.close:.2f}，涨跌 {q.pct:+.2f}%'
        if code in values:
            groups['中长期价值'] = '当日简报价值组，已披露利润、同比增速和市盈率均为正'
        if not groups:
            continue
        origin = '、'.join(sorted(original)) if original else ('四榜外' if complete else '四榜归属待核')
        evidence = [origin]
        risks = []
        if pd.notna(q.peer):
            evidence.append(f'近20日 {q.r20:+.2f}%，相对另 {q.peers} 家同行中位数 {q.peer:+.2f} 个百分点')
            if q.peer <= 0:
                risks.append('近20日未跑赢同行')
        else:
            risks.append('近20日同行对比不足')
        if q.pct < 0:
            risks.append(f'当日下跌 {abs(q.pct):.2f}%')
        if q.close < q.ma20:
            risks.append('收盘低于20日线')
        for label, amount in [(f'{source}全天', q.net), ('午后', q.pm)]:
            if pd.isna(amount):
                risks.append(f'{label}资金待核')
            elif amount == 0:
                evidence.append(f'{label}净额为零')
            else:
                direction = '净流入' if amount > 0 else '净流出'
                text = f'{abs(amount)/1e4:.2f} 万元' if abs(amount) >= 100 else f'{abs(amount):.2f} 元'
                (evidence if amount > 0 else risks).append(f'{label}{direction} {text}')
        for group, basis in groups.items():
            risk = '，'.join(risks) or '持续性、经营依据及延迟后能否成交待核'
            result.append(dict(code=code, name=q.name, industry=q.sector or '行业待核', group=group,
                               reason='，'.join([basis, *evidence]), risk=risk, origin=origin))
    return result


def _industry_snapshot(day, rows):
    """按选股日查询当时生效的证监会分类。更新日与查询日分别记录。"""
    from . import bars
    with bars.bs_session() as bs:
        query = bs.query_stock_industry(date=day)
        # BaoStock 的批量读取仍调用 pandas 2 已移除的 DataFrame.append。
        records = []
        while query.error_code == '0' and query.next():
            records.append(query.get_row_data())
        frame = pd.DataFrame(records, columns=query.fields)
        if query.error_code != '0' or frame.empty:
            raise ValueError('无行业截面')
    frame = frame.loc[frame.industryClassification == '证监会行业分类'].copy()
    frame['code'] = frame.code.str.replace('.', '', regex=False)
    frame = frame.loc[~frame.code.duplicated(keep=False)].set_index('code').reindex(rows.index)
    updated = pd.to_datetime(frame.updateDate, format='%Y-%m-%d', errors='coerce')
    matching = frame.code_name.fillna('').map(board.clean_name).eq(rows.name.map(board.clean_name))
    valid = matching & updated.le(pd.Timestamp(day)) & ~frame.industry.fillna('').isin(['', '-'])
    if not valid.any():
        raise ValueError('无可核行业分类')
    return frame.loc[valid, ['industry', 'updateDate']]


def build(day: str, *, query_industry=False) -> dict:
    """返回全量分类记录，同一代码可以出现在不同组，供展示端按个人设置过滤。"""
    gaps = []
    result = dict(day=day, coverage='未完成收盘初筛', gaps=gaps, industries=[], candidates=[])
    try:
        when = date.fromisoformat(day)
    except (ValueError, TypeError):
        gaps.append('研究日格式无效，应为 YYYY-MM-DD。')
        return result
    if str(when) != day or not exchange_calendar.is_session(when):
        gaps.append('研究日非交易日或交易日历未核实。')
        return result
    audit = flow_audit.inspect(day, 0)
    close, noon = audit.close, audit.noon
    if not close.quotes_ok or not {'volume', 'close'} <= set(close.rows):
        gaps.append(close.issue or '收盘行情字段不全')
        if noon.quotes_ok:
            gaps.append('有午间档，不能代替当日收盘。')
        return result
    rows = close.rows.loc[close.rows.index.map(board.is_main)].copy()
    fields = ['close', 'volume', 'pct']
    rows[fields] = rows[fields].apply(pd.to_numeric, errors='coerce')
    rows = rows[np.isfinite(rows[fields]).all(axis=1) & rows.close.gt(0) & rows.volume.gt(0)].copy()
    if rows.empty:
        gaps.append('收盘档没有价格、涨跌幅与成交量有效的非 ST 主板股票。')
        return result
    if len(rows) < len(close.rows):
        gaps.append(f'{len(close.rows)-len(rows)} 只报价或成交量无效，已排除。')
    rows['net'] = rows.net_main if not close.issue else np.nan
    rows['pm'] = np.nan
    if audit.reason:
        gaps.append(f'午后资金未全量核实，{audit.reason}。')
    if audit.split:
        if 'trade_date' not in noon.rows and not (paths.day_dir(day)/'midday.sha256').is_file():
            gaps.append('午间档缺日期凭据，不能推算午后净额。')
        else:
            invalid = sources.invalid_splits(rows, noon.rows)
            am = noon.rows.reindex(rows.index)
            paired = rows.amount.gt(am.amount) & ~rows.index.isin(invalid)
            rows['pm'] = (rows.net - am.net_main).round(2).where(paired)
    if rows.net.isna().any() or rows.pm.isna().any():
        gaps.append(f'全天资金缺口 {rows.net.isna().sum()} 只，午后缺口 {rows.pm.isna().sum()} 只，均未补零。')
    prior = list(islice(brief_changes._prior_days(day), 60))
    rows['current_industry'] = rows.industry.fillna('').isin(['', '-']).eq(False) if 'industry' in rows else False
    if query_industry and not rows.current_industry.any():
        try:
            snapshot = _industry_snapshot(day, rows)
        except (OSError, ValueError, KeyError, AttributeError, IndexError, ImportError) as exc:
            gaps.append(f'BaoStock 当日行业未核实（{type(exc).__name__}）。')
        else:
            result['classification'] = dict(source='BaoStock 证监会行业分类', as_of=day,
                                            updated=snapshot.updateDate.to_dict())
            rows['industry'] = snapshot.industry
            rows['current_industry'] = rows.industry.notna()
            gaps.append(f'收盘源无行业，按 {day} 查询证监会分类，匹配 {len(snapshot)} 只。')
    rows['sector'] = _industries(rows, [] if 'classification' in result else prior, gaps)
    rows['bar_ok'] = False
    rows[['ma20', 'ma60', 'r20', 'peer', 'peers', 'top']] = np.nan
    _history(rows, prior[::-1] + [day], gaps)
    lists, complete = _lists(day, rows, gaps)
    memberships = brief_changes._previous(day, {'short', 'pull', 'trend', 'value'})
    if memberships is None:
        gaps.append('当日完整简报分类缺档，中长期价值组待核。')
    values = {c for c, labels in (memberships or {}).items() if 'value' in labels}
    result['industries'] = _sectors(rows)
    candidates = _candidates(rows, lists, complete, values, close.source if not close.issue else '')
    result['candidates'] = candidates
    # 后续的同行与落选对照沿用选股日全体样本。空值与资金净额为零分别保留。
    universe = {}
    for q in rows.itertuples():
        universe[q.Index] = dict(name=q.name, industry=q.sector, close=float(q.close),
                                 pct=float(q.pct), volume=float(q.volume), bar_ok=bool(q.bar_ok),
                                 current_industry=bool(q.current_industry),
                                 net=None if pd.isna(q.net) else float(q.net),
                                 pm=None if pd.isna(q.pm) else float(q.pm), groups=[],
                                 origin='四榜外' if complete else '四榜归属待核')
    for c in candidates:
        stock = universe[c['code']]
        stock['groups'].append(c['group'])
        stock['origin'] = c['origin']
    result.update(universe=universe, flow_source=close.source, lists_ok=complete)
    if not candidates:
        gaps.append('可核资料中无四榜或价值组记录，也未发现均线多头且跑赢同行或60日收盘新高。')
    result['coverage'] = (f'{day} 沪深非 ST 主板程序初筛 {len(rows)} 只，行业 {len(result["industries"])} 个，'
                          f'60日连续对照 {rows.top.count()} 只，20日同行可比 {rows.peer.count()} 只，'
                          f'{close.source if not close.issue else ""}全天资金 {rows.net.count()} 只，'
                          f'同源午后 {rows.pm.count()} 只，候选去重 {len({c["code"] for c in candidates})} 只。'
                          '程序初筛不计作 AI 研究。')
    return result
