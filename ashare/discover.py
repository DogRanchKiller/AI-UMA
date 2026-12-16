"""主板发现：给离线研究页准备逐日快照、实际四榜和按市场日期对齐的量价。"""
from __future__ import annotations

import json
from datetime import date

import numpy as np
import pandas as pd

from . import bars, board, exchange_calendar, flow_audit, horizons, paths, patterns, sources, trend

WINDOW = 20
CHART = 20


def _snapshot(day, summary, industries, errors):
    path = paths.day_dir(day) / 'market.csv'
    if not path.is_file():
        return {}
    if summary.get('partial_snapshot') or '快照只取到' in (summary.get('source') or ''):
        raise ValueError('快照不完整')
    x = pd.read_csv(path, dtype={'code': str}, float_precision='round_trip').reindex(columns=[
        'code', 'name', 'industry', 'pct', 'close', 'preclose', 'volume', 'vol_ratio', 'trade_date'])
    x = x[x.trade_date.eq(day) & ~x.code.duplicated(keep=False) & x.code.fillna('').map(board.is_main)
          & x.name.fillna('').map(board.tradable_name)].set_index('code')
    fields = ['close', 'preclose', 'volume', 'pct', 'vol_ratio']
    x[fields] = x[fields].apply(pd.to_numeric, errors='coerce').replace([np.inf, -np.inf], np.nan)
    x = x[x.close.gt(0) & x.volume.gt(0) & x.pct.notna()].copy()
    if x.empty:
        raise ValueError('无有效报价')
    x['industry'] = x.industry.replace(['', '-'], np.nan)
    industries = industries.replace(['', '-'], np.nan)
    fallback = x.industry.isna() & x.index.isin(industries.dropna().index)
    x['industry'] = x.industry.fillna(industries).fillna('')
    # 个股以研究日有效样本核对；不能因其他股票停牌或此后上市而抹掉当日净额。
    audit = flow_audit.inspect(day, len(x))
    batch = audit.close
    flow = batch.source if not batch.issue else ''
    x['net'] = batch.rows.net_main.reindex(x.index) if flow else np.nan
    morning = {}
    if audit.split:
        am = audit.noon.rows.reindex(x.index)
        turnover = batch.rows.amount.reindex(x.index) - am.amount
        invalid = sources.invalid_splits(batch.rows, audit.noon.rows)
        morning = am.net_main[turnover.gt(0) & x.net.notna() & ~x.index.isin(invalid)].dropna().to_dict()
    try:
        label = sources.saved_source(path.parent, x)
    except OSError:
        label = ''
    # 连涨按交易所昨收和按分取整的涨停价算，不拿涨停池替代价格判断。
    limit = patterns.upper_limit(x.preclose).where(x.preclose.gt(0))
    x['rise'] = (x.close.gt(x.preclose) & x.close.lt(limit)).where(limit.notna())
    zb = path.with_name('zb.csv')
    if zb.is_file() and 'zb' not in (summary.get('pool_missing') or []):
        try:
            broken = pd.read_csv(zb, usecols=['code']).code
            conflict = x.loc[x.index.isin(broken) & x.close.eq(limit), 'name']
            if len(conflict):
                errors.append(f'{day} {"、".join(conflict)}收盘到涨停价，存档列入炸板池。行业涨停数按池，连涨按价格。')
        except (OSError, ValueError):
            errors.append(f'{day} 炸板池无法核对')
    x['vol_ratio'] = x.vol_ratio.where(x.vol_ratio.gt(0))
    fields = ['name', 'industry', 'pct', 'close', 'vol_ratio', 'net', 'rise']
    rows = x[fields].astype(object).where(x[fields].notna(), None).T.to_dict('list')
    return dict(rows=rows, fallback=int(fallback.sum()), flow=flow, morning=morning,
                splitNote='' if morning else audit.reason or '缺有效同源分段',
                quote='腾讯' if '腾讯' in label else '东财' if sources.source_kind(label) == '东财' else '本机收盘快照')


