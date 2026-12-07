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

from . import frozen, report, rules, viz

AUCTION_SLOT = '<!--今早竞价-->'
MOOD_CLASS = {'偏强': 'up', '一般': 'mid', '偏弱': 'down'}
GAP_CLASS = {'低开': 'down', '高开': 'up', '大幅高开': 'up'}   # 平开用灰色
SIGNED = ('pct', 'net_main')          # 这些列按正负上色
# 手机上名单一只一行：名称、代码·名单·行业在左，右边只放两项（见 CSS 的 data-m）
MOBILE_MAIN = {'l-all': ('pct', 'net_main'), 'l-ladder': ('boards', 'first_seal'), 'l-first': ('first_seal', 'net_main'),
               'l-pullback': ('pct', 'trigger_price'), 'l-breakout': ('pct', 'vol_x')}
MOBILE_LABEL = {'net_main': '主力', 'first_seal': '首封', 'trigger_price': '触发', 'vol_x': '量'}
ALIGN = {'name': 'name', 'code': 'code', 'industry': 'ind', 'first_seal': 'c', 'lists': 'ind',
         'reason': 'why', 'top_concept': 'ind'}   # 其余列是数字，右对齐


PAGES = (('复盘', '最新.html'), ('盘中', '盘中.html'), ('历史', '历史.html'), ('体检', '体检.html'), ('规则', '规则.html'),
         ('模拟', '模拟.html'))
LOCAL_PAGES = {'模拟'}   # 只在本机：线上版不放，放进线上 iframe 时也藏起来（.embed .local）
# viewport-fit=cover：iPhone 上页面铺到刘海和底部横条下面，靠 CSS 的 env(safe-area-inset-*) 让开
VIEWPORT = '<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">'
# 各页侧边栏「本页」里的小节：(锚点, 名字)。页面里没有的那节（比如还没插进来的今早竞价）由 NAV_SCRIPT 藏起来
RECAP_TOC = (('auction', '今早竞价'), ('mood', '今天情绪'), ('ladder', '连板梯队'), ('fate', '昨天涨停的今天去哪了'),
             ('hot', '热点和主力资金'), ('lists', '明天可以看的'), ('trend', '近几个交易日'),
             ('rules', '今天这种情绪下的做法'), ('track', '这些名单以前怎么样'), ('notes', '说明'))
HISTORY_TOC = (('links', '数据链路'), ('status', '运行状态'), ('days', '每天的情绪'))
# 线上版把这些页面用 srcdoc 放进铺满窗口的 iframe：页面自己认出来，藏起只在本机能打开的链接；
# 栏目链接（data-v）改成切换外层的 #v=栏目；srcdoc 里的 #锚点 会按外层网址跳（iframe 里又载入一遍外层页），所以改成页内滚动
EMBED = """<script>if (window.top !== window) {
  document.documentElement.classList.add('embed');
  document.addEventListener('click', e => {
    const a = e.target.closest && e.target.closest('a[href]');
    if (!a || !document.documentElement.classList.contains('embed')) return;
    if (a.dataset.v) {
      e.preventDefault();
      parent.location.hash = '#v=' + encodeURIComponent(a.dataset.v);
      return;
    }
    if (a.getAttribute('href')[0] !== '#') return;
    e.preventDefault();
    const t = document.getElementById(a.getAttribute('href').slice(1));
    if (t) t.scrollIntoView();
  });
}</script>
"""
# 「本页」只列页面里有、而且没藏起来的小节（盘中页的点评、线上版输密码前的整页都可能藏着），滚动时标出看到哪一节
NAV_SCRIPT = """
(() => {
  const nav = document.querySelector('nav.site'), box = nav && nav.querySelector('.side-toc');
  if (!box) return;
  const btn = nav.querySelector('.toc-btn');
  const items = [...box.querySelectorAll('a[href^="#"]')].map(a => ({a, el: document.getElementById(a.getAttribute('href').slice(1))}));
  let shown = [];
  function spy() {
    const root = document.documentElement, line = Math.min(innerHeight * 0.3, 160);
    let cur = shown[0];
    for (const it of shown) if (it.el.getBoundingClientRect().top <= line) cur = it;
    if (shown.length && root.scrollHeight > innerHeight + 4 && innerHeight + scrollY >= root.scrollHeight - 4) cur = shown[shown.length - 1];
    for (const it of shown) {
      if (it === cur) it.a.setAttribute('aria-current', 'location'); else it.a.removeAttribute('aria-current');
    }
  }
  // 只在真变了时才改 hidden：改了会再触发下面的 MutationObserver
  const hide = (el, on) => { if (el.hidden !== on) el.hidden = on; };
  function sync() {
    shown = items.filter(it => {
      const ok = !!it.el && !it.el.closest('[hidden]');
      hide(it.a, !ok);
      return ok;
    });
    hide(box, !shown.length);
    hide(btn, !shown.length);
    spy();
  }
  let raf = 0;
  const later = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; spy(); }); };
  addEventListener('scroll', later, {passive: true});
  addEventListener('resize', later);
  new MutationObserver(recs => { if (recs.some(r => !nav.contains(r.target))) sync(); })
    .observe(document.body, {subtree: true, attributes: true, attributeFilter: ['hidden']});
  const open = on => { nav.classList.toggle('open', on); btn.setAttribute('aria-expanded', String(on)); };
  btn.addEventListener('click', () => open(!nav.classList.contains('open')));
  box.addEventListener('click', e => { if (e.target.closest('a')) open(false); });
  document.addEventListener('click', e => { if (!nav.contains(e.target)) open(false); });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && nav.classList.contains('open')) { open(false); btn.focus(); }
  });
  sync();
})();
"""


def _e(v) -> str:
    return escape(str(v))


def nav(current: str, online: bool = False, toc=()) -> str:
    """栏目和本页小节。宽屏是左边的侧边栏，窄屏收成顶上一条、小节放进「本页」菜单（见 NAV_SCRIPT）。
    本机直接链到 复盘/ 下的文件；线上版用 #v=栏目 在同一页里切换（见 live.py）。"""
    items = ''.join(f'<a href="{"#v=" + name if online else href}" data-v="{name}"'
                    f'{" class=local" if name in LOCAL_PAGES else ""}'
                    f'{" aria-current=page" if name == current else ""}>{name}</a>'
                    for name, href in PAGES if not (online and name in LOCAL_PAGES))
    side = ''
    if toc:
        links = ''.join(f'<a href="#{a}">{_e(t)}</a>' for a, t in toc)
        side = ('<button type="button" class="toc-btn" aria-expanded="false" aria-controls="side-toc">本页</button>'
                f'<div class="side-toc" id="side-toc"><p class="side-h">本页</p>{links}</div>')
    return (f'<nav class="site" aria-label="栏目"><div class="site-in"><p class="brand">沪深主板短线</p>'
            f'<p class="side-h">栏目</p><div class="views">{items}</div>{side}</div></nav>\n')


def _doc(title: str, body: str, script: str = '') -> str:
    return ('<!doctype html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
            f'{VIEWPORT}\n'
            f'<title>{_e(title)}</title>\n{EMBED}<style>{CSS}{viz.CSS}</style>\n</head>\n<body>\n{body}'
            f'<script>{NAV_SCRIPT}</script>\n' + (f'<script>{script}</script>\n' if script else '') + '</body>\n</html>\n')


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


def _cells(r, cols, main=None) -> str:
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
            # 「芯片+卫星通信+国企」只在加号后换行，不把一个词拆到两行
            parts = re.split(r'(?<=\+)', v) if isinstance(v, str) else []
            text = '<wbr>'.join(f'<span>{_e(p)}</span>' for p in parts if p)
        elif key == 'top_concept':
            text = f'<span class="tag">{_e(v)}</span>' if isinstance(v, str) and v else ''
        elif key == 'trigger_price':
            attr = ' class="trig"'
            text = f'{report._num(v)}<small> / {report._num(r.get("trigger_cut"))}</small>' if pd.notna(v) else '—'
        else:
            text = _e(fn(r))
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
    cols = _shown(df, cols)
    main = MOBILE_MAIN.get(lid, ())
    rows = ''.join(f'<tr{_row_attrs(r)}{" hidden" if i >= report.SHOW else ""}>{_cells(r, cols, main)}</tr>'
                   for i, (_, r) in enumerate(df.iterrows()))
    rest = max(0, len(df) - report.SHOW)
    button = (f'<button type="button" class="more" data-rows="{lid}">展开其余 {rest} 只</button>' if rest else '')
    return (f'<div class="tbl tbl-rows"><table class="sortable"><thead><tr>{_sort_head(cols)}</tr></thead>'
            f'<tbody>{rows}</tbody></table></div><p class="empty" data-none hidden>没有符合条件的。</p>{button}'
            + _trigger_note(cols))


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
                    f'<span class="n"><span class="up">{r["zt"]}</span> / '
                    f'<span class="down">{report._num(r.get("dt"), "{:.0f}")}</span></span></li>'
                    for r in rows)
    return (f'<div class="days"><span class="k">近几个交易日<small>涨停 / 跌停</small></span><ol>{items}</ol>'
            '<a href="#trend">明细</a></div>')


def _hero(s: dict, ladder: pd.DataFrame, trend: list[dict]) -> str:
    """情绪和它的两个依据放左边，其余当天的数放右边，底下一条近几日的情绪。"""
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
    mood = (f'<div class="mood {cls}"><span class="k">今天情绪</span>{idx}<strong>{_e(s["mood"])}</strong>'
            f'<dl>{"".join(basis)}</dl><a href="#notes">怎么判断</a></div>')

    top = ladder.loc[ladder['boards'] == s['top_boards'], 'name'].tolist() if s['top_boards'] >= 2 else []
    net = _signed(s.get('net_main'), lambda v: f'{v:+.0f}亿')
    if s.get('net_am') is not None:
        pm = s.get('net_pm')
        split = f"上午 {s['net_am']:+.0f} 亿，下午 {'—' if pm is None else f'{pm:+.0f} 亿'}"
    elif s.get('net_main') is not None:
        split = '上午 / 下午要 11:35 那次运行成功、取到主力净额才有'
    else:
        split = '新浪个股净额不算主板合计' if s.get('flow_source') == '新浪' else '这天没有资金数据'
    # 家数是 None = 那个池子没取到，和 0 家分开写
    zb = f"炸板 {s['zb']} 家" if s.get('zb') is not None else '炸板家数没取到'
    dt = (f'<span class="down">{s["dt"]}</span>', '') if s.get('dt') is not None else ('—', '没取到')
    amount = report.amount_text(s, trend)
    kpis = [('涨停', f'<span class="up">{s["zt"]}</span>', zb),
            ('跌停', *dt),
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
    rows = [(int(r['boards']), f' data-code="{_e(r["code"])}"', _cells(r, cols)) for _, r in df.iterrows()]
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
    return _frame(head, tiers(shown), tiers(rest, cont), len(rest), 'ladder-more') + _trigger_note(cols)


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
            ('涨停原因', 'reason', lambda r: r['reason'] if isinstance(r.get('reason'), str) else ''),
            ('涨跌', 'pct', lambda r: report._pctv(r['pct'])), ('成交额', 'amount', lambda r: report._amt(r['amount'])),
            ('换手', 'turnover', lambda r: report._num(r['turnover'], '{:.1f}%')),
            ('主力净额', 'net_main', lambda r: report._yi(r['net_main'])), ('上午/下午', '', report._flow),
            report.TRIGGER_COL]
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
             'autocomplete="off"></label><button type="button" class="more" data-f="reset" hidden>清除筛选</button>'
             '<button type="button" class="more" data-f="copy">复制代码</button></div>'
             '<p class="cnt" id="lt-cnt" aria-live="polite"></p><p class="cnt" id="lt-copy" aria-live="polite"></p></div>')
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
    return f'<div class="panel pad t5">{head}<ol>{"".join(items)}</ol><p class="note">{_e(note)}</p></div>'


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
                if text not in ('—', ''):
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
    out = [f'<p class="lead">{_e(report.TRACK_NOTE)}</p>']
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
    out.append(f'<p class="history">{_inline(report._history(history)[0])}</p>')
    return ''.join(out)


