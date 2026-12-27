"""按日、按档案来源独立核对资金、同行和披露事件。只读本机资料。"""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from statistics import mean

import numpy as np
import pandas as pd

from .. import sources
from ..decision_auto import EVENTS
from .archives import disclosures, industries, read_json as _json


def _snapshot(folder, summary, midday=False):
    file = folder / ('midday.csv' if midday else 'market.csv')
    frame = sources.saved_table(file, require_date=not midday)
    if frame is None or (midday and 'trade_date' not in frame and not file.with_suffix('.sha256').is_file()):
        return '', pd.DataFrame()
    try:
        kind = sources.source_kind(sources.saved_source(folder, frame, midday=midday))
    except (OSError, ValueError):
        kind = ''
    name = sources.FLOW_NAMES.get(kind, '')
    if not midday and (not summary or name != (summary.get('flow_source') or '东财')):
        name = ''
    frame = frame.set_index('code')
    frame['net'] = sources.flow_values(frame, kind if name else '')
    for col in ('amount', 'close'):
        frame[col] = pd.to_numeric(frame.get(col), errors='coerce')
    return name, frame


def _ft(path, day, at):
    """FTShare 存档有全量和名单摘录两种，时点为北京时间。"""
    data = _json(path / f'{day}-{at}.json.gz')
    try:
        query, rows, total = data['query'], data['rows'], data['total']
        stamp = datetime.strptime(day + at, '%Y-%m-%d%H%M').replace(tzinfo=timezone(timedelta(hours=8)))
        if (query['date'] != day.replace('-', '') or query['time'] != at
                or data['ts_nanos'] != int(stamp.timestamp()) * 10**9
                or not isinstance(rows, dict) or not 0 < len(rows) <= total):
            return '', pd.Series(dtype=float)
    except (KeyError, TypeError):
        return '', pd.Series(dtype=float)
    values = {}
    for code, row in rows.items():
        if not isinstance(row, list) or len(row) != 3 or code[6:] not in ('.SH', '.SZ'):
            continue
        try:
            net, extra, large = map(float, row)
        except (TypeError, ValueError):
            continue
        if abs(net - extra - large) <= .010001:
            values[code[7:].lower() + code[:6]] = net
    return 'FT全档' if len(rows) == total else 'FT摘录', pd.Series(values, dtype=float)


def _events(news, day):
    start = str(date.fromisoformat(day) - timedelta(days=6))
    groups = defaultdict(dict)
    for code, item in news.items():
        if not isinstance(item, dict) or item.get('source') not in ('巨潮', '东财'):
            continue
        rows = item.get('rows')
        if not isinstance(rows, list):
            continue
        try:
            if not all(start <= date.fromisoformat(r['day']).isoformat() <= day
                       and isinstance(r['title'], str) and r['title'].strip() for r in rows):
                continue
        except (KeyError, TypeError, ValueError):
            continue
        flagged = any(word in r['title'] for r in rows for word in EVENTS)
        groups[item['source']][code] = (bool(rows), flagged)
    return groups


def _historical(root, days):
    # 保留原当日子样本；新跟踪组只从首次可核的补查日之后开始。
    batches = defaultdict(dict)
    for file in sorted((root / 'news').glob('????-??-??-*.json')):
        day = file.name[:10]
        if day not in days:
            continue
        batch = _json(file)
        if isinstance(batch, dict):
            for code, item in batch.items():
                batches[day][code] = None if code in batches[day] else item
    first = {}
    for day, batch in sorted(batches.items()):
        for items in _events(batch, day).values():
            for code in items:
                first.setdefault(code, day)
    by_day = defaultdict(dict)
    for file in (root / 'sina').glob('*.json'):
        rows = _json(file)
        if not isinstance(rows, list):
            continue
        for row in rows:
            if not isinstance(row, dict):
                continue
            day, code = row.get('opendate'), file.stem
            if (not isinstance(day, str) or day not in days or
                    (code not in batches.get(day, {}) and day <= first.get(code, day))):
                continue
            try:
                values = tuple(float(row[k]) for k in ('trade', 'netamount', 'ratioamount'))
            except (TypeError, ValueError, KeyError):
                continue
            by_day[day][code] = None if code in by_day[day] else values
    return batches, by_day


