"""决策台资金行为。离线核对当日净额、同源时段与后续复权收盘。"""
from collections import defaultdict
from datetime import date
from statistics import mean

import numpy as np
import pandas as pd

from . import exchange_calendar, flow_audit, paths
from .lab import archives, flow_events


def _frames(day, rows, industry):
    audit = flow_audit.inspect(day, len(rows))
    close, noon = audit.close, audit.noon
    if close.rows.empty or 'close' not in close.rows:
        return audit, {}
    base = close.rows.reindex(list(rows)).copy()
    price = pd.Series({c: r[3] for c, r in rows.items()})
    quoted = pd.to_numeric(base.close, errors='coerce').round(2).eq(price.round(2))
    amount = pd.to_numeric(base.amount, errors='coerce').where(quoted)
    base['amount'] = amount.where(np.isfinite(amount) & amount.gt(0))
    base['pct'] = pd.to_numeric(base.pct, errors='coerce').replace([np.inf, -np.inf], np.nan)
    base['sector'] = industry.reindex(base.index)
    frames = {}

    def add(source, net, am, am_amount=None, at1430=None):
        f = base[['amount', 'pct', 'sector']].copy()
        net = net.reindex(f.index)
        f['net'] = net.where(net.abs().le(f.amount))
        f = f.dropna(subset=['net'])
        if f.empty:
            return
        f['share'] = 100 * f.net / f.amount
        am = am.reindex(f.index)
        pm = (f.net - am).round(2)
        valid = (am.abs() + pm.abs()).round(2).le(f.amount)
        if am_amount is not None:
            first = pd.to_numeric(am_amount.reindex(f.index), errors='coerce')
            second = (f.amount - first).round(2)
            valid &= first.gt(0) & second.gt(0) & am.abs().le(first) & pm.abs().le(second)
        f['am'], f['pm'] = am.where(valid), pm.where(valid)
        f['tail'] = np.nan
        if at1430 is not None:
            earlier = at1430.reindex(f.index)
            tail = (f.net - earlier).round(2)
            f['tail'] = tail.where((earlier.abs() + tail.abs()).round(2).le(f.amount))
        frames[source] = f

    empty = pd.Series(dtype=float)
    if not close.issue and close.source in ('新浪', '东财'):
        paired = (not noon.issue and noon.source == close.source
                  and exchange_calendar.is_session(date.fromisoformat(day)) is True)
        add(close.source, base.net_main, noon.rows.net_main if paired else empty,
            noon.rows.amount if paired else None)
        if paired and close.source in frames:
            frame = frames[close.source]
            metrics = flow_audit.afternoon(base, noon.rows, close.label, noon.label)
            frames[close.source] = frame.join(metrics)
    ft = paths.DATA / 'research' / 'flow_257' / 'ftshare'
    label, net = flow_events._ft(ft, day, '1530')
    if label:
        am_label, am = flow_events._ft(ft, day, '1130')
        early_label, earlier = flow_events._ft(ft, day, '1430')
        add(label, net, am if am_label == label else empty, at1430=earlier if early_label == label else None)
    return audit, frames


def _split(am, pm):
    if pd.isna(am) or pd.isna(pm):
        return '—'
    if am == 0 or pm == 0:
        return '有零值'
    if am > 0:
        return '入转出' if pm < 0 else '两段流入'
    return '出转入' if pm > 0 else '两段流出'


def _study(prices, windows, signals, frame, history, source, increments):
    for horizon, (day, end) in windows.items():
        r = (prices[end] / prices[day] - 1).mul(100).reindex(frame.index)
        for name, known in signals.items():
            hit, rest = r[known.fillna(False)].dropna(), r[(~known).fillna(False)].dropna()
            if len(hit) and len(rest):
                history[source, name, horizon].append((len(hit), len(rest), hit.mean() - rest.mean()))
        if 'pm_price_pct' in frame:
            # 两组用同一批可核股票、同一到期日。只改变是否加“午后净流入”这一条件。
            known = frame.pm_price_pct.gt(0) & frame.pm_share.notna() & frame.pm.notna()
            price_only = r[known].dropna()
            with_flow = r[known & frame.pm_per_minute.gt(0)].dropna()
            if len(with_flow) and len(price_only):
                increments[source, horizon].append((len(price_only), len(with_flow),
                                                    price_only.mean(), with_flow.mean()))