def _footer(generated: datetime) -> str:
    items = ''.join(f'<li>{_e(n)}</li>' for n in report.NOTES)
    return f'<footer id="notes"><h2>说明</h2><ul>{items}<li>生成时间 {generated:%m-%d %H:%M}。</li></ul></footer>'


def auction_section(day: str, rows: pd.DataFrame, hints: dict | None = None, total: int | None = None) -> str:
    """rows：昨晚名单在今早竞价的表现（list, name, code, pct, amount, ratio, label）；total：截断前一共几只。"""
    head = f'<h2>今早竞价<small>{_e(report._day(day))} 9:25 · 昨晚的名单今早怎么开</small></h2>'
    st = report.st_note(rows.attrs.get('excluded_st', 0))
    if rows.empty:
        return (f'<section id="auction" class="auction">{head}'
                f'<p class="empty">{_e(st or "昨晚名单里的股票今早都没有竞价数据。")}</p>'
                + ('' if hints else f'<p class="note">{_no_pass()}</p>') + '</section>')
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
    if st:
        out.append(f'<p class="note">{_e(st)}</p>')
    if hints:
        items = ''.join(f'<li><b>{_e(rules.TITLES.get(k, k))}</b>：{_e("；".join(v))}</li>' for k, v in hints.items())
        out.append(f'<div class="hints"><h3>符合昨晚名单与情绪的已通过做法</h3><ul>{items}</ul></div>')
    else:
        out.append(f'<p class="note">{_no_pass()}</p>')
    return f'<section id="auction" class="auction">{"".join(out)}</section>'


def page(s: dict, trend: list[dict], lists: dict, track_summary, generated: datetime,
         history: pd.DataFrame | None = None, fate: pd.DataFrame | None = None,
         ind5: dict | None = None, cards: dict | None = None, theme5: dict | None = None) -> str:
    title = f"{report._day(s['day'])} 主板复盘"
    flow_note = f'<p class="note">{report.SINA_NOTE}</p>' if s.get('flow_source') == '新浪' else ''
    ladder = lists['ladder']
    tiers = '、'.join(f'{int(b)} 板 {n} 家' for b, n in ladder['boards'].value_counts().sort_index(ascending=False).items())
    y_note = f"昨天涨停的 {s['y_zt']} 只（不含上一交易日停牌的），按昨天几板分组" if s.get('y_zt') else ''
    body = [_header(title, generated),
            f'<p class="warn" id="stale" data-day="{s["day"]}" hidden></p>',
            AUCTION_SLOT,
            f'<p class="warn">注意：{_e(s["source"])}。</p>' if s.get('source') else '',
            _hero(s, ladder, trend),
            _section('ladder', '连板梯队', _ladder(ladder), tiers),
            _section('fate', '昨天涨停的今天去哪了', _fate(s, fate), y_note),
            _section('hot', '热点和主力资金', _hot(s) + _theme5(theme5) + _ind5(ind5)),
            _section('lists', '明天可以看的', flow_note + _lists(lists), '名单只是把几千只缩到几十只，不是买入理由；点一行看走势'),
            _section('trend', '近几个交易日',
                     viz.block('trend-3d', viz.bars(trend), '近几个交易日的涨停、炸板、跌停家数，立体柱子') + _trend(trend),
                     '情绪在升温还是退潮'),
            _section('rules', '今天这种情绪下的做法', _rules(s.get('passed_hints'))),
            _section('track', '这些名单以前怎么样', _track(track_summary, history)),
            _footer(generated)]
    data = f'<script type="application/json" id="cards">{_json(_card_data(lists, fate, cards))}</script>\n'
    return _doc(title, nav('复盘', toc=RECAP_TOC) + '<main class="wrap">\n' + '\n'.join(b for b in body if b)
                + '\n</main>\n' + CARD + data + (viz.tag() if trend else ''), SCRIPT + CARD_SCRIPT)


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
                ('online', '线上页推送', '每次更新后'), ('backup', '数据备份', '盘后复盘之后'),
                ('checkup', '体检和规则实验', '手动'),
                ('live', '重出盘中页', '手动'), ('backfill', '补历史复盘', '手动'))
STATUS_TEXT = {'ok': ('完成', 'ok'), 'skip': ('跳过', 'skip'), 'error': ('出错', 'err')}


def _status(status: dict) -> str:
    rows = []
    for key, name, when in STATUS_TASKS:
        st = status.get(key)
        if not st and key in ('live', 'backfill'):
            continue
        text, cls = STATUS_TEXT.get(st.get('result'), ('不明', '')) if st else ('还没记录', 'none')
        try:
            at = datetime.strptime((st or {}).get('at', ''), '%Y-%m-%d %H:%M').strftime('%m-%d %H:%M')
        except (ValueError, TypeError):
            at = '—'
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
        g.append(f'<g><title>{_e(r["day"])} {_e(r.get("mood") or "")}：涨停 {zt}，'
                 f'跌停 {report._num(r.get("dt"), "{:.0f}", "没取到")}</title>'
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


SOURCE_KIND = {'rebuilt': '池子重建', 'bars': '日线推算', 'ths': '同花顺池子', 'incomplete': '池子不全'}


def _hist_table(rows: list[dict]) -> str:
    head = ''.join(f'<th scope="col"{f" class={c}" if c else ""}>{t}</th>' for t, c in (
        ('日期', 'name'), ('情绪', 'c'), ('涨停', ''), ('跌停', ''), ('炸板率', ''), ('昨涨停今日', ''), ('晋级率', ''),
        ('最高板', ''), ('主力净额', ''), ('名单', ''), ('快照', 'ind'), ('复盘', 'c')))
    trs = []
    for r in reversed(rows):
        lists = r.get('lists') or {}
        n = '/'.join(str(lists.get(k, 0)) for k in TAGS)
        snap = r.get('snap') or ''
        kind = SOURCE_KIND.get(r.get('source_kind'), '数据提示') if r.get('source') else ''
        data = (('腾讯＋新浪' if '新浪' in snap else _e(snap[:2]) if snap else '—')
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
            '表里的主板主力净额只用东财汇总；「腾讯＋新浪」只在名单里显示新浪个股净额。「池子重建」= 东财涨停池那天不完整，按下一个交易日的昨日涨停名单补的，没有首封时间和炸板次数；'
            '「日线推算」= 涨停池没取到，涨停、炸板按日线算；「同花顺池子」= 东财的池子没取到，用的同花顺的同名池子'
            '（同花顺的跌停池没有封单、末封时间和连续跌停天数）。鼠标停上去看原话。'
            '「复盘」只有生成过网页的日子才能打开（线上版只放最新一天）。</p>')


def history_page(rows: list[dict], status: dict, generated: datetime, themes_ok: bool | None = None) -> str:
    """复盘/历史.html：数据链路、运行状态、每天的情绪和涨停跌停、能打开的历史复盘。
    themes_ok：最近一次复盘那天的题材文件在不在（None = 不知道）。"""
    span = f'{rows[0]["day"]} 到 {rows[-1]["day"]}，{len(rows)} 个交易日' if rows else '还没有'
    links = viz.pipeline(status or {}, rows[-1] if rows else None, themes_ok)
    body = [f'<header class="top"><div><h1>历史和运行状态</h1><p>每天收盘复盘的摘要；只描述，不预测</p></div>'
            f'<p class="meta">生成于 {generated:%m-%d %H:%M}</p></header>',
            _section('links', '数据链路', viz.block('links-3d', links, '电脑端的数据链路：数据源、计划任务和结果，断了的标红'),
                     '数据源 → 计划任务 → 结果；红 = 断了，黄 = 用了备用或到点没跑，灰 = 没用上'),
            _section('status', '运行状态', _status(status or {})),
            _section('days', '每天的情绪', viz.block('days-3d', viz.bars(rows), '每天涨停、炸板、跌停家数，立体柱子')
                     + _hist_chart(rows) + _hist_table(rows) if rows else
                     '<p class="empty">还没有整理过的交易日。</p>', span)]
    return _doc('历史和运行状态', nav('历史', toc=HISTORY_TOC) + '<main class="wrap">\n' + '\n'.join(body) + '\n</main>\n'
                + viz.tag())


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
            '规则': '各种买法、卖法、止损按情况分开的历史检验，按保守口径算（每笔成本 0.3%，低吸要穿价）。'
                    '「待验证」「观察对象」都只是历史筛选的结果，不是买入信号。'}


def doc_page(kind: str, md: str, generated: datetime) -> str:
    """复盘/体检.html、复盘/规则.html：checkup 写的 Markdown 换成网页，内容一字不改；二级标题进侧边栏的「本页」。"""
    title, html, toc = md_html(md)
    title = title or kind
    body = (f'<header class="top"><div><h1>{_e(title)}</h1><p>{_e(DOC_NOTE.get(kind, ""))}</p></div>'
            f'<p class="meta">网页生成于 {generated:%m-%d %H:%M}</p></header>'
            f'<article class="doc">{html}</article>')
    return _doc(title, nav(kind, toc=toc) + f'<main class="wrap">\n{body}\n</main>\n')


PAPER_TOC = (('p-now', '账户'), ('p-curve', '资金曲线'), ('p-rank', '前 5 榜'), ('p-pos', '当前持仓'), ('p-trades', '每一笔'),
             ('p-orders', '下单记录'), ('p-rules', '规矩和判定'))
PAPER_NOTE = ('模拟账户，没有真钱，没有通过检验，不是买卖建议。只用日线结算：盘中先后看不出来时按不利的一边算，'
              '没有盘口排队和滑点，真实成交可能更差，也可能更好。')


