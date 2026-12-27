"""生成给人看的网页：和 Markdown 同一份内容，跟着系统的浅色 / 深色走，一个自带样式的 HTML 文件。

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
from urllib.parse import quote

import pandas as pd

from . import assets, exchange_calendar, frozen, relay, report, rules, user_picks, viz, web_factors
# 既有调用方从 web 取这些入口；各页在调用时才取公共外壳。
from .web_doc import DOC_NOTE, NUMERIC_CELL, SIGNED_PCT, _md_cell, doc_page, md_html
from .web_history import (HISTORY_TOC, SOURCE_KIND, STATUS_TASKS, STATUS_TEXT, _hist_chart,
                          _hist_table, _status, history_page)
from .web_paper import (PAPER_NOTE, PAPER_TOC, _last, _paper_curve, _paper_kpis, _paper_orders,
                        _paper_positions, _paper_rank, _paper_rules, _paper_trades, _px, _yuan, paper_page)

AUCTION_SLOT = '<!--今早竞价-->'
MOOD_CLASS = {'偏强': 'up', '一般': 'mid', '偏弱': 'down'}
GAP_CLASS = {'低开': 'down', '高开': 'up', '大幅高开': 'up'}   # 平开用灰色
SIGNED = ('pct', 'net_main')          # 这些列按正负上色
# 手机上名单一只一行：名称、代码·名单·行业在左，右边只放两项（见 CSS 的 data-m）
MOBILE_MAIN = {'l-all': ('pct', 'net_main'), 'l-ladder': ('boards', 'first_seal'), 'l-first': ('first_seal', 'net_main'),
               'l-pullback': ('pct', 'trigger_price'), 'l-breakout': ('pct', 'vol_x'),
               'ladder': ('first_seal', 'net_main')}
MOBILE_LABEL = {'net_main': '主力', 'first_seal': '首封', 'trigger_price': '触发', 'vol_x': '量'}
ALIGN = {'name': 'name', 'code': 'code', 'industry': 'ind', 'first_seal': 'c', 'lists': 'ind',
         'reason': 'why', 'top_concept': 'ind'}   # 其余列是数字，右对齐


MAIN = ('今天', '持仓', '机会', '成绩')
# 路由名沿用「持仓」，页面只读浏览器标记，真实账本在私人站。
MAIN_LABELS = {'持仓': '标记的股票'}
HUBS = MAIN + ('归档',)
PAGES = (('复盘', '最新.html'), ('每日精选', '每日精选.html'), ('盘中', '盘中.html'), ('发现', '发现.html'), ('历史', '历史.html'),
         ('个股分析', '个股分析.html'), ('行情问答', '行情问答.html'), ('盘中跟踪', '盘中跟踪.html'), ('消息中心', '消息中心.html'),
         ('明日', '明日.html'), ('决策', '决策.html'), ('模拟', '模拟.html'), ('体检', '体检.html'),
         ('规则', '规则.html'), ('因子', '因子研究.html'), ('自动运行', '自动运行.html'))
LOCAL_PAGES = {'明日', '决策', '行情问答', '盘中跟踪', '消息中心', '自动运行'}
COPY_PAGES = ('最新.html', '盘中.html', '历史.html', '体检.html', '规则.html')
RESEARCH_LINK = '<a class="research-link" href="AI研究.html"><strong>AI 每日研究</strong><span>依据、复核与我的计划 ›</span></a>'
# viewport-fit=cover：iPhone 上页面铺到刘海和底部横条下面，靠 CSS 的 env(safe-area-inset-*) 让开
VIEWPORT = '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
# 各页侧边栏「本页」里的小节：(锚点, 名字)。页面里没有的那节（比如还没插进来的今早竞价）由 NAV_SCRIPT 藏起来
RECAP_TOC = (('auction', '今早竞价'), ('mood', '收盘概况'), ('lists', '候选名单'), ('ladder', '连板梯队'),
             ('fate', '昨日涨停去向'), ('relay', '接力'), ('hot', '热点与资金'), ('trend', '近期走势'),
             ('rules', '情绪与规则'), ('track', '名单表现'), ('notes', '说明'))
# 线上版把这些页面用 srcdoc 放进铺满窗口的 iframe：页面自己认出来，藏起只在本机能打开的链接；
# 栏目链接（data-v）改成切换外层的 #v=栏目；srcdoc 里的 #锚点 会按外层网址跳（iframe 里又载入一遍外层页），所以改成页内滚动
EMBED = '<script>' + assets.text('embed.js') + '</script>\n'
# 「本页」只列页面里有、而且没藏起来的小节（盘中页的点评、线上版输密码前的整页都可能藏着），滚动时标出看到哪一节
NAV_SCRIPT = assets.text('nav.js')
# 宽表格在窄屏能横向滚，但滚动区默认 Tab 到不了；只在真溢出时补 tabindex/role（见 a11y.js）
A11Y_SCRIPT = assets.text('a11y.js')


def _e(v) -> str:
    return escape(str(v))


def shared_hub(page, available):
    """四入口与归档只保留目标包内实际提供的链接。"""
    return re.sub(r'<a [^>]*href="([^"#]+\.html)[^"]*"[^>]*>.*?</a>',
                  lambda m: m[0] if m[1] in available else '', page)


def copy_page(page, available):
    """日期版可能保留旧导航，只去掉同步目录不提供的入口。"""
    page = page.replace(RESEARCH_LINK, '')
    if '今天.html' in available:
        return shared_hub(page, available)
    head, marker, tail = page.partition('<div class="views">')
    links, end, body = tail.partition('</div>')
    if not end:
        return page
    if 'data-v="今天"' in links:
        links = ''.join(f'<a href="{file}" data-v="{name}">{MAIN_LABELS.get(name, name)}</a>' for name,file in PAGES if file in available)
        body = re.sub(r'<div class="shelf">.*?</div>', '', body, count=1)
        body = re.sub(r'<div class="routes" hidden>.*?</div>', '', body, count=1)
    else:
        links = re.sub(r'<a href="([^"]+)"[^>]*>[^<]*</a>', lambda m: m[0] if m[1] in available else '', links)
    return head + marker + links + end + body


def nav(current: str, online: bool = False, toc=()) -> str:
    """栏目和本页小节。宽屏是左边的侧边栏，窄屏收成顶上一条、小节放进「本页」菜单（见 NAV_SCRIPT）。
    本机直接链到 复盘/ 下的文件；线上版用 #v=栏目 在同一页里切换（见 live.py）。"""
    parent = {'复盘':'今天','盘中':'今天','历史':'成绩','体检':'成绩','规则':'成绩','模拟':'成绩','决策':'成绩',
              '每日精选':'机会','明日':'机会','个股分析':'机会','发现':'机会'}.get(current, current)
    def link(name):
        href = '#v=' + name if online else name + '.html'
        selected = ' aria-current="page"' if name == parent else ''
        return f'<a href="{href}" data-v="{name}"{selected}>{MAIN_LABELS.get(name, name)}</a>'
    items = ''.join(map(link, MAIN))
    shelf = '<div class="shelf">' + link('归档') + '</div>'
    # 旧书签和盘中外壳仍按原栏目名路由。独立入口只含四项和归档。
    routes = ''.join(f'<a href="{"#v=" + name if online else href}" data-v="{name}"'
                    f'{" class=local" if name in LOCAL_PAGES else ""}'
                    f'{" aria-current=page" if name == current else ""}>{name}</a>'
                    for name, href in PAGES if (online and name not in LOCAL_PAGES) or
                    (not online and current not in HUBS and (name == current or name in ('盘中','复盘','历史','明日','因子','发现','决策','个股分析'))))
    if routes:
        shelf += f'<div class="routes" hidden>{routes}</div>'
    side = ''
    if toc:
        links = ''.join(f'<a href="#{a}">{_e(t)}</a>' for a, t in toc)
        side = ('<button type="button" class="toc-btn" aria-expanded="false" aria-controls="side-toc">本页</button>'
                f'<div class="side-toc" id="side-toc"><p class="side-h">本页</p>{links}</div>')
    return (f'<nav class="site" aria-label="栏目"><div class="site-in"><p class="brand">沪深主板</p>'
            f'<p class="side-h">日常</p><div class="views">{items}</div>{shelf}{side}</div></nav>\n')


def _doc(title: str, body: str, script: str = '', css: str = '', *, hub=False) -> str:
    theme = HUB_CSS if hub else CSS
    if hub or 'data-v="复盘" aria-current=page' in body:
        theme = re.sub(r'(?m)^\.views a\[data-v="(?:每日精选|模拟)"\]\{[^}]+\}', '', theme)
    return ('<!doctype html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
            f'{VIEWPORT}\n'
            f'<title>{_e(title)}</title>\n{EMBED}<style>{theme}{viz.CSS}{css}</style>\n</head>\n<body>\n{body}'
            f'<script>{NAV_SCRIPT}</script>\n<script>{A11Y_SCRIPT}</script>\n'
            + (f'<script>{script}</script>\n' if script else '') + '</body>\n</html>\n')


