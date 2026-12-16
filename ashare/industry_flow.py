"""最新版复盘的行业截面。五列是逐日分布，缺档不向前补位。"""
from datetime import date, timedelta
from html import escape

import numpy as np

from . import assets, exchange_calendar, flow_audit, patterns, report


def _examples(day, close, picks, bars, leaders):
    if not close.ok or picks is None or bars is None or 'close' not in close.rows:
        return [], '资金或日线资料不足'
    # 与发现页的趋势条件同口径：连续交易日、复权价，比较后再舍入。
    cursor = date.fromisoformat(day)
    dates = []
    while len(dates) < 25:
        session = exchange_calendar.is_session(cursor)
        if session is None:
            return [], '交易日历待核'
        if session:
            dates.append(str(cursor))
        cursor -= timedelta(days=1)
    x = bars[bars.code.isin(picks.code) & bars.date.le(day)]
    x = x[~x.duplicated(['date', 'code'], keep=False) & x.volume.gt(0) & x.close.gt(0) & x.adj.gt(0)]
    chosen = {}
    rows = picks.set_index('code')
    for code, history in x.groupby('code'):
        if code not in close.rows.index or len(history) < patterns.MIN_BARS:
            continue
        quote = close.rows.loc[code]
        net = quote.net_main
        recent = history.set_index('date').reindex(dates)
        price = (recent.close * recent.adj).to_numpy()
        if not (net > 0 and quote.close == recent.close.iloc[0] and np.isfinite(price).all()):
            continue
        gain = (price[0] / price[20] - 1) * 100
        if not (price[0] > price[20] * 1.01 and price[0] > price[:20].mean() > price[5:].mean()
                and price[0] > price[5] * 1.01):
            continue
        row = rows.loc[code]
        name = row.industry
        if not isinstance(name, str) or name in ('', '-'):
            continue
        if name not in chosen or net > chosen[name][0]:
            chosen[name] = (net, code, row, gain)
    ranked = sorted(chosen, key=lambda k: (k not in leaders, -chosen[k][0], k))[:2]
    return [chosen[k] for k in ranked], '四榜暂无同时满足趋势与净流入条件的可核个股'


def _brief(days, close, picks, bars, focus):
    today = days[-1]
    current = today['sectors']
    amounts = {k: v['net_yuan'] for k, v in current.items() if v['net_yuan'] is not None}
    leaders = sorted((k for k in amounts if amounts[k] > 0), key=lambda k: (-amounts[k], k))[:2]
    md, html = [], []
    if leaders:
        heading = '当日主力净流入居前 · 东财'
        md.extend([f'**{heading}**', ''])
        html.append(f'<div class="sf-title"><b>{heading}</b></div><div class="sf-leads">')
        for name in leaders:
            values = [d['sectors'].get(name, {}).get('net_yuan') for d in days]
            known = [n for n in values if n is not None]
            span = f'近 {len(days)} 日'
            if len(known) == 1:
                span += '仅当日可核'
            elif len(known) == len(days):
                span += f'净入 {sum(n > 0 for n in known)} 日，合计 {report._yi(sum(known))}'
            else:
                span += f'可核 {len(known)} 日，净入 {sum(n > 0 for n in known)} 日'
            amount = report._yi(amounts[name])
            move = '涨跌中位数 ' + report._pctv(current[name]['median'])
            md.append(f'- {escape(name)}　{amount} · {move} · {span}')
            html.append(f'<div><b>{escape(name)}</b> <strong class="up">{amount}</strong><p>{move}</p><p>{span}</p></div>')
        html.append('</div>')
    else:
        issue = ('可核行业中没有主力净流入' if amounts else '新浪仅列净入家数，行业净额待核'
                 if today['source'] == '新浪' and not today['issue'] else '当日行业净额待核')
        md.append(issue)
        html.append(f'<p>{issue}</p>')
        for name in focus:
            v = current.get(name)
            if not v or not v['covered']:
                continue
            text = f'{escape(name)} · 中位数 {report._pctv(v["median"])} · 当日净入 {v["inflow"]}/{v["covered"]} 家'
            md.append(f'- {text}')
            html.append(f'<p>{text}</p>')

    examples, reason = _examples(today['day'], close, picks, bars, leaders)
    heading = '四榜趋势观察'
    md.extend(['', f'**{heading}**', ''])
    html.append(f'<div class="sf-title"><b>{heading}</b><span>仅供观察</span></div>')
    for net, code, row, gain in examples:
        code = escape(code)
        title = escape(f'{row["name"]} · {row.industry} · {row.lists}')
        evidence = f'20 日 {gain:+.1f}% · 20 日线上行 · {close.source}净入 {report._yi(net)}'
        md.append(f'- {title}（{code[2:]}）　{evidence}')
        html.append(f'<div class="sf-pick"><div><b>{title}</b><p>{evidence}</p></div>'
                    f'<a data-v="个股分析" data-stock="{code}" href="个股分析.html#{code}" '
                    f'aria-label="个股分析：{escape(row["name"])}">个股分析</a></div>')
    if not examples:
        md.append(reason)
        html.append(f'<p>{reason}</p>')
    rule = ('四榜内近 5 日和 20 日均涨超 1%，收在上行的 20 日线上，且当日主力净流入。'
            '每行业取净入最多的一只，优先看行业净入居前的两组，其余按个股净入补足，最多两只。涨停时不一定能成交。')
    md.extend(['', rule, ''])
    html.append('<div class="sf-links"><a data-v="发现" href="发现.html">五类机会</a>'
                '<a class="local" href="行情问答.html">行情问答</a><a class="local" href="消息中心.html">消息中心</a></div>')
    return md, html, rule