def _yuan(v, sign=False) -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return '—'
    return f'{v:+,.0f}' if sign else f'{v:,.0f}'


def _px(v) -> str:
    return '—' if v is None else f'{v:.2f}'


def _last(xs):
    xs = [x for x in (xs or []) if x is not None]
    return xs[-1] if xs else None


def _paper_curve(L: dict) -> str:
    """agent、副对照、沪深 300 三条线，随机替身画 5%–95% 的带和中位数；横轴是交易日。"""
    days = L.get('days') or []
    if not days:
        return '<p class="empty">还没有结算过的交易日。第一张单的目标日收盘以后才有曲线。</p>'
    cap = (L.get('account') or {}).get('capital', 20000)
    sh = L.get('shadow') or {}
    series = {'agent': (L.get('agent') or {}).get('equity'), 'mirror': (L.get('mirror') or {}).get('equity'),
              'hs300': L.get('hs300'), 'p50': sh.get('p50')}
    vals = [cap] + [v for s in (*series.values(), sh.get('p5'), sh.get('p95')) for v in (s or []) if v is not None]
    lo, hi = min(vals), max(vals)
    pad = max((hi - lo) * .08, cap * .005)
    lo, hi = lo - pad, hi + pad
    # 线和带画在拉伸的 SVG 里（线宽不随拉伸变），刻度用 HTML 字，窄屏上也看得清
    W, H = 1000, 300
    n = len(days)

    def x(i):
        return W * (i / (n - 1) if n > 1 else .5)

    def y(v):
        return H * (hi - v) / (hi - lo)

    def pts(s):
        p = [(x(i), y(v)) for i, v in enumerate(s or []) if v is not None]
        if len(p) == 1:
            p = [(p[0][0] - 40, p[0][1]), (p[0][0] + 40, p[0][1])]
        return ' '.join(f'{a:.1f},{b:.1f}' for a, b in p)
    g = [f'<line class="base" x1="0" x2="{W}" y1="{y(cap):.1f}" y2="{y(cap):.1f}"/>']
    p5, p95 = sh.get('p5') or [], sh.get('p95') or []
    if p5 and p95 and n > 1:
        band = [f'{x(i):.1f},{y(v):.1f}' for i, v in enumerate(p95)] + [f'{x(i):.1f},{y(v):.1f}' for i, v in reversed(list(enumerate(p5)))]
        g.append(f'<polygon class="band" points="{" ".join(band)}"/>')
    for key in ('p50', 'hs300', 'mirror', 'agent'):
        if series[key]:
            g.append(f'<polyline class="{key}" points="{pts(series[key])}"/>')
    ticks = ''.join(f'<span class="ya {c}" style="top:{y(v) / H * 100:.1f}%">{_yuan(v)}</span>'
                    for v, c in ((hi, 't'), (cap, ''), (lo, 'b')) if v == cap or abs(y(v) - y(cap)) > H * .12)
    xs = f'<span>{days[0][5:]}</span>' + (f'<span>{days[-1][5:]}</span>' if n > 1 else '')
    legend = ('<i class="agent"></i>agent 账户<i class="mirror"></i>同样的票、机械卖法<i class="p50"></i>随机替身中位数'
              '<i class="band"></i>随机替身 5%–95%' + ('<i class="hs300"></i>沪深 300（价格指数，背景）' if series['hs300'] else ''))
    return (f'<div class="panel pad pchart"><div class="pplot"><svg viewBox="0 0 {W} {H}" preserveAspectRatio="none" '
            f'role="img" aria-label="模拟账户资金曲线">{"".join(g)}</svg>{ticks}</div>'
            f'<p class="xa{" one" if n == 1 else ""}">{xs}</p><p class="legend">{legend}</p></div>'
            '<p class="note">5%–95% 的带是 200 个随机替身的分布，不是未来收益的范围。'
            + ('沪深 300 这次没取到。' if not series['hs300'] else '') + '</p>')


def _paper_kpis(L: dict) -> str:
    cap = (L.get('account') or {}).get('capital', 20000)
    ag = L.get('agent') or {}
    eq, cash = _last(ag.get('equity')), _last(ag.get('cash'))
    v = L.get('verdict') or {}
    va, vr = v.get('account') or {}, v.get('ranking') or {}
    mirror, hs = _last((L.get('mirror') or {}).get('equity')), _last(L.get('hs300'))
    total = len((L.get('shadow') or {}).get('final') or [])
    lo, hi, est = va.get('k_min'), va.get('k_max'), va.get('k_est')
    if lo is not None:
        k, k_note = (f'{lo}' if lo == hi else f'{lo}–{hi}'), '有待核的替身时给区间' if lo != hi else '名次只作描述，不是检验'
    else:
        k, k_note = ('—', '还没结算') if est is None else (f'约 {est}', 'A1 有待核，按暂估净值数的，名次定不了')

    def kpi(label, big, small, cls=''):
        return f'<div class="kpi"><span class="k">{label}</span><b class="{cls}">{big}</b><small>{small}</small></div>'
    ret = None if eq is None else eq - cap
    mean, t = vr.get('mean'), vr.get('t')
    n, end = len(L.get('days') or []), (L.get('account') or {}).get('end_n', 120)
    items = [
        kpi('总资产', _yuan(eq if eq is not None else cap), f'本金 {_yuan(cap)}，' + (f'盈亏 {_yuan(ret, True)}' if ret is not None else '还没结算')
            + f'<br>现金 {_yuan(cash if cash is not None else cap)}，持仓 {len(ag.get("positions") or [])} / 2 只', _sign(ret)),
        kpi('前 5 榜比同晚名单', '—' if mean is None else f'{mean:+.2f}<small class="of"> 点/只</small>',
            ('t 算不出' if t is None else f't = {t:.2f}，要大于 {vr["t_crit"]:.2f}' if vr.get('t_crit') else f't = {t:.2f}')
            + f'，{vr.get("valid", 0)} 晚有效、{vr.get("missing", 0)} 晚缺榜', _sign(mean)),
        kpi('随机替身里不低于它的', k if k == '—' else f'{k}<small class="of"> / {total}</small>', k_note),
        kpi('进度', f'{n}<small class="of"> / {end} 天</small>', f'完整买卖 {va.get("round_trips", 0)} 笔'),
        kpi('同样的票、机械卖法', _yuan(mirror), '盈亏 ' + (_yuan(mirror - cap, True) if mirror is not None else '—'),
            _sign(None if mirror is None else mirror - cap)),
        kpi('沪深 300 同期', _yuan(hs), '折成 2 万本金，只作背景' if hs is not None else '没取到或还没开始',
            _sign(None if hs is None else hs - cap)),
    ]
    lines = [t for t in (va.get('text'), vr.get('text') and '挑票：' + vr['text']) if t] or ['还没开始。']
    return ('<div class="panel hero">' + ''.join(f'<p class="verdict">{_e(t)}</p>' for t in lines)
            + f'<div class="kpis">{"".join(items)}</div></div>')


def _paper_rank(R: dict) -> str:
    """前 5 榜：每晚榜内平均减同晚名单平均（百分点），画累计和，下面列最近 10 晚。"""
    series = R.get('series') or []
    if not series:
        return '<p class="empty">还没有结算过的晚。</p>'
    run, pts = 0.0, []
    for s in series:
        run += s.get('score') or 0
        pts.append(run)
    lo, hi = min(0, *pts), max(0, *pts)
    pad = max((hi - lo) * .1, .5)
    lo, hi = lo - pad, hi + pad
    W, H, n = 1000, 160, len(pts)

    def xy(i, v):
        return f'{W * (i / (n - 1) if n > 1 else .5):.1f},{H * (hi - v) / (hi - lo):.1f}'
    line = ' '.join(xy(i, v) for i, v in enumerate(pts)) if n > 1 else f'{W/2-40:.1f},{H*(hi-pts[0])/(hi-lo):.1f} {W/2+40:.1f},{H*(hi-pts[0])/(hi-lo):.1f}'
    zero = H * hi / (hi - lo)
    chart = (f'<div class="panel pad pchart"><div class="pplot short"><svg viewBox="0 0 {W} {H}" preserveAspectRatio="none" role="img" '
             f'aria-label="前 5 榜累计超额"><line class="base" x1="0" x2="{W}" y1="{zero:.1f}" y2="{zero:.1f}"/>'
             f'<polyline class="agent" points="{line}"/></svg>'
             f'<span class="ya t" style="top:0">{hi:+.1f}</span><span class="ya" style="top:{zero / H * 100:.1f}%">0</span>'
             f'<span class="ya b" style="top:100%">{lo:+.1f}</span></div>'
             f'<p class="xa{" one" if n == 1 else ""}"><span>{_e(series[0].get("signal_day", "")[5:])}</span>'
             + (f'<span>{_e(series[-1].get("signal_day", "")[5:])}</span>' if n > 1 else '') + '</p>'
             '<p class="legend"><i class="agent"></i>每晚超额的累计和（百分点）</p></div>')
    label = {'valid': '有效', 'missing': '缺榜', 'empty': '名单空'}

    def pct(v):
        return '—' if v is None else f'{v:+.2f}'
    rows = ''.join(
        f'<tr><td class="name">{_md(s["signal_day"]) if s.get("signal_day") else "—"}</td>'
        f'<td class="c"><span class="st {"ok" if s.get("status") == "valid" else "err"}">{label.get(s.get("status"), "—")}</span></td>'
        f'<td>{"—" if s.get("M") is None else s["M"]}</td><td>{pct(s.get("top_mean"))}</td><td>{pct(s.get("pool_mean"))}</td>'
        f'<td>{_signed(s.get("score"), lambda v: f"{v:+.2f}") if s.get("score") is not None else "—"}</td>'
        f'<td class="ind">{"待核" if s.get("undetermined") else ""}</td></tr>'
        for s in reversed(series[-10:]))
    cov = R.get('coverage')
    facts = (f'计入 {R.get("counted", 0)} 晚：有效 {R.get("valid", 0)}、缺榜 {R.get("missing", 0)}（记 0 分）、'
             f'名单空 {R.get("empty", 0)}（不计入）、待核 {R.get("undetermined", 0)}；'
             f'覆盖 {"—" if cov is None else f"{cov:.0%}"}，不到 90% 不下结论。')
    alt = R.get('alt') or {}
    if alt.get('mean') is not None:
        facts += f'剔除待核晚：每只 {alt["mean"]:+.2f} 点' + (f'，t = {alt["t"]:.2f}' if alt.get('t') is not None else '') + '（只作参考）。'
    return (chart + f'<p class="note">{_e(facts)}</p>'
            '<div class="tbl"><table><thead><tr><th class="name">信号日</th><th class="c">状态</th><th>名单只数</th>'
            '<th>榜内平均</th><th>名单平均</th><th>超额</th><th class="ind">备注</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>'
            '<p class="note">每晚 agent 报 5 只最看好的票，不占资金。每只按 1 万元在目标日开盘买、跌破买价 7% 止损、最多拿 3 天，'
            '和同晚名单每只同样做法的平均比。单位是百分点。测的是挑票，不是账户的钱。</p>')