def _card(source, r):
    if r.share > 0:
        direction = '净流入'
    elif r.share < 0:
        direction = '净流出'
    else:
        direction = '净额为零'
    text = f'{source}净额 {r.net / 10000:+,.2f} 万元，占成交额 {r.share:+.2f}%。'
    bits = []
    if r.pct * r.net < 0:
        bits.append('价涨净流出' if r.pct > 0 else '价跌净流入')
    if pd.notna(r.am):
        bits.append(_split(r.am, r.pm))
    if pd.notna(r.streak):
        bits.append(f'近三日连续同向 {int(abs(r.streak))} 日')
    metrics = []
    if pd.notna(r.pm) and pd.notna(getattr(r, 'pm_share', None)):
        metrics.extend([['午后净额速度', f'{r.pm_per_minute:+,.2f} 元/分钟'],
                        ['午后成交占比', f'{r.pm_share:+.2f}%'],
                        ['午后价格变化', f'{r.pm_price_pct:+.2f}%' if pd.notna(r.pm_price_pct) else '待核']])
    if pd.notna(r.tail):
        metrics.append(['尾盘净额', f'{r.tail / 10000:+,.2f} 万元'])
    return dict(title=direction, summary=text + '，'.join(bits), metrics=metrics, tables=[], notes=[])


def _sectors(day, source, frame, trio):
    rows = []
    for key, group in frame.groupby('sector'):
        if len(group) < 5:
            continue
        three = group.streak.dropna()
        direction = '—'
        if trio:
            # 固定三天都有报价、行业归属也相同的成员，避免进出样本造成假转向。
            panel = pd.concat([f.share.where(f.sector.eq(key)) for f in trio], axis=1).reindex(group.index).dropna()
            if len(panel) >= 5:
                medians = panel.median().tolist()
                direction = '→'.join('入' if v > 0 else '出' if v < 0 else '零' for v in medians) + f'（{len(panel)} 只）'
        share = group.share.median()
        rows.append((share, [day, source, f'行业 {key}', len(group), f'{share:+.2f}%', direction,
                             f'{(three == 3).sum()}/{len(three)}' if len(three) else '—',
                             f'{(three == -3).sum()}/{len(three)}' if len(three) else '—']))
    rows.sort(key=lambda item: (-item[0], item[1][2]))
    return [r for _, r in rows[:3] + rows[max(3, len(rows)-3):]]


