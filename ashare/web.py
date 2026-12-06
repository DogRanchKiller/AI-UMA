"""生成给人看的网页：和 Markdown 同一份内容，深色，一个自带样式的 HTML 文件。

双击 复盘/最新.html 就能用浏览器打开，不用开服务，也不联网。颜色按 A 股习惯红涨绿跌。
9:26 竞价那次把今早的表插在 AUCTION_SLOT 的位置（见 daily.auction）。
"""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime
from html import escape
from itertools import groupby

import pandas as pd

from . import report, rules

AUCTION_SLOT = '<!--今早竞价-->'
MOOD_CLASS = {'偏强': 'up', '一般': 'mid', '偏弱': 'down'}
GAP_CLASS = {'低开': 'down', '高开': 'up', '大幅高开': 'up'}   # 平开用灰色
SIGNED = ('pct', 'net_main')          # 这些列按正负上色
ALIGN = {'name': 'name', 'code': 'code', 'industry': 'ind', 'first_seal': 'c', 'lists': 'ind'}   # 其余列是数字，右对齐


PAGES = (('复盘', '最新.html'), ('盘中', '盘中.html'), ('历史', '历史.html'), ('体检', '体检.html'), ('规则', '规则.html'))
# 线上版把这些页面用 srcdoc 放进 iframe：页面自己认出来，藏起自己的栏目条和只在本机能打开的链接；
# srcdoc 里的 #锚点 会按外层网址跳（iframe 里又载入一遍外层页），所以改成页内滚动
EMBED = """<script>if (window.top !== window) {
  document.documentElement.classList.add('embed');
  document.addEventListener('click', e => {
    const a = e.target.closest && e.target.closest('a[href^="#"]');
    if (!a) return;
    e.preventDefault();
    const t = document.getElementById(a.getAttribute('href').slice(1));
    if (t) t.scrollIntoView();
  });
}</script>
"""


def _e(v) -> str:
    return escape(str(v))


def nav(current: str, online: bool = False) -> str:
    """各页最上面的一排栏目。本机直接链到 复盘/ 下的文件；线上版用 #v=栏目 在同一页里切换（见 live.py）。"""
    items = ''.join(f'<a href="{"#v=" + name if online else href}" data-v="{name}"'
                    f'{" aria-current=page" if name == current else ""}>{name}</a>' for name, href in PAGES)
    return f'<nav class="site" aria-label="栏目"><div class="site-in">{items}</div></nav>\n'


def _doc(title: str, body: str, script: str = '') -> str:
    return ('<!doctype html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f'<title>{_e(title)}</title>\n{EMBED}<style>{CSS}</style>\n</head>\n<body>\n{body}'
            + (f'<script>{script}</script>\n' if script else '') + '</body>\n</html>\n')


def _num_attr(v) -> str:
    if v is None or isinstance(v, str) or pd.isna(v):
        return ''
    return f'{float(v):.6g}'


def _inline(text: str) -> str:
    """report 里现成的句子带一点 Markdown（**粗体**、`命令`）。"""
    t = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', _e(text))
    return re.sub(r'`(.+?)`', r'<code>\1</code>', t)


def _sign(v) -> str:
    if v is None or pd.isna(v) or v == 0:
        return ''
    return 'up' if v > 0 else 'down'


def _signed(v, fmt) -> str:
    if v is None or pd.isna(v):
        return '—'
    cls = _sign(v)
    return f'<span class="{cls}">{_e(fmt(v))}</span>' if cls else _e(fmt(v))


def _flow(r) -> str:
    am, pm = r.get('net_am'), r.get('net_pm')
    if (am is None or pd.isna(am)) and (pm is None or pd.isna(pm)):
        return '—'
    return f'{_signed(am, report._yi)} / {_signed(pm, report._yi)}'


def _head(cols) -> str:
    return ''.join(f'<th scope="col" class="{ALIGN.get(key, "")}">{_e(title)}</th>' for title, key, _ in cols)


def _cells(r, cols) -> str:
    """一行的格子。data-v 是排序用的原值（名单表点表头排序，见 SCRIPT）。"""
    out = []
    for _, key, fn in cols:
        if not key:
            out.append(f'<td data-v="{_num_attr(r.get("net_am"))}">{_flow(r)}</td>')
            continue
        v = r[key]
        raw = _e(v) if key in ALIGN or key == 'lists' else _num_attr(v)
        cls = _sign(v) if key in SIGNED else ALIGN.get(key, '')
        attr = f' class="{cls}"' if cls else ''
        out.append(f'<td{attr} data-v="{raw}">{_e(fn(r))}</td>')
    return ''.join(out)


def _row_attrs(r) -> str:
    """名单行带上筛选要用的值：代码、行业、全天和上午 / 下午的主力净额。"""
    ind = r.get('industry')
    ind = ind if isinstance(ind, str) else ''
    return (f' data-code="{_e(r["code"])}" data-ind="{_e(ind)}" data-net="{_num_attr(r.get("net_main"))}"'
            f' data-am="{_num_attr(r.get("net_am"))}" data-pm="{_num_attr(r.get("net_pm"))}"')


def _frame(head: str, shown: str, rest: str = '', n_rest: int = 0, tid: str = '') -> str:
    """一张表；超过 report.SHOW 行的部分先收起，点按钮展开。"""
    more = button = ''
    if n_rest:
        label = f'展开其余 {n_rest} 只'
        more = f'<tbody id="{tid}" hidden>{rest}</tbody>'
        button = (f'<button type="button" class="more" data-more="{tid}" data-label="{label}" '
                  f'aria-controls="{tid}" aria-expanded="false">{label}</button>')
    return f'<div class="tbl"><table><thead><tr>{head}</tr></thead><tbody>{shown}</tbody>{more}</table></div>{button}'


def _sort_head(cols) -> str:
    return ''.join(f'<th scope="col" class="{ALIGN.get(key, "")}" aria-sort="none"><button type="button" data-sort="{i}">'
                   f'{_e(title)}</button></th>' for i, (title, key, _) in enumerate(cols))


def _list_table(df: pd.DataFrame, cols, lid: str) -> str:
    """名单表：一个 tbody，前 report.SHOW 行之外先藏起来；筛选、排序、展开由 SCRIPT 管。"""
    rows = ''.join(f'<tr{_row_attrs(r)}{" hidden" if i >= report.SHOW else ""}>{_cells(r, cols)}</tr>'
                   for i, (_, r) in enumerate(df.iterrows()))
    rest = max(0, len(df) - report.SHOW)
    button = (f'<button type="button" class="more" data-rows="{lid}">展开其余 {rest} 只</button>' if rest else '')
    return (f'<div class="tbl"><table class="sortable"><thead><tr>{_sort_head(cols)}</tr></thead>'
            f'<tbody>{rows}</tbody></table></div><p class="empty" data-none hidden>没有符合条件的。</p>{button}')


def _section(sid: str, title: str, body: str, note: str = '') -> str:
    if not body:
        return ''
    small = f'<small>{note}</small>' if note else ''
    return f'<section id="{sid}"><h2>{_e(title)}{small}</h2>{body}</section>'


def _header(title: str, generated: datetime) -> str:
    return (f'<header class="top"><div><h1>{_e(title)}</h1>'
            '<p>只整理行情、缩小范围，不替你下单，也不预测涨跌</p></div>'
            f'<p class="meta">生成于 {generated:%m-%d %H:%M}</p></header>')


def _md(d: str) -> str:
    return f'{d[5:]}<small>周{report.WEEK[date.fromisoformat(d).weekday()]}</small>'


def _days(rows: list[dict], today: str) -> str:
    """首屏的一条：近几日的情绪和涨停 / 跌停家数，看升温还是退潮；细节在「近几个交易日」。"""
    if not rows:
        return ''
    items = ''.join(f'<li{" class=now" if r["day"] == today else ""}><span class="d">{_md(r["day"])}</span>'
                    f'<span class="pill {MOOD_CLASS.get(r["mood"], "")}">{_e(r["mood"])}</span>'
                    f'<span class="n"><span class="up">{r["zt"]}</span> / <span class="down">{r["dt"]}</span></span></li>'
                    for r in rows)
    return (f'<div class="days"><span class="k">近几个交易日<small>涨停 / 跌停</small></span><ol>{items}</ol>'
            '<a href="#trend">明细</a></div>')


def _hero(s: dict, ladder: pd.DataFrame, trend: list[dict]) -> str:
    """情绪和它的两个依据放左边，其余当天的数放右边，底下一条近几日的情绪。"""
    cls = MOOD_CLASS.get(s['mood'], '')
    basis = []
    if s.get('y_zt'):
        basis.append(f"<dt>昨天涨停的 {s['y_zt']} 只今天平均</dt><dd>{_signed(s.get('y_zt_avg'), report._pctv)}</dd>")
    if s.get('zb_rate') is not None:
        basis.append(f"<dt>炸板率（摸到涨停又被砸开）</dt><dd>{report._rate(s['zb_rate'])}</dd>")
    mood = (f'<div class="mood {cls}"><span class="k">今天情绪</span><strong>{_e(s["mood"])}</strong>'
            f'<dl>{"".join(basis)}</dl><a href="#notes">怎么判断</a></div>')

    top = ladder.loc[ladder['boards'] == s['top_boards'], 'name'].tolist() if s['top_boards'] >= 2 else []
    net = _signed(s.get('net_main'), lambda v: f'{v:+.0f}亿')
    if s.get('net_am') is not None:
        pm = s.get('net_pm')
        split = f"上午 {s['net_am']:+.0f} 亿，下午 {'—' if pm is None else f'{pm:+.0f} 亿'}"
    elif s.get('net_main') is not None:
        split = '上午 / 下午要 11:35 那次运行成功、取到主力净额才有'
    else:
        split = '这天没有资金数据'
    zb = f"炸板 {s['zb']} 家" if s.get('zb') is not None else ''
    amount = f"成交 {report._num(s.get('amount'), '{:.0f}')} 亿"
    kpis = [('涨停', f'<span class="up">{s["zt"]}</span>', zb),
            ('跌停', f'<span class="down">{s["dt"]}</span>', ''),
            ('晋级率', report._rate(s.get('y_promote')), f"首板晋级 {report._rate(s.get('y_first_promote'))}"),
            ('最高板', f"{s['top_boards']} 板" if s['top_boards'] else '—', '、'.join(top) or '今天没有连板'),
            ('主力净额', net, split),
            ('上涨 / 下跌', f'<span class="up">{s["up"]}</span> / <span class="down">{s["down"]}</span>', amount)]
    cells = ''.join(f'<div class="kpi"><span class="k">{k}</span><b>{v}</b><small>{_e(sub)}</small></div>'
                    for k, v, sub in kpis)
    return (f'<section id="mood" class="hero panel" aria-label="今天情绪">{mood}<div class="kpis">{cells}</div>'
            f'{_days(trend, s["day"])}</section>')