def _paper_positions(ps: list) -> str:
    if not ps:
        return '<p class="empty">现在空仓。</p>'
    rows = ''.join(
        f'<tr><td class="name">{_e(p.get("name") or "")}</td><td class="code">{_e(p.get("code", ""))}</td>'
        f'<td>{_yuan(p.get("shares"))}</td><td>{_px(p.get("buy_price"))}</td><td>{_e(p.get("buy_day") or "—")}</td>'
        f'<td>{_px(p.get("stop"))}</td><td>{p.get("held_days", 0)} / {p.get("max_days", "—")}</td>'
        f'<td class="ind">{"待卖（跌停没卖掉）" if p.get("pending_sell") else ""}{_e("；".join(p.get("flags") or []))}</td></tr>'
        for p in ps)
    return ('<div class="tbl"><table><thead><tr><th class="name">名称</th><th class="code">代码</th><th>股数</th><th>买价</th>'
            '<th>买入日</th><th>止损</th><th>已拿 / 最多</th><th class="ind">备注</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>')


def _paper_trades(ts: list) -> str:
    if not ts:
        return '<p class="empty">还没有交易。</p>'
    rows = []
    for t in reversed(ts):
        bought = t.get('buy_price') is not None
        pnl = t.get('pnl')
        sell = (f'{_e((t.get("sell_day") or "")[5:])} {_px(t.get("sell_price"))}<small>{_e(t.get("sell_reason") or "")}</small>'
                if t.get('sell_day') else ('拿着' if bought else '—'))
        head, _, why = (t.get('status') or '').partition('：')
        rows.append(
            f'<tr><td class="name">{_e(t.get("name") or "")}<small>{_e(t.get("code", ""))}</small></td>'
            f'<td class="code">{_e((t.get("signal_day") or "")[5:])} → {_e((t.get("target_day") or "")[5:])}</td>'
            f'<td class="ind">{_e(head)}{f"<small>{_e(why)}</small>" if why else ""}</td>'
            f'<td>{(_px(t.get("buy_price")) + " × " + _yuan(t.get("shares"))) if bought else "—"}</td>'
            f'<td class="sell">{sell}</td><td>{_signed(pnl, lambda v: f"{v:+,.0f}") if pnl is not None else "—"}</td>'
            f'<td>{_yuan(t.get("planned_risk"))}</td>'
            f'<td class="why">{_e(t.get("reason") or "")}'
            + (f'<small>{_e("；".join(t.get("flags") or []))}</small>' if t.get('flags') else '') + '</td></tr>')
    return ('<div class="tbl ptrades"><table><thead><tr><th class="name">票</th><th class="code">下单 → 执行</th>'
            '<th class="ind">结果</th><th>买入</th><th>卖出</th><th>盈亏（扣费）</th><th>计划风险</th><th class="why">理由</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>'
            '<p class="note">计划风险 = (最坏买价 − 止损) × 股数 + 预计双边费用，不能超过下单时总资产的 2%。'
            '跳空低开、跌停卖不掉时，实际亏损会超过计划风险。</p>')


def _paper_orders(L: dict) -> str:
    os_ = L.get('orders') or []
    missed = L.get('missed') or []
    rows = [(o.get('signal_day', ''),
             f'<tr><td class="name">{_md(o["signal_day"]) if o.get("signal_day") else "—"}</td>'
             f'<td class="c">{"不操作" if o.get("action") == "none" else "下单"}</td>'
             f'<td>{o.get("n_buys", 0)} / {o.get("n_sells", 0)}</td>'
             f'<td class="code">{_e((o.get("received_at") or "")[11:16])}</td>'
             f'<td class="c"><span class="st {"ok" if o.get("pushed") and not o.get("late_local") else "err"}">'
             f'{("已推送，本机推完晚于 19:00" if o.get("late_local") else "已推送") if o.get("pushed") else "没推上，无凭证"}</span></td>'
             f'<td class="code">{_e((o.get("commit") or "")[:7]) or "—"}</td><td class="ind msg">{_e(o.get("note") or "")}</td></tr>')
            for o in os_]
    rows += [(d, f'<tr><td class="name">{_md(d)}</td><td class="c"><span class="st err">没交单</span></td>'
                 '<td>—</td><td>—</td><td>—</td><td>—</td><td class="ind msg">19:00 前没收到单子，这天不操作，已有持仓照规矩走</td></tr>')
             for d in missed]
    if not rows:
        return '<p class="empty">还没有单子。每个交易日 18:20 叫 agent 下单，19:00 截止。</p>'
    body = ''.join(r for _, r in sorted(rows, key=lambda t: t[0], reverse=True))
    return ('<div class="tbl status-t"><table><thead><tr><th class="name">信号日</th><th class="c">类型</th><th>买 / 卖</th>'
            '<th class="code">收单</th><th class="c">私库</th><th class="code">提交</th><th class="ind">说明</th></tr></thead>'
            f'<tbody>{body}</tbody></table></div>'
            '<p class="note">收单时间是本机时间。能证明单子在开盘前写好的，是 GitHub 私库 ashare-data 的 Activity 页记下的推送时间，'
            '对着上面的提交号去核对。</p>')


def _paper_rules(acc: dict) -> str:
    cap = acc.get('capital', 20000)
    items = (f'本金 {_yuan(cap)} 元，不追加、不取出；只从当晚封存的复盘名单里选；同时最多 2 只；100 股一手，不透支，T+1。',
             '每笔都带止损；按最坏买价到止损的价差加双边费用，不超过下单时总资产的 2%。开盘买必须写最高买价。',
             '每个交易日 18:20 叫 agent 下单，当晚 19:00 截止，交了不能改；第二天早上不能补单。',
             '开盘买只参加集合竞价，开盘涨停就作废；限价买要穿价 0.3%。一字跌停卖不掉转待卖；盘中跌破止损、收盘封在跌停价的，'
             '也算没卖掉、转待卖（打开过又封回时偏悲观）。限价卖只在第二天有效，价格要高于跌停价。',
             '除权按「持仓上一日收盘 / 当天昨收」折算股数和止损；本地缺日线、对不上时不折算，记待核。',
             '佣金万 2.5、每笔最低 5 元，卖出印花税 0.05%，过户费十万分之一，按分四舍五入。',
             '每晚另报前 5 榜（不占资金）：每只 1 万元、目标日开盘买、跌破买价 7% 止损、最多 3 天，和同晚名单平均比。'
             '这是唯一的检验：第 120 晚时，每晚超额的平均数用 Newey–West（滞后 5 晚）做单边 5% 检验。'
             '缺榜记 0 分、留在分母里；有选择的晚交齐不到 90%、有待核的晚、或从某天起没核清，都不下结论。',
             '随机替身：A1 每条买单（不管成交没有），200 个替身各从同一份名单里自己下得了单的票中随机挑一只，'
             '按同样的价格幅度、止损幅度和资金比例取整一次，再按现金和 2% 风险往下减，只用机械卖法。'
             '「200 个替身里有几个不低于 A1」只作描述，不是检验。',
             '固定在第 120 个交易日收盘算账，不提前、不延长。中途改规矩只能另开新账户，旧账户照样跑完、原样展示。')
    return '<ul class="prules">' + ''.join(f'<li>{_e(t)}</li>' for t in items) + '</ul>'


def paper_page(L: dict | None, generated: datetime) -> str:
    """复盘/模拟.html：agent 操盘的模拟账户（data/paper/ledger.json，见 paper.py）。只在本机导航里出现。"""
    L = L or {}
    acc = L.get('account') or {}
    warns = []
    if L.get('code_changed'):
        warns.append('第一张单以后结算代码改过，结果按现在的代码重算。')
    if L.get('corrections'):
        warns.append(f'有 {L["corrections"]} 个交易日后来重算的结果和第一次不同（行情修订），原数在 data/paper/corrections.csv。')
    eq = _last((L.get('agent') or {}).get('equity'))
    if eq is not None and eq < acc.get('capital', 20000) * .7:
        warns.append('总资产已经跌到本金的 70% 以下，照规矩继续跑到终点。')
    for f in L.get('flags') or []:
        warns.append(f)
    if L.get('blocked'):
        b = L['blocked']
        warns.insert(0, f'从 {b.get("day")} 起未核（{b.get("reason")}），结算只到 {L.get("last_settled") or "—"}，两项都不下结论。')
    if L.get('pending'):
        warns.append('还没结算的单子：' + '、'.join(
            p if isinstance(p, str) else f'{p.get("signal_day")}（{p.get("reason")}）' for p in L['pending']) + '。')
    if any(o.get('late_local') for o in L.get('orders') or []):
        warns.append('有单子本机推完的时间晚于 19:00，要去私库 Activity 页核对推送时间。')
    last = L.get('last_settled')
    sub = f'账户 {acc.get("id", "A1")}，最后结算到 {last}' if last else '还没开始结算'
    body = [f'<header class="top"><div><h1>模拟账户</h1><p>agent 每晚下单，程序按日线结算，和随机挑的比</p></div>'
            f'<p class="meta">{_e(sub)}<br>生成于 {generated:%m-%d %H:%M}</p></header>',
            f'<p class="warn">{_e(PAPER_NOTE)}</p>',
            ('<ul class="warn plist">' + ''.join(f'<li>{_e(w)}</li>' for w in warns) + '</ul>') if warns else '',
            _section('p-now', '账户', _paper_kpis(L)),
            _section('p-curve', '资金曲线', _paper_curve(L)),
            _section('p-rank', '前 5 榜', _paper_rank(dict((L.get('verdict') or {}).get('ranking') or {}, **(
                L.get('ranking') or {})))),
            _section('p-pos', '当前持仓', _paper_positions((L.get('agent') or {}).get('positions') or [])),
            _section('p-trades', '每一笔', _paper_trades((L.get('agent') or {}).get('trades') or [])),
            _section('p-orders', '下单记录', _paper_orders(L)),
            _section('p-rules', '规矩和判定', _paper_rules(acc), '12-08 登记，之后不改')]
    # 窄屏栏目条横向滚动，「模拟」排在最后会被挤出去，把它滚进来
    script = ("const a=document.querySelector('.views a[aria-current]'),v=a&&a.parentNode;"
              "if(v)v.scrollLeft+=a.getBoundingClientRect().right-v.getBoundingClientRect().right+4;")
    return _doc('模拟账户', nav('模拟', toc=PAPER_TOC) + '<main class="wrap">\n' + '\n'.join(b for b in body if b)
                + '\n</main>\n', script)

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
  document.getElementById('lt-copy').textContent = '';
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