def refresh_archive(page: str, *, current_lists=None) -> str:
    """用当日已封存的正文、图表和业务脚本重新出页，不用今天的行情重算历史。"""
    title = re.search(r'<title>(.*?)</title>', page)
    start = page.index('<main class="wrap">')
    end = page.index("<script>\n(() => {\n  const nav = document.querySelector('nav.site')", start)
    script = page.rsplit('<script>', 1)[1].split('</script>', 1)[0]
    body = page[start:end]
    if current_lists is not None:
        # 当前页仅用同日已封存的四榜更新交互，保留揭晓状态、预案、竞价和当时的行情。
        universe = json.loads(re.search(r'id="universe">(.*?)</script>', body, re.S)[1])
        if universe['lists'] != {k: list(df.code) for k, df in current_lists.items()}:
            raise ValueError('四榜与本页记录不一致')
        first = body.index('<div class="lt" id="lt">')
        last = body.index('<div class="list" id="l-breakout"', first)
        end_list = body.index('</div>', body.index('data-none hidden', last)) + len('</div>') if len(current_lists['breakout']) else body.index('</div>', last) + len('</div>')
        advice = 'id="advice"' in body
        body = body[:first] + _lists(current_lists, advice) + body[end_list:]
        script = SCRIPT + CARD_SCRIPT + (ADVICE_SCRIPT if advice else '')
    return _doc(title[1], nav('复盘', toc=RECAP_TOC) + body, script)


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


def _cells(r, cols, main=None, pick=False) -> str:
    """一行的格子。data-v 是排序用的原值（名单表点表头排序，见 SCRIPT）。旧存档缺的列（涨停原因等）当空。
    main：名单表手机上一行右边显示的两列（MOBILE_MAIN），给格子写 data-k（列键）、data-m（第几项）、data-l（短标签），
    只给样式用；不传时不写。"""
    out = []
    for _, key, fn in cols:
        mark = ''
        if main is not None:
            mark = f' data-k="{key or "flow"}"'
            if key in main:
                mark += f' data-m="{main.index(key) + 1}"' + (f' data-l="{MOBILE_LABEL[key]}"' if key in MOBILE_LABEL else '')
        if not key:
            out.append(f'<td{mark} data-v="{_num_attr(r.get("net_am"))}">{_flow(r)}</td>')
            continue
        v = r.get(key)
        raw = (_e(v) if isinstance(v, str) else '') if key in ALIGN else _num_attr(v)
        cls = _sign(v) if key in SIGNED else ALIGN.get(key, '')
        attr = f' class="{cls}"' if cls else ''
        if key == 'reason':
            # 「芯片+卫星通信+国企」只在加号后换行，不把一个词拆到两行；超过两段时表格里只露前两段，
            # 其余收进 .why-rest（悬停看 title，手机点开个股卡看全文），一行省下两三行高
            parts = [p for p in re.split(r'(?<=\+)', v) if p] if isinstance(v, str) else []
            text = '<wbr>'.join(f'<span>{_e(p)}</span>' for p in parts[:2])
            if len(parts) > 2:
                text += (f'<span class="why-rest">{"".join(f"<span>{_e(p)}</span>" for p in parts[2:])}</span>'
                         f'<small class="why-n">+{len(parts) - 2}</small>')
                attr += f' title="{_e(v)}"'
        elif key == 'top_concept':
            text = f'<span class="tag">{_e(v)}</span>' if isinstance(v, str) and v else ''
        elif key == 'trigger_price':
            attr = ' class="trig"'
            text = f'{report._num(v)}<small> / {report._num(r.get("trigger_cut"))}</small>' if pd.notna(v) else '—'
        else:
            text = _e(fn(r))
        if key == 'name' and main is not None:
            text = f'<button type="button" class="stock-name" aria-haspopup="dialog" aria-label="查看{_e(v)}的走势">{text}</button>'
            if pick:
                text = (f'<label class="pick-hit"><input type="checkbox" class="pick-cb" aria-label="选中{_e(v)}"></label>'
                        + text)
        out.append(f'<td{attr}{mark} data-v="{raw}">{text}</td>')
    return ''.join(out)


def _shown(df: pd.DataFrame, cols) -> list:
    """一只都没有触发价的表不出触发价这一列（和 md 一样）。"""
    if report.TRIGGER_COL in cols and ('trigger_price' not in df or not df['trigger_price'].notna().any()):
        return [c for c in cols if c != report.TRIGGER_COL]
    return list(cols)


def _trigger_note(cols) -> str:
    return f'<p class="note">{_e(report.TRIGGER_NOTE)}</p>' if report.TRIGGER_COL in cols else ''


def _row_attrs(r) -> str:
    """名单行带上筛选要用的值：代码、行业、全天和上午 / 下午的主力净额。"""
    ind = r.get('industry')
    ind = ind if isinstance(ind, str) else ''
    return (f' data-code="{_e(r["code"])}" data-ind="{_e(ind)}" data-net="{_num_attr(r.get("net_main"))}"'
            f' data-am="{_num_attr(r.get("net_am"))}" data-pm="{_num_attr(r.get("net_pm"))}"'
            f' data-change="{_num_attr(r.get("pct"))}"')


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
    return ''.join(f'<th scope="col" class="{ALIGN.get(key, "")}" data-k="{key or "flow"}" aria-sort="none"><button type="button" data-sort="{i}">'
                   f'{_e(title)}</button></th>' for i, (title, key, _) in enumerate(cols))


def _list_table(df: pd.DataFrame, cols, lid: str) -> str:
    """名单表：一个 tbody，前 report.SHOW 行之外先藏起来；筛选、排序、展开由 SCRIPT 管。"""
    cols = _shown(df, cols)
    main = MOBILE_MAIN.get(lid, ())
    rows = ''.join(f'<tr{_row_attrs(r)}{" hidden" if i >= report.SHOW else ""}>{_cells(r, cols, main, pick=True)}</tr>'
                   for i, (_, r) in enumerate(df.iterrows()))
    rest = max(0, len(df) - report.SHOW)
    button = (f'<button type="button" class="more" aria-controls="rows-{lid}" aria-expanded="false" data-rows="{lid}">'
              f'展开其余 {rest} 只</button>' if rest else '')
    return (f'<div class="tbl tbl-rows"><table class="sortable"><thead><tr>{_sort_head(cols)}</tr></thead>'
            f'<tbody id="rows-{lid}">{rows}</tbody></table></div><p class="empty" data-none hidden>没有符合条件的。</p>{button}'
            + _trigger_note(cols))


def _section(sid: str, title: str, body: str, note: str = '') -> str:
    if not body:
        return ''
    small = f'<small>{note}</small>' if note else ''
    return f'<section id="{sid}"><h2><span class="h2-t">{_e(title)}</span>{small}</h2>{body}</section>'


def _header(title: str, generated: datetime) -> str:
    day, _, label = title.rpartition(' ')
    return (f'<header class="top recap-top"><h1>{_e(day)}<span> {_e(label)}</span></h1>'
            f'<p class="meta">生成于 {generated:%m-%d %H:%M}</p></header>')


def _md(d: str) -> str:
    return f'{d[5:]}<small>周{report.WEEK[date.fromisoformat(d).weekday()]}</small>'


def _days(rows: list[dict], today: str) -> str:
    """首屏的一条：近几日的情绪和涨停 / 跌停家数，看升温还是退潮；细节在「近几个交易日」。"""
    if not rows:
        return ''
    items = ''.join(f'<li{" class=now" if r["day"] == today else ""}><span class="d">{_md(r["day"])}</span>'
                    f'<span class="pill {MOOD_CLASS.get(r["mood"], "")}">{_e(r["mood"])}</span>'
                    f'<span class="n"><span class="up">{r["zt"]}</span> / '
                    f'<span class="down">{report._num(r.get("dt"), "{:.0f}")}</span></span></li>'
                    for r in rows)
    return (f'<div class="days"><span class="k">近几个交易日<small>涨停 / 跌停</small></span><ol>{items}</ol>'
            '<a href="#trend">明细</a></div>')


def market_section(title, rows):
    evidence = ''.join(f'<dt>{_e(key)}</dt><dd>{_e(value)}</dd>' for key, value in rows)
    return (f'<details class="market-read"><summary><strong>{_e(title)}</strong>'
            f'<span>依据与轮动</span></summary><dl>{evidence}</dl></details>')