def _trend(rows: list[dict]) -> str:
    """近几个交易日，一天一列，最后一列是今天。"""
    if not rows:
        return ''
    head = ''.join(f'<th scope="col">{_md(r["day"])}</th>' for r in rows)
    lines = [('情绪', [f'<span class="pill {MOOD_CLASS.get(r["mood"], "")}">{_e(r["mood"])}</span>' for r in rows]),
             ('涨停', [f'<span class="up">{r["zt"]}</span>' for r in rows]),
             ('跌停', [f'<span class="down">{r["dt"]}</span>' for r in rows]),
             ('炸板率', [report._rate(r.get('zb_rate')) for r in rows]),
             ('昨涨停<wbr>今日', [_signed(r.get('y_zt_avg'), report._pctv) for r in rows]),
             ('晋级率', [report._rate(r.get('y_promote')) for r in rows]),
             ('首板晋级', [report._rate(r.get('y_first_promote')) for r in rows]),
             ('最高板', [str(r['top_boards']) for r in rows]),
             ('主力净额', [_signed(r.get('net_main'), lambda v: f'{v:+.0f}亿') for r in rows])]
    body = ''.join(f'<tr><th scope="row">{label}</th>{"".join(f"<td>{c}</td>" for c in cells)}</tr>'
                   for label, cells in lines)
    return (f'<div class="tbl trend"><table><thead><tr><th scope="col"><span class="sr">项目</span></th>{head}</tr></thead>'
            f'<tbody>{body}</tbody></table></div>')


def _ladder(df: pd.DataFrame) -> str:
    """几板一组，左边一格写几板、几家，同一组的票接着往下排。"""
    if df.empty:
        return '<p class="empty">今天没有连板股。</p>'
    top = int(df['boards'].max())
    counts = df['boards'].value_counts()
    rows = [(int(r['boards']), f' data-code="{_e(r["code"])}"', _cells(r, report.FIRST_COLS)) for _, r in df.iterrows()]
    shown, rest = rows[:report.SHOW], rows[report.SHOW:]

    def tiers(part, continued=False):
        out = []
        for b, group in groupby(part, key=lambda x: x[0]):
            group = list(group)
            note = '续' if continued else f'{counts[b]} 家'
            cls = 'tier peak' if b == top else 'tier'
            for i, (_, code, cells) in enumerate(group):
                lead = f'<th scope="rowgroup" rowspan="{len(group)}" class="{cls}"><b>{b}</b>板<small>{note}</small></th>'
                out.append(f'<tr class="first"{code}>{lead}{cells}</tr>' if i == 0 else f'<tr{code}>{cells}</tr>')
            continued = False
        return ''.join(out)
    head = '<th scope="col" class="tier">几板</th>' + _head(report.FIRST_COLS)
    cont = bool(rest) and rest[0][0] == shown[-1][0]
    return _frame(head, tiers(shown), tiers(rest, cont), len(rest), 'ladder-more')


def _flows(inflow, outflow) -> str:
    peak = max(abs(v or 0) for _, v in [*inflow, *outflow]) or 1

    def col(items, title):
        rows = ''.join(f'<li><span>{_e(k)}</span><span class="bar"><i class="{_sign(v)}" '
                       f'style="width:{abs(v or 0) / peak * 100:.0f}%"></i></span>{_signed(v, lambda x: f"{x:+.1f}亿")}</li>'
                       for k, v in items)
        return f'<div><h3>{title}</h3><ul class="flow">{rows}</ul></div>'
    return f'<div class="flows">{col(inflow, "主力净流入最多")}{col(outflow, "主力净流出最多")}</div>'


def _hot(s: dict) -> str:
    parts = []
    if s.get('hot'):
        items = ''.join(f'<li><b>{_e(h["industry"])}</b><span class="n">{h["zt"]} 家</span>'
                        f'<span class="names">{_e("、".join(h["names"]))}</span></li>' for h in s['hot'])
        parts.append(f'<div><h3>涨停 ≥2 家的行业</h3><ul class="hot">{items}</ul></div>')
    if s.get('flow_in'):
        parts.append(_flows(s['flow_in'], s['flow_out']))
    return f'<div class="panel pad two">{"".join(parts)}</div>' if parts else ''


TAGS = {'ladder': '连板', 'first': '首板', 'pullback': '回调', 'breakout': '突破'}   # 标签上的短名，也是显示顺序
ALL_COLS = [('名称', 'name', report._s('name')), ('代码', 'code', lambda r: r['code'][2:]),
            ('名单', 'lists', report._s('lists')), ('行业', 'industry', report._s('industry')),
            ('涨跌', 'pct', lambda r: report._pctv(r['pct'])), ('成交额', 'amount', lambda r: report._amt(r['amount'])),
            ('换手', 'turnover', lambda r: report._num(r['turnover'], '{:.1f}%')),
            ('主力净额', 'net_main', lambda r: report._yi(r['net_main'])), ('上午/下午', '', report._flow)]
LIST_COLS = {'ladder': report.LADDER_COLS, **{key: cols for key, cols, _, _ in report.LISTS}}
LIST_HOW = {'all': '四张名单合在一起，一只票只列一次，顺序是连板、首板、回调、突破',
            'ladder': '按几板、首次封板早晚排序', **{key: how for key, _, _, how in report.LISTS}}
FLOW_FILTERS = (('', '资金不限'), ('in', '全天主力净流入'), ('out', '全天主力净流出'),
                ('in-out', '上午流入、下午流出'), ('out-in', '上午流出、下午流入'))


def _tag(key: str, r) -> str:
    return f"{int(r['boards'])} 板" if key == 'ladder' and pd.notna(r['boards']) else TAGS[key]


def _merged(lists: dict) -> pd.DataFrame:
    """四张名单按代码合成一张，名单一栏写这只票在哪几张里。"""
    parts = [df.assign(lists=[_tag(key, r) for _, r in df.iterrows()]) for key in TAGS
             if (df := lists.get(key)) is not None and len(df)]
    if not parts:
        return pd.DataFrame(columns=['code', 'name', 'lists', 'industry', 'pct', 'amount', 'turnover', 'net_main'])
    m = pd.concat(parts, ignore_index=True)
    tags = m.groupby('code', sort=False)['lists'].agg(' · '.join)
    return m.drop_duplicates('code').assign(lists=lambda d: d['code'].map(tags)).reset_index(drop=True)


def _lists(lists: dict) -> str:
    merged = _merged(lists)
    boxes = [('all', '全部', ALL_COLS, merged)] + [(key, TAGS[key], LIST_COLS[key], lists[key]) for key in TAGS]
    tabs = ''.join(f'<button type="button" role="tab" id="t-{key}" data-tab="{key}" aria-controls="l-{key}" '
                   f'aria-selected="{"true" if key == "all" else "false"}">{name}<b>{len(df)}</b></button>'
                   for key, name, _, df in boxes)
    inds = merged['industry'].dropna()
    inds = inds[inds != ''].value_counts()
    ind_opts = '<option value="">行业不限</option>' + ''.join(f'<option value="{_e(k)}">{_e(k)}（{n}）</option>'
                                                             for k, n in inds.items())
    split = 'net_am' in merged and merged['net_am'].notna().any()     # 没有午间数时不给上午 / 下午两项
    flow_opts = ''.join(f'<option value="{k}">{v}</option>' for k, v in FLOW_FILTERS if split or '-' not in k)
    tools = (f'<div class="lt" id="lt"><div class="tabs" role="tablist" aria-label="名单">{tabs}</div>'
             f'<div class="filters"><label><span class="sr">行业</span><select data-f="ind">{ind_opts}</select></label>'
             f'<label><span class="sr">资金</span><select data-f="flow">{flow_opts}</select></label>'
             '<label class="q"><span class="sr">名称或代码</span><input type="search" data-f="q" placeholder="名称或代码" '
             'autocomplete="off"></label><button type="button" class="more" data-f="reset" hidden>清除筛选</button></div>'
             '<p class="cnt" id="lt-cnt" aria-live="polite"></p></div>')
    out = [tools]
    for key, name, cols, df in boxes:
        body = _list_table(df, cols, f'l-{key}') if len(df) else '<p class="empty">今天没有。</p>'
        out.append(f'<div class="list" id="l-{key}" data-list="{key}" role="tabpanel" aria-labelledby="t-{key}"'
                   f'{"" if key == "all" else " hidden"}><h3>{name}<small>{len(df)} 只 · {LIST_HOW[key]}</small></h3>'
                   f'{body}</div>')
    return ''.join(out)


FATES = ('连板', '炸板', '跌停', '其他', '停牌或缺行情')
FATE_CLASS = {'连板': 'up', '炸板': 'mid', '跌停': 'down', '其他': 'gray', '停牌或缺行情': 'na'}
LEVELS = {1: '首板', 2: '2 板', 3: '3 板及以上'}


