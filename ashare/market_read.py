"""收盘诊断：区分全市场涨跌、连续日线趋势与涨停接力，仅描述已发生的变化。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import board, horizons, paths, sources


def _market(s, industries):
    if not s or s.get('partial_snapshot') or '快照只取到' in (s.get('source') or ''):
        return None
    x = sources.saved_table(paths.day_dir(s['day']) / 'market.csv', require_date=True)
    if x is None or x.empty or not {'name', 'close', 'pct', 'volume'}.issubset(x):
        return None
    x = x.loc[x.name.map(board.tradable_name)].set_index('code')
    if x.empty or len(x) != s.get('flow_total', len(x)):
        return None
    x['industry'] = industries.reindex(x.index).replace('', pd.NA).fillna(x.get('industry', ''))
    return x


def _width(s, f, market):
    if market is None or f.empty:
        return None
    day = s['day']
    calendar = set(f.date.unique()) | set(s.get('missing_bar_days') or [])
    if s.get('previous_day'):
        calendar.add(s['previous_day'])
    days = sorted(d for d in calendar if d <= day)[-61:]
    if len(days) < 61 or days[-1] != day:
        return None
    x = f.loc[f.date.isin(days) & f.code.isin(market.index), ['date', 'code', 'volume', 'close', 'adj']]
    x = x[~x.duplicated(['date', 'code'], keep=False) & x.volume.gt(0) & x.close.gt(0) & x.adj.gt(0)]
    # 和决策页一样，均线用同一组连续 61 日、当日收盘能与快照对上的股票。
    last = x[x.date.eq(day)].set_index('code').close
    matched = last.index[last.sub(market.close.reindex(last.index)).abs().le(.0001)]
    grid = x.assign(price=x.close * x.adj).pivot(index='date', columns='code', values='price')
    grid = grid.reindex(index=days, columns=matched).replace(np.inf, np.nan).dropna(axis=1)
    n = len(grid.columns)
    if not n or n < .7 * len(market):
        return None
    return (n, *(float((grid.iloc[-1] > grid.tail(k).mean() * (1 + horizons.EPS)).mean()) for k in (20, 60)))


def _shares(x):
    if x is None or 'amount' not in x or x.amount.isna().any() or x.amount.sum() <= 0:
        return {}
    return (x.groupby('industry').amount.sum() / x.amount.sum()).to_dict()


def _rotation(s, prior, ind, market, previous, pool):
    days = ind['days']
    if (not days or days[-1] != s['day'] or not ind['verified'][-1] or 'zt' in (s.get('pool_missing') or [])
            or pool is None or len(pool) != s.get('zt')):
        return [('行业轮动', '涨停池未核，无法判断行业延续。')]
    comparable = (prior and len(days) >= 2 and days[-2] == prior['day'] and ind['verified'][-2]
                  and 'zt' not in (prior.get('pool_missing') or []))
    shares, old = _shares(market), _shares(previous)
    peers = {}
    if market is not None:
        rest = market.loc[~market.index.isin(pool.code) & market.pct.notna() & market.volume.gt(0)]
        peers = rest.pct.gt(0).groupby(rest.industry).agg(['sum', 'size']).to_dict('index')
    result = []
    for r in ind['rows']:
        name, today = r['industry'], r['zt'][-1]
        if today < 2:
            continue
        before = r['zt'][-2] if comparable else None
        counts = f'{before} → {today}' if comparable else f'{today}（上日待核）'
        broken = None if 'zb' in (s.get('pool_missing') or []) else r['zb']
        first, ladder = r['first'], r['ladder']
        group = peers.get(name)
        if broken is None or ladder is None or first is None:
            label = '结构待核'
        elif broken >= today:
            label = '分歧较大'
        elif before is None:
            label = '延续待核'
        elif before < 2:
            label = '新升温'
        elif today < before:
            label = '热度回落'
        elif today > before and ladder and first and group and group['size'] >= 5 and group['sum'] * 2 > group['size']:
            label = '主线扩散'
        else:
            label = '热点延续'
        structure = '首连板待核' if first is None or ladder is None else f'首板 {first}、连板 {ladder}'
        detail = [f'涨停 {counts}', structure, '炸板待核' if broken is None else f'炸板 {broken}']
        if group:
            detail.append(f'剔除涨停后 {group["sum"]}/{group["size"]} 上涨')
        else:
            detail.append('其余同行待核')
        if name in shares:
            prev = f'{old[name]:.2%} → ' if comparable and name in old else ''
            detail.append(f'成交占比 {prev}{shares[name]:.2%}')
        result.append((f'{name} · {label}', '，'.join(detail) + '。'))
    if comparable and ind['cooled']:
        result.append(('退出热点', '、'.join(ind['cooled']) + '。'))
    if not result:
        return [('行业轮动', '今天没有至少 2 家涨停的已知行业。')]
    result.append(('口径', '行业至少 2 家涨停算热点。连续两日达标、涨停增加、首板和连板都有、炸板少于涨停，且其余同行至少 5 只、过半上涨，标为主线扩散。成交占比指占主板成交额的比例。'))
    return result


def build(s, recent, f, industries, ind, pool):
    prior = next((r for r in recent if r['day'] == s.get('previous_day') and r['day'] < s['day']), None)
    market = _market(s, industries)
    previous = _market(prior, industries)
    rows = []
    title = '涨跌范围待核'
    if market is not None and s.get('up') is not None and s.get('down') is not None:
        up, down = s['up'] / len(market), s['down'] / len(market)
        title = '普涨' if up >= 2/3 else '普跌' if down >= 2/3 else '涨多跌少' if up > down else '跌多涨少' if down > up else '涨跌家数相同'
        text = f'{len(market):,} 只中 {up:.1%} 上涨、{down:.1%} 下跌'
        if previous is not None and prior.get('amount') and s.get('amount') is not None:
            delta = round((s['amount'] / prior['amount'] - 1) * 100, 1)
            title = ('缩量' if delta < 0 else '放量' if delta > 0 else '') + title
            text += f'，成交额较上日 {delta:+.1f}%'
        rows.append(('全市场', text + '。'))
    width = _width(s, f, market)
    if width:
        n, short, medium = width
        state = ('短期回暖，中期偏弱' if short > .55 and medium < .4 else '短中期均偏强' if min(short, medium) >= .55
                 else '短中期均偏弱' if max(short, medium) < .4 else '短期偏弱，中期仍强' if short < .4 and medium >= .55 else '趋势分化')
        rows.append(('趋势', f'{state}。连续 61 日的 {n:,} 只中，站上 20 日线 {short:.1%}、60 日线 {medium:.1%}。'))
    else:
        rows.append(('趋势', '连续日线或当日快照覆盖不足，短中期趋势待核。'))
    def rate(r):
        if r and not {'zt', 'zb'}.intersection(r.get('pool_missing') or []):
            return r.get('zb_rate')
    now, old = rate(s), rate(prior)
    if now is None:
        title += '，封板情况待核'
        rows.append(('接力', '炸板率不可核，无法比较封板分歧。'))
    else:
        if old is not None:
            change = round(now * 100) - round(old * 100)
            title += '，封板分歧加大' if change > 0 else '，封板分歧减小' if change < 0 else '，炸板率持平'
        rate_text = f'{old:.0%} → {now:.0%}' if old is not None else f'{now:.0%}（上日待核）'
        rows.append(('接力', f'触及涨停的股票中，炸板率 {rate_text}。接力情绪还看昨日涨停股今天的平均涨跌。'))
    rows += _rotation(s, prior, ind, market, previous, pool)
    if now is not None and market is not None:
        rows.append(('次日核对', '看上涨占比和成交额能否同步增加，炸板率是否回落，热点行业中未涨停的股票是否多数上涨。'))
    return title, rows