def _peers(frame, industry):
    rise = frame.r1.dropna().gt(0)
    groups = rise.groupby(industry, sort=False)
    peers = groups.transform('count') - 1
    up = groups.transform('sum') - rise.astype(int)
    return (up / peers).loc[peers >= 5].ge(.6)


def _compare(frame, signal, cutoff):
    """False 是可判未命中；缺值不进任一组。只在两边都有可核结果时配对。"""
    hit = signal.reindex(frame.index).astype('boolean')
    counts = dict(known=int(hit.count()), hits=int(hit.sum()))
    for h in (1, 3):
        end, y = frame[f'end{h}'], frame[f'y{h}']
        valid = end.notna() & end.le(cutoff) & np.isfinite(y)
        a, b = y[valid & hit], y[valid & ~hit]
        counts[f'y{h}'] = dict(n=len(a), control=len(b),
                              delta=float(a.mean() - b.mean()) if len(a) and len(b) else None)
    return counts


def _summarize(rows):
    known = [d for d, v in rows.items() if v['known']]
    result = dict(days=len(known), first=min(known, default=None), last=max(known, default=None),
                  known=sum(v['known'] for v in rows.values()), hits=sum(v['hits'] for v in rows.values()))
    for h in ('y1', 'y3'):
        observed = [v[h] for v in rows.values()]
        paired = [v for v in observed if v['delta'] is not None]
        result[h] = dict(days=len(paired), n=sum(v['n'] for v in paired),
                         control=sum(v['control'] for v in paired), resolved=sum(v['n'] for v in observed),
                         delta=round(mean(v['delta'] for v in paired), 4) if paired else None)
    return result