def sections(day, industries, hot, *, publishing=None, picks=None, bars=None):
    history = flow_audit.history(day, len(industries), limit=5, publishing=publishing)
    if not history or history[0].day != day:
        return '### 行业涨跌与五日资金\n\n交易日历待核。\n\n', '<p>行业涨跌与五日资金：交易日历待核。</p>'
    days = [flow_audit.industry_day(r, industries) for r in reversed(history)]
    dates = [d['day'][5:] for d in days]
    current = days[-1]['sectors']
    moves = [v['median'] for v in current.values() if v['median'] is not None]
    title = (f'行业中位数　{sum(x > 0 for x in moves)} 涨 · {sum(x < 0 for x in moves)} 跌'
             if moves else '行业涨跌待核')
    if moves.count(0):
        title += f' · {moves.count(0)} 平'
    sources = '、'.join(dict.fromkeys(d['source'] for d in days if d['source'] not in ('', '—')))
    label = f'{sources or "资金待核"} · 每日净入家数 / 有值家数'
    gaps = [f'{date} {d["issue"]}' for date, d in zip(dates, days) if d['issue']]
    if len(days) < 5:
        gaps.append(f'交易日历只可核 {len(days)} 日')
    notes = []
    for result, d, date in zip(reversed(history), days, dates):
        close = result.close
        line = f'{date}　{close.detail}'
        if close.quotes_ok:
            line += f'，行业补缺 {d["fallback"]}，未分类 {d["unmapped"]}'
        notes.append(line)
    notes.extend(['按当日主板非 ST 个股涨跌幅取中位数，涨跌家数不含平盘。行业优先用当日分类，本机补缺仅供回看。',
                  '净额绝对值超过成交额的个股不计入资金覆盖。新浪仅列同日个股分布，家数不代表金额或连续流入。仅东财整批达标且行业全覆盖时列当日行业净额，缺数记 —。'])

    # 当日无档或行业变更时，保留窗口内其余日期的同行数据。
    names = set().union(*(d['sectors'] for d in days))
    medians = {name: v['median'] for name, v in current.items() if v['median'] is not None}
    ordered = sorted(names, key=lambda name: (-medians.get(name, -float('inf')), name))
    focus = [h['industry'] for h in hot[:2] if h['industry'] in names] or ordered[:2]
    amounts = any(v['net_yuan'] is not None for d in days for v in d['sectors'].values())
    if not amounts:
        label += ' · 行业净额 —'
    rows = {}
    for name in ordered:
        today = current.get(name, {})
        price = report._pctv(today.get('median'))
        breadth = '—'
        if today.get('priced'):
            coverage = str(today['n']) if today['priced'] == today['n'] else f"{today['priced']}/{today['n']}"
            breadth = f"{today['up']} 涨 {today['down']} 跌 · {coverage} 只"
        values = [d['sectors'].get(name, {}) for d in days]
        counts = [f"{v['inflow']}/{v['covered']}" if v.get('covered') else '—' for v in values]
        money = [report._yi(v.get('net_yuan')) for v in values] if amounts else []
        rows[name] = (price, breadth, counts, money)

    brief, panel, rule = _brief(days, history[0].close, picks, bars, focus)
    md = ['### 行业涨跌与五日资金', '', *brief, f'**{title}**　{label}', '']
    html = [f'<style>{assets.text("industry-flow.css")}</style><div class="sector-flow">', *panel,
            '<details><summary>五日资金明细与筛选依据</summary>', f'<p>{rule}</p>',
            f'<div class="sf-title"><b>{title}</b><span>{escape(label)}</span></div>']
    if gaps:
        warning = '；'.join(gaps)
        md.extend([warning, ''])
        html.append(f'<p>{escape(warning)}</p>')
    for detail, group in [(False, focus), (True, ordered)]:
        if detail:
            caption = f'全部 {len(ordered)} 个行业与数据来源' if ordered else '数据来源'
            md.extend([f'<details><summary>{caption}</summary>', ''])
            html.append(f'<details><summary>{caption}</summary>')
        if not group:
            continue
        header = ['行业', f'{dates[-1]} 中位数', '涨跌家数 · 样本', *dates]
        md.extend(['|' + '|'.join(header) + '|', '|' + '---|' * len(header)])
        html.append('<div class="sf-grid"' + (' tabindex="0" role="region" aria-label="全部行业，按当日涨跌幅中位数排列"' if detail else '') + '>')
        html.append('<div class="sf-dates"><span>行业 · 收盘涨跌</span>' + ''.join(f'<span>{x}</span>' for x in dates) + '</div>')
        for name in group:
            price, breadth, counts, money = rows[name]
            safe_name = escape(name).replace('|', r'\|')
            md.append('|' + '|'.join([safe_name, price, breadth, *counts]) + '|')
            median = medians.get(name, 0)
            color = 'up' if median > 0 else 'down' if median < 0 else ''
            html.append(f'<div class="sf-row"><div><b>{escape(name)}</b> <b class="{color}">{price}</b>'
                        f'<span>{breadth}</span></div>' + ''.join(f'<span>{x}</span>' for x in counts) + '</div>')
            if money:
                md.append(f'|{safe_name} · 行业净额|||' + '|'.join(money) + '|')
                html.append('<div class="sf-money"><span>行业净额</span>' + ''.join(f'<span>{x}</span>' for x in money) + '</div>')
        md.append('')
        html.append('</div>')
    md.extend(['**资金来源与覆盖**', '', *(f'- {line}' for line in notes), '', '</details>', '', ''])
    html.append('<b>资金来源与覆盖</b>' + ''.join(f'<p>{escape(x)}</p>' for x in notes))
    html.append('</details></details></div>')
    return '\n'.join(md), ''.join(html)