def _fate(s: dict, fate: pd.DataFrame | None) -> str:
    """昨天涨停的按昨天几板分组，各组今天连板、炸板、跌停、其他、停牌各几只；下面可以逐只展开。"""
    groups = s.get('fate') or []
    if not groups:
        return ''
    head = ('<th scope="col" class="name">昨天</th><th scope="col" class="ind">今天去向</th>'
            + ''.join(f'<th scope="col">{"停牌 / 缺" if f == "停牌或缺行情" else f}</th>' for f in FATES)
            + '<th scope="col">今天涨跌中位数</th>')
    rows = []
    for g in groups:
        n = g['n'] or 1
        bar = ''.join(f'<i class="{FATE_CLASS[f]}" style="width:{g[f] / n * 100:.1f}%" title="{f} {g[f]}"></i>'
                      for f in FATES if g.get(f))
        cells = ''.join(f'<td>{g.get(f, 0) or "—"}{f"<small>{g[f] / n:.0%}</small>" if g.get(f) else ""}</td>'
                        for f in FATES)
        rows.append(f'<tr><th scope="row" class="name">{LEVELS.get(g["level"], "板数不明")}<small>{g["n"]} 只</small></th>'
                    f'<td class="ind"><span class="stack" aria-hidden="true">{bar}</span></td>{cells}'
                    f'<td>{_signed(g.get("median"), report._pctv)}</td></tr>')
    out = [f'<div class="tbl fate"><table><thead><tr>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>']
    if fate is not None and len(fate):
        grp = []
        lv = fate['y_boards'].clip(upper=3)
        for level in (3, 2, 1, None):
            part = fate[lv.isna()] if level is None else fate[lv == level]
            if part.empty:
                continue
            lines = []
            for f in FATES:
                sub = part[part['fate'] == f]
                if sub.empty:
                    continue
                chips = ''.join(f'<button type="button" class="chip" data-code="{_e(r["code"])}">{_e(r["name"])}'
                                f'{f"<small>{int(r.y_boards)}板</small>" if level == 3 else ""}'
                                f'<span class="{_sign(r["pct"])}">{_e(report._pctv(r["pct"]))}</span></button>'
                                for _, r in sub.iterrows())
                lines.append(f'<p><span class="pill {FATE_CLASS[f]}">{f} {len(sub)}</span>{chips}</p>')
            grp.append(f'<div class="fgrp"><h4>昨天{LEVELS.get(level, "涨停、板数不明")}（{len(part)} 只）</h4>{"".join(lines)}</div>')
        out.append(f'<details class="fate-det"><summary>逐只看（点名称看走势）</summary>{"".join(grp)}</details>')
    return ''.join(out)


def _ind5(ind5: dict | None) -> str:
    """行业近几日的涨停家数并排，旁边是今天的首板、连板、炸板、最高板、主力净额，最后一格跳到名单。"""
    if not ind5 or not ind5.get('rows'):
        return ''
    days, rows = ind5['days'], ind5['rows']
    peak = max(max(r['zt']) for r in rows) or 1
    span = f'{days[0][5:]} 到 {days[-1][5:]}' if len(days) > 1 else days[-1][5:]
    head = (f'<th scope="col" class="name">行业</th><th scope="col" class="ind">近 {len(days)} 日涨停<small>{span}</small></th>'
            '<th scope="col">今天首板</th><th scope="col">连板</th><th scope="col">炸板</th><th scope="col">最高板</th>'
            '<th scope="col">主力净额</th><th scope="col">名单</th>')
    trs = []
    for r in rows:
        label = '，'.join(f'{d[5:]} {n} 家' for d, n in zip(days, r['zt']))
        bars = ''.join(f'<i{" class=now" if i == len(days) - 1 else ""} style="height:{2 + n / peak * 20:.0f}px" '
                       f'title="{d[5:]} 涨停 {n} 家"><em>{n}</em></i>' for i, (d, n) in enumerate(zip(days, r['zt'])))
        jump = (f'<button type="button" class="chip" data-ind="{_e(r["industry"])}">{r["picks"]} 只</button>'
                if r.get('picks') else '—')
        top = f'{r["top"]} 板' if r.get('top') else '—'
        trs.append(f'<tr><td class="name">{_e(r["industry"])}</td>'
                   f'<td class="ind"><span class="spark" role="img" aria-label="{_e(label)}">{bars}</span></td>'
                   + ''.join(f'<td>{"—" if r.get(k) is None else r[k]}</td>' for k in ('first', 'ladder', 'zb'))
                   + f'<td>{top}</td>'
                   f'<td>{_signed(r.get("net"), lambda v: f"{v:+.1f}亿")}</td><td>{jump}</td></tr>')
    return (f'<div class="ind5"><h3>行业近 {len(days)} 日<small>按今天涨停家数排；行业用东财快照里的行业分类，不是题材</small></h3>'
            f'<div class="tbl"><table><thead><tr>{head}</tr></thead><tbody>{"".join(trs)}</tbody></table></div></div>')