def run(ctx: dict) -> dict:
    day, data, panel = ctx['day'], ctx['data'], ctx['panel']
    calendar = {d: i for i, d in enumerate(ctx['calendar']) if d <= day}
    research = data / 'research'
    ft = research / 'flow_257' / 'ftshare'
    news, historical = _historical(research / 'd1-3m-20261211', calendar)
    dates = set(news) | set(historical) | {day} | {p.name for p in (data / 'daily').glob('????-??-??')}
    dates.update(p.stem for p in (data / 'decision').glob('????-??-??.json'))
    dates.update(p.name[:10] for p in ft.glob('*-1530.json.gz'))
    dates.intersection_update(calendar)
    bars = ctx['bars']
    # 仅资金档需要成交额；多年行业和披露分日取列，不把整张面板再联结一遍。
    amount = bars.loc[bars.date.isin(dates), ['date', 'code', 'amount']].set_index(['date', 'code']).amount
    root = research / 'model-lab' / 'sources'
    sectors = industries(root, calendar)
    reports = disclosures(root, calendar)
    columns = ['date', 'code', 'close', 'r1', 'is_limit', 'y1', 'end1', 'y3', 'end3']
    base = panel[columns]
    if not base.date.is_monotonic_increasing:
        base = base.sort_values('date')
    days = sorted(dates | sectors.keys() | reports.keys())
    starts, ends = base.date.searchsorted(days), base.date.searchsorted(days, side='right')
    series = defaultdict(dict)
    history = {}
    audit = {}
    for d, start, end in zip(days, starts, ends):
        if start == end:
            continue
        frame = base.iloc[start:end].set_index('code')

        def check(label, signal):
            series[label][d] = _compare(frame, signal, day)

        for name, industry in sectors.get(d, {}).items():
            check(name + '·同行六成上涨', _peers(frame, industry))
        for name, signal in reports.get(d, {}).items():
            check(name, signal)
        if d not in dates:
            continue
        frame['amount'] = amount.loc[d] if d in amount.index.levels[0] else np.nan
        folder = data / 'daily' / d
        summary = _json(folder / 'summary.json')
        if not isinstance(summary, dict) or summary.get('day') != d:
            summary = {}
        source, market = _snapshot(folder, summary)
        am_source, am = _snapshot(folder, summary, midday=True)
        status = audit[d] = dict(universe=len(frame), source=source or None, midday=am_source or None)

        def flows(label, net, morning, turnover, am_amount=None):
            net = net.reindex(frame.index)
            net = net.where(np.isfinite(turnover) & turnover.gt(0) & net.abs().le(turnover))
            share = net / turnover
            check(label + '·强度', share.dropna().ge(.05))
            morning = morning.reindex(frame.index)
            pm = (net - morning).round(2)
            if am_amount is not None:
                first = am_amount.reindex(frame.index)
                second = (turnover - first).round(2)
                morning = morning.where(first.gt(0) & second.gt(0) & morning.abs().le(first) & pm.abs().le(second))
            else:
                # FTShare 没有分段成交额，只能核对两段净额绝对值之和的上限。
                morning = morning.where((morning.abs() + pm.abs()).round(2).le(turnover))
            joined = pd.concat([net, morning], axis=1, keys=['net', 'am']).dropna()
            check(label + '·两段流入', joined.am.gt(0) & joined.net.gt(joined.am))
            if label in ('东财', 'FT全档'):
                i = calendar[d]
                history[label, i] = net
                signal = pd.Series(dtype=bool)
                if (label, i-1) in history and (label, i-2) in history:
                    triple = pd.concat([history[label, j] for j in (i-2, i-1, i)], axis=1).dropna()
                    signal = triple.gt(0).all(axis=1)
                check(label + '·三日流入', signal)

        if not market.empty:
            market = market.reindex(frame.index)
            market = market[market.close.round(2).eq(frame.close.round(2))]
            if source:
                morning = am.net if am_source == source else pd.Series(dtype=float)
                flows(source, market.net, morning, market.amount.reindex(frame.index), am.get('amount'))
            if 'industry' in market:
                industry = market.industry.str.strip() if market.industry.notna().any() else pd.Series(dtype=str)
                group = industry.replace({'': None, '-': None, '—': None}).reindex(frame.index)
                check('同行六成上涨', _peers(frame, group))

        pool = sources.saved_table(folder / 'zt.csv')
        if (pool is not None and 'industry' in pool and summary.get('zt') == len(pool)
                and '重建' not in str(summary.get('source', ''))):
            # 只比较当日池内且日线也封板的股票，不把池外行业缺失当成零家。
            industry = pool.set_index('code').industry.reindex(frame.index[frame.is_limit]).dropna()
            industry = industry[~industry.isin(['', '-', '—'])]
            check('封板同行另有≥2只', industry.groupby(industry).transform('size').ge(3))

        label, end = _ft(ft, d, '1530')
        if label:
            am_label, morning = _ft(ft, d, '1130')
            if am_label != label:
                morning = pd.Series(dtype=float)
            flows(label, end, morning, frame.amount)
        if d in historical:
            saved = pd.DataFrame.from_dict({c: v for c, v in historical[d].items() if v is not None},
                                           orient='index', columns=['price', 'net', 'share']).reindex(frame.index)
            ratio = saved.net / frame.amount.where(frame.amount.gt(0) & np.isfinite(frame.amount))
            ok = saved.price.round(2).eq(frame.close.round(2)) & ratio.abs().le(1) & (ratio - saved.share).abs().le(.0001)
            batch = frame.index.isin(news.get(d, {}))
            if d in news:
                check('新浪回补·强度', ratio[ok & batch].ge(.05))
            if (ok & ~batch).any():
                check('新浪回补跟踪·强度', ratio[ok & ~batch].ge(.05))

        feed = _json(data / 'decision' / f'{d}.json')
        archived = {}
        if (isinstance(feed, dict) and feed.get('day') == d and isinstance(feed.get('news'), dict)
                and feed.get('start') == str(date.fromisoformat(d) - timedelta(days=6))):
            try:
                updated = datetime.fromisoformat(feed['updated'])
                if updated.tzinfo:
                    updated = updated.astimezone(timezone(timedelta(hours=8)))
                if str(updated.date()) == d and updated.hour >= 15:
                    archived = feed['news']
            except (KeyError, ValueError, TypeError):
                pass
            if not archived and d == day:
                groups = _events(feed['news'], d)
                status['unverified_news'] = {src: dict(known=len(items), hits=sum(x[0] for x in items.values()),
                                                      flags=sum(x[1] for x in items.values()))
                                             for src, rows in groups.items()
                                             if (items := {c: v for c, v in rows.items() if c in frame.index})}
        for suffix, batch in [('存档', archived), ('回补', news.get(d, {}))]:
            for src, items in _events(batch, d).items():
                for i, name in enumerate(('有公告', '风险词')):
                    check(src + suffix + '·' + name, pd.Series({c: v[i] for c, v in items.items()}))

    results = {k: _summarize(v) for k, v in series.items()}
    today = audit.get(day, {})
    source = today.get('source')
    current = {k: v[day] for k, v in series.items() if day in v}
    diagnostics = '，'.join(f"{k} {v['hits']}/{v['known']}" if v['known'] else f'{k} 待核' for k, v in current.items())
    lines = [f"{day} 样本 {today.get('universe', 0)} 只，午间{today.get('midday') or '待核'}、收盘{source or '待核'}。"
             f"当日命中/可核：{diagnostics or '无可核项'}；未到期不计收益。"]
    for src, v in today.get('unverified_news', {}).items():
        lines.append(f"{src}公告档无法确认当晚可见，仅回看：核过 {v['known']} 只，有公告 {v['hits']} 只，风险词 {v['flags']} 只；不进对照。")
    table = ['| 条件 | 有档日 | 命中/可核股次 | 1日差 | 3日差 |', '|---|---:|---:|---:|---:|']
    for name, v in results.items():
        cells = []
        for h in ('y1', 'y3'):
            r = v[h]
            cells.append(f"{r['delta']:+.2f}（{r['days']}日，{r['n']}/{r['control']}）" if r['days'] else '—')
        coverage = f"{v['hits']}/{v['known']}" if v['known'] else '—'
        table.append(f"| {name} | {v['days']} | {coverage} | {cells[0]} | {cells[1]} |")
    if results:
        lines.append('\n'.join(table))
    # 每一来源只用其基础条件计覆盖，不把强度、连续性和公告风险词重复相加。
    coverage = {}
    for name, v in results.items():
        if name.endswith(('·两段流入', '·三日流入', '·风险词')):
            continue
        label = name.removesuffix('·强度').removesuffix('·有公告').removesuffix('·同行六成上涨')
        label = {'同行六成上涨': '收盘行业', '封板同行另有≥2只': '涨停池行业'}.get(label, label)
        coverage[label] = {key: v[key] for key in ('first', 'last', 'days', 'known', 'hits')}
        coverage[label]['paired3'] = v['y3']['days']
    if coverage:
        lines.append('各来源可核范围（首末日之间可能缺档，来源间有重叠）：' + '；'.join(
            f"{name} {v['first']} 至 {v['last']}，{v['days']}日、{v['known']:,}股次" if v['known'] else f'{name} 暂无可核样本'
            for name, v in coverage.items()) + '。')
    lines.extend([
        '差为次日开盘起的净收益差（百分点），同日同源命中减可判未命中，先股等权再日等权。括号为配对天数、命中/对照股次；未成交、尚不可知或缺对照不计。',
        '强度为净额占成交额≥5%；两段均正用同源收盘减午间判下午。三日要求连续市场日逐日为正，新浪只作同日比较。FTShare 11:30/15:30 历史全档与摘录分列，空档及未收齐的分页不用。',
        '新浪回补分为D1当天补查对象、首次核过公告后另日跟踪（排除当天补查对象）。核对收盘价和净额占比；两组都有选样偏差。',
        '同行剔除自身后至少5只。收盘行业只用当天；证监会季表和 BaoStock 历史截面分列，从发布或查询截面次日起沿用至多365天，分类可能已变。封板只比当天池内日线也封板者，排除次日重建池。',
        '公告标题查含当日在内7个自然日，风险词沿用D1词表，不代表事件定性。巨潮定期报告另按实际披露后的首个交易日，与同一期已更早披露者比；不使用预约日、未披露者或缺档。所有回补均为事后重建，不能证明当晚已取得。',
    ])
    paired = sum(v['y3']['days'] > 0 for v in results.values())
    summary = (f'共 {paired} 项有3日同日对照，存档覆盖不一，只作探索。' if paired else '暂无可配对的3日结果，缺失和未到期不作零收益。')
    return dict(title='资金持续性、行业联动与公告', summary=summary, lines=lines,
                metrics=dict(signals=results, today=today, current=current, coverage=coverage), daily=dict(series))
