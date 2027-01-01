"""主动选股的收盘程序初筛。只读研究日及以前的本机档案。"""
from datetime import date, datetime, timedelta, timezone
from itertools import islice
from unicodedata import normalize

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
        moves = prices.iloc[:, -21:].pct_change(axis=1, fill_method=None).iloc[:, 1:]
        rows['volatility'] = moves.std(axis=1, skipna=False) * 100
        rows['up_days'] = moves.gt(0).sum(axis=1).where(rows.r20.notna())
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
    picks = picks.drop_duplicates()
    prices = pd.to_numeric(picks.close, errors='coerce')
    match = np.isclose(prices, picks.code.map(rows.close), rtol=0, atol=.0001)
    if 'name' in picks:
        match &= picks.name.eq(picks.code.map(rows.name)).to_numpy()
    selected = {}
    for code, kind in zip(picks.code[match], picks['list'][match]):
        selected.setdefault(code, set()).add(patterns.PATTERNS[kind])
    pool = sources.saved_table(folder/'zt.csv')
    sealed = {c for c, groups in selected.items() if groups & {'首板', '连板'}}
    complete = (match.all() and not picks.duplicated(['list', 'code']).any()
                and pool is not None and 'zt' not in (summary.get('pool_missing') or [])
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
        leader = group.net.idxmax() if group.net.notna().all() else None
        rest = float(group.net.drop(leader).sum()) if leader and len(group) > 1 else None
        if rest is not None:
            detail.append(f'剔除净额最大股 {leader} 后 {rest/1e4:+.2f} 万元')
        result.append(dict(name=name, detail='，'.join(detail), median=float(mid), size=len(group),
                           breadth=float(group.pct.gt(0).mean()), leader=leader, ex_leader=rest))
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


def _industry_archive(day, cutoff, market_sha256):
    import json
    from . import evo_store, link_history
    meta = json.loads((paths.DATA/'research-evidence'/day/'industry.json').read_bytes())
    digest = meta.pop('digest')
    at = link_history._instant(meta['received'])
    if (meta['as_of'] != day or meta['source'] != 'BaoStock 证监会行业分类'
            or str(at.date()) != day or at.hour < 15 or at > cutoff or not market_sha256
            or meta['market_sha256'] != market_sha256 or digest != evo_store.digest(meta)):
        raise ValueError('分类回执与收盘原件不符')
    labels = {c:v for c,v in meta.pop('labels').items() if v and v != '-'
              and date.fromisoformat(meta['updated'][c]) <= at.date()}
    return meta, labels


def build(day: str, *, query_industry=False, industry_at=None) -> dict:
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
    rows = close.rows.loc[close.rows.index.map(board.is_main) & close.rows.name.map(
        lambda name: board.tradable_name(normalize('NFKC', name)))].copy()
    fields = ['close', 'volume', 'pct']
    rows[fields] = rows[fields].apply(pd.to_numeric, errors='coerce')
    rows = rows[np.isfinite(rows[fields]).all(axis=1) & rows.close.gt(0) & rows.volume.gt(0)].copy()
    if rows.empty:
        gaps.append('收盘档没有价格、涨跌幅与成交量有效的非 ST 主板股票。')
        return result
    if len(rows) < len(close.rows):
        gaps.append(f'{len(close.rows)-len(rows)} 只名称、报价或成交量不符，已排除。')
    rows['net'] = rows.net_main if not close.issue else np.nan
    rows['pm'] = np.nan
    rows[['pm_share', 'pm_reaction']] = np.nan
    if audit.reason:
        gaps.append(f'午后资金未全量核实，{audit.reason}。')
    if audit.split:
        if 'trade_date' not in noon.rows and not (paths.day_dir(day)/'midday.sha256').is_file():
            gaps.append('午间档缺日期凭据，不能推算午后净额。')
        else:
            am = noon.rows.reindex(rows.index)
            segment = flow_audit.afternoon(rows, am, close.label, noon.label)
            if close.label != noon.label or close.label == sources.MIXED_SINA_SOURCE:
                gaps.append('午间与收盘报价来源不一致或混合，无法核对同源午后区间。')
            rows['pm'] = (rows.net - am.net_main).round(2).where(segment.pm_share.notna())
            rows['pm_share'] = segment.pm_share / 100
            rows['pm_reaction'] = segment.pm_price_pct / 100
            if 'close' in am:
                noon_price = pd.to_numeric(am.close, errors='coerce')
                rows['pm_reaction'] = (rows.close / noon_price.where(noon_price.gt(0)) - 1).where(rows.pm.notna())
    if rows.net.isna().any() or rows.pm.isna().any():
        gaps.append(f'全天资金缺口 {rows.net.isna().sum()} 只，午后缺口 {rows.pm.isna().sum()} 只，均未补零。')
    prior = list(islice(brief_changes._prior_days(day), 60))
    rows['current_industry'] = rows.industry.fillna('').isin(['', '-']).eq(False) if 'industry' in rows else False
    archive = paths.DATA/'research-evidence'/day/'industry.json'
    if industry_at and not rows.current_industry.any() and archive.is_file():
        from . import link_history
        try:
            meta, labels = _industry_archive(day,industry_at,close.rows.attrs['market_sha256'])
            rows['industry'] = pd.Series(labels, dtype=object)
            rows['current_industry'] = rows.industry.notna()
            result['classification'] = meta
        except link_history.BAD:
            gaps.append('当日行业补采原件或时点待核。')
    if query_industry and not rows.current_industry.any():
        try:
            snapshot = _industry_snapshot(day, rows)
        except (OSError, ValueError, KeyError, AttributeError, IndexError, ImportError) as exc:
            gaps.append(f'BaoStock 当日行业未核实（{type(exc).__name__}）。')
        else:
            result['classification'] = dict(source='BaoStock 证监会行业分类', as_of=day,
                                            received=datetime.now(timezone(timedelta(hours=8))).isoformat(),
                                            updated=snapshot.updateDate.to_dict())
            rows['industry'] = snapshot.industry
            rows['current_industry'] = rows.industry.notna()
            gaps.append(f'收盘源无行业，按 {day} 查询证监会分类，匹配 {len(snapshot)} 只。')
    rows['sector'] = _industries(rows, [] if 'classification' in result else prior, gaps)
    rows['bar_ok'] = False
    rows[['ma20', 'ma60', 'r20', 'peer', 'peers', 'top', 'volatility', 'up_days']] = np.nan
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
    quote_cutoff = datetime.now(timezone(timedelta(hours=8)))
    for q in rows.itertuples():
        universe[q.Index] = dict(name=q.name, industry=q.sector, close=float(q.close),
                                 pct=float(q.pct), volume=float(q.volume), bar_ok=bool(q.bar_ok),
                                 current_industry=bool(q.current_industry),
                                 net=None if pd.isna(q.net) else float(q.net),
                                  pm=None if pd.isna(q.pm) else float(q.pm), groups=[],
                                  origin='四榜外' if complete else '四榜归属待核')
        provider = _quote_provider(close.label, getattr(q, 'quote_source', None))
        stamp = _visible(getattr(q, 'available_at', None), day, close=True)
        if provider and stamp and datetime.fromisoformat(stamp) <= quote_cutoff:
            received = _visible(getattr(q, 'collected_at', None), day, close=True)
            universe[q.Index].update(available_at=stamp, quote_source=provider,
                                     collected_at=received or None, market_sha256=close.rows.attrs.get('market_sha256'))
    for c in candidates:
        stock = universe[c['code']]
        stock['groups'].append(c['group'])
        stock['origin'] = c['origin']
    result.update(universe=universe, flow_source=close.source, quote_source=close.label, lists_ok=complete,
                  market_sha256=close.rows.attrs.get('market_sha256'))
    result['research'] = research(day, rows, result)
    if not candidates:
        gaps.append('可核资料中无四榜或价值组记录，也未发现均线多头且跑赢同行或60日收盘新高。')
    result['coverage'] = (f'{day} 沪深非 ST 主板程序初筛 {len(rows)} 只，行业 {len(result["industries"])} 个，'
                          f'60日连续对照 {rows.top.count()} 只，20日同行可比 {rows.peer.count()} 只，'
                          f'{close.source if not close.issue else ""}全天资金 {rows.net.count()} 只，'
                          f'同源午后 {rows.pm.count()} 只，候选去重 {len({c["code"] for c in candidates})} 只。'
                          '程序初筛不计作 AI 研究。')
    return result


def _visible(stamp, day, *, close=False):
    # 交易日、采集和封包时刻都不能证明供应商何时发布。
    if not isinstance(stamp, str):
        return ''
    try:
        at = datetime.fromisoformat(stamp)
    except ValueError:
        return ''
    if at.tzinfo is None:
        return ''
    at = at.astimezone(timezone(timedelta(hours=8)))
    if str(at.date()) > day or (close and (str(at.date()) != day or at.hour < 15)):
        return ''
    return at.isoformat()


def _quote_provider(label, provider):
    # 混合批次只认行内标记，不能凭资金来源或净额是否缺失猜行情源。
    if label == sources.MIXED_SINA_SOURCE or ('腾讯补' in label and sources.source_kind(label)):
        return provider if provider in ('东财', '腾讯') else ''
    expected = {'东财': '东财', sources.EM_SINA_SOURCE: '东财', sources.SINA_SOURCE: '腾讯',
                sources.QQ_SOURCE: '腾讯'}.get(label, '')
    return expected if pd.isna(provider) or provider == expected else ''


def _research_sources(day, q, scan, industry, evidence, report):
    stock = scan['universe'][q.Index]
    quote = _quote_provider(scan['quote_source'], getattr(q, 'quote_source', None)) or '收盘档来源待核'
    flow = scan['flow_source']
    visible = stock.get('available_at', '')
    records = []

    def add(kind, provider, fact, *, stamp='', visible_date=None, against=False, required=False):
        records.append(dict(kind=kind, source=provider, source_id=provider, visible=stamp, fact=fact,
                            stance='反对' if against else '支持', required=required))
        if visible_date:
            records[-1].update(visible_date=visible_date, time_basis='公告日早于研究日')

    add('行情', quote, dict(close=q.close, pct=q.pct, volume=q.volume), stamp=visible, required=True)
    if q.pct < 0:
        add('当日下跌', quote, q.pct, stamp=visible, against=True)
    if visible:
        for row in records:
            row.update(time_basis='供应商逐股报价时刻', collected_at=stock.get('collected_at'),
                       market_sha256=stock.get('market_sha256'))
    if '相对趋势' in evidence:
        add('相对趋势', '复权日线', dict(peer=evidence['相对趋势'], r20=q.r20, peers=q.peers,
                                       industry=q.sector, current_industry=q.current_industry))
    if '低波趋势' in evidence:
        add('低波趋势', '复权日线', evidence['低波趋势'])
    if industry and q.current_industry:
        if '行业扩散' in evidence or industry['median'] < 0 < q.pct:
            add('行业扩散' if industry['median'] > 0 else '行业下行', quote,
                dict(industry=q.sector, breadth=industry['breadth'], median=industry['median'], size=industry['size']),
                against=industry['median'] < 0)
        if industry['ex_leader'] is not None and industry['ex_leader'] < 0:
            add('行业剔除头部净额', flow, industry['ex_leader'], against=True)
    if pd.notna(q.net):
        add('全天净额', flow, q.net, stamp=_visible(getattr(q, 'flow_available_at', None), day, close=True),
            against=q.net < 0)
    if pd.notna(q.pm):
        add('午后净额', flow, q.pm, against=q.pm < 0)
    if '资金与价格' in evidence:
        add('资金与价格', flow, evidence['资金与价格'])
    if '经营' in evidence:
        source = report.get('source') or '财报来源待核'
        published = report['published']
        available = report.get('available_at')
        stamp = _visible(available, day)
        if stamp and stamp[:10] < published:
            stamp = ''
        # 看原始字段，避免把未来或冲突的时刻降级为往日公告。
        visible_date = published if available in (None, '') and published < day else None
        add('经营', source, evidence['经营'], stamp=stamp, visible_date=visible_date, required=True)
        if report.get('profit') is not None and report['profit'] <= 0:
            add('归母利润非正', source, report['profit'], stamp=stamp, visible_date=visible_date, against=True)
    return records


def research(day, rows, scan):
    """全截面独立发现，保留原四榜为对照。缺失资金只影响资金证据。"""
    from . import decision_feed
    feed = decision_feed.read(day, previous_funds=False)
    at = decision_feed.batch_time(feed.get('updated'))
    if not at or str(at.date()) != day:
        feed = dict(reports={}, funds={})
    sectors = {s['name']: s for s in scan['industries']}
    median_vol = rows.volatility.dropna().median() if rows.volatility.notna().any() else None
    candidates, rejected = [], {}
    coverage = dict(main=len(rows), other=None, outside=0 if scan['lists_ok'] else None,
                    origin_unknown=0, industry_current=int(rows.current_industry.sum()),
                    volatility_known=int(rows.volatility.count()))
    for q in rows.itertuples():
        c = q.Index
        industry = sectors.get(q.sector)
        themes = list(scan['universe'][c]['groups'])
        evidence, risks = {}, []
        band = None if pd.isna(q.volatility) else ('低波' if q.volatility <= median_vol else '高波')
        if q.r20 > 0 and q.peer > 0:
            evidence['相对趋势'] = round(float(q.peer), 3)
        if q.r20 > 0 and q.up_days > 10 and band == '低波':
            themes.append('低波稳步走强')
            evidence['低波趋势'] = dict(r20=round(q.r20, 3), up_days=int(q.up_days),
                                        volatility=round(q.volatility, 4), median=round(float(median_vol), 4))
        if industry and q.current_industry:
            if industry['median'] < 0 < q.pct:
                themes.append('逆势强股')
                risks.append('行业下行，需核对业务差异和补跌风险')
            if industry['breadth'] > .5 and industry['median'] > 0:
                evidence['行业扩散'] = industry['breadth']
            if industry['ex_leader'] is not None and industry['ex_leader'] < 0:
                risks.append('剔除头部后行业净流出')
        if pd.notna(q.pm):
            if q.pm > 0 and q.pm_reaction > 0:
                evidence['资金与价格'] = dict(per_minute=q.pm / 120, share=q.pm_share, reaction=q.pm_reaction)
            elif q.pm < 0:
                risks.append('午后净流出')
        report = feed['reports'].get(c, {})
        try:
            published = date.fromisoformat(report['published']).isoformat() if report else None
        except (KeyError, TypeError, ValueError):
            published = None
        if published and published == report['published'] and published <= day:
            if (report.get('yoy') or 0) > 0 and (report.get('ocf') or 0) > 0:
                themes.append('经营改善待核')
                evidence['经营'] = {k:report.get(k) for k in ('period','published','profit','yoy','ocf','source')}
                if report.get('profit') is None:
                    risks.append('归母利润待核')
                elif report['profit'] <= 0:
                    risks.append('归母利润非正，核查毛利、交付及回款')
        if q.pct < 0:
            risks.append('当日下跌')
        if not themes and not evidence:
            rejected[c] = '尚无独立证据' if q.bar_ok else '日线待核'
            continue
        if not themes:
            themes.append('提前跟踪')
        if q.close >= getattr(q, 'preclose', np.nan) * 1.0995:
            risks.append('接近涨停，另核对手盘')
        records = _research_sources(day, q, scan, industry, evidence, report)
        gaps = [r['kind'] for r in records if not r['visible'] and not r.get('visible_date')]
        stock = scan['universe'][c]
        stock['research_themes'] = themes
        if stock['origin'] == '四榜外':
            coverage['outside'] += 1
        elif stock['origin'] == '四榜归属待核':
            coverage['origin_unknown'] += 1
        candidates.append(dict(code=c, themes=themes, evidence=evidence, risks=risks, sources=records,
                               origin=stock['origin'], volatility_band=band, simulated=True,
                               gaps=['缺可见时刻：' + '、'.join(gaps)] if gaps else [],
                               flow_missing=pd.isna(q.pm), personal=board.tradable_name(q.name),
                               review='需独立复核' if evidence else '仅线索'))
    candidates.sort(key=lambda r: (-len(r['evidence']), len(r['risks']), r['code']))
    incomplete = sum(bool(row['gaps']) for row in candidates)
    if incomplete:
        scan['gaps'].append(f'{incomplete} 只研究候选有证据缺可见时刻，详见各股缺口。')
    funds = {code: data[day][0] for code, data in feed['funds'].items() if day in data and data[day][0]}
    return dict(candidates=candidates, rejected=rejected, benchmark_cash=0, funds=funds,
                coverage=dict(coverage, etf=len(funds), nominated=len(candidates), rejected=len(rejected)),
                without_flow=[r['code'] for r in candidates if r['evidence'].keys() - {'资金与价格'}
                              or scan['universe'][r['code']]['groups']],
                status='待复核' if candidates else '资料不足' if scan['gaps'] else '无机会')