def _hero(s: dict, ladder: pd.DataFrame, trend: list[dict], lists: dict | None = None) -> str:
    """首屏同时给出涨跌分布、四榜和行业入口，口径与历史读数按需展开。"""
    cls = MOOD_CLASS.get(s['mood'], '')
    basis = []
    if s.get('y_zt'):
        miss = report.y_missing_note(s)
        basis.append(f"<dt>昨天涨停的 {s['y_zt']} 只今天平均{f'<small>{_e(miss)}</small>' if miss else ''}</dt>"
                     f"<dd>{_signed(s.get('y_zt_avg'), report._pctv)}</dd>")
    if s.get('zb_rate') is not None:
        basis.append(f"<dt>炸板率（摸到涨停又被砸开）</dt><dd>{report._rate(s['zb_rate'])}</dd>")
    elif s.get('zb') is None:
        basis.append('<dt>炸板率（摸到涨停又被砸开）</dt><dd>没取到</dd>')
    if s.get('indices'):
        idx = ''.join(f'<span>{_e(x["name"])}<b class="{_sign(x["pct"])}">{x["pct"]:+.2f}%</b></span>' for x in s['indices'])
        idx = f'<p class="idx">{idx}</p>'
    else:
        idx = f'<p class="idx">{_e(report.indices_text(s))}</p>'
    mood = f'<div class="mood {cls}"><span class="k">涨停接力</span><strong>{_e(s["mood"])}</strong></div>'
    hottest = ''.join(f'<button type="button" data-ind="{_e(h["industry"])}" aria-pressed="false">'
                      f'{_e(h["industry"])}<span>{h["zt"]} 家涨停</span></button>' for h in s.get('hot', [])[:2])
    if not hottest:
        hottest = '行业数据没取到' if s.get('zt') is None or 'zt' in (s.get('pool_missing') or []) else '暂无涨停集中的行业'

    top = ladder.loc[ladder['boards'] == s['top_boards'], 'name'].tolist() if s['top_boards'] >= 2 else []
    net = _signed(s.get('net_main'), lambda v: f'{v:+.0f}亿')
    if s.get('net_am') is not None:
        pm = s.get('net_pm')
        split = f"上午 {s['net_am']:+.0f} 亿，下午 {'—' if pm is None else f'{pm:+.0f} 亿'}"
    elif s.get('net_main') is not None:
        split = '上午 / 下午要 11:35 那次运行成功、取到主力净额才有'
    else:
        split = report.flow_note(s)
    # 家数是 None = 那个池子没取到，和 0 家分开写
    zb = f"炸板 {s['zb']} 家" if s.get('zb') is not None else '炸板家数没取到'
    dt = (f'<span class="down">{s["dt"]}</span>', '') if s.get('dt') is not None else ('—', '没取到')
    amount = report.amount_text(s, trend)
    updown = ('上涨 / 下跌', f'<span class="up">{s["up"]}</span> / <span class="down">{s["down"]}</span>'
              if s.get('up') is not None and s.get('down') is not None else '—', amount)
    counts = [('up', '上涨', 'up'), ('down', '下跌', 'down'), ('zt', '涨停', 'up'), ('zb', '炸板', ''), ('dt', '跌停', 'down')]
    stats = ''.join(f'<div><span>{label}</span><b class="{color}">{s[key] if s.get(key) is not None else "—"}</b></div>'
                    for key, label, color in counts)
    missing = '、'.join(label for key, label, _ in counts if s.get(key) is None)
    gap = f'<p class="note">{missing}家数没取到</p>' if missing else ''
    kpis = [('涨停', f'<span class="up">{s["zt"]}</span>' if s.get('zt') is not None else '—', zb),
            ('跌停', *dt),
            ('晋级率', report._rate(s.get('y_promote')), f"首板晋级 {report._rate(s.get('y_first_promote'))}"),
            ('最高板', f"{s['top_boards']} 板" if s['top_boards'] else '—', '、'.join(top) or '今天没有连板')]
    if s.get('net_main') is None:
        # 没有主力合计时不占一整格放大号「—」：并到上涨 / 下跌那格的小字里，字一个不少
        kpis.append((updown[0], updown[1], f'{amount}；主力净额 —，{split}', 'wide'))
    else:
        kpis += [('主力净额', net, split), updown]
    cells = ''.join(f'<div class="kpi{" " + k[3] if len(k) > 3 else ""}"><span class="k">{k[0]}</span><b>{k[1]}</b>'
                    f'<small>{_e(k[2])}</small></div>' for k in kpis)
    breadth = ''
    if s.get('up') is not None and s.get('down') is not None and s['up'] + s['down'] > 0:
        breadth = (f'<div class="breadth-strip" aria-hidden="true"><i class="up" style="flex:{s["up"]}"></i>'
                   f'<i class="down" style="flex:{s["down"]}"></i></div>')
    return (f'<section id="mood" class="hero" aria-label="收盘方向"><div class="focus-title">短线观察{mood}</div>{relay.MARKET_SLOT}'
            f'<div class="close-stats">{stats}</div>{breadth}{gap}{_jump(lists)}'
            f'<div class="focus-industries">{hottest}</div>'
            '<div class="close-tools"><details class="market-more"><summary>市场概况</summary>'
            f'<div class="mood">{idx}</div><div class="kpis">{cells}</div>'
            f'<dl>{"".join(basis)}</dl><a href="#notes">怎么判断</a>'
            f'{_days(trend, s["day"])}{web_factors.direction(s["day"])}</details>'
            '<div class="recap-research local" hidden><a data-shortcut="明日" hidden>明日候选</a>'
            '<a data-shortcut="决策" hidden>仓位试算</a><a data-shortcut="发现" hidden>市场宽度</a></div></div></section>')


def _jump(lists: dict | None) -> str:
    """首屏一排名单入口：点哪张就切到那张名单、滚过去（recap.js 的 data-jump）。只数和名单标签上的一样。"""
    if not lists:
        return ''
    items = ''.join(f'<button type="button" data-jump="{key}">{name}<b>{len(lists[key])}</b></button>'
                    for key, name in TAGS.items() if lists.get(key) is not None)
    return f'<nav class="jump" aria-label="明天可以看的名单"><span class="k">名单</span>{items}</nav>'


def _trend(rows: list[dict]) -> str:
    """近几个交易日，一天一列，最后一列是今天。"""
    if not rows:
        return ''
    head = ''.join(f'<th scope="col">{_md(r["day"])}</th>' for r in rows)
    lines = [('情绪', [f'<span class="pill {MOOD_CLASS.get(r["mood"], "")}">{_e(r["mood"])}</span>' for r in rows]),
             ('涨停', [f'<span class="up">{r["zt"]}</span>' for r in rows]),
             ('跌停', [f'<span class="down">{report._num(r.get("dt"), "{:.0f}")}</span>' for r in rows]),
             ('炸板率', [report._rate(r.get('zb_rate')) for r in rows]),
             ('昨涨停<wbr>今日', [_signed(r.get('y_zt_avg'), report._pctv) for r in rows]),
             ('晋级率', [report._rate(r.get('y_promote')) for r in rows]),
             ('首板晋级', [report._rate(r.get('y_first_promote')) for r in rows]),
             ('最高板', [str(r['top_boards']) for r in rows]),
             ('主力净额', [_signed(r.get('net_main'), lambda v: f'{v:+.0f}亿') for r in rows]),
             ('主板成交（亿）', [report._num(r.get('amount'), '{:.0f}') for r in rows])]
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
    cols = _shown(df, report.FIRST_COLS)
    rows = [(int(r['boards']), f' data-code="{_e(r["code"])}"', _cells(r, cols, MOBILE_MAIN['ladder']))
            for _, r in df.iterrows()]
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
    head = '<th scope="col" class="tier">几板</th>' + _head(cols)
    cont = bool(rest) and rest[0][0] == shown[-1][0]
    return (f'<div class="ladder-tbl">{_frame(head, tiers(shown), tiers(rest, cont), len(rest), "ladder-more")}</div>'
            + _ladder_chips(df, top) + _trigger_note(cols))