def _archive(day, summary):
    folder = paths.day_dir(day)
    result = {'zt': None, 'lists': {}, 'complete': False}
    pool = folder / 'zt.csv'
    if pool.is_file() and 'zt' not in (summary.get('pool_missing') or []):
        frame = pd.read_csv(pool, dtype={'code': str})
        codes = frame['code']
        confirmed = len(codes) or pool.with_suffix('.empty').is_file()
        if confirmed and codes.fillna('').map(board.is_main).all() and codes.is_unique and len(codes) == summary.get('zt'):
            result['zt'] = codes.tolist()
            # 只用当日池的行业，不能拿当前 info 分类或次日重建池回推龙头。
            if not summary.get('source') and {'boards', 'industry'} <= set(frame):
                levels = pd.to_numeric(frame.boards, errors='coerce')
                sectors = frame.industry.fillna('').astype(str).str.strip()
                if (levels.ge(1) & levels.mod(1).eq(0) & ~sectors.isin(['', '-'])).all():
                    top = levels.groupby(sectors).transform('max')
                    result['ladder'] = {c: [s, int(n), int(t)] for c, s, n, t in zip(codes, sectors, levels, top)}
    if (folder / 'picks.csv').is_file():
        picks = pd.read_csv(folder / 'picks.csv', usecols=['list', 'code'], dtype={'code': str})
        if (picks['list'].isin(patterns.PATTERNS).all() and picks.code.fillna('').map(board.is_main).all()
                and not picks.duplicated(['list', 'code']).any()):
            picks['label'] = picks['list'].map(patterns.PATTERNS)
            result['lists'] = picks.groupby('code').label.agg('、'.join).to_dict()
            sealed = picks.loc[picks['list'].isin(['first', 'ladder']), 'code']
            result['complete'] = result['zt'] is not None and set(sealed) == set(result['zt'])
    return result


def _history(b, dates, codes):
    """缺日留空，不以复牌日冒充 T+1。每个代码只存一份跨视图共用的复权收盘和成交量。"""
    x = b[b.date.isin(dates) & b.code.isin(codes)].copy()
    x['price'] = (x.close * x.adj).round(8)
    x = x[~x.duplicated(['date', 'code'], keep=False) & x.volume.between(0, np.inf, inclusive='neither')
          & x.close.gt(0) & x.price.between(0, np.inf, inclusive='neither')]
    result = {}
    for field in ('price', 'volume'):
        values = x.pivot(index='code', columns='date', values=field).reindex(columns=dates)
        result[field] = values.astype(object).where(values.notna(), None).T.to_dict('list')
    return result


def build(info, *, through=None):
    summaries, errors = {}, []
    for path in sorted(paths.DAILY.glob('????-??-??/summary.json'), reverse=True):
        day = path.parent.name
        if through and day > str(through):
            continue
        try:
            summary = json.loads(path.read_text(encoding='utf-8'))
            marker = path.parent / 'published.txt'
            if not isinstance(summary, dict) or summary.get('day') != day or (
                    marker.is_file() and marker.read_text(encoding='utf-8').strip() not in ('等盘中页', '已发布')):
                raise ValueError('未完成')
            summaries[day] = summary
        except (OSError, KeyError, ValueError):
            errors.append(f'{day} 复盘批次未核实')
        if len(summaries) == WINDOW:
            break
    if not summaries:
        raise ValueError('还没有已整理的复盘')
    last = max(summaries)
    b = bars.load(paths.DATA / 'bars.csv.gz')
    calendar = set(b.loc[b.date <= last, 'date']) | set(summaries)
    for s in summaries.values():
        calendar.update(s.get('missing_bar_days') or [])
        if s.get('previous_day'):
            calendar.add(s['previous_day'])
    # 即使整日行情和摘要同时缺失，也保留对应交易日的空位。
    cursor = date.fromisoformat(min(summaries))
    while str(cursor) < last:
        cursor = exchange_calendar.next_session(cursor)
        if not cursor:
            break
        calendar.add(str(cursor))
    dates = sorted(d for d in calendar if d <= last)[-(WINDOW + CHART - 1):]
    industries = info.set_index('code').industry
    market, codes = {}, set()
    for day in dates[-WINDOW:]:
        if day not in summaries:
            continue
        summary = summaries[day]
        try:
            market[day] = _archive(day, summary)
        except (OSError, KeyError, ValueError):
            market[day] = {'zt': None, 'lists': {}, 'complete': False}
            errors.append(f'{day} 名单或涨停池未核实')
        try:
            snap = _snapshot(day, summary, industries, errors)
            if snap:
                previous = summary.get('previous_day')
                if previous in dates and previous < day and str(exchange_calendar.next_session(date.fromisoformat(previous))) == day:
                    snap['previous'] = previous
                market[day].update(snap)
                codes.update(snap['rows'])
        except (OSError, KeyError, ValueError):
            errors.append(f'{day} 市场快照不可用')
    if not codes:
        raise ValueError('还没有日期相符的有效主板快照')
    if 'rows' not in market[last]:
        errors.append(f'{last} 缺全市场数据，研究日已回到最近有效快照')
    history = _history(b, dates, codes)
    quotes = {d: {c: row[3] for c, row in m['rows'].items()} for d, m in market.items() if 'rows' in m}
    changes = trend.daily_changes(b, quotes, calendar)
    windows = horizons.build(b, calendar, market, codes)
    return dict(dates=dates, market=market, errors=errors, chart=CHART, changes=changes, **history, **windows)