def _clean(v):
    """JSON 写不了 NaN、Infinity，换成 null；numpy 数换成普通数。"""
    if isinstance(v, dict):
        return {k: _clean(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_clean(x) for x in v]
    if isinstance(v, float) and not math.isfinite(v):
        return None
    if hasattr(v, 'item'):
        return _clean(v.item())
    return v


def _card_data(lists: dict, fate: pd.DataFrame | None, cards: dict | None) -> dict:
    """个股卡用的数据：名单和昨日涨停里出现的每只票的名称、标签、当天的几个数，加上 trend.cards 的日线。"""
    meta: dict[str, dict] = {}

    def entry(r) -> dict:
        ind = r.get('industry')
        return meta.setdefault(r['code'], {'name': r['name'], 'ind': ind if isinstance(ind, str) else '',
                                           'tags': [], 'facts': []})
    for key in TAGS:
        df = lists.get(key)
        if df is None:
            continue
        for _, r in df.iterrows():
            m = entry(r)
            m['tags'].append(_tag(key, r))
            seen = {f[0] for f in m['facts']}
            for title, k, fn in LIST_COLS[key]:
                if k in ('name', 'code', 'industry', 'boards') or title in seen:
                    continue
                text = str(fn(r))
                if text != '—':
                    m['facts'].append([title, text, _sign(r[k]) if k in SIGNED else ''])
    if fate is not None:
        for _, r in fate.iterrows():
            m = entry(r)
            yb = f'{int(r["y_boards"])} 板涨停' if pd.notna(r['y_boards']) else '涨停（板数不明）'
            m['facts'][:0] = [['昨天', yb, ''], ['今天', r['fate'], FATE_CLASS.get(r['fate'], '')]]
            if not m['tags']:
                m['facts'] += [['涨跌', report._pctv(r['pct']), _sign(r['pct'])],
                               ['主力净额', report._yi(r['net_main']), _sign(r['net_main'])]]
    cards = cards or {}
    return {code: _clean({**m, 'k': cards.get(code)}) for code, m in meta.items()}


def _json(data) -> str:
    # allow_nan=False：漏网的 NaN / Infinity 在这里报错，而不是写进页面让浏览器整批解析失败
    return json.dumps(_clean(data), ensure_ascii=False, separators=(',', ':'), allow_nan=False).replace('<', '\\u003c')


def _rule(r) -> str:
    stats = [f"2019–22 {_signed(r['early'], report._pctv)}", f"2023–26 {_signed(r['late'], report._pctv)}",
             f"随便买一只同样做法 {report._pctv(r['base_early'])} / {report._pctv(r['base_late'])}",
             f"赚钱 {r['win']:.0f}%", f"平均拿 {r['hold']:.1f} 天"]
    return f'<li><b>{_e(rules.name(r))}</b><span class="stats">{"".join(f"<span>{x}</span>" for x in stats)}</span></li>'


def _rules(res: pd.DataFrame | None, mood: str) -> str:
    if res is None or res.empty:
        return '<p class="empty">还没算：运行一次 <code>python -m ashare checkup</code>。</p>'
    groups = report.rules_for_mood(res, mood)
    found = [(title, part) for title, part in groups if len(part)]
    if not found:
        return (f'<div class="panel pad"><p>今天情绪「{_e(mood)}」。历史上同样情绪下，各名单（包括明天盘中打板）都没有站得住的做法。</p>'
                f'<p class="note">{_e(report.RULES_NOTE)}</p></div>')
    items = ''.join(f'<div class="grp"><h3>{title}</h3><ul>{"".join(_rule(r) for _, r in part.iterrows())}</ul></div>'
                    for title, part in found)
    none = [title for title, part in groups if part.empty]
    rest = f'<p class="muted">其余（{"、".join(none)}）：没有。</p>' if none else ''
    star = report.STAR_NOTE if not all(part['sure'].all() for _, part in found) else ''
    return (f'<div class="panel pad rules"><p>今天情绪「{_e(mood)}」。历史上同样情绪下站得住的做法：</p>{items}{rest}'
            f'<p class="note">{_e(star + report.RULES_NOTE)}</p></div>')


def _track(summary, history) -> str:
    out = [f'<p class="lead">{_e(report.TRACK_NOTE)}</p>']
    if summary is None or summary.empty:
        out.append('<p class="empty">还没有可统计的名单（名单要等之后 2–3 个交易日的行情出来才有结果）。</p>')
    else:
        head = ''.join(f'<th scope="col"{" class=name" if i == 0 else ""}>{t}</th>' for i, t in enumerate(
            ('名单', '天数', '只数', '买不进', '买入当天收盘', '第2天收盘卖', '按规则卖', '赚钱比例', '止损比例')))
        order = {k: i for i, k in enumerate(report.LIST_TITLES)}
        rows = ''.join(f"<tr><td class=\"name\">{_e(report.LIST_TITLES.get(r['list'], r['list']))}</td><td>{r['days']}</td>"
                       f"<td>{r['n']}</td><td>{r['blocked']}</td><td>{_signed(r['day1'], report._pctv)}</td>"
                       f"<td>{_signed(r['d2'], report._pctv)}</td><td>{_signed(r['rule'], report._pctv)}</td>"
                       f"<td>{report._pctv(r['win'], False)}</td><td>{report._pctv(r['stop'], False)}</td></tr>"
                       for _, r in summary.sort_values('list', key=lambda s: s.map(order)).iterrows())
        out.append(_frame(head, rows))
        note = report.sample_note(summary)
        if note:
            out.append(f'<p class="note">{_e(note)}</p>')
    out.append(f'<p class="history">{_inline(report._history(history)[0])}</p>')
    return ''.join(out)


def _footer(generated: datetime) -> str:
    items = ''.join(f'<li>{_e(n)}</li>' for n in report.NOTES)
    return f'<footer id="notes"><h2>说明</h2><ul>{items}<li>生成时间 {generated:%m-%d %H:%M}。</li></ul></footer>'


def auction_section(day: str, rows: pd.DataFrame, hints: dict | None = None, total: int | None = None) -> str:
    """rows：昨晚名单在今早竞价的表现（list, name, code, pct, amount, ratio, label）；total：截断前一共几只。"""
    head = f'<h2>今早竞价<small>{_e(report._day(day))} 9:25 · 昨晚的名单今早怎么开</small></h2>'
    if rows.empty:
        return f'<section id="auction" class="auction">{head}<p class="empty">昨晚名单里的股票今早都没有竞价数据。</p></section>'
    trs = []
    for key, group in groupby(rows.to_dict('records'), key=lambda r: r['list']):
        group = list(group)
        for i, r in enumerate(group):
            lead = (f'<th scope="rowgroup" rowspan="{len(group)}" class="tier">'
                    f'{_e(report.LIST_TITLES.get(key, key))}</th>') if i == 0 else ''
            ratio = r['ratio'] * 100 if pd.notna(r['ratio']) else None
            label = f'<span class="pill {GAP_CLASS.get(r["label"], "")}">{_e(r["label"])}</span>' if r['label'] else '—'
            cells = (f'<td class="name">{_e(r["name"])}</td><td class="code">{_e(r["code"][2:])}</td>'
                     f'<td>{_signed(r["pct"], report._pctv)}</td><td>{report._amt(r["amount"])}</td>'
                     f'<td>{report._num(ratio, "{:.1f}%")}</td><td class="c">{label}</td>')
            trs.append(f'<tr class="first">{lead}{cells}</tr>' if i == 0 else f'<tr>{cells}</tr>')
    cols = ('<th scope="col" class="tier">名单</th><th scope="col" class="name">名称</th><th scope="col" class="code">代码</th>'
            '<th scope="col">竞价涨幅</th><th scope="col">竞价成交</th><th scope="col">占昨日成交</th>'
            '<th scope="col" class="c">开盘</th>')
    out = [head, _frame(cols, ''.join(trs))]
    if total and total > len(rows):
        out.append(f'<p class="note">每张名单只列前 {report.SHOW} 只，顺序和昨晚一样；一共 {total} 只，'
                   '全部见 data/daily/当天目录/auction_picks.csv。</p>')
    if hints:
        items = ''.join(f'<li><b>{_e(report.LIST_TITLES.get(k, k))}</b>：{_e("；".join(v))}</li>' for k, v in hints.items())
        out.append('<div class="hints"><h3>这几种开盘情况下，历史上站得住的做法<small>见 复盘/规则.md；＊ = 要按涨停价成交，'
                   f'排不排得到没保证</small></h3><ul>{items}</ul></div>')
    return f'<section id="auction" class="auction">{"".join(out)}</section>'


def page(s: dict, trend: list[dict], lists: dict, track_summary, generated: datetime,
         history: pd.DataFrame | None = None, rule_res: pd.DataFrame | None = None,
         fate: pd.DataFrame | None = None, ind5: dict | None = None, cards: dict | None = None) -> str:
    title = f"{report._day(s['day'])} 主板复盘"
    ladder = lists['ladder']
    tiers = '、'.join(f'{int(b)} 板 {n} 家' for b, n in ladder['boards'].value_counts().sort_index(ascending=False).items())
    y_note = f"昨天涨停的 {s['y_zt']} 只（不含上一交易日停牌的），按昨天几板分组" if s.get('y_zt') else ''
    body = [_header(title, generated),
            AUCTION_SLOT,
            f'<p class="warn">注意：{_e(s["source"])}。</p>' if s.get('source') else '',
            _hero(s, ladder, trend),
            _section('ladder', '连板梯队', _ladder(ladder), tiers),
            _section('fate', '昨天涨停的今天去哪了', _fate(s, fate), y_note),
            _section('hot', '热点和主力资金', _hot(s) + _ind5(ind5)),
            _section('lists', '明天可以看的', _lists(lists), '名单只是把几千只缩到几十只，不是买入理由；点一行看走势'),
            _section('trend', '近几个交易日', _trend(trend), '情绪在升温还是退潮'),
            _section('rules', '今天这种情绪下，历史上站得住的做法', _rules(rule_res, s['mood'])),
            _section('track', '这些名单以前怎么样', _track(track_summary, history)),
            _footer(generated)]
    data = f'<script type="application/json" id="cards">{_json(_card_data(lists, fate, cards))}</script>\n'
    return _doc(title, nav('复盘') + '<main class="wrap">\n' + '\n'.join(b for b in body if b) + '\n</main>\n'
                + CARD + data, SCRIPT + CARD_SCRIPT)


CARD = """<dialog id="card" class="card" aria-labelledby="card-name"><div class="card-in">
<div class="card-top"><div><h2 id="card-name"></h2><p id="card-tags" class="card-tags"></p></div>
<button type="button" class="x" data-close aria-label="关闭">×</button></div>
<div id="card-chart" class="card-chart"></div><p id="card-tip" class="card-tip"></p>
<p class="legend"><i class="l5"></i>5 日<i class="l10"></i>10 日<i class="l20"></i>20 日 · 前复权 · 红点 = 收盘涨停 · 下面是成交量</p>
<ul id="card-desc" class="chips"></ul><dl id="card-facts" class="facts"></dl>
<p class="note">只描述走势和当天的数，不是买入理由；按走势分组的历史表现见「规则」页。</p>
<div class="card-nav"><button type="button" class="more" data-step="-1">上一只</button><span id="card-pos"></span>
<button type="button" class="more" data-step="1">下一只</button></div></div></dialog>
"""


STATUS_TASKS = (('auction', '竞价对照', '交易日 9:26'), ('midday', '午间资金', '11:35'),
                ('close', '盘后复盘', '15:40，18:00 补跑'), ('note', '点评', '11:35、15:50'),
                ('online', '线上页推送', '每次更新后'), ('checkup', '体检和规则实验', '手动'),
                ('live', '重出盘中页', '手动'), ('backfill', '补历史复盘', '手动'))
STATUS_TEXT = {'ok': ('完成', 'ok'), 'skip': ('跳过', 'skip'), 'error': ('出错', 'err')}


def _status(status: dict) -> str:
    rows = []
    for key, name, when in STATUS_TASKS:
        st = status.get(key)
        if not st and key in ('live', 'backfill'):
            continue
        text, cls = STATUS_TEXT.get(st.get('result'), ('不明', '')) if st else ('还没记录', 'none')
        at = st['at'][5:] if st and st.get('at') else '—'
        msg = (st.get('msg', '') + (f'（{st["note"]}）' if st.get('note') else '')) if st else ''
        rows.append(f'<tr><td class="name">{name}<small>{when}</small></td><td class="code">{_e(at)}</td>'
                    f'<td class="c"><span class="st {cls}">{text}</span></td><td class="ind msg">{_e(msg)}</td></tr>')
    return ('<div class="tbl status-t"><table><thead><tr><th scope="col" class="name">任务</th><th scope="col" class="code">上次</th>'
            '<th scope="col" class="c">结果</th><th scope="col" class="ind">说明</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>'
            '<p class="note">每次运行结束记一笔（data/status.json）。交易日 9:40 以后竞价还是前一天的、或 16:10 以后盘后还是前一天的，'
            '多半是电脑没开或任务没跑。</p>')


def _hist_chart(rows: list[dict]) -> str:
    """每天一根：上面红柱是涨停家数，下面绿柱是跌停家数，底下一格是当天情绪。"""
    if not rows:
        return ''
    w, top, bottom = 22, 120, 70
    peak = max(max(r.get('zt') or 0 for r in rows), max(r.get('dt') or 0 for r in rows), 1)
    width = w * len(rows)
    g = []
    for i, r in enumerate(rows):
        x = i * w + 3
        zt, dt = r.get('zt') or 0, r.get('dt') or 0
        hz, hd = zt / peak * (top - 16), dt / peak * (bottom - 6)
        mood = MOOD_CLASS.get(r.get('mood'), 'gray')
        g.append(f'<g><title>{_e(r["day"])} {_e(r.get("mood") or "")}：涨停 {zt}，跌停 {dt}</title>'
                 f'<rect class="up" x="{x}" y="{top - hz:.1f}" width="{w - 6}" height="{hz:.1f}" rx="2"/>'
                 f'<rect class="down" x="{x}" y="{top + 1}" width="{w - 6}" height="{hd:.1f}" rx="2"/>'
                 f'<text x="{x + (w - 6) / 2}" y="{top - hz - 3:.1f}">{zt}</text>'
                 f'<rect class="m {mood}" x="{x}" y="{top + bottom + 4}" width="{w - 6}" height="6" rx="3"/></g>')
    step = max(1, len(rows) // 6)
    labels = ''.join(f'<text class="d" x="{i * w + w / 2}" y="{top + bottom + 24}">{rows[i]["day"][5:]}</text>'
                     for i in range(0, len(rows), step))
    return (f'<div class="panel pad hchart"><svg viewBox="0 0 {width} {top + bottom + 30}" style="max-width:{len(rows) * 40}px" '
            f'role="img" aria-label="每天涨停、跌停家数和情绪"><line x1="0" x2="{width}" y1="{top + .5}" y2="{top + .5}"/>'
            f'{"".join(g)}{labels}</svg><p class="legend"><i class="up"></i>涨停家数<i class="down"></i>跌停家数'
            '<i class="m"></i>情绪（红偏强、黄一般、绿偏弱）</p></div>')


SOURCE_KIND = {'rebuilt': '池子重建', 'bars': '日线推算'}


def _hist_table(rows: list[dict]) -> str:
    head = ''.join(f'<th scope="col"{f" class={c}" if c else ""}>{t}</th>' for t, c in (
        ('日期', 'name'), ('情绪', 'c'), ('涨停', ''), ('跌停', ''), ('炸板率', ''), ('昨涨停今日', ''), ('晋级率', ''),
        ('最高板', ''), ('主力净额', ''), ('名单', ''), ('快照', 'ind'), ('复盘', 'c')))
    trs = []
    for r in reversed(rows):
        lists = r.get('lists') or {}
        n = '/'.join(str(lists.get(k, 0)) for k in TAGS)
        snap = r.get('snap') or ''
        kind = SOURCE_KIND.get(r.get('source_kind'), '池子不全') if r.get('source') else ''
        data = ((_e(snap[:2]) if snap else '—')
                + (f' <span class="pill mid" title="{_e(r["source"])}">{kind}</span>' if kind else ''))
        link = f'<a class="local" href="{r["day"]}.html">打开</a>' if r.get('page') else '—'
        trs.append(f'<tr><td class="name">{_md(r["day"])}</td>'
                   f'<td class="c"><span class="pill {MOOD_CLASS.get(r.get("mood"), "")}">{_e(r.get("mood") or "—")}</span></td>'
                   f'<td class="up">{r.get("zt") if r.get("zt") is not None else "—"}</td>'
                   f'<td class="down">{r.get("dt") if r.get("dt") is not None else "—"}</td>'
                   f'<td>{report._rate(r.get("zb_rate"))}</td><td>{_signed(r.get("y_zt_avg"), report._pctv)}</td>'
                   f'<td>{report._rate(r.get("y_promote"))}</td><td>{_e(r.get("top_boards") or "—")}</td>'
                   f'<td>{_signed(r.get("net_main"), lambda v: f"{v:+.0f}亿")}</td><td title="连板/首板/回调/突破">{n}</td>'
                   f'<td class="ind">{data}</td><td class="c">{link}</td></tr>')
    return (f'<div class="tbl hist"><table><thead><tr>{head}</tr></thead><tbody>{"".join(trs)}</tbody></table></div>'
            '<p class="note">名单一栏是连板 / 首板 / 回调 / 突破的只数。「快照」是收盘那次全市场行情从哪来的，'
            '主力净额要有东财快照才有。「池子重建」= 东财涨停池那天不完整，按下一个交易日的昨日涨停名单补的，没有首封时间和炸板次数；'
            '「日线推算」= 涨停池没取到，涨停、炸板按日线算（鼠标停上去看原话）。'
            '「复盘」只有生成过网页的日子才能打开（线上版只放最新一天）。</p>')


def history_page(rows: list[dict], status: dict, generated: datetime) -> str:
    """复盘/历史.html：运行状态、每天的情绪和涨停跌停、能打开的历史复盘。"""
    span = f'{rows[0]["day"]} 到 {rows[-1]["day"]}，{len(rows)} 个交易日' if rows else '还没有'
    body = [f'<header class="top"><div><h1>历史和运行状态</h1><p>每天收盘复盘的摘要；只描述，不预测</p></div>'
            f'<p class="meta">生成于 {generated:%m-%d %H:%M}</p></header>',
            _section('status', '运行状态', _status(status or {})),
            _section('days', '每天的情绪', _hist_chart(rows) + _hist_table(rows) if rows else
                     '<p class="empty">还没有整理过的交易日。</p>', span)]
    return _doc('历史和运行状态', nav('历史') + '<main class="wrap">\n' + '\n'.join(body) + '\n</main>\n')


SIGNED_PCT = re.compile(r'([+-])(\d+(?:\.\d+)?%)')
NUMERIC_CELL = re.compile(r'[+\-\d.%\s/]+')


def _md_cell(text: str) -> str:
    """规则 / 体检表格里的一格。只由数字组成的格子（如「+0.78% / -0.14%」），每个带正负号的百分数各自上色。"""
    html = _inline(text)
    if not NUMERIC_CELL.fullmatch(text):
        return html

    def color(m):
        if float(m.group(2)[:-1]) == 0:
            return m.group(0)
        return f'<span class="{"up" if m.group(1) == "+" else "down"}">{m.group(0)}</span>'
    return SIGNED_PCT.sub(color, html)


def md_html(md: str) -> tuple[str, str, list[tuple[str, str]]]:
    """把 checkup / rules 写的 Markdown 转成 HTML。只认它们用到的：# 标题、段落、- 列表（两格缩进续行）、
    | 表格 |、**粗体**、`代码`。返回（第一个 # 标题，正文 HTML，[(锚点, 二级标题)]）。"""
    title, out, toc = '', [], []
    para: list[str] = []
    items: list[str] = []
    table: list[str] = []

    def flush():
        if para:
            out.append(f'<p>{_inline(" ".join(para))}</p>')
            para.clear()
        if items:
            out.append('<ul>' + ''.join(f'<li>{_inline(x)}</li>' for x in items) + '</ul>')
            items.clear()
        if table:
            cells = [[c.strip() for c in line.strip().strip('|').split('|')] for line in table]
            body = [r for r in cells[1:] if not all(set(c) <= set('-: ') for c in r)]
            head = ''.join(f'<th scope="col"{" class=name" if i == 0 else ""}>{_inline(c)}</th>' for i, c in enumerate(cells[0]))
            trs = ''.join('<tr>' + ''.join(f'<td{" class=name" if i == 0 else ""}>{_md_cell(c)}</td>'
                                           for i, c in enumerate(r)) + '</tr>' for r in body)
            out.append(f'<div class="tbl"><table><thead><tr>{head}</tr></thead><tbody>{trs}</tbody></table></div>')
            table.clear()

    for line in md.splitlines():
        if line.startswith('|'):
            if not table:
                flush()
            table.append(line)
            continue
        if table:
            flush()
        if not line.strip():
            flush()
        elif line.startswith('# ') and not title:
            title = line[2:].strip()
        elif line.startswith(('## ', '### ')):
            flush()
            level = 2 if line.startswith('## ') else 3
            text = line[level + 1:].strip()
            if level == 2:
                toc.append((f's{len(toc) + 1}', text))
                out.append(f'<h2 id="s{len(toc)}">{_inline(text)}</h2>')
            else:
                out.append(f'<h3>{_inline(text)}</h3>')
        elif line.startswith('- '):
            if para:
                flush()
            items.append(line[2:].strip())
        elif line.startswith('  ') and items:
            items[-1] += ' ' + line.strip()
        else:
            if items:
                flush()
            para.append(line.strip())
    flush()
    return title, '\n'.join(out), toc


DOC_NOTE = {'体检': '四种买点 2019 年以来按固定规则买卖的历史表现。历史统计，不是买入信号。',
            '规则': '各种买法、卖法、止损按情况分开的历史检验。「站得住」只说明历史上没被推翻，不是买入信号。'}


def doc_page(kind: str, md: str, generated: datetime) -> str:
    """复盘/体检.html、复盘/规则.html：checkup 写的 Markdown 换成网页，内容一字不改。"""
    title, html, toc = md_html(md)
    title = title or kind
    jump = ''.join(f'<a href="#{a}">{_e(t)}</a>' for a, t in toc)
    body = (f'<header class="top"><div><h1>{_e(title)}</h1><p>{_e(DOC_NOTE.get(kind, ""))}</p></div>'
            f'<p class="meta">网页生成于 {generated:%m-%d %H:%M}</p></header>'
            + (f'<nav class="jump toc" aria-label="本页">{jump}</nav>' if len(toc) > 2 else '')
            + f'<article class="doc">{html}</article>')
    return _doc(title, nav(kind) + f'<main class="wrap">\n{body}\n</main>\n')

SCRIPT = """
document.addEventListener('click', e => {
  const b = e.target.closest('button[data-more]');
  if (!b) return;
  const t = document.getElementById(b.dataset.more);
  t.hidden = !t.hidden;
  b.setAttribute('aria-expanded', String(!t.hidden));
  b.textContent = t.hidden ? b.dataset.label : '收起';
});

// —— 名单：标签切换、按行业 / 资金 / 名称筛选、点表头排序。筛选时列出全部符合的，不筛时前 SHOW 行之外收起 ——
const SHOW = %(show)d;
const LT = document.getElementById('lt');
const F = {tab: 'all', ind: '', flow: '', q: ''}, OPEN = {};
const num = s => (s === '' || s == null) ? NaN : Number(s);

function hit(tr) {
  const d = tr.dataset;
  if (F.ind && d.ind !== F.ind) return false;
  if (F.q) {
    const q = F.q.trim().toLowerCase(), name = (tr.querySelector('td.name') || tr).textContent.toLowerCase();
    if (q && !name.includes(q) && !d.code.includes(q)) return false;
  }
  const net = num(d.net), am = num(d.am), pm = num(d.pm);
  switch (F.flow) {
    case 'in': return net > 0;
    case 'out': return net < 0;
    case 'in-out': return am > 0 && pm < 0;
    case 'out-in': return am < 0 && pm > 0;
  }
  return true;
}

function applyLists() {
  if (!LT) return;
  const on = !!(F.ind || F.flow || F.q.trim());
  let shown = 0, total = 0;
  document.querySelectorAll('.list[data-list]').forEach(box => {
    const key = box.dataset.list, rows = [...box.querySelectorAll('tbody tr')];
    let n = 0;
    rows.forEach(tr => {
      const ok = hit(tr);
      if (ok) n++;
      tr.hidden = !ok || (!on && !OPEN[key] && n > SHOW);
    });
    const tab = document.getElementById('t-' + key);
    if (tab) tab.querySelector('b').textContent = on ? n + '/' + rows.length : rows.length;
    const none = box.querySelector('[data-none]'), more = box.querySelector('[data-rows]');
    if (none) none.hidden = n > 0 || !rows.length;
    if (more) {
      more.hidden = on || rows.length <= SHOW;
      more.textContent = OPEN[key] ? '收起' : '展开其余 ' + (rows.length - SHOW) + ' 只';
    }
    box.hidden = key !== F.tab;
    if (key === F.tab) { shown = n; total = rows.length; }
  });
  document.querySelectorAll('#lt [role=tab]').forEach(t => t.setAttribute('aria-selected', String(t.dataset.tab === F.tab)));
  LT.querySelector('[data-f=reset]').hidden = !on;
  document.getElementById('lt-cnt').textContent = on ? '符合条件的 ' + shown + ' 只，这张名单一共 ' + total + ' 只' : '';
}

function setFilter(k, v) {
  F[k] = v;
  const el = LT.querySelector('[data-f=' + k + ']');
  if (el && el.value !== v) el.value = v;
  applyLists();
}

if (LT) {
  LT.addEventListener('click', e => {
    const t = e.target.closest('[data-tab]');
    if (t) { F.tab = t.dataset.tab; applyLists(); }
    if (e.target.closest('[data-f=reset]')) { setFilter('ind', ''); setFilter('flow', ''); setFilter('q', ''); }
  });
  LT.addEventListener('keydown', e => {
    const t = e.target.closest('[role=tab]');
    if (!t || !['ArrowLeft', 'ArrowRight'].includes(e.key)) return;
    const tabs = [...LT.querySelectorAll('[role=tab]')], i = tabs.indexOf(t);
    const next = tabs[(i + (e.key === 'ArrowRight' ? 1 : tabs.length - 1)) %% tabs.length];
    next.focus(); next.click();
  });
  LT.querySelectorAll('select[data-f]').forEach(el => el.addEventListener('change', () => setFilter(el.dataset.f, el.value)));
  LT.querySelector('input[data-f]').addEventListener('input', e => setFilter('q', e.target.value));
  applyLists();
}

document.addEventListener('click', e => {
  const more = e.target.closest('[data-rows]');
  if (more) { const k = more.closest('.list').dataset.list; OPEN[k] = !OPEN[k]; applyLists(); return; }
  const ind = e.target.closest('button[data-ind]');
  if (ind && LT) {
    F.tab = 'all';
    setFilter('ind', ind.dataset.ind);
    document.getElementById('lists').scrollIntoView({behavior: 'smooth', block: 'start'});
    return;
  }
  const b = e.target.closest('button[data-sort]');
  if (!b) return;
  const th = b.closest('th'), table = th.closest('table'), body = table.tBodies[0], i = Number(b.dataset.sort);
  const dir = th.getAttribute('aria-sort') === 'descending' ? 'ascending' : 'descending';
  table.querySelectorAll('thead th').forEach(x => x.setAttribute('aria-sort', 'none'));
  th.setAttribute('aria-sort', dir);
  const val = tr => tr.cells[i].dataset.v ?? '';
  const sign = dir === 'ascending' ? 1 : -1;
  const rows = [...body.rows].sort((a, c) => {
    const x = val(a), y = val(c), nx = num(x), ny = num(y);
    if (x === '' || y === '') return (x === '') - (y === '');          // 空的总在最后
    if (!isNaN(nx) && !isNaN(ny)) return (nx - ny) * sign;
    return x.localeCompare(y, 'zh-CN') * sign;
  });
  rows.forEach(tr => body.appendChild(tr));
  applyLists();
});
""" % {'show': report.SHOW}

CARD_SCRIPT = r"""
// —— 个股卡：点名单里的一行、梯队里的一行或「去哪了」里的名字，弹出近 60 个交易日的 K 线、均线、量和几句走势描述 ——
const CARDS = JSON.parse((document.getElementById('cards') || {}).textContent || '{}');
const DLG = document.getElementById('card');
const C = {list: [], i: 0};
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]);
const pc = (v, d = 1) => v == null ? '—' : (v > 0 ? '+' : '') + v.toFixed(d) + '%';
const cls = v => v > 0 ? 'up' : v < 0 ? 'down' : '';

function svg(k) {
  const n = k.c.length, W = 640, H = 210, G = 10, VH = 54, R = 50, P = 6;
  const vals = [...k.h, ...k.l, ...k.ma5, ...k.ma10, ...k.ma20].filter(v => v != null);
  const hi = Math.max(...vals), lo = Math.min(...vals), span = (hi - lo) || 1;
  const step = (W - P - R) / n, bw = Math.max(1, step * 0.64), vmax = Math.max(...k.v, 1);
  const x = i => P + i * step + (step - bw) / 2, xc = i => P + (i + .5) * step;
  const y = v => P + (H - 2 * P) * (hi - v) / span, vy = v => H + G + VH - v / vmax * VH;
  let g = '';
  for (let i = 0; i < n; i++) {
    const o = k.o[i], c = k.c[i];
    const s = c > o ? 'up' : c < o ? 'down' : (k.pct[i] > 0 ? 'up' : k.pct[i] < 0 ? 'down' : 'flat');
    const top = y(Math.max(o, c)), h = Math.max(1, Math.abs(y(o) - y(c)));
    g += `<line class="${s}" x1="${xc(i)}" x2="${xc(i)}" y1="${y(k.h[i])}" y2="${y(k.l[i])}"/>` +
         `<rect class="${s}${c > o ? ' hollow' : ''}" x="${x(i)}" y="${top}" width="${bw}" height="${h}"/>` +
         `<rect class="${s} vol" x="${x(i)}" y="${vy(k.v[i])}" width="${bw}" height="${H + G + VH - vy(k.v[i])}"/>`;
    if (k.zt[i]) g += `<circle class="zt" cx="${xc(i)}" cy="${Math.max(3, y(k.h[i]) - 5)}" r="2.4"/>`;
  }
  const line = (m, c) => '<polyline class="' + c + '" points="' +
    m.map((v, i) => v == null ? '' : xc(i).toFixed(1) + ',' + y(v).toFixed(1)).filter(Boolean).join(' ') + '"/>';
  g += line(k.ma5, 'l5') + line(k.ma10, 'l10') + line(k.ma20, 'l20');
  const ax = (v, t) => `<text class="ax" x="${W - R + 6}" y="${t}">${v.toFixed(2)}</text>`;
  g += ax(hi, P + 8) + ax(lo, H - P) + `<line class="grid" x1="${P}" x2="${W - R}" y1="${H + G / 2}" y2="${H + G / 2}"/>`;
  const days = [0, Math.floor((n - 1) / 2), n - 1].filter((v, i, a) => a.indexOf(v) === i);
  const anchor = i => i === 0 ? 'start' : i === n - 1 ? 'end' : 'middle';
  g += days.map(i => `<text class="ax" text-anchor="${anchor(i)}" x="${i === 0 ? P : i === n - 1 ? W - R : xc(i)}" ` +
                     `y="${H + G + VH + 14}">${k.d[i]}</text>`).join('');
  g += `<line id="card-x" class="cross" x1="0" x2="0" y1="${P}" y2="${H + G + VH}" visibility="hidden"/>`;
  return `<svg viewBox="0 0 ${W} ${H + G + VH + 18}" role="img" aria-label="近 ${n} 个交易日 K 线">${g}</svg>`;
}

function tip(k, i) {
  const p = x => x == null ? '—' : x.toFixed(2);
  const v = k.v[i] == null ? '—' : k.v[i] >= 1e4 ? (k.v[i] / 1e4).toFixed(1) + ' 万手' : k.v[i] + ' 手';
  return `<b>${k.d[i]}</b> 开 ${p(k.o[i])} 高 ${p(k.h[i])} 低 ${p(k.l[i])} ` +
         `收 ${p(k.c[i])} <span class="${cls(k.pct[i])}">${pc(k.pct[i])}</span> 量 ${v}` + (k.zt[i] ? ' · 涨停' : '');
}

function descs(k) {
  const d = k.desc || {}, out = [];
  const order = {多头: '均线多头排列（5 日 > 10 日 > 20 日）', 空头: '均线空头排列（5 日 < 10 日 < 20 日）', 缠绕: '均线缠绕'};
  if (d.order) out.push([order[d.order] || d.order, d.order === '多头' ? 'up' : d.order === '空头' ? 'down' : '']);
  if (d.r20 != null) out.push([`近 20 个交易日 ${pc(d.r20)}`, cls(d.r20)]);
  if (d.hi60 != null) out.push([d.hi60 >= 0 ? `收在近 ${k.c.length} 日最高` : `离近 ${k.c.length} 日最高 ${pc(d.hi60)}`, '']);
  if (d.vol != null) out.push([`近 5 天的量是之前 20 天的 ${d.vol.toFixed(2)} 倍`, '']);
  if (d.last_zt === 0) out.push(['今天涨停', 'up']);
  else if (d.last_zt != null) out.push([`${d.last_zt} 个交易日前涨停过`, '']);
  else out.push([`近 ${k.c.length} 天没涨停`, '']);
  if (d.zt60) out.push([`近 ${k.c.length} 天涨停 ${d.zt60} 次`, '']);
  return out.map(([t, c]) => `<li class="${c}">${esc(t)}</li>`).join('');
}

function show(code) {
  const m = CARDS[code];
  if (!m) return;
  const k = m.k;
  document.getElementById('card-name').innerHTML = esc(m.name) + ` <small>${esc(code.slice(2))}${m.ind ? ' · ' + esc(m.ind) : ''}</small>`;
  document.getElementById('card-tags').innerHTML = m.tags.map(t => `<span class="pill">${esc(t)}</span>`).join('');
  const box = document.getElementById('card-chart'), tipEl = document.getElementById('card-tip');
  if (k && k.c && k.c.length) {
    box.innerHTML = svg(k);
    tipEl.innerHTML = tip(k, k.c.length - 1);
    document.getElementById('card-desc').innerHTML = descs(k);
    const el = box.querySelector('svg'), cross = box.querySelector('#card-x');
    const at = e => {
      const r = el.getBoundingClientRect(), W = 640, P = 6, R = 50;
      const i = Math.max(0, Math.min(k.c.length - 1, Math.floor(((e.clientX - r.left) * W / r.width - P) / ((W - P - R) / k.c.length))));
      const cx = P + (i + .5) * (W - P - R) / k.c.length;
      cross.setAttribute('x1', cx); cross.setAttribute('x2', cx); cross.setAttribute('visibility', 'visible');
      tipEl.innerHTML = tip(k, i);
    };
    el.addEventListener('pointermove', at);
    el.addEventListener('pointerdown', at);
  } else {
    box.innerHTML = '<p class="empty">本地没有这只票的日线。</p>';
    tipEl.textContent = '';
    document.getElementById('card-desc').innerHTML = '';
  }
  document.getElementById('card-facts').innerHTML =
    m.facts.map(([t, v, c]) => `<div><dt>${esc(t)}</dt><dd class="${c}">${esc(v)}</dd></div>`).join('');
  document.getElementById('card-pos').textContent = C.list.length > 1 ? (C.i + 1) + ' / ' + C.list.length : '';
  DLG.querySelectorAll('[data-step]').forEach(b => b.hidden = C.list.length < 2);
}

function step(d) {
  if (C.list.length < 2) return;
  C.i = (C.i + d + C.list.length) % C.list.length;
  show(C.list[C.i]);
}

document.addEventListener('click', e => {
  if (!DLG || e.target.closest('button[data-sort], button[data-more], button[data-rows], button[data-ind], a, dialog')) return;
  const el = e.target.closest('[data-code]');
  if (!el || !CARDS[el.dataset.code]) return;
  const scope = el.closest('tbody, .fgrp') || document;
  C.list = [...scope.querySelectorAll('[data-code]')].filter(x => !x.hidden && CARDS[x.dataset.code]).map(x => x.dataset.code);
  C.i = Math.max(0, C.list.indexOf(el.dataset.code));
  show(el.dataset.code);
  if (!DLG.open) DLG.showModal();
});

if (DLG) {
  DLG.addEventListener('click', e => {
    if (e.target === DLG || e.target.closest('[data-close]')) DLG.close();
    const s = e.target.closest('[data-step]');
    if (s) step(Number(s.dataset.step));
  });
  DLG.addEventListener('keydown', e => {
    if (e.key === 'ArrowLeft') step(-1);
    if (e.key === 'ArrowRight') step(1);
  });
  document.querySelectorAll('tr[data-code]').forEach(tr => { if (CARDS[tr.dataset.code]) tr.classList.add('pick'); });
}
"""

CSS = """
:root{color-scheme:dark;--bg:#0b0d11;--panel:#13161c;--panel2:#191d24;--line:#232831;--line2:#323a46;
--text:#e8eaef;--text2:#a7afbc;--text3:#818a98;--up:#f6465d;--up-bg:rgba(246,70,93,.12);--down:#0ecb81;
--down-bg:rgba(14,203,129,.10);--mid:#e8b339;--mid-bg:rgba(232,179,57,.11);--accent:#7aa7ff;
--sans:"Segoe UI Variable Text","Segoe UI","PingFang SC","Microsoft YaHei UI","Microsoft YaHei","Noto Sans SC",system-ui,sans-serif;
--mono:"Cascadia Mono",Consolas,"SF Mono",ui-monospace,monospace}
*{box-sizing:border-box}
html{background:var(--bg)}
body{margin:0;color:var(--text);font:14px/1.55 var(--sans);font-variant-numeric:tabular-nums;-webkit-text-size-adjust:100%}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px;border-radius:4px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.wrap{display:block;max-width:1280px;margin:0 auto;padding:24px 28px 64px}
.top{display:flex;justify-content:space-between;align-items:flex-end;gap:8px 24px;flex-wrap:wrap;padding-bottom:16px;border-bottom:1px solid var(--line)}
h1{margin:0;font-size:22px;font-weight:650;letter-spacing:.01em}
.top p{margin:4px 0 0;color:var(--text3);font-size:12.5px}
.top .meta a{display:inline-block;padding:4px 0}
section{margin-top:28px}
h2{margin:0 0 12px;font-size:16px;font-weight:600;display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 10px}
h3{margin:0 0 10px;font-size:14px;font-weight:600;display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 10px}
h2 small,h3 small{font-size:12.5px;font-weight:400;color:var(--text3)}
p{margin:0}
.panel{background:var(--panel);border:1px solid var(--line);border-radius:12px}
.pad{padding:16px 18px}
.up{color:var(--up)}.down{color:var(--down)}.mid{color:var(--mid)}
.muted,.note,.empty{color:var(--text3);font-size:12.5px}
.note,.muted{margin-top:10px}
.empty{padding:14px 0}
.lead{color:var(--text2);font-size:13px;margin-bottom:12px;max-width:80em}
.history{color:var(--text2);font-size:13px;margin-top:14px;max-width:80em}
.warn{margin-top:16px;padding:10px 14px;border:1px solid rgba(232,179,57,.35);background:var(--mid-bg);border-radius:10px;color:#f1d58f}
code{font-family:var(--mono);font-size:12.5px;background:var(--panel2);padding:1px 6px;border-radius:5px}
.hero{display:grid;grid-template-columns:minmax(240px,300px) minmax(0,1fr);margin-top:20px;overflow:hidden}
.mood{padding:18px 22px;display:flex;flex-direction:column;gap:2px}
.mood.up{background:var(--up-bg)}.mood.down{background:var(--down-bg)}.mood.mid{background:var(--mid-bg)}
.mood .k{color:var(--text2);font-size:13px}
.mood strong{font-size:46px;font-weight:700;line-height:1.15;letter-spacing:.08em;margin:2px 0 6px}
.mood.up strong{color:var(--up)}.mood.down strong{color:var(--down)}.mood.mid strong{color:var(--mid)}
.mood dl{margin:0;max-width:26em;display:grid;grid-template-columns:1fr auto;gap:4px 12px;font-size:12.5px}
.mood dt{color:var(--text2)}.mood dd{margin:0;text-align:right;font-weight:600}
.mood a{align-self:flex-start;font-size:12px;margin-top:4px;padding:4px 0}
.kpis{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1px;background:var(--line);border-left:1px solid var(--line)}
.kpi{background:var(--panel);padding:14px 18px;min-width:0}
.kpi .k{display:block;color:var(--text3);font-size:12.5px}
.kpi b{display:block;font-size:24px;font-weight:600;line-height:1.3;margin-top:2px;white-space:nowrap}
.kpi small{display:block;color:var(--text3);font-size:12px;margin-top:2px}
.tbl{overflow-x:auto;background:var(--panel);border:1px solid var(--line);border-radius:12px}
table{width:100%;border-collapse:collapse;font-size:13.5px}
th,td{padding:8px 12px;text-align:right;white-space:nowrap;border-bottom:1px solid var(--line)}
thead th{color:var(--text3);font-weight:500;font-size:12.5px;background:var(--panel2)}
tbody tr:last-child>*{border-bottom:0}
tbody+tbody tr:first-child>*{border-top:1px solid var(--line)}
tbody tr:hover>td{background:rgba(255,255,255,.03)}
th.name,td.name,th.code,td.code,th.ind,td.ind{text-align:left}
th.c,td.c{text-align:center}
td.name{font-weight:600}
td.code{font-family:var(--mono);font-size:12.5px;color:var(--text3)}
td.ind{color:var(--text2)}
th.tier{text-align:center;vertical-align:top;min-width:64px;background:var(--panel2);border-right:1px solid var(--line);color:var(--text2);font-weight:500}
tbody th.tier b{display:block;font-size:22px;line-height:1.15;font-weight:700;color:var(--up)}
tbody th.tier small{display:block;color:var(--text3);font-size:11.5px;font-weight:400}
tbody th.tier.peak b{color:#fff;background:var(--up);border-radius:8px;padding:2px 8px;margin:0 auto 2px;width:max-content}
tr.first>*{border-top:1px solid var(--line2)}
tbody tr.first:first-child>*{border-top:0}
.more{margin-top:8px;background:var(--panel);border:1px solid var(--line);color:var(--text2);border-radius:8px;padding:6px 14px;font:inherit;font-size:13px;cursor:pointer}
.more:hover{border-color:var(--line2);color:var(--text)}
.pill{display:inline-block;white-space:nowrap;padding:1px 9px;border-radius:999px;font-size:12px;font-weight:600;background:var(--panel2);color:var(--text2)}
.pill.up{background:var(--up-bg);color:var(--up)}.pill.down{background:var(--down-bg);color:var(--down)}.pill.mid{background:var(--mid-bg);color:var(--mid)}
.days{grid-column:1/-1;display:flex;align-items:center;gap:10px 18px;padding:10px 18px;border-top:1px solid var(--line)}
.days .k{color:var(--text3);font-size:12.5px;white-space:nowrap}
.days .k small{display:block;font-size:11.5px}
.days ol{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:6px;flex:1;margin:0;padding:0;list-style:none}
.days li{display:flex;align-items:center;justify-content:space-between;gap:4px 8px;padding:6px 10px;border-radius:8px;background:var(--panel2);font-size:13px;min-width:0}
.days li.now{box-shadow:inset 0 0 0 1px var(--line2)}
.days .d{color:var(--text3);white-space:nowrap}
.days .d small{margin-left:4px}
.days .n{font-weight:600;white-space:nowrap}
.days a{font-size:12.5px;white-space:nowrap;padding:4px 2px}
.trend th,.trend td{text-align:center;padding:7px 12px}
.trend tbody th{text-align:left;color:var(--text3);font-weight:400;font-size:12.5px;width:92px}
.trend thead th small{display:block;font-size:11.5px;color:var(--text3);font-weight:400}
.trend thead th:last-child,.trend td:last-child{background:rgba(255,255,255,.035)}
.two{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.3fr);gap:20px 28px}
.hot{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.hot li{display:grid;grid-template-columns:auto auto 1fr;gap:4px 10px;align-items:baseline;padding:9px 12px;background:var(--panel2);border-radius:8px}
.hot .n{color:var(--up);font-weight:600}
.hot .names{color:var(--text2);font-size:13px}
.flows{display:grid;grid-template-columns:1fr 1fr;gap:20px}
.flow{list-style:none;margin:0;padding:0;display:grid;gap:7px}
.flow li{display:grid;grid-template-columns:5.5em minmax(0,1fr) 4.8em;gap:10px;align-items:center;font-size:13px}
.flow li>span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text2)}
.flow li>:last-child{text-align:right;font-weight:600}
.bar{height:8px;background:var(--panel2);border-radius:4px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:4px;background:var(--text3)}
.bar i.up{background:var(--up)}.bar i.down{background:var(--down)}
.jump{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px}
.jump a{padding:6px 14px;border:1px solid var(--line);border-radius:999px;background:var(--panel);color:var(--text2)}
.jump a:hover{border-color:var(--line2);color:var(--text);text-decoration:none}
.jump b{color:var(--text);margin-left:6px}
.list+.list{margin-top:24px}
.rules>p:first-child{color:var(--text2)}
.rules .grp{margin-top:14px}
.rules ul,.hints ul{margin:0;padding:0;list-style:none;display:grid;gap:8px}
.rules li{padding:10px 14px;background:var(--panel2);border-radius:8px}
.rules li b{display:block;font-weight:600}
.stats{display:flex;flex-wrap:wrap;gap:2px 18px;margin-top:4px;color:var(--text2);font-size:12.5px}
.stats span span{font-weight:600}
.auction .tbl{border-color:rgba(232,179,57,.45)}
.auction h2::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--mid);align-self:center}
.hints{margin-top:14px}
.hints li{color:var(--text2);font-size:13px}
.hints li b{color:var(--text)}
footer{margin-top:40px;padding-top:16px;border-top:1px solid var(--line);color:var(--text3);font-size:12.5px}
footer h2{font-size:14px;color:var(--text2)}
footer ul{margin:0;padding-left:18px;display:grid;gap:4px}
.site{position:sticky;top:0;z-index:5;background:rgba(11,13,17,.92);-webkit-backdrop-filter:blur(8px);backdrop-filter:blur(8px);border-bottom:1px solid var(--line)}
.site-in{max-width:1280px;margin:0 auto;padding:0 28px;display:flex;gap:4px;overflow-x:auto;scrollbar-width:none}
.site a{flex:none;padding:11px 14px 10px;color:var(--text2);font-size:14px;border-bottom:2px solid transparent}
.site a:hover{color:var(--text);text-decoration:none}
.site a[aria-current=page]{color:var(--text);font-weight:600;border-bottom-color:var(--accent)}
.embed .site,.embed .local{display:none}
.gray{color:var(--text2)}
.lt{display:flex;flex-wrap:wrap;align-items:center;gap:10px 16px;margin-bottom:14px}
.tabs{display:flex;flex-wrap:wrap;gap:6px}
.tabs button,.filters select,.filters input{font:inherit;font-size:13px;color:var(--text2);background:var(--panel);border:1px solid var(--line);border-radius:999px;padding:6px 14px}
.tabs button{cursor:pointer}
.tabs button b{color:var(--text);margin-left:6px;font-weight:600}
.tabs button[aria-selected=true]{background:var(--panel2);border-color:var(--accent);color:var(--text)}
.filters{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.filters select{padding-right:10px;max-width:14em}
.filters input{width:11em;border-radius:8px}
.filters input::placeholder{color:var(--text3)}
.filters .more{margin:0}
.cnt{color:var(--text3);font-size:12.5px;flex-basis:100%}
.cnt:empty{display:none}
table.sortable thead th{padding:0}
table.sortable thead button{all:unset;box-sizing:border-box;display:block;width:100%;padding:8px 12px;cursor:pointer;text-align:inherit}
table.sortable thead button:focus-visible{outline:2px solid var(--accent);outline-offset:-2px}
table.sortable th[aria-sort=descending] button::after{content:" ↓";color:var(--accent)}
table.sortable th[aria-sort=ascending] button::after{content:" ↑";color:var(--accent)}
tr.pick{cursor:pointer}
tr.pick:hover>td,tr.pick:hover>th:not(.tier){background:rgba(122,167,255,.07)}
.fate table{min-width:640px}
.fate tbody th.name{text-align:left;font-weight:600;color:var(--text)}
.fate tbody th small,.fate td small,.ind5 th small{display:block;color:var(--text3);font-size:11.5px;font-weight:400}
.fate td.ind{width:28%;min-width:140px}
.stack{display:flex;height:10px;border-radius:5px;overflow:hidden;background:var(--panel2)}
.stack i{display:block;height:100%}
.stack i.up{background:var(--up)}.stack i.mid{background:var(--mid)}.stack i.down{background:var(--down)}
.stack i.gray{background:#4a5260}.stack i.na{background:#2a3039}
.pill.gray{color:var(--text2)}.pill.na{color:var(--text3)}
.fate-det{margin-top:10px}
.fate-det summary{cursor:pointer;color:var(--accent);font-size:13px;padding:4px 0;width:max-content}
.fgrp{margin-top:12px}
.fgrp h4{margin:0 0 6px;font-size:13px;font-weight:600;color:var(--text2)}
.fgrp p{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:0 0 8px}
.fgrp .pill{min-width:5.5em;text-align:center}
.chip{font:inherit;font-size:12.5px;color:var(--text);background:var(--panel2);border:1px solid var(--line);border-radius:8px;padding:3px 9px;cursor:pointer;display:inline-flex;gap:6px;align-items:baseline}
.chip:hover{border-color:var(--line2)}
.chip small{color:var(--text3)}
.ind5{margin-top:20px}
.ind5 td.ind{min-width:170px}
.spark{display:inline-flex;align-items:flex-end;gap:4px;height:38px;vertical-align:middle}
.spark i{position:relative;display:block;width:22px;background:#5a3640;border-radius:3px 3px 0 0}
.spark i.now{background:var(--up)}
.spark em{position:absolute;bottom:100%;left:0;right:0;text-align:center;font-style:normal;font-size:11px;color:var(--text3);line-height:1.2}
.spark i.now em{color:var(--text);font-weight:600}
dialog.card{padding:0;border:1px solid var(--line2);border-radius:14px;background:var(--panel);color:var(--text);width:min(720px,calc(100vw - 24px));max-height:calc(100dvh - 24px)}
dialog.card::backdrop{background:rgba(0,0,0,.6)}
.card-in{padding:16px 18px 14px}
.card-top{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}
.card-top h2{margin:0;font-size:18px}
.card-top h2 small{font-size:12.5px;color:var(--text3);font-weight:400;font-family:var(--mono)}
.card-tags{display:flex;gap:6px;flex-wrap:wrap;margin-top:4px}
.x{font:inherit;font-size:22px;line-height:1;background:none;border:0;color:var(--text2);cursor:pointer;padding:2px 6px;border-radius:6px}
.x:hover{color:var(--text);background:var(--panel2)}
.card-chart{margin-top:10px}
.card-chart svg{display:block;width:100%;height:auto;touch-action:pan-y}
.card-chart line.up,.card-chart rect.up{stroke:var(--up);fill:var(--up)}
.card-chart line.down,.card-chart rect.down{stroke:var(--down);fill:var(--down)}
.card-chart line.flat,.card-chart rect.flat{stroke:var(--text3);fill:var(--text3)}
.card-chart rect.hollow{fill:var(--panel)}
.card-chart rect.vol{opacity:.5;stroke:none}
.card-chart rect.vol.hollow{fill:var(--up)}
.card-chart polyline{fill:none;stroke-width:1.3}
.l5{stroke:#e8eaef;background:#e8eaef}.l10{stroke:#e8b339;background:#e8b339}.l20{stroke:#7aa7ff;background:#7aa7ff}
.card-chart circle.zt{fill:var(--up);stroke:var(--panel);stroke-width:1}
.card-chart .ax{fill:var(--text3);font-size:11px}
.card-chart .ax.d{text-anchor:middle}
.card-chart .grid{stroke:var(--line)}
.card-chart .cross{stroke:var(--text3);stroke-dasharray:3 3}
.card-tip{min-height:1.6em;margin-top:4px;color:var(--text2);font-size:12.5px}
.legend{color:var(--text3);font-size:12px;margin-top:2px}
.legend i{display:inline-block;width:12px;height:3px;border-radius:2px;vertical-align:middle;margin:0 4px 0 10px}
.legend i:first-child{margin-left:0}
.legend i.up{background:var(--up);height:8px}.legend i.down{background:var(--down);height:8px}.legend i.m{background:var(--mid);height:6px}
.chips{list-style:none;margin:10px 0 0;padding:0;display:flex;flex-wrap:wrap;gap:6px}
.chips li{background:var(--panel2);border-radius:999px;padding:2px 10px;font-size:12.5px;color:var(--text2)}
.chips li.up{color:var(--up)}.chips li.down{color:var(--down)}
.facts{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:8px;margin:12px 0 0}
.facts div{background:var(--panel2);border-radius:8px;padding:6px 10px}
.facts dt{color:var(--text3);font-size:11.5px}
.facts dd{margin:0;font-weight:600;font-size:13.5px}
.card-nav{display:flex;justify-content:space-between;align-items:center;margin-top:12px;color:var(--text3);font-size:12.5px}
.card-nav .more{margin:0}
.st{display:inline-block;padding:1px 9px;border-radius:999px;font-size:12px;font-weight:600;background:var(--panel2)}
.st.ok{color:var(--accent);background:rgba(122,167,255,.12)}.st.skip{color:var(--text2)}
.st.err{color:#ffb454;background:rgba(255,180,84,.12)}.st.none{color:var(--text3);font-weight:400}
.status-t td.name small{display:block;color:var(--text3);font-size:11.5px;font-weight:400}
.status-t td.msg{white-space:normal;min-width:16em;font-size:12.5px}
.hchart{overflow-x:auto}
.hchart svg{display:block;width:100%;height:auto}
.hchart line{stroke:var(--line2)}
.hchart rect.up{fill:var(--up)}.hchart rect.down{fill:var(--down)}
.hchart rect.m{fill:var(--text3)}.hchart rect.m.up{fill:var(--up)}.hchart rect.m.down{fill:var(--down)}.hchart rect.m.mid{fill:var(--mid)}
.hchart text{fill:var(--text3);font-size:8px;text-anchor:middle}
.hist{margin-top:14px}
.hist td.name small{margin-left:4px;color:var(--text3)}
.toc{margin-top:16px}
.doc{max-width:100%}
.doc h2{margin-top:30px;scroll-margin-top:56px}
.doc h3{margin-top:18px}
.doc>p,.doc>ul{color:var(--text2);font-size:13.5px;max-width:80em;margin:10px 0}
.doc ul{padding-left:20px}
.doc li+li{margin-top:4px}
.doc .tbl{margin:12px 0}
.doc td.name,.doc th.name{white-space:normal;min-width:7em;max-width:22em}
section{scroll-margin-top:52px}
@media (max-width:1240px){.days{flex-wrap:wrap}.days .k small{display:inline;margin-left:6px}.days a{margin-left:auto}
.days ol{flex-basis:100%;order:1}.days li{flex-direction:column}}
@media (max-width:1000px){.hero{grid-template-columns:1fr}.kpis{border-left:0;border-top:1px solid var(--line)}.two{grid-template-columns:1fr}}
@media (max-width:640px){.site-in{padding:0 6px}.site a{padding:10px 10px 9px}.filters{width:100%}.filters label{flex:1 1 40%}
.filters select,.filters input{width:100%;max-width:none}.card-in{padding:14px 12px 12px}.card-chart .ax{font-size:17px}
.wrap{padding:16px 12px 48px}h1{font-size:19px}.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}
.kpi{padding:12px 14px}.kpi b{font-size:21px}.mood strong{font-size:40px}.flows{grid-template-columns:1fr}
.days{padding:12px 10px}.days ol{gap:4px}.days li{padding:6px 2px;font-size:12.5px}.days .d small{display:none}
.trend th,.trend td{padding:6px 3px;font-size:12.5px}.trend tbody th{white-space:normal;word-break:keep-all;width:4em;padding-left:10px}
th,td{padding:7px 9px}td.name,th.name{position:sticky;left:0;z-index:1;background:var(--panel)}thead th.name{background:var(--panel2)}}
"""