def _ladder_chips(df: pd.DataFrame, top: int) -> str:
    """手机上的梯队：一层一行，这一层的票做成胶囊（名称 + 首封，炸过又封住的写「回封」），点开个股卡看全部字段。
    电脑上不显示（还是上面的表）。同一份数据，不另取。"""
    def chip(r):
        seal = r.get('first_seal')
        seal = seal if isinstance(seal, str) and seal else ''
        again = '回封' if pd.notna(r.get('breaks')) and r.get('breaks') > 0 else ''
        small = ' · '.join(x for x in (seal, again) if x)
        return (f'<button type="button" class="chip" data-code="{_e(r["code"])}">{_e(r["name"])}'
                + (f'<small>{_e(small)}</small>' if small else '') + '</button>')
    shown, rest, count = [], [], 0
    for b, group in df.groupby(df['boards'].astype(int), sort=False):
        row = (f'<div class="lrow{" peak" if b == top else ""}"><span class="lv"><b>{b}</b>板<small>{len(group)} 家</small>'
               f'</span><span class="lchips">{"".join(chip(r) for _, r in group.iterrows())}</span></div>')
        # 和电脑表一样大约先列 SHOW 只：一层不拆开，凑满以后的层先收起
        (shown if count < report.SHOW else rest).append(row)
        count += len(group)
    more = ''
    if rest:
        n = sum(1 for r in rest for _ in re.finditer('class="chip"', r))
        label = f'展开其余 {n} 只'
        more = (f'<div id="ladder-chips-more" hidden>{"".join(rest)}</div></div><button type="button" class="more" '
                f'data-more="ladder-chips-more" data-label="{label}" aria-controls="ladder-chips-more" aria-expanded="false">'
                f'{label}</button>')
    return (f'<div class="ladder-chips" aria-label="连板梯队（按几板分行）">{"".join(shown)}'
            + (more if rest else '</div>'))


def _flows(inflow, outflow) -> str:
    peak = max(abs(v or 0) for _, v in [*inflow, *outflow]) or 1

    def col(items, title):
        rows = ''.join(f'<li><span>{_e(k)}</span><span class="bar"><i class="{_sign(v)}" '
                       f'style="width:{abs(v or 0) / peak * 100:.0f}%"></i></span>{_signed(v, lambda x: f"{x:+.1f}亿")}</li>'
                       for k, v in items)
        return f'<div><h3>{title}</h3><ul class="flow">{rows}</ul></div>'
    groups = ((inflow, '主力净流入最多'), (outflow, '主力净流出最多'))
    return '<div class="flows">' + ''.join(col(items, title) for items, title in groups if items) + '</div>'


def _hot(s: dict) -> str:
    parts = []
    if s.get('hot'):
        items = ''.join(f'<li><b>{_e(h["industry"])}</b><span class="n">{h["zt"]} 家</span>'
                        f'<span class="names">{_e("、".join(h["names"]))}</span></li>' for h in s['hot'])
        parts.append(f'<div><h3>涨停 ≥2 家的行业</h3><ul class="hot">{items}</ul></div>')
    if s.get('flow_in') or s.get('flow_out'):
        parts.append(_flows(s.get('flow_in') or [], s.get('flow_out') or []))
    return f'<div class="panel pad two">{"".join(parts)}</div>' if parts else ''


TAGS = {'ladder': '连板', 'first': '首板', 'pullback': '回调', 'breakout': '突破'}   # 标签上的短名，也是显示顺序
ALL_COLS = [('名称', 'name', report._s('name')), ('代码', 'code', lambda r: r['code'][2:]),
            ('名单', 'lists', report._s('lists')), ('行业', 'industry', report._s('industry')),
            ('涨停原因', 'reason', lambda r: r['reason'] if isinstance(r.get('reason'), str) else ''),
            ('涨跌', 'pct', lambda r: report._pctv(r['pct'])), ('成交额', 'amount', lambda r: report._amt(r['amount'])),
            ('换手', 'turnover', lambda r: report._num(r['turnover'], '{:.1f}%')),
            ('主力净额', 'net_main', lambda r: report._yi(r['net_main'])), ('上午/下午', '', report._flow),
            report.TRIGGER_COL]
LIST_COLS = {'ladder': report.LADDER_COLS, **{key: cols for key, cols, _, _ in report.LISTS}}
LIST_HOW = {'all': '四张名单合在一起，一只票只列一次，顺序是连板、首板、回调、突破',
            'ladder': '按几板、首次封板早晚排序', **{key: how for key, _, _, how in report.LISTS}}