def build(data, desk) -> dict:
    day = desk['day']
    dates = [d for d in data['dates'] if d <= day]
    days = dates[-20:]
    prices = pd.DataFrame({c: v[:len(dates)] for c, v in data['price'].items()}, index=dates, dtype=float).T
    prices = prices.where(np.isfinite(prices) & prices.gt(0))
    calendar = {d: str(n) for d in days if (n := exchange_calendar.next_session(date.fromisoformat(d)))}
    sectors = archives.industries(paths.DATA / 'research' / 'model-lab' / 'sources', days)
    coverage, behavior, sector_rows = [], [], {}
    studies, increments, frames = defaultdict(list), defaultdict(list), {}
    cards = {}
    today_source, paired_count, known_count = '', 0, 0
    previous = {following: current for current, following in calendar.items()}
    for d in days:
        rows = data['market'].get(d, {}).get('rows', {})
        if not rows:
            coverage.append([d, '缺收盘报价', '—', '—', '—'])
            continue
        industry = sectors.get(d, {}).get('BaoStock历史行业', pd.Series(dtype=str))
        audit, batches = _frames(d, rows, industry)
        if not batches or audit.close.source not in batches:
            coverage.append([d, audit.close.issue or '无可核收盘净额', '—', '—', '—'])
        end = d
        windows = {}
        for h in range(1, 4):
            end = calendar.get(end)
            if end not in dates:
                break
            if h in (1, 3):
                windows[h] = (d, end)
        for source, f in batches.items():
            frames[d, source] = f
            am = f.am.notna()
            reversed_am = (f.am * f.pm < 0).astype('boolean').where(am)
            divergence = (f.net * f.pct < 0).astype('boolean').where(f.pct.notna())
            signals = {'净流入占比≥5%': f.share.ge(5), '价资背离': divergence, '午后反转': reversed_am}
            f['streak'] = np.nan
            trio = []
            if source != '新浪':
                # 无档、换源或个股缺值会截断。三天都可判才给连续天数。
                prior = previous.get(d)
                older = previous.get(prior)
                if (prior, source) in frames and (older, source) in frames:
                    trio = [frames[t, source] for t in (older, prior, d)]
                    triple = pd.concat([batch.net for batch in trio], axis=1).reindex(f.index)
                    signs = np.sign(triple)
                    last, prev, first = (signs.iloc[:, i] for i in (2, 1, 0))
                    match = last.eq(prev)
                    streak = last * (1 + match.astype(int) + (match & last.eq(first)).astype(int))
                    f['streak'] = streak.where(triple.notna().all(axis=1))
                    signals['连续三日流入'] = f.streak.eq(3).astype('boolean').where(f.streak.notna())
            _study(prices, windows, signals, f, studies, source, increments)
            comparable = f.streak.dropna()
            counts = [int((comparable == x).sum()) for x in (3, -3)] if len(comparable) else ['—', '—']
            paired = int(am.sum())
            split = f'{paired}/{len(f)}' if paired else ('—' if source.startswith('FT') else audit.split_detail or '—')
            if not paired and not source.startswith('FT') and audit.split:
                split = '分段金额未通过核对'
            coverage.append([d, source, f'{len(f)}/{len(rows)}', split,
                             str(f['tail'].count()) if f['tail'].notna().any() else '—'])
            behavior.append([d, source, *counts, int(f.share.ge(5).sum()), int(divergence.sum()) if divergence.count() else '—',
                             int(((f.am > 0) & (f.pm < 0)).sum()) if paired else '—',
                             int(((f.am < 0) & (f.pm > 0)).sum()) if paired else '—'])
            if sector := _sectors(d, source, f, trio):
                sector_rows[source] = sector
            if d == day:
                if not today_source:
                    today_source, known_count, paired_count = source, len(f), paired
                for r in f.itertuples():
                    if r.Index not in desk['stocks']:
                        continue
                    if r.Index not in cards:
                        cards[r.Index] = _card(source, r)
                    elif pd.notna(r.tail):
                        cards[r.Index]['metrics'].append([source + '尾盘净额', f'{r.tail / 10000:+,.2f} 万元'])

    research_rows = [[source, label, f'{h} 日', len(sample), sum(v[0] for v in sample), sum(v[1] for v in sample),
                      f'{mean(v[2] for v in sample):+.2f}'] for (source, label, h), sample in sorted(studies.items())]
    paired_rows = []
    for (source, horizon), sample in sorted(increments.items()):
        base, selected, price, flow = zip(*sample)
        paired_rows.append([source, f'{horizon} 日', len(sample), sum(base), sum(selected),
                            f'{mean(price):+.2f}%', f'{mean(flow):+.2f}%', f'{mean(flow) - mean(price):+.2f}'])
    n = len(desk['stocks'])
    tables = [dict(title='逐日资金方向', columns=['日期', '来源', '三日流入', '三日流出', '净入≥5%', '价资背离', '入转出', '出转入'],
                   rows=behavior[::-1], note='单位为只。背离指当日涨跌与净额异号。反转只认同源午间和日终。新浪只作同日个股比较。'),
              dict(title='行业内个股资金', columns=['日期', '来源', '证监会行业', '有值股', '净额占比中位数', '三日行业方向', '三日流入/可核', '三日流出/可核'],
                   rows=[r for group in sector_rows.values() for r in group],
                   note='各来源最近可核日。行业代码取自该日以前一年内的 BaoStock 历史行业档（证监会分类），至少五只有值，列强度中位数最高和最低各三组。三日行业方向取同源、归属相同的固定成员逐日强度中位数。'),
              dict(title='同日后续表现对照', columns=['来源', '条件', '期限', '配对日', '命中股次', '其余股次', '涨跌差（百分点）'],
                   rows=research_rows, note='信号日收盘至第 1、3 个交易日复权收盘。只取已到期且两端有价、两组均有值的同日同源样本，组内股等权、日等权。为事后价格变化，未扣费。'),
              dict(title='原档覆盖', columns=['日期', '收盘来源', '收盘有值/报价', '可拆/有值或缺因', '尾盘可核股'], rows=coverage[::-1],
                   note='按最近 20 个决策台交易日核查。收盘净额与成交额均按元，净额绝对值不能超过成交额。同源分段还须通过成交额边界。FT 全档与名单摘录分别核对。'),
              dict(title='午后资金增量对照', columns=['来源', '期限', '配对日', '仅价格股次', '叠加资金股次', '仅价格', '叠加资金', '增量（百分点）'],
                   rows=paired_rows, note='同源午间至收盘，按 120 个交易分钟折算；用两端涨跌幅估算午后涨幅。两组均限分段和后续价格可核的样本，比较午后上涨与其中净流入者。信号日收盘至到期复权收盘，股等权、配对日等权，未扣费。无配对日不估增量，仅作事后研究。')]
    title = '当日资金缺可核原档'
    if today_source:
        split_text = f'午后可拆 {paired_count} 只' if paired_count else '午后分拆待核'
        title = f'{today_source}可核 {known_count} 只，{split_text}'
    return dict(title=title, summary=f'截至 {day}，近 {len(days)} 个交易日有 {len(set(d for d, _ in frames))} 日可核资金。',
                metrics=[['当日首选来源', today_source or '—'], ['有值/当日报价', f'{known_count}/{n}' if today_source else '—'],
                         ['同源午后分拆', f'{paired_count} 只' if paired_count else '—']],
                tables=tables, byCode=cards, notes=['净额按供应商的大单分类计算，无法据此识别交易者或真实意图。研究结果仅供复盘。',
                'FT 午间 11:30、日终 15:30。尾盘只认同日同源 14:30 至日终的累计净额差。缺档留空。'])