// 复制当前标签下符合筛选的全部代码（含收起的行），6 位、一行一个，可以直接粘进看盘软件的自选股
async function copyCodes() {
  const box = document.getElementById('l-' + F.tab), msg = document.getElementById('lt-copy');
  const codes = box ? [...box.querySelectorAll('tbody tr')].filter(hit).map(tr => tr.dataset.code.slice(2)) : [];
  if (!codes.length) { msg.textContent = '这张名单没有符合条件的，没复制'; return; }
  const text = codes.join('\\n');
  let ok = false;
  try { await navigator.clipboard.writeText(text); ok = true; } catch (err) {
    // 线上版在 iframe 里、或者浏览器不给剪贴板权限时，退回老办法
    const t = document.createElement('textarea');
    t.value = text; t.readOnly = true; t.className = 'sr';
    document.body.appendChild(t); t.select();
    try { ok = document.execCommand('copy'); } catch (err2) { ok = false; }
    t.remove();
  }
  msg.textContent = ok ? '已复制 ' + codes.length + ' 只的代码，一行一个' : '浏览器不让复制，请手动选：' + codes.join(' ');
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
    if (e.target.closest('[data-f=copy]')) copyCodes();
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

// —— 最新.html 过期提示：复盘日之后又有工作日过了 16:30（北京时间），复盘还没换。存档页（日期.html）不提示 ——
(() => {
  const el = document.getElementById('stale');
  if (!el || /\\d{4}-\\d{2}-\\d{2}\\.html$/.test(decodeURIComponent(location.pathname))) return;
  const DAY = 86400e3, now = new Date(Date.now() + 8 * 3600e3), today = now.toISOString().slice(0, 10);
  const late = now.getUTCHours() * 60 + now.getUTCMinutes() >= 990;
  const wk = d => d.slice(5) + ' 周' + '日一二三四五六'[new Date(d + 'T00:00:00Z').getUTCDay()];
  let n = 0;
  for (let t = Date.parse(el.dataset.day + 'T00:00:00Z') + DAY; ; t += DAY) {
    const d = new Date(t), iso = d.toISOString().slice(0, 10);
    if (iso > today || (iso === today && !late)) break;
    if (![0, 6].includes(d.getUTCDay())) n += 1;
  }
  if (!n) return;
  el.innerHTML = '这是 ' + wk(el.dataset.day) + ' 收盘的复盘，之后又过了 ' + n + ' 个工作日的收盘。不是放假的话，'
    + '就是复盘没更新，去<a href="历史.html" data-v="历史">历史页</a>看运行状态。';
  el.hidden = false;
})();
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
  if (k.stale) return `<li>本日无有效日线，图表截至 ${esc(k.d[k.d.length - 1])}</li>`;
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
:root{color-scheme:dark;--bg:#000;--panel:#1c1c1e;--panel2:#2c2c2e;--panel3:#3a3a3c;
--line:rgba(84,84,88,.6);--line2:rgba(142,142,147,.5);
--text:#f5f5f7;--text2:rgba(235,235,245,.68);--text3:rgba(235,235,245,.55);
--fill:rgba(118,118,128,.24);--fill2:rgba(118,118,128,.16);--sel:#636366;
--up:#ff453a;--up-bg:rgba(255,69,58,.15);--down:#30d158;--down-bg:rgba(48,209,88,.13);
--mid:#ff9f0a;--mid-bg:rgba(255,159,10,.14);--accent:#0a84ff;--accent-bg:rgba(10,132,255,.18);
--side:232px;--r:12px;--r2:10px;--nav:52px;
--sans:-apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Segoe UI Variable Text","Segoe UI","Microsoft YaHei UI","Microsoft YaHei","Noto Sans SC",system-ui,sans-serif;
--mono:ui-monospace,"SF Mono","Cascadia Mono",Consolas,monospace}
*{box-sizing:border-box}
[hidden]{display:none!important}
html{background:var(--bg)}
@media (prefers-reduced-motion:no-preference){html{scroll-behavior:smooth}}
body{margin:0;color:var(--text);font:15px/1.5 var(--sans);font-variant-numeric:tabular-nums;-webkit-text-size-adjust:100%;-webkit-font-smoothing:antialiased}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
:focus-visible{outline:3px solid rgba(10,132,255,.7);outline-offset:2px;border-radius:6px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.wrap{display:block;max-width:1200px;margin:0 auto;padding:28px 32px 72px}
.top{display:flex;justify-content:space-between;align-items:flex-end;gap:6px 24px;flex-wrap:wrap}
h1{margin:0;font-size:34px;line-height:1.15;font-weight:700;word-break:keep-all}
.top p{margin:6px 0 0;color:var(--text2);font-size:15px}
.top .meta{color:var(--text3);font-size:13px}
.top .meta a{display:inline-block;padding:4px 0}
section{margin-top:40px}
h2{margin:0 0 12px;font-size:22px;line-height:1.25;font-weight:700;display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 10px}
h3{margin:0 0 10px;font-size:17px;line-height:1.3;font-weight:600;display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 10px}
h2 small,h3 small{font-size:14px;font-weight:400;color:var(--text2)}
h2 small{flex-basis:100%;margin-top:2px}
p{margin:0}
.panel{background:var(--panel);border-radius:var(--r)}
.pad{padding:18px 20px}
.up{color:var(--up)}.down{color:var(--down)}.mid{color:var(--mid)}
.muted,.note,.empty{color:var(--text3);font-size:13px}
.note,.muted{margin-top:10px}
.empty{padding:14px 0}
.lead{color:var(--text2);font-size:14px;margin-bottom:12px;max-width:56em}
.history{color:var(--text2);font-size:14px;margin-top:14px;max-width:56em}
.warn{margin-top:16px;padding:12px 16px;background:var(--mid-bg);border-radius:var(--r);color:#ffd48a}
code{font-family:var(--mono);font-size:13px;background:var(--fill2);padding:1px 6px;border-radius:6px}
.hero{display:grid;grid-template-columns:minmax(0,1fr);margin-top:24px;overflow:hidden}
.mood{display:grid;grid-template-columns:auto minmax(0,1fr) auto;grid-template-areas:"k i a" "w d d";align-items:end;gap:2px 36px;padding:20px 22px 20px;border-bottom:1px solid var(--line)}
.mood.up{background:linear-gradient(90deg,var(--up-bg),transparent 75%)}
.mood.down{background:linear-gradient(90deg,var(--down-bg),transparent 75%)}
.mood.mid{background:linear-gradient(90deg,var(--mid-bg),transparent 75%)}
.mood .k{grid-area:k;color:var(--text2);font-size:15px;font-weight:500}
.mood strong{grid-area:w;font-size:48px;font-weight:700;line-height:1.05;letter-spacing:.04em}
.mood.up strong{color:var(--up)}.mood.down strong{color:var(--down)}.mood.mid strong{color:var(--mid)}
.mood dl{grid-area:d;margin:0;display:grid;grid-auto-flow:column;grid-template-rows:auto auto;grid-auto-columns:max-content;gap:2px 36px}
.mood dt{color:var(--text2);font-size:13px;align-self:end}
.mood dt small{display:block;color:var(--text3);font-size:12px}
.mood dd{margin:0;font-size:28px;font-weight:600;line-height:1.15}
.mood a{grid-area:a;justify-self:end;align-self:start;font-size:14px;padding:4px 0}
.mood .idx{grid-area:i;display:flex;flex-wrap:wrap;gap:0 14px;color:var(--text2);font-size:13px}
.idx span{white-space:nowrap}
.idx b{margin-left:4px;font-weight:600}
.kpis{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:1px;background:var(--line)}
.kpi{background:var(--panel);padding:14px 18px 16px;min-width:0}
.kpi .k{display:block;color:var(--text2);font-size:13px}
.kpi b{display:block;font-size:26px;font-weight:600;line-height:1.25;margin-top:2px;white-space:nowrap}
.kpi small{display:block;color:var(--text3);font-size:12.5px;margin-top:2px}
.tbl{overflow-x:auto;background:var(--panel);border-radius:var(--r)}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{padding:10px 14px;text-align:right;white-space:nowrap;border-bottom:1px solid var(--line)}
thead th{color:var(--text3);font-weight:500;font-size:12.5px;padding-top:12px;padding-bottom:8px}
tbody tr:last-child>*{border-bottom:0}
tbody+tbody tr:first-child>*{border-top:1px solid var(--line)}
tbody tr:hover>td{background:rgba(255,255,255,.035)}
th.name,td.name,th.code,td.code,th.ind,td.ind{text-align:left}
th.c,td.c{text-align:center}
td.name{font-weight:600}
td.code{font-family:var(--mono);font-size:13px;color:var(--text3)}
td.ind{color:var(--text2)}
th.tier{text-align:center;vertical-align:top;min-width:68px;border-right:1px solid var(--line);color:var(--text2);font-weight:500;padding-top:14px}
tbody th.tier b{display:block;font-size:24px;line-height:1.1;font-weight:700;color:var(--up)}
tbody th.tier small{display:block;color:var(--text3);font-size:12px;font-weight:400}
tbody th.tier.peak b{color:#fff;background:var(--up);border-radius:999px;padding:2px 10px;margin:0 auto 4px;width:max-content}
tr.first>*{border-top:1px solid var(--line2)}
tbody tr.first:first-child>*{border-top:0}
.more{margin-top:10px;background:var(--fill);border:0;color:var(--accent);border-radius:999px;padding:8px 16px;font:inherit;font-size:14px;font-weight:500;cursor:pointer}
.more:hover{background:rgba(118,118,128,.32)}
.pill{display:inline-block;white-space:nowrap;padding:2px 10px;border-radius:999px;font-size:12.5px;font-weight:600;background:var(--fill2);color:var(--text2)}
.pill.up{background:var(--up-bg);color:var(--up)}.pill.down{background:var(--down-bg);color:var(--down)}.pill.mid{background:var(--mid-bg);color:var(--mid)}
.days{grid-column:1/-1;display:flex;flex-wrap:wrap;align-items:center;gap:10px 18px;padding:12px 20px;border-top:1px solid var(--line)}
.days .k{color:var(--text2);font-size:13px;white-space:nowrap}
.days .k small{display:inline;margin-left:6px;font-size:12px;color:var(--text3)}
.days ol{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px;flex-basis:100%;order:1;margin:0;padding:0;list-style:none}
.days li{display:flex;flex-direction:column;align-items:center;justify-content:space-between;gap:4px 8px;padding:7px 12px;border-radius:var(--r2);background:var(--fill2);font-size:14px;min-width:0}
.days li.now{background:var(--fill);box-shadow:inset 0 0 0 1px var(--line2)}
.days .d{color:var(--text2);white-space:nowrap}
.days .d small{margin-left:4px;color:var(--text3)}
.days .n{font-weight:600;white-space:nowrap}
.days a{margin-left:auto;font-size:14px;white-space:nowrap;padding:4px 2px}
.trend th,.trend td{text-align:center;padding:9px 12px}
.trend tbody th{text-align:left;color:var(--text2);font-weight:400;font-size:13px;width:96px}
.trend thead th small{display:block;font-size:12px;color:var(--text3);font-weight:400}
.trend thead th:last-child,.trend td:last-child{background:rgba(255,255,255,.04)}
.two{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1.3fr);gap:20px 32px}
.hot{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.hot li{display:grid;grid-template-columns:auto auto 1fr;gap:4px 10px;align-items:baseline;padding:10px 14px;background:var(--fill2);border-radius:var(--r2)}
.hot .n{color:var(--up);font-weight:600}
.hot .names{color:var(--text2);font-size:14px}
.t5{margin-top:16px}
.t5 ol{list-style:none;margin:0;padding:0;display:grid;gap:8px}
.t5 li{display:grid;grid-template-columns:minmax(9em,15em) auto minmax(0,1fr);grid-template-areas:"t s w" "m s w";align-items:center;gap:2px 20px;padding:10px 14px;background:var(--fill2);border-radius:var(--r2)}
.t5 .t{grid-area:t;font-weight:600}
.t5 .t .n{margin-left:8px;color:var(--up);white-space:nowrap}
.t5 .meta{grid-area:m;align-self:start;color:var(--text3);font-size:12.5px}
.t5 .spark{grid-area:s}
.t5 .names{grid-area:w;color:var(--text2);font-size:14px}
.t5 .names small{margin-left:2px;color:var(--up);font-size:12.5px}
.flows{display:grid;grid-template-columns:1fr 1fr;gap:20px}
.flow{list-style:none;margin:0;padding:0;display:grid;gap:9px}
.flow li{display:grid;grid-template-columns:6em minmax(0,1fr) 4.8em;gap:10px;align-items:center;font-size:14px}
.flow li>span:first-child{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--text2)}
.flow li>:last-child{text-align:right;font-weight:600}
.bar{height:6px;background:var(--fill2);border-radius:3px;overflow:hidden}
.bar i{display:block;height:100%;border-radius:3px;background:var(--text3)}
.bar i.up{background:var(--up)}.bar i.down{background:var(--down)}
.list+.list{margin-top:24px}
.rules>p:first-child{color:var(--text2)}
.rules ul,.hints ul{margin:0;padding:0;list-style:none;display:grid;gap:8px}
.rules li{padding:12px 16px;background:var(--fill2);border-radius:var(--r2)}
.rules li b{display:block;font-weight:600}
th.why,td.why{text-align:left;white-space:normal;min-width:9em;max-width:15em}
td.why{color:var(--text2);font-size:13px;line-height:1.45}
td.why span{white-space:nowrap}
.tag{display:inline-block;padding:2px 8px;border-radius:6px;background:var(--fill);color:var(--text);font-size:12.5px;white-space:nowrap}
td.trig small{color:var(--text3);font-size:12.5px}
.auction .tbl{box-shadow:inset 0 0 0 1px rgba(255,159,10,.45)}
.auction h2::before{content:"";width:8px;height:8px;border-radius:50%;background:var(--mid);align-self:center}
.hints{margin-top:14px}
.hints li{color:var(--text2);font-size:14px}
.hints li b{color:var(--text)}
footer{margin-top:48px;padding-top:18px;border-top:1px solid var(--line);color:var(--text3);font-size:13px}
footer h2{font-size:15px;color:var(--text2)}
footer ul{margin:0;padding-left:18px;display:grid;gap:6px}
.site{position:sticky;top:0;z-index:5;background:rgba(22,22,23,.78);-webkit-backdrop-filter:saturate(180%) blur(20px);backdrop-filter:saturate(180%) blur(20px);border-bottom:1px solid var(--line)}
.site-in{position:relative;max-width:1200px;height:var(--nav);margin:0 auto;padding:0 32px;display:flex;align-items:center;gap:14px}
.brand{flex:none;margin:0;font-size:15px;font-weight:600;white-space:nowrap}
.side-h{display:none}
.views{display:flex;min-width:0;overflow-x:auto;scrollbar-width:none;background:var(--fill);border-radius:9px;padding:2px;gap:2px}
.views a{flex:none;display:flex;align-items:center;padding:5px 14px;border-radius:7px;color:var(--text);font-size:13.5px;font-weight:500}
.views a:hover{text-decoration:none;background:rgba(255,255,255,.06)}
.views a[aria-current=page]{background:var(--sel);font-weight:600;box-shadow:0 1px 3px rgba(0,0,0,.35)}
.toc-btn{flex:none;margin-left:auto;font:inherit;font-size:14px;color:var(--accent);background:none;border:0;border-radius:8px;padding:8px 4px;cursor:pointer}
.toc-btn::after{content:"";display:inline-block;width:6px;height:6px;margin-left:8px;border:solid currentColor;border-width:0 1.5px 1.5px 0;transform:translateY(-3px) rotate(45deg)}
.open .toc-btn::after{transform:translateY(1px) rotate(225deg)}
.side-toc{display:none;position:absolute;top:calc(100% + 8px);right:16px;width:min(300px,calc(100vw - 24px));max-height:calc(100dvh - 72px);overflow-y:auto;padding:6px;background:rgba(44,44,46,.94);-webkit-backdrop-filter:blur(20px);backdrop-filter:blur(20px);border-radius:14px;box-shadow:0 16px 48px rgba(0,0,0,.55)}
.open .side-toc{display:block}
.side-toc a{display:block;padding:9px 12px;border-radius:9px;color:var(--text);font-size:15px;line-height:1.35}
.side-toc a:hover{background:var(--fill2);text-decoration:none}
.side-toc a[aria-current=location]{background:var(--fill);font-weight:600}
main [id]{scroll-margin-top:64px}
@media (min-width:1240px){
body{padding-left:var(--side)}
.site{position:fixed;top:0;bottom:0;left:0;width:var(--side);overflow-y:auto;scrollbar-width:thin;background:#111113;border:0;border-right:1px solid var(--line);-webkit-backdrop-filter:none;backdrop-filter:none}
.site-in{display:block;height:auto;max-width:none;padding:24px 12px 28px}
.brand{margin:0 10px 20px;font-size:15px}
.side-h{display:block;margin:0 10px 6px;color:var(--text3);font-size:12px;font-weight:600}
.views{display:grid;gap:2px;overflow:visible;background:none;padding:0;border-radius:0}
.views a{padding:7px 10px;border-radius:8px;font-size:14px;color:var(--text2)}
.views a[aria-current=page]{background:var(--fill);color:var(--text);box-shadow:none}
.toc-btn{display:none}
.side-toc{display:block;position:static;width:auto;max-height:none;overflow:visible;margin-top:24px;padding:0;background:none;border-radius:0;box-shadow:none;-webkit-backdrop-filter:none;backdrop-filter:none}
.side-toc a{padding:6px 10px;border-radius:8px;color:var(--text3);font-size:13.5px}
.side-toc a[aria-current=location]{background:var(--fill2);color:var(--text);font-weight:600}
main [id]{scroll-margin-top:24px}}
.embed .local{display:none}
.gray{color:var(--text2)}
.lt{display:flex;flex-wrap:wrap;align-items:center;gap:12px 16px;margin-bottom:16px}
.tabs{display:inline-flex;gap:2px;padding:2px;background:var(--fill);border-radius:10px;max-width:100%;overflow-x:auto;scrollbar-width:none}
.tabs button{flex:none;font:inherit;font-size:14px;font-weight:500;color:var(--text);background:none;border:0;border-radius:8px;padding:6px 14px;cursor:pointer}
.tabs button b{color:var(--text2);margin-left:6px;font-weight:500}
.tabs button[aria-selected=true]{background:var(--sel);box-shadow:0 1px 3px rgba(0,0,0,.35)}
.tabs button[aria-selected=true] b{color:var(--text)}
.filters{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.filters select,.filters input{font:inherit;font-size:14px;color:var(--text);background:var(--fill);border:0;border-radius:10px;padding:8px 12px}
.filters select{max-width:14em}
.filters input{width:12em}
.filters input::placeholder{color:var(--text3)}
.filters .more{margin:0}
.cnt{color:var(--text3);font-size:13px;flex-basis:100%}
.cnt:empty{display:none}
table.sortable thead th{padding:0}
table.sortable thead button{all:unset;box-sizing:border-box;display:block;width:100%;padding:12px 14px 8px;cursor:pointer;text-align:inherit}
table.sortable thead button:focus-visible{outline:3px solid rgba(10,132,255,.7);outline-offset:-3px}
table.sortable th[aria-sort=descending] button::after{content:" ↓";color:var(--accent)}
table.sortable th[aria-sort=ascending] button::after{content:" ↑";color:var(--accent)}
tr.pick{cursor:pointer}
tr.pick:hover>td,tr.pick:hover>th:not(.tier){background:rgba(10,132,255,.08)}
.fate table{min-width:640px}
.fate tbody th.name{text-align:left;font-weight:600;color:var(--text)}
.fate tbody th small,.fate td small,.ind5 th small{display:block;color:var(--text3);font-size:12px;font-weight:400}
.fate td.ind{width:28%;min-width:150px}
.stack{display:flex;height:8px;border-radius:4px;overflow:hidden;background:var(--fill2)}
.stack i{display:block;height:100%}
.stack i.up{background:var(--up)}.stack i.mid{background:var(--mid)}.stack i.down{background:var(--down)}
.stack i.gray{background:#636366}.stack i.na{background:#3a3a3c}
.pill.gray{color:var(--text2)}.pill.na{color:var(--text3)}
.fate-det{margin-top:12px}
.fate-det summary{cursor:pointer;color:var(--accent);font-size:14px;padding:6px 0;width:max-content}
.fgrp{margin-top:14px}
.fgrp h4{margin:0 0 8px;font-size:14px;font-weight:600;color:var(--text2)}
.fgrp p{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:0 0 8px}
.fgrp .pill{min-width:5.5em;text-align:center}
.chip{font:inherit;font-size:13.5px;color:var(--text);background:var(--fill2);border:0;border-radius:8px;padding:5px 10px;cursor:pointer;display:inline-flex;gap:6px;align-items:baseline}
.chip:hover{background:var(--fill)}
.chip small{color:var(--text3)}
.ind5{margin-top:24px}
.ind5>summary{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 10px;padding:4px 0;font-size:17px;line-height:1.3;font-weight:600;cursor:pointer;list-style:none}
.ind5>summary::-webkit-details-marker{display:none}
.ind5>summary::before{content:"";align-self:center;width:7px;height:7px;margin:0 2px;border-right:2px solid var(--accent);border-bottom:2px solid var(--accent);transform:rotate(-45deg)}
.ind5[open]>summary{margin-bottom:10px}
.ind5[open]>summary::before{transform:rotate(45deg)}
.ind5>summary small{font-size:14px;font-weight:400;color:var(--text2)}
.ind5 td.ind{min-width:170px}
.spark{display:inline-flex;align-items:flex-end;gap:4px;height:38px;vertical-align:middle}
.spark i{position:relative;display:block;width:22px;background:rgba(255,69,58,.32);border-radius:4px 4px 1px 1px}
.spark i.now{background:var(--up)}
.spark i.none{height:2px;background:var(--fill)}
.spark i.miss{height:22px;background:none;outline:1px dashed var(--text3);outline-offset:-1px}
.spark em{position:absolute;bottom:100%;left:0;right:0;text-align:center;font-style:normal;font-size:11px;color:var(--text3);line-height:1.2}
.spark i.now em{color:var(--text);font-weight:600}
dialog.card{padding:0;border:0;border-radius:16px;background:#1c1c1e;color:var(--text);width:min(760px,calc(100vw - 32px));max-height:calc(100dvh - 32px);box-shadow:0 0 0 1px rgba(255,255,255,.08),0 24px 80px rgba(0,0,0,.7)}
dialog.card::backdrop{background:rgba(0,0,0,.55);-webkit-backdrop-filter:blur(6px);backdrop-filter:blur(6px)}
.card-in{padding:18px 20px 16px}
.card-top{display:flex;justify-content:space-between;gap:12px;align-items:flex-start}
.card-top h2{margin:0;font-size:22px}
.card-top h2 small{flex-basis:auto;margin:0;font-size:13px;color:var(--text3);font-weight:400;font-family:var(--mono)}
.card-tags{display:flex;gap:6px;flex-wrap:wrap;margin-top:6px}
.x{font:inherit;font-size:17px;line-height:1;width:30px;height:30px;display:grid;place-items:center;flex:none;background:var(--fill);border:0;color:var(--text2);cursor:pointer;border-radius:50%}
.x:hover{color:var(--text);background:rgba(118,118,128,.36)}
.card-chart{margin-top:12px}
.card-chart svg{display:block;width:100%;height:auto;touch-action:pan-y}
.card-chart line.up,.card-chart rect.up{stroke:var(--up);fill:var(--up)}
.card-chart line.down,.card-chart rect.down{stroke:var(--down);fill:var(--down)}
.card-chart line.flat,.card-chart rect.flat{stroke:var(--text3);fill:var(--text3)}
.card-chart rect.hollow{fill:#1c1c1e}
.card-chart rect.vol{opacity:.5;stroke:none}
.card-chart rect.vol.hollow{fill:var(--up)}
.card-chart polyline{fill:none;stroke-width:1.3}
.l5{stroke:#f5f5f7;background:#f5f5f7}.l10{stroke:#ffd60a;background:#ffd60a}.l20{stroke:#64d2ff;background:#64d2ff}
.card-chart circle.zt{fill:var(--up);stroke:#1c1c1e;stroke-width:1}
.card-chart .ax{fill:var(--text3);font-size:11px}
.card-chart .ax.d{text-anchor:middle}
.card-chart .grid{stroke:rgba(84,84,88,.45)}
.card-chart .cross{stroke:var(--text3);stroke-dasharray:3 3}
.card-tip{min-height:1.6em;margin-top:6px;color:var(--text2);font-size:13px}
.legend{color:var(--text3);font-size:12.5px;margin-top:2px}
.legend i{display:inline-block;width:12px;height:3px;border-radius:2px;vertical-align:middle;margin:0 4px 0 10px}
.legend i:first-child{margin-left:0}
.legend i.up{background:var(--up);height:8px}.legend i.down{background:var(--down);height:8px}.legend i.m{background:var(--mid);height:6px}
.chips{list-style:none;margin:12px 0 0;padding:0;display:flex;flex-wrap:wrap;gap:6px}
.chips li{background:var(--fill2);border-radius:999px;padding:3px 10px;font-size:13px;color:var(--text2)}
.chips li.up{color:var(--up)}.chips li.down{color:var(--down)}
.facts{display:grid;grid-template-columns:repeat(auto-fill,minmax(128px,1fr));gap:8px;margin:14px 0 0}
.facts div{background:var(--fill2);border-radius:10px;padding:8px 12px}
.facts dt{color:var(--text3);font-size:12px}
.facts dd{margin:0;font-weight:600;font-size:14.5px}
.card-nav{display:flex;justify-content:space-between;align-items:center;margin-top:14px;color:var(--text3);font-size:13px}
.card-nav .more{margin:0}
.st{display:inline-block;padding:2px 10px;border-radius:999px;font-size:12.5px;font-weight:600;background:var(--fill2)}
.st.ok{color:var(--down);background:var(--down-bg)}.st.skip{color:var(--text2)}
.st.err{color:var(--mid);background:var(--mid-bg)}.st.none{color:var(--text3);font-weight:400}
.status-t td.name small{display:block;color:var(--text3);font-size:12px;font-weight:400}
.status-t td.msg{white-space:normal;min-width:16em;font-size:13px}
.hchart{overflow-x:auto}
.hchart svg{display:block;width:100%;height:auto}
.hchart line{stroke:var(--line2)}
.hchart rect.up{fill:var(--up)}.hchart rect.down{fill:var(--down)}
.hchart rect.m{fill:var(--text3)}.hchart rect.m.up{fill:var(--up)}.hchart rect.m.down{fill:var(--down)}.hchart rect.m.mid{fill:var(--mid)}
.hchart text{fill:var(--text3);font-size:8px;text-anchor:middle}
.hist{margin-top:14px}
.warn+.warn{margin-top:8px}
.warn.plist{list-style:none;font-size:14px}.plist li+li{margin-top:4px}
.verdict{padding:16px 20px;border-bottom:1px solid var(--line);color:var(--text);font-size:15px;font-weight:500}
.kpi b small.of{display:inline;font-size:15px;font-weight:500;color:var(--text3);margin:0}
.pplot{position:relative;height:260px}
.pplot svg{display:block;width:100%;height:100%;overflow:visible}
.pplot.short{height:140px}
.pplot svg *{vector-effect:non-scaling-stroke}
.pchart .base{stroke:var(--line2);stroke-dasharray:4 4}
.pplot .ya{position:absolute;left:0;transform:translateY(-50%);padding:0 6px;border-radius:6px;background:rgba(28,28,30,.85);color:var(--text3);font-size:12px}
.pplot .ya.t{transform:none}.pplot .ya.b{transform:translateY(-100%)}
.pchart .xa{display:flex;justify-content:space-between;color:var(--text3);font-size:12px;margin:6px 0 4px}
.pchart .xa.one{justify-content:center}
.pchart polyline{fill:none;stroke-width:2;stroke-linejoin:round}
.pchart .band{fill:rgba(142,142,147,.2)}
.pchart polyline.agent{stroke:var(--accent);stroke-width:2.5}
.pchart polyline.mirror{stroke:#bf5af2;stroke-dasharray:6 4}
.pchart polyline.p50{stroke:var(--text3);stroke-dasharray:2 3}
.pchart polyline.hs300{stroke:#ffd60a;stroke-width:1.5}
.legend i.agent{background:var(--accent)}.legend i.mirror{background:#bf5af2}.legend i.p50{background:var(--text3)}
.legend i.band{background:rgba(142,142,147,.35);height:8px}.legend i.hs300{background:#ffd60a}
.ptrades td.name small,.ptrades td.sell small,.ptrades td.ind small{display:block;color:var(--text3);font-size:12px;font-weight:400}
.ptrades td.why{text-align:left;white-space:normal;min-width:14em;max-width:26em;color:var(--text2);font-size:13px}
.ptrades td.why small{display:block;color:var(--mid);margin-top:2px}
.ptrades th.why{text-align:left}
.prules{margin:0;padding:14px 20px 14px 36px;background:var(--panel);border-radius:var(--r);color:var(--text2);font-size:14px;line-height:1.6}
.prules li+li{margin-top:6px}
.hist td.name small{margin-left:4px;color:var(--text3)}
.doc{max-width:100%}
.doc h2{margin-top:32px}
.doc h3{margin-top:20px}
.doc>p,.doc>ul{color:var(--text2);font-size:15px;max-width:44em;margin:10px 0;line-height:1.6}
.doc ul{padding-left:20px}
.doc li+li{margin-top:4px}
.doc .tbl{margin:12px 0}
.doc td.name,.doc th.name{white-space:normal;min-width:7em;max-width:22em}
@media (max-width:759px){.brand{display:none}}
@media (max-width:1000px){.two{grid-template-columns:1fr}}
@media (max-width:640px){
body{font-size:16px}
.site-in{padding:0 12px;gap:8px;--nav:50px}
.views a{padding:5px 10px;font-size:13px}
.side-toc{right:8px}
.wrap{padding:20px 16px 56px}
.pplot{height:200px}
h1{font-size:28px}
.top p{font-size:14px}
section{margin-top:32px}
h2{font-size:20px}
.mood{grid-template-columns:auto minmax(0,1fr);grid-template-areas:"k a" "i i" "w w" "d d";padding:16px 16px 16px;gap:2px 12px}
.mood .idx{margin-top:2px}
.mood strong{font-size:44px;margin:2px 0 10px}
.mood dl{grid-auto-flow:row;grid-template-rows:none;grid-template-columns:minmax(0,1fr) auto;align-items:baseline;gap:10px 16px}
.mood dt{align-self:baseline;font-size:14px}
.mood dd{font-size:24px;text-align:right}
.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}
.kpi{padding:12px 16px}
.kpi b{font-size:22px}
.flows{grid-template-columns:1fr}
.t5 li{grid-template-columns:minmax(0,1fr) auto;grid-template-areas:"t s" "m m" "w w";gap:4px 12px;padding:10px 12px}
.days{padding:12px 12px}.days ol{gap:4px}.days li{padding:6px 2px;font-size:13px}.days .d small{display:none}
.trend th,.trend td{padding:7px 4px;font-size:13px}.trend tbody th{white-space:normal;word-break:keep-all;width:4em;padding-left:12px}
th,td{padding:9px 10px}
td.name,th.name{position:sticky;left:0;z-index:1;background:var(--panel)}
.filters{width:100%}.filters label{flex:1 1 40%}
.filters select,.filters input{width:100%;max-width:none;font-size:16px}
.card-in{padding:12px 16px 14px}.card-chart .ax{font-size:17px}
dialog.card{width:100%;max-width:none;margin:auto 0 0;border-radius:16px 16px 0 0;max-height:92dvh}
.card-in::before{content:"";display:block;width:36px;height:5px;border-radius:3px;background:rgba(235,235,245,.3);margin:0 auto 10px}
.list .tbl-rows{overflow:visible;background:none;border-radius:0}
.list table.sortable{display:block}
.list table.sortable thead{display:block}
.list table.sortable thead tr{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;margin:0 -16px;padding:0 16px 10px}
.list table.sortable thead th{display:block;flex:none;border:0;padding:0;position:static;background:none}
.list table.sortable thead button{width:auto;padding:6px 12px;border-radius:999px;background:var(--fill2);color:var(--text2);font-size:13px}
.list table.sortable th[aria-sort=descending] button,.list table.sortable th[aria-sort=ascending] button{background:var(--accent-bg);color:var(--accent)}
.list table.sortable tbody{display:block;background:var(--panel);border-radius:var(--r);overflow:hidden}
.list table.sortable tbody tr{display:grid;grid-template-columns:auto auto auto minmax(0,1fr) auto;grid-template-areas:"n n n n m1" "c l i . m2";align-items:baseline;row-gap:1px;padding:11px 16px;border-bottom:1px solid var(--line)}
.list table.sortable tbody tr:last-child{border-bottom:0}
.list table.sortable tbody tr:active{background:var(--fill2)}
.list table.sortable td{display:none;padding:0;border:0;background:none!important;position:static;white-space:nowrap}
.list table.sortable td[data-k=name]{display:block;grid-area:n;font-size:17px;font-weight:600;overflow:hidden;text-overflow:ellipsis}
.list table.sortable td[data-k=code]{display:block;grid-area:c;font-size:13px}
.list table.sortable td[data-k=lists]{display:block;grid-area:l;font-size:13px;color:var(--text2)}
.list table.sortable td[data-k=industry]{display:block;grid-area:i;font-size:13px;color:var(--text3);overflow:hidden;text-overflow:ellipsis;max-width:7.5em}
.list table.sortable td[data-k=lists]::before,.list table.sortable td[data-k=industry]::before{content:"·";margin:0 6px;color:var(--text3)}
.list table.sortable td[data-m="1"]{display:block;grid-area:m1;justify-self:end;font-size:17px;font-weight:600;text-align:right;padding-left:12px}
.list table.sortable td[data-m="2"]{display:block;grid-area:m2;justify-self:end;font-size:13px;text-align:right;padding-left:12px}
.list table.sortable td[data-m="2"]:not(.up):not(.down){color:var(--text2)}
.list table.sortable td[data-m][data-l]::before{content:attr(data-l) " ";font-size:12px;font-weight:400;color:var(--text3)}
.list table.sortable td[data-k=boards]::after{content:" 板"}
.list table.sortable td[data-m] small{font-size:12px;color:var(--text3)}
.tabs button{padding:6px 9px}
.tabs button b{margin-left:4px}
}
"""

# 系统设成浅色时用：上面的深色是默认，这里只换颜色，连同上面写死的几处深色值
LIGHT_CSS = """
@media (prefers-color-scheme:light){
:root{color-scheme:light;--bg:#f2f2f7;--panel:#fff;--panel2:#f2f2f7;--panel3:#e5e5ea;
--line:rgba(60,60,67,.16);--line2:rgba(60,60,67,.3);
--text:#1d1d1f;--text2:#515156;--text3:#6a6a6f;
--fill:rgba(118,118,128,.12);--fill2:rgba(118,118,128,.08);--sel:#fff;
--up:#d70015;--up-bg:rgba(215,0,21,.08);--down:#1a7f37;--down-bg:rgba(26,127,55,.08);
--mid:#9c5b00;--mid-bg:rgba(156,91,0,.1);--accent:#0066cc;--accent-bg:rgba(0,102,204,.1)}
:focus-visible,table.sortable thead button:focus-visible{outline-color:rgba(0,102,204,.55)}
.warn{color:#6b3500}
.site{background:rgba(249,249,250,.82)}
.views a:hover{background:rgba(0,0,0,.04)}
.views a[aria-current=page],.tabs button[aria-selected=true]{box-shadow:0 1px 2px rgba(0,0,0,.1),0 0 0 .5px rgba(0,0,0,.05)}
.more:hover,.x:hover{background:rgba(118,118,128,.2)}
tbody tr:hover>td{background:rgba(0,0,0,.025)}
tr.pick:hover>td,tr.pick:hover>th:not(.tier){background:rgba(0,102,204,.06)}
.trend thead th:last-child,.trend td:last-child{background:rgba(0,0,0,.03)}
.side-toc{background:rgba(255,255,255,.94);box-shadow:0 0 0 .5px rgba(0,0,0,.08),0 12px 36px rgba(0,0,0,.16)}
.auction .tbl{box-shadow:inset 0 0 0 1px rgba(156,91,0,.4)}
.stack i.gray{background:#aeaeb2}.stack i.na{background:#d1d1d6}
.spark i{background:rgba(215,0,21,.22)}
dialog.card{background:var(--panel);box-shadow:0 0 0 .5px rgba(0,0,0,.08),0 24px 80px rgba(0,0,0,.22)}
dialog.card::backdrop{background:rgba(0,0,0,.25)}
.card-in::before{background:rgba(60,60,67,.3)}
.card-chart rect.hollow{fill:var(--panel)}
.card-chart circle.zt{stroke:var(--panel)}
.card-chart .grid{stroke:rgba(60,60,67,.12)}
.l5{stroke:#1d1d1f;background:#1d1d1f}.l10{stroke:#a66f00;background:#a66f00}.l20{stroke:#0071a4;background:#0071a4}
.pplot .ya{background:rgba(255,255,255,.88)}
.pchart polyline.mirror{stroke:#8944ab}.pchart polyline.hs300{stroke:#8f6f00}
.legend i.mirror{background:#8944ab}.legend i.hs300{background:#8f6f00}}
@media (prefers-color-scheme:light) and (min-width:1240px){
.site{background:#ebebf0}
.views a[aria-current=page]{box-shadow:none}
.side-toc{background:none;box-shadow:none}}
"""

# 手机上栏目放到屏幕底部的标签栏（图标在上、字在下），顶上一条只剩名字和「本页」。
# 手机上顶栏不用毛玻璃：父元素带 backdrop-filter 时，里面 position:fixed 的标签栏会跟着顶栏定位，贴不到屏幕底部。
# iPhone 上左右的刘海、底部的横条用 env(safe-area-inset-*) 让开（要配合 VIEWPORT 里的 viewport-fit=cover）。
TABBAR_CSS = """
.wrap{padding-left:max(32px,env(safe-area-inset-left,0px));padding-right:max(32px,env(safe-area-inset-right,0px))}
@media (max-width:1239px){.site-in{padding-left:max(32px,env(safe-area-inset-left,0px));padding-right:max(32px,env(safe-area-inset-right,0px))}}
@media (max-width:640px){
:root{--tab:50px}
body{padding-bottom:calc(var(--tab) + env(safe-area-inset-bottom,0px))}
.wrap{padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(16px,env(safe-area-inset-right,0px))}
.site{-webkit-backdrop-filter:none;backdrop-filter:none;background:rgba(0,0,0,.92)}
.site-in{padding-left:max(16px,env(safe-area-inset-left,0px));padding-right:max(12px,env(safe-area-inset-right,0px))}
.brand{display:block}
.views{position:fixed;left:0;right:0;bottom:0;display:grid;grid-auto-flow:column;grid-auto-columns:minmax(0,1fr);gap:0;overflow:visible;
padding:0 env(safe-area-inset-right,0px) env(safe-area-inset-bottom,0px) env(safe-area-inset-left,0px);border-radius:0;
background:rgba(22,22,23,.82);-webkit-backdrop-filter:saturate(180%) blur(20px);backdrop-filter:saturate(180%) blur(20px);border-top:1px solid var(--line)}
.views a{flex-direction:column;justify-content:center;gap:3px;height:var(--tab);padding:0;border-radius:0;color:var(--text2);
font-size:11px;font-weight:500;line-height:1.1;-webkit-tap-highlight-color:transparent}
.views a::before{content:"";width:24px;height:24px;background:currentColor;-webkit-mask:var(--ico) center/contain no-repeat;mask:var(--ico) center/contain no-repeat}
.views a:hover{background:none;text-decoration:none}
.views a[aria-current=page]{background:none;box-shadow:none;color:var(--accent);font-weight:600}
.side-toc{max-height:calc(100dvh - 64px - var(--tab) - env(safe-area-inset-bottom,0px))}
.card-in{padding-bottom:calc(14px + env(safe-area-inset-bottom,0px))}}
@media (max-width:640px) and (prefers-color-scheme:light){
.site{background:rgba(242,242,247,.94)}
.views{background:rgba(249,249,250,.86)}}
@media (min-width:1240px){
.views a{gap:10px}
.views a::before{content:"";flex:none;width:18px;height:18px;background:var(--accent);-webkit-mask:var(--ico) center/contain no-repeat;mask:var(--ico) center/contain no-repeat}}
"""

# 栏目图标（手机标签栏、宽屏侧栏）：24×24 的 SVG 只当遮罩，颜色跟着文字或强调色。PAGES 加栏目时这里也要加
NAV_ICONS = {
    '复盘': "<path fill-rule='evenodd' d='M7.5 2.5h9A2.5 2.5 0 0 1 19 5v14a2.5 2.5 0 0 1-2.5 2.5h-9A2.5 2.5 0 0 1 5 19V5a2.5 2.5 0 0 1 2.5-2.5z"
            "M8.5 7.2h7v1.7h-7zm0 4h7v1.7h-7zm0 4h4.5v1.7H8.5z'/>",
    '盘中': "<g fill='none' stroke='black' stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'>"
            "<path d='M3.5 3.5v17h17'/><path d='M7.5 15.5l3.8-4.3 3 2.6 5.2-5.8M16 8h3.5v3.5'/></g>",
    '历史': "<mask id='m'><rect width='24' height='24' fill='white'/><path d='M12 6.8V12l3.6 2.2' fill='none' stroke='black' "
            "stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'/></mask><circle cx='12' cy='12' r='9.8' mask='url(#m)'/>",
    '体检': "<mask id='m'><rect width='24' height='24' fill='white'/><path d='M7.6 12.4l3 3 5.8-6.4' fill='none' stroke='black' "
            "stroke-width='2.2' stroke-linecap='round' stroke-linejoin='round'/></mask><circle cx='12' cy='12' r='9.8' mask='url(#m)'/>",
    '规则': "<path d='M3 5.2c2.9-1.4 5.9-1.3 8.1.5v14.1c-2.3-1.5-5.2-1.6-8.1-.5zM21 5.2c-2.9-1.4-5.9-1.3-8.1.5v14.1c2.3-1.5 5.2-1.6 8.1-.5z'/>",
    '模拟': "<path fill-rule='evenodd' d='M3.5 6h17a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-17a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2z"
            "M12 9.2a2.8 2.8 0 1 0 0 5.6 2.8 2.8 0 0 0 0-5.6zM5.5 11a1 1 0 1 0 0 2 1 1 0 0 0 0-2zm13 0a1 1 0 1 0 0 2 1 1 0 0 0 0-2z'/>",
}
_SVG = "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'>{}</svg>"
CSS += LIGHT_CSS + TABBAR_CSS + ''.join(
    f'.views a[data-v="{name}"]{{--ico:url("data:image/svg+xml,{quote(_SVG.format(body))}")}}\n' for name, body in NAV_ICONS.items())