FLOW_FILTERS = (('', '资金不限'), ('in', '全天主力净流入'), ('out', '全天主力净流出'),
                ('riseOut', '上涨净流出'), ('fallIn', '下跌净流入'),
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


def _lists(lists: dict, advice: bool = False, blind=None) -> str:
    merged = _merged(lists)
    boxes = [('all', '全部', ALL_COLS, merged)] + [(key, TAGS[key], LIST_COLS[key], lists[key]) for key in TAGS]
    tabs = ''.join(f'<button type="button" role="tab" id="t-{key}" tabindex="{0 if key == "all" else -1}" data-tab="{key}" aria-controls="l-{key}" '
                   f'aria-selected="{"true" if key == "all" else "false"}">{name}<b>{len(df)}</b></button>'
                   for key, name, _, df in boxes)
    inds = merged['industry'].dropna()
    inds = inds[inds != ''].value_counts()
    ind_opts = '<option value="">行业不限</option>' + ''.join(f'<option value="{_e(k)}">{_e(k)}（{n}）</option>'
                                                             for k, n in inds.items())
    split = 'net_am' in merged and merged['net_am'].notna().any()     # 没有午间数时不给上午 / 下午两项
    flow_opts = ''.join(f'<option value="{k}">{v}</option>' for k, v in FLOW_FILTERS if split or '-' not in k)
    match = ''
    if blind:
        state = '本晚已揭晓 · 再锁只作补记' if blind.get('revealed') else '机器已锁定'
        match = ('<div class="duel-line"><b>人机选股</b>'
                 f'<span id="duel-state" aria-live="polite">{state}</span>'
                 '<a class="local" href="历史.html#duel">历史对账</a></div>')
    tools = ('<div class="lt" id="lt"><button type="button" class="industry-clear" hidden></button>'
             f'<div class="tabs" role="tablist" aria-label="名单">{tabs}</div>'
             '<label class="all-columns"><input type="checkbox">完整列</label>'
             f'<details class="list-options"><summary>筛选与<span class="phone-sort">排序</span><span class="desk-copy">复制</span></summary><div class="filters"><label><span class="sr">行业</span><select data-f="ind">{ind_opts}</select></label>'
             f'<label><span class="sr">资金</span><select data-f="flow">{flow_opts}</select></label>'
             '<label class="q"><span class="sr">名称或代码</span><input type="search" data-f="q" placeholder="名称或代码" '
             'autocomplete="off"></label><button type="button" class="more" data-f="reset" hidden>清除筛选</button>'
             '<button type="button" class="more" data-f="pick-matches" hidden>勾选筛选结果</button>'
             '<button type="button" class="more" data-f="copy">复制代码</button></div></details>'
             '<div class="picked" id="lt-picked" hidden><span id="lt-picked-n"></span>'
             '<span id="lt-picked-st" class="picked-st" aria-live="polite"></span>'
             '<a class="more" data-f="research" hidden>批量研究</a><a class="more" data-f="basket" hidden>组合核对</a>'
             '<button type="button" class="more" data-f="picked-only" aria-pressed="false" hidden>只看所选</button>'
             '<button type="button" class="more" data-f="copy-picked">复制所选</button>'
             + ('<button type="button" class="more" data-f="advice" aria-haspopup="dialog">分析所选</button>' if advice else '')
             + '<button type="button" class="more" data-f="clear-picked">清空</button>'
             '<button type="button" class="more pri" data-f="lock" aria-haspopup="dialog" hidden>锁定今晚所选</button></div>'
             '<p class="cnt" id="lt-cnt" aria-live="polite"></p><p class="cnt" id="lt-copy" aria-live="polite"></p>'
             '<p class="cnt phone-sort" id="lt-sort" aria-live="polite"></p></div>')
    out = [tools]
    for key, name, cols, df in boxes:
        body = _list_table(df, cols, f'l-{key}') if len(df) else '<p class="empty">今天没有。</p>'
        out.append(f'<div class="list" id="l-{key}" data-list="{key}" role="tabpanel" aria-labelledby="t-{key}"'
                   f'{"" if key == "all" else " hidden"}><h3>{name}<small>{len(df)} 只 · {LIST_HOW[key]}</small></h3>'
                   f'{body}</div>')
    return ''.join(out) + match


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
        cells = ''.join(f'<td>{g[f] if g.get(f) is not None else "—"}{f"<small>{g[f] / n:.0%}</small>" if g.get(f) else ""}</td>'
                        for f in FATES)
        rows.append(f'<tr><th scope="row" class="name">{LEVELS.get(g["level"], "板数不明")}<small>{g["n"]} 只</small></th>'
                    f'<td class="ind"><span class="stack" aria-hidden="true">{bar}</span></td>{cells}'
                    f'<td>{_signed(g.get("median"), report._pctv)}</td></tr>')
    out = [f'<div class="tbl fate"><table><thead><tr>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>']
    if report.fate_note(s):
        out.append(f'<p class="note">{_e(report.fate_note(s))}</p>')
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


def relay_section(rel: dict | None) -> str:
    """晚间补充段「接力」，只进最新版（见 relay.py）；内容和 report.relay_section 一样。"""
    parts = report.relay_parts(rel)
    if not parts or not (parts['rows'] or parts['ladder'] or parts['broken_title'] or parts['facts']):
        return ''
    out = []
    # 手机上只留「昨天、封住/只数、封住/摸到」三列，只数和近 5 日放进格子里的小字（auc-wide / auc-compact）
    wide = (False, True, True, True, False, False, True, True)
    if parts['rows']:
        head = ''.join(f'<th scope="col" class="{"name" if i == 0 else ("auc-wide" if wide[i] else "")}">{_e(h)}</th>'
                       for i, h in enumerate(report.RELAY_HEAD))
        def share(today, window):
            # 「10/85（12%）」：手机上大字只放 12%，分数和近 5 日放小字
            m = re.fullmatch(r'(\d+/\d+)（(\d+%)）', today)
            main, frac = (m[2], m[1] + ' · ') if m else (today, '')
            w = re.fullmatch(r'\d+/\d+（(\d+%)）', window)
            return (f'<td><span class="auc-wide">{_e(today)}</span><span class="rl-main">{_e(main)}</span>'
                    f'<small class="auc-compact">{_e(frac)}5 日 {_e(w[1] if w else window)}</small></td>')
        trs = []
        for tier, n, touched, sealed, r1, r2, w1, w2 in parts['rows']:
            trs.append(f'<tr><th scope="row" class="name">{_e(tier)}<small class="auc-compact">'
                       f'{_e(f"{n} 只 · 摸到 {touched}")}</small></th>'
                       + ''.join(f'<td class="auc-wide">{_e(c)}</td>' for c in (n, touched, sealed))
                       + share(r1, w1) + share(r2, w2)
                       + ''.join(f'<td class="auc-wide">{_e(c)}</td>' for c in (w1, w2)) + '</tr>')
        out.append(f'<div class="tbl relay"><table><thead><tr>{head}</tr></thead><tbody>{"".join(trs)}</tbody></table></div>')
    if parts['notes']:
        out.append(f'<p class="note">{_e("".join(parts["notes"]))}</p>')
    if parts['facts']:
        out.append(f'<p>{_e("".join(parts["facts"]))}</p>')
    if parts['ladder']:
        out.append(f'<p>{_e(parts["ladder"])}</p>')
    if parts['broken_title']:
        out.append(f'<h3>{_e(parts["broken_title"])}</h3>')
        if parts['broken']:
            wide = (False, True, False, False, False, True)
            head = ''.join(f'<th scope="col" class="{"name" if i == 0 else ("auc-wide" if wide[i] else "")}">{_e(h)}</th>'
                           for i, h in enumerate(report.BROKEN_HEAD))

            def pct(c):
                return _signed(float(c.rstrip('%')), report._pctv) if c.endswith('%') else _e(c)
            trs = ''.join(
                f'<tr><td class="name">{_e(name)}<small class="auc-compact">{_e(code)}</small></td>'
                f'<td class="auc-wide">{_e(code)}</td><td>{pct(d)}</td><td>{pct(auc)}</td>'
                f'<td>{pct(close)}<small class="auc-compact">{"封住" if sealed == "封住" else ""}</small></td>'
                f'<td class="auc-wide">{_e(sealed)}</td></tr>'
                for name, code, d, auc, close, sealed in parts['broken'])
            out.append(f'<div class="tbl relay"><table><thead><tr>{head}</tr></thead><tbody>{trs}</tbody></table></div>'
                       f'<p class="note">{_e(report.BROKEN_NOTE)}</p>')
        if parts['broken_note']:
            out.append(f'<p class="note">{_e(parts["broken_note"])}</p>')
    return _section('relay', '接力', ''.join(out), '昨天的板今天怎样')


def _theme5(t5: dict | None) -> str:
    """同花顺前 20 的概念，每行是近几日的主板涨停家数、连着几天在前 20、今天的主板涨停股。"""
    if not t5 or not t5.get('days'):
        return ''
    days, ok = t5['days'], t5['ok']
    span = f'{days[0][5:]} 到 {days[-1][5:]}' if len(days) > 1 else days[-1][5:]
    head = f'<h3>题材近 {len(days)} 日<small>{_e(report.THEME_HOW)}；柱子是 {span} 每天的家数</small></h3>'
    if not ok[-1] or not t5['rows']:
        text = report.THEME_TODAY_MISSING if not ok[-1] else report.THEME_EMPTY
        return f'<div class="panel pad t5">{head}<p class="empty">{text}</p></div>'
    peak = max((n for r in t5['rows'] for n in r['zt'] if n), default=1)
    items = []
    for r in t5['rows']:
        bars, label = [], []
        for i, (d, good, n) in enumerate(zip(days, ok, r['zt'])):
            # 虚线框 = 那天的题材没取到；扁的一条 + 「—」= 那天没进前 20
            text = f'{d[5:]} 没取到' if not good else f'{d[5:]} 不在前 20' if n is None else f'{d[5:]} {n} 家'
            label.append(text)
            if not good:
                bars.append(f'<i class="miss" title="{text}"></i>')
            elif n is None:
                bars.append(f'<i class="none" title="{text}"><em>—</em></i>')
            else:
                bars.append(f'<i{" class=now" if i == len(days) - 1 else ""} style="height:{2 + n / peak * 20:.0f}px" '
                            f'title="{text}"><em>{n}</em></i>')
        names = '、'.join(_e(x['name']) + (f'<small>{x["boards"]}板</small>' if (x.get('boards') or 0) >= 2 else '')
                         for x in r['stocks'])
        if r['n'] > len(r['stocks']):
            names += f' 等 {r["n"]} 只'
        meta = report.theme_run(r) + (f' · 并入 {"、".join(r["also"])}' if r['also'] else '')
        items.append(f'<li><p class="t">{_e(r["block"])}<span class="n">{r["n"]} 家</span></p><p class="meta">{_e(meta)}</p>'
                     f'<span class="spark" role="img" aria-label="{_e("，".join(label))}">{"".join(bars)}</span>'
                     f'<p class="names">{names}</p></li>')
    gaps = report.theme_gaps(t5)
    note = (gaps + '（虚线框）。' if gaps else '') + report.THEME_NOTES
    more = (f'<button type="button" class="more t5-more" data-t5-more aria-expanded="false">'
            f'展开其余 {len(items) - 3} 个题材</button>') if len(items) > 3 else ''
    return f'<div class="panel pad t5">{head}<ol>{"".join(items)}</ol>{more}<p class="note">{_e(note)}</p></div>'


def _ind5(ind5: dict | None) -> str:
    """行业近几日的涨停家数并排，旁边是今天的首板、连板、炸板、最高板、主力净额，最后一格跳到名单。默认收起。"""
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
    return (f'<details class="ind5"><summary>行业近 {len(days)} 日<small>按今天涨停家数排；行业用东财快照里的行业分类，不是题材</small></summary>'
            f'<div class="tbl"><table><thead><tr>{head}</tr></thead><tbody>{"".join(trs)}</tbody></table></div></details>')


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


def _card_data(lists: dict, fate: pd.DataFrame | None, cards: dict | None, seals: dict | None = None) -> dict:
    """个股卡用的数据：名单和昨日涨停里出现的每只票的名称、标签、当天的几个数，加上 trend.cards 的日线。
    seals：当天涨停池的末封（代码 → 'HH:MM'），只放卡片、跟在首封后面；名单表和 md 不加这一列（日期版 md 进模拟资料包）。"""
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
                if text not in ('—', ''):
                    m['facts'].append([title, text, _sign(r[k]) if k in SIGNED else ''])
                    if k == 'first_seal' and seals is not None:
                        last = seals.get(r['code'])
                        m['facts'].append(['末封', last if isinstance(last, str) and last else '—', ''])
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


def _no_pass() -> str:
    """frozen.NO_PASS 那句话，「规则.md」换成规则页的链接（线上版由 EMBED 切到规则栏目）。"""
    return _e(frozen.NO_PASS).replace('规则.md', '<a href="规则.html" data-v="规则">规则页</a>')


def _rules(hints: dict | None) -> str:
    """和 md 一样：有冻结后通过检验、又对得上今天情绪的做法才逐条列，没有就一句话。"""
    if not hints:
        return f'<div class="panel pad rules"><p>{_no_pass()}</p></div>'
    items = ''.join(f'<li><b>{_e(rules.TITLES.get(k, k))}</b>{_e("；".join(v))}</li>' for k, v in hints.items())
    return f'<div class="panel pad rules"><ul>{items}</ul></div>'


def _track(summary, history) -> str:
    lead, blocks = report.attribution(summary)
    out = [f'<p class="lead">{_inline(lead)}</p>'] if lead else []
    out.append(f'<p class="lead">{_e(report.TRACK_NOTE)}</p>')
    head = ''.join(f'<th scope="col"{" class=name" if i == 0 else ""}>{t}</th>' for i, t in enumerate(
        ('名单', '天数', '只数', '买不进', '买入当天收盘', '第2天收盘卖', '按规则卖', '赚钱比例', '止损比例')))
    rows = []
    for r in report.track_rows(summary):
        cells = [report._num(r.get(k), '{:.0f}') for k in ('days', 'n', 'blocked')]
        cells.extend(_signed(r.get(k), report._pctv) for k in ('day1', 'd2', 'rule'))
        cells.extend(report._pctv(r.get(k), False) for k in ('win', 'stop'))
        rows.append(f'<tr><td class="name">{_e(report.LIST_TITLES.get(r["list"], r["list"]))}</td>'
                    + ''.join(f'<td>{cell}</td>' for cell in cells) + '</tr>')
    out.append(_frame(head, ''.join(rows)))
    out.append(f'<p class="note">{_e(report.sample_note(summary))}</p>')
    for title, note, headers, data in blocks:
        head = ''.join(f'<th scope="col"{" class=name" if i == 0 else ""}>{_e(h)}</th>' for i, h in enumerate(headers))
        rows = []
        for name, *values in data:
            cells = []
            for value in values:
                color = 'up' if value.startswith('+') else 'down' if value.startswith('-') else ''
                cells.append(f'<td class="{color}">{_e(value)}</td>' if color else f'<td>{_e(value)}</td>')
            rows.append(f'<tr><td class="name">{_e(name)}</td>{"".join(cells)}</tr>')
        text = _e(note).replace('「个股分析」', '<a href="个股分析.html" data-v="个股分析">个股分析</a>')
        out.append(f'<details class="fate-det"><summary>{_e(title)}</summary><p class="lead">{text}</p>'
                   f'{_frame(head, "".join(rows))}</details>')
    out.append(f'<p class="history">{_inline(report._history(history)[0])}</p>')
    return ''.join(out)


def _footer(generated: datetime) -> str:
    items = ''.join(f'<li>{_e(n)}</li>' for n in report.NOTES)
    return f'<footer id="notes"><h2>说明</h2><ul>{items}<li>生成时间 {generated:%m-%d %H:%M}。</li></ul></footer>'


def _auction_tiers(tiers: list[dict]) -> str:
    if not tiers:
        return ''
    cols = ('<th scope="col" class="name">昨晚几板</th><th scope="col" class="auc-wide">只数</th>'
            '<th scope="col" class="auc-wide">今早有竞价</th><th scope="col" class="auc-wide">ST 排除</th>'
            '<th scope="col" class="auc-wide">其余不可比</th><th scope="col">涨幅&gt;0</th>'
            '<th scope="col"><span class="auc-wide">开在涨停价</span><span class="auc-compact">涨停价开</span></th>'
            '<th scope="col"><span class="auc-wide">竞价涨幅中位数</span><span class="auc-compact">涨幅中位数</span></th>')
    trs = []
    for t in tiers:
        coverage = f'有竞价 {t["valid"]}/{t["n"]}'
        missing = f'ST 排除 {t["st"]} · 其余不可比 {t["missing"]}' if t['st'] or t['missing'] else ''
        detail = f'<small class="auc-compact">{missing}</small>' if missing else ''
        counts = ''.join(f'<td class="auc-wide">{t[key]}</td>' for key in ('n', 'valid', 'st', 'missing'))
        trs.append(f'<tr><td class="name">{_e(t["tier"])}<small class="auc-compact">{coverage}</small>{detail}</td>'
                   f'{counts}<td>{t["up"]}</td><td>{_e(report.limit_cell(t))}</td>'
                   f'<td>{_signed(t["median"], report._pctv)}</td></tr>')
    return f'<div class="auc-tiers">{_frame(cols, "".join(trs))}</div><p class="note">{_e(report.TIER_NOTE)}</p>'


def auction_section(day: str, rows: pd.DataFrame, hints: dict | None = None, total: int | None = None,
                    tiers: list[dict] | None = None, cover: dict | None = None) -> str:
    """竞价全量按昨晚名单分表、各自折叠；旧调用只传截断行和 total 时保留 CSV 提示。cover 见 report.cover_text。"""
    head = (f'<h2>今早竞价<small>{_e(report._day(day))} 9:25 · 昨晚的名单今早怎么开</small></h2>'
            + _auction_tiers(tiers or []))
    st = report.st_note(rows.attrs.get('excluded_st', 0))
    if cover:
        head += ('<p class="note">名单覆盖：' + _e('；'.join(f'{report.LIST_TITLES.get(k, k)} {report.cover_text(c)}'
                                                         for k, c in cover.items()))
                 + '。没有可用报价的可能是停牌，也可能是没取到，不当成平开。</p>') if rows.empty else ''
    if rows.empty:
        return (f'<section id="auction" class="auction" data-day="{_e(day)}">{head}'
                f'<p class="empty">{_e(st or "昨晚名单里的股票今早都没有竞价数据。")}</p>'
                + ('' if hints else f'<p class="note">{_no_pass()}</p>') + '</section>')
    cols = ('<th scope="col" class="name">名称</th><th scope="col" class="code auc-wide">代码</th>'
            '<th scope="col">竞价涨幅</th><th scope="col">竞价成交</th><th scope="col">占昨日成交</th>'
            '<th scope="col" class="c auc-wide">涨幅分档</th>')
    out = [head]
    for key, group in rows.groupby('list', sort=False):
        trs = []
        for r in group.itertuples():
            code = _e(r.code[2:])
            label = _e(r.label) if isinstance(r.label, str) and r.label else '—'
            flag = getattr(r, 'at_limit', None)
            at = '' if pd.isna(flag) else '1' if flag else '0'
            limit = '<small class="auc-limit">涨停价</small>' if at == '1' else ''
            ratio = report._num(r.ratio * 100, '{:.1f}%') if pd.notna(r.ratio) else '—'
            # data-p / data-pct / data-limit 给 SCRIPT 标预案用：9:26 只有竞价价和涨幅，没有开盘后的走势
            price = getattr(r, 'close', None)
            price = '' if price is None or pd.isna(price) else f'{float(price):.2f}'
            pct = '' if pd.isna(r.pct) else f'{float(r.pct):.2f}'
            trs.append(f'<tr data-p="{price}" data-pct="{pct}" data-limit="{at}"><td class="name">{_e(r.name)}{limit}'
                       f'<small class="auc-picked" data-auction-code="{_e(r.code)}" hidden>已选</small>'
                       f'<small class="auc-plan" data-plan-code="{_e(r.code)}" hidden></small>'
                       f'<small class="auc-compact">{code}</small></td><td class="code auc-wide">{code}</td>'
                       f'<td>{_signed(r.pct, report._pctv)}<small class="auc-compact">{label}</small></td>'
                       f'<td>{report.auction_amount(r.amount)}</td><td>{ratio}</td><td class="c auc-wide">'
                       f'<span class="pill {GAP_CLASS.get(label, "")}">{label}</span></td></tr>')
        table = _frame(cols, ''.join(trs[:report.SHOW]), ''.join(trs[report.SHOW:]), max(0, len(trs) - report.SHOW),
                       f'auction-more-{_e(key)}')
        count = report.cover_text(cover[key]) if cover and key in cover else f'{len(trs)} 只'
        out.append(f'<div class="auction-group"><h3>{_e(report.LIST_TITLES.get(key, key))}<small>{_e(count)}</small></h3>{table}</div>')
    empty = [f'{report.LIST_TITLES.get(k, k)} {report.cover_text(c)}' for k, c in (cover or {}).items()
             if k not in set(rows['list'])]
    if empty:
        out.append(f'<p class="note">{_e("；".join(empty))}。</p>')
    if cover and any(c['n'] - c['shown'] - c['st'] > 0 for c in cover.values()):
        out.append('<p class="note">没有可用报价的可能是停牌，也可能是没取到，不当成平开。</p>')
    if total and total > len(rows):
        out.append(f'<p class="note">每张名单只列前 {report.SHOW} 只，顺序和昨晚一样；一共 {total} 只，'
                   '全部见 data/daily/当天目录/auction_picks.csv。</p>')
    if st:
        out.append(f'<p class="note">{_e(st)}</p>')
    if hints:
        items = ''.join(f'<li><b>{_e(rules.TITLES.get(k, k))}</b>：{_e("；".join(v))}</li>' for k, v in hints.items())
        out.append(f'<div class="hints"><h3>符合昨晚名单与情绪的已通过做法</h3><ul>{items}</ul></div>')
    else:
        out.append(f'<p class="note">{_no_pass()}</p>')
    return f'<section id="auction" class="auction" data-day="{_e(day)}">{"".join(out)}</section>'


def _lock(s: dict, recent=(), advice=None, blind=None) -> str:
    """锁定面板：手填与独立生成的两版共用勾选范围。"""
    auto = user_picks.auto_version(s, recent, advice)
    rows = []
    for key, (title, field, eps, unit) in user_picks.MARKET.items():
        v = s.get(field)
        today = '没取到' if v is None or pd.isna(v) else f'{v * 100:.0f}%' if unit == '%' else f'{v:.0f} {unit}'
        rule = f'差 {eps} {unit}以内算平' if key == 'zt' else '差 5 个百分点以内算平' if unit == '%' else '一样才算平'
        opts = ''.join(f'<label><input type="radio" name="mk-{key}" value="{value}"{"" if value else " checked"}>'
                       f'<span>{text}</span></label>' for value, text in (('', '不填'), *user_picks.CALLS.items()))
        rows.append(f'<div class="mk-row" data-metric="{key}"><span>{title}<small>今天 {_e(today)} · {rule}</small></span>'
                    f'<span class="seg" role="radiogroup" aria-label="{title}">{opts}</span></div>')
    cutoff = user_picks._cutoff(s['day'], []).isoformat()
    status = ''
    if blind:
        status = ('<div class="duel-lock"><b>人机选股</b> <span id="duel-lock-state"></span>'
                  '<p class="muted">人机对账取揭晓前最后一份准时稿，揭晓后再锁只作补记。两版预案都用你勾的股票。</p></div>')
    return (f'<dialog id="lock" class="card lock" aria-labelledby="lock-title" data-cutoff="{cutoff}"><div class="card-in">'
            '<div class="card-top"><div><h2 id="lock-title">锁定今晚所选</h2><p id="lock-sub" class="muted"></p></div>'
            '<button type="button" class="x" data-close aria-label="关闭"><span aria-hidden="true">×</span></button></div>'
            f'{status}<div class="plan-mode" role="group" aria-label="建仓预案视图">'
            '<button type="button" data-mode="mine" aria-pressed="true">我的版本</button>'
            '<button type="button" data-mode="auto" aria-pressed="false">自动版本</button>'
            '<button type="button" data-mode="compare" aria-pressed="false">对照</button></div>'
            '<div id="lock-plans" class="plan-list" aria-label="建仓预案" role="group"></div>'
            '<div id="lock-readonly" hidden></div><div id="lock-inputs">'
            f'<fieldset class="mk"><legend>明天市场<small>可不填</small></legend>{"".join(rows)}</fieldset>'
            '<label class="lock-note"><span>我的备注<small>随文件保存在本机</small></span>'
            '<textarea id="lock-text" maxlength="500" rows="2" placeholder="理由、什么情况算看错…"></textarea></label></div>'
            '<details class="lock-info"><summary>次日 9:15 前最后一份为准 · 两版一起保存</summary>'
            '<p>手机文件需放进电脑下载文件夹。盘后收取，历史页对账；9:15 起算补记。竞价只核对当前浏览器里的价格条件。</p></details>'
            '<div class="lock-acts"><label>主版本 <select id="lock-primary"><option value="mine">我的</option>'
            '<option value="auto">自动</option></select></label>'
            '<button type="button" class="more" data-close>关闭</button>'
            '<button type="button" class="more pri" data-lock-go>锁定并下载</button></div></div></dialog>\n'
            f'<script type="application/json" id="plan-auto">{_json(auto)}</script>\n'
            '<script type="application/json" id="plan-enums">'
            + _json(dict(mood=user_picks.MOOD_FLOOR, trigger=user_picks.PLAN_TRIGGERS,
                         giveup=user_picks.PLAN_GIVEUP)) + '</script>\n')


ADVICE_FLOW = {'东财': '资金是东财口径', '新浪': '资金是新浪口径（和东财不同）'}


def _advice_box(advice: dict, history: pd.DataFrame | None) -> str:
    """「分析所选」的面板：每只票怎么判由 ADVICE_SCRIPT 按 #advice 的数现算，这里只放外框和底下的说明。"""
    vs = None if history is None or history.empty else report.vs_random(history.set_index('list'))
    if vs is None:
        checkup = '体检还没算，说不了这几种买点以前赚不赚钱。'
    elif vs[0]:
        checkup = f"体检里次日开盘买、按规则卖，按笔均值比随机对照高至少 0.5 个百分点的只有{'、'.join(vs[0])}。"
    else:
        checkup = '体检里次日开盘买、按规则卖，没有名单的按笔均值比随机对照高出 0.5 个百分点。'
    flow = ADVICE_FLOW.get(advice.get('flow'), '这天没有资金数据，没核对主力净流出')
    note = f"数据截至 {advice['day'][5:]} 收盘，{flow}。按你说过的买卖规则逐条核对，不是收益判断：{checkup}"
    return ('<dialog id="adv" class="card adv" aria-labelledby="adv-title"><div class="card-in">'
            '<div class="card-top"><div><h2 id="adv-title">分析所选</h2><p id="adv-sub" class="muted"></p></div>'
            '<button type="button" class="x" data-close aria-label="关闭"><span aria-hidden="true">×</span></button></div>'
            '<form id="adv-add" class="adv-add"><label for="adv-code">主板股票</label>'
            '<input id="adv-code" type="text" autocomplete="off" placeholder="代码或名称，如 600396">'
            '<button type="submit" class="more">查看</button><button type="submit" name="hold" class="more">加为持仓</button>'
            '<p id="adv-add-st" class="cnt" aria-live="polite"></p></form>'
            '<div id="adv-watch"></div>'
            f'<p class="note">{_e(note)}</p><div id="adv-list" class="adv-list"></div></div></dialog>\n')


def _changes(changes) -> str:
    if not changes:
        return ''
    body = []
    for kind, items in changes['groups'].items():
        if not items:
            continue
        body.append(f'<h3>{kind}<small>{len(items)} 只</small></h3><ul>')
        for code, name, text in items:
            label = _e(name) + ' <small>' + _e(code[2:]) + '</small>'
            if kind != '退出':
                label = f'<a href="#stock-{_e(code)}">{label}</a>'
            body.append(f'<li><span>{label}</span><span>{_e(text)}</span></li>')
        body.append('</ul>')
    caption = _e(changes['caption'])
    return (f'<div class="list-delta"><details><summary>{caption}</summary>'
            f'<p>{_e(changes["coverage"])}</p>{"".join(body)}</details></div>')


def page(s: dict, trend: list[dict], lists: dict, track_summary, generated: datetime,
         history: pd.DataFrame | None = None, fate: pd.DataFrame | None = None,
         ind5: dict | None = None, cards: dict | None = None, theme5: dict | None = None,
         seals: dict | None = None, advice: dict | None = None, changes=None, blind=None) -> str:
    title = f"{report._day(s['day'])} 主板复盘"
    flow_note = f'<p class="note">{report.SINA_NOTE}</p>' if s.get('flow_source') == '新浪' else ''
    ladder = lists['ladder']
    tiers = '、'.join(f'{int(b)} 板 {n} 家' for b, n in ladder['boards'].value_counts().sort_index(ascending=False).items())
    y_note = f"昨天涨停的 {s['y_zt']} 只（不含上一交易日停牌的），按昨天几板分组" if s.get('y_zt') else ''
    body = [_header(title, generated),
            f'<p class="warn" id="stale" data-day="{s["day"]}" hidden></p>',
            AUCTION_SLOT,
            f'<p class="warn">注意：{_e(s["source"])}。</p>' if s.get('source') else '',
            _hero(s, ladder, trend, lists),
            # 用户盘后要做的决定是「明天看哪几只」，名单紧跟情绪（MD 的顺序另有一套，内容一样）
            _section('lists', '候选名单', _changes(changes) + _lists(lists, bool(advice), blind) + flow_note,
                     ('新浪资金 · ' if flow_note else '') + '仅缩小范围，不是买入理由'),
            _section('ladder', '连板梯队', _ladder(ladder), tiers),
            _section('fate', '昨天涨停的今天去哪了', _fate(s, fate), y_note),
            relay.SLOT,   # 晚间补充段只进最新版，日期版留空位（见 relay.py）
            _section('hot', '热点和主力资金', _hot(s) + _theme5(theme5) + _ind5(ind5)),
            _section('trend', '近几个交易日',
                     viz.block('trend-3d', viz.bars(trend), '近几个交易日的涨停、炸板、跌停家数，立体柱子') + _trend(trend),
                     '情绪在升温还是退潮'),
            _section('rules', '今天这种情绪下的做法', _rules(s.get('passed_hints'))),
            _section('track', '这些名单以前怎么样', _track(track_summary, history)),
            _footer(generated)]
    uni = user_picks.universe(lists)
    data = (f'<script type="application/json" id="cards">{_json(_card_data(lists, fate, cards, seals))}</script>\n'
            '<script type="application/json" id="universe">'
            f'{_json(dict(day=s["day"], id=user_picks.universe_id(uni), lists=uni))}</script>\n')
    if blind:
        data += f'<script type="application/json" id="duel-seal">{_json(blind)}</script>\n'
    if advice:
        data += _advice_box(advice, history) + f'<script type="application/json" id="advice">{_json(advice)}</script>\n'
    return _doc(title, nav('复盘', toc=RECAP_TOC) + '<main class="wrap">\n' + '\n'.join(b for b in body if b)
                + '\n</main>\n' + CARD + _lock(s, trend, advice, blind) + data + (viz.tag() if trend else ''),
                SCRIPT + CARD_SCRIPT + (ADVICE_SCRIPT if advice else ''))


CARD = """<dialog id="card" class="card" aria-labelledby="card-name"><div class="card-in">
<div class="card-top"><div><h2 id="card-name"></h2><p id="card-tags" class="card-tags"></p></div>
<button type="button" class="x" data-close aria-label="关闭"><span aria-hidden="true">×</span></button></div>
<div id="card-chart" class="card-chart"></div><p id="card-tip" class="card-tip"></p>
<p class="legend"><i class="l5"></i>5 日<i class="l10"></i>10 日<i class="l20"></i>20 日 · 前复权 · 红点 = 收盘涨停 · 下面是成交量</p>
<ul id="card-desc" class="chips"></ul><dl id="card-facts" class="facts"></dl>
<p class="note" id="card-seal" hidden>末封是最后一次封住的时间；首封到末封之间可能开过板，不是一直封着。</p>
<p class="note">只描述走势和当天的数，不是买入理由；按走势分组的历史表现见「规则」页。</p>
<p class="note"><a id="card-stock" data-v="个股分析" hidden>个股分析</a> <a class="local" id="card-decision">多周期走势、公司与仓位试算</a></p>
<div class="card-nav"><button type="button" class="more" data-step="-1">上一只</button><span id="card-pos"></span>
<button type="button" class="more" data-step="1">下一只</button></div></div></dialog>
"""

SCRIPT = assets.text('pick-list.js') + '\n' + assets.text('recap.js').replace('/*休市安排*/{}',json.dumps(exchange_calendar.HOLIDAYS))
assert SCRIPT.count('__SHOW__') == 1
SCRIPT = SCRIPT.replace('__SHOW__', str(report.SHOW))

CARD_SCRIPT = assets.text('card.js')

# 「分析所选」：要接在 CARD_SCRIPT 后面，用到它的 CARDS、show、esc 和 recap.js 的 PICKED
ADVICE_SCRIPT = '\n'.join(assets.text(name) for name in ('daily-change.js', 'journal-core.js', 'personal-stocks.js', 'advice.js'))

CSS = assets.text('site.css')

# 系统设成浅色时用：上面的深色是默认，这里只换颜色，连同上面写死的几处深色值
LIGHT_CSS = assets.text('site-light.css')

# 手机上栏目放到屏幕底部的标签栏（图标在上、字在下），顶上一条只剩名字和「本页」。
# 手机上顶栏不用毛玻璃：父元素带 backdrop-filter 时，里面 position:fixed 的标签栏会跟着顶栏定位，贴不到屏幕底部。
# iPhone 上左右的刘海、底部的横条用 env(safe-area-inset-*) 让开（要配合 VIEWPORT 里的 viewport-fit=cover）。
TABBAR_CSS = assets.text('site-tabbar.css')

# 电脑上（宽 ≥641px、用鼠标或触控板）照 macOS：方角按钮，宽 ≥800 用侧栏；手机和平板仍是上面 iOS 的样子
MAC_CSS = assets.text('site-mac.css')

# 栏目图标（手机标签栏、宽屏侧栏）：24×24 的 SVG 只当遮罩，颜色跟着文字或强调色。PAGES 加栏目时这里也要加
NAV_ICONS = {
    '每日精选': "<path fill='none' stroke='black' stroke-width='2' stroke-linejoin='round' "
              "d='M12 3l2.8 5.8 6.2.9-4.5 4.4 1.1 6.3-5.6-3-5.6 3 1.1-6.3L3 9.7l6.2-.9z'/>",
    '行情问答': "<path fill='none' stroke='black' stroke-width='2' stroke-linejoin='round' d='M3 4h18v13H10l-5 4v-4H3zM7 9h10m-10 4h6'/>",
    '盘中跟踪': "<path fill='none' stroke='black' stroke-width='2' stroke-linejoin='round' d='M2 12h5l3-8 4 16 3-8h5'/>",
    '消息中心': "<path fill='none' stroke='black' stroke-width='2' stroke-linejoin='round' d='M5 11a7 7 0 0 1 14 0v3l2 3H3l2-3zM10 20q2 2 4 0'/>",
    '自动运行': "<g fill='none' stroke='black' stroke-width='2'><circle cx='12' cy='12' r='9'/><path d='M7 12l4 4 6-8'/></g>",
    '个股分析': "<path fill='none' stroke='black' stroke-width='2' stroke-linecap='round' "
              "d='M5 8v12M12 3v14M19 6v14M3 11h4v5H3zM10 6h4v7h-4zM17 10h4v6h-4z'/>",
    '复盘': "<path fill-rule='evenodd' d='M7.5 2.5h9A2.5 2.5 0 0 1 19 5v14a2.5 2.5 0 0 1-2.5 2.5h-9A2.5 2.5 0 0 1 5 19V5a2.5 2.5 0 0 1 2.5-2.5z"
            "M8.5 7.2h7v1.7h-7zm0 4h7v1.7h-7zm0 4h4.5v1.7H8.5z'/>",
    '明日': "<g fill='none' stroke='black' stroke-width='2.2' stroke-linecap='round'>"
            "<circle cx='12' cy='12' r='7.6'/><circle cx='12' cy='12' r='2.8'/>"
            "<path d='M12 1.8v3.4M12 18.8v3.4M1.8 12h3.4M18.8 12h3.4'/></g>",
    '盘中': "<g fill='none' stroke='black' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'>"
            "<path d='M3.5 3.5v17h17'/><path d='M7.5 15.5l3.8-4.3 3 2.6 5.2-5.8M16 8h3.5v3.5'/></g>",
    '发现': "<g fill='none' stroke='black' stroke-width='2.3' stroke-linecap='round'>"
            "<circle cx='10.5' cy='10.5' r='7.5'/><path d='m16 16 5 5'/></g>",
    '决策': "<g fill='none' stroke='black' stroke-width='2.1' stroke-linejoin='round'>"
            "<circle cx='12' cy='12' r='9.2'/><path d='M16.9 7.1l-3.1 6.7-6.7 3.1 3.1-6.7z'/></g>",
    '历史': "<mask id='m'><rect width='24' height='24' fill='white'/><path d='M12 6.8V12l3.6 2.2' fill='none' stroke='black' "
            "stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'/></mask><circle cx='12' cy='12' r='9.8' mask='url(#m)'/>",
    '体检': "<mask id='m'><rect width='24' height='24' fill='white'/><path d='M7.6 12.4l3 3 5.8-6.4' fill='none' stroke='black' "
            "stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'/></mask><circle cx='12' cy='12' r='9.8' mask='url(#m)'/>",
    '规则': "<path d='M3 5.2c2.9-1.4 5.9-1.3 8.1.5v14.1c-2.3-1.5-5.2-1.6-8.1-.5zM21 5.2c-2.9-1.4-5.9-1.3-8.1.5v14.1c2.3-1.5 5.2-1.6 8.1-.5z'/>",
    '模拟': "<path fill-rule='evenodd' d='M3.5 6h17a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-17a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2z"
            "M12 9.2a2.8 2.8 0 1 0 0 5.6 2.8 2.8 0 0 0 0-5.6zM5.5 11a1 1 0 1 0 0 2 1 1 0 0 0 0-2zm13 0a1 1 0 1 0 0 2 1 1 0 0 0 0-2z'/>",
    '因子': "<path fill='none' stroke='black' stroke-width='3.5' stroke-linecap='round' d='M5 19V9M12 19V4M19 19v-6'/>",
}
_SVG = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'>{}</svg>"
CSS += LIGHT_CSS + TABBAR_CSS + MAC_CSS + ''.join(
    f'.views a[data-v="{name}"]{{--ico:url("data:image/svg+xml,{quote(_SVG.format(body))}")}}\n' for name, body in NAV_ICONS.items())
for title, icon in zip(MAIN, ('复盘', '模拟', '决策', '因子')):
    CSS += f'.views a[data-v="{title}"]{{--ico:url("data:image/svg+xml,{quote(_SVG.format(NAV_ICONS[icon]))}")}}\n'
HUB_CSS = CSS + assets.text('site-hubs.css')
CSS += assets.text('site-twilight.css')
