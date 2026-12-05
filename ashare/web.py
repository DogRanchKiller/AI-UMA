"""生成给人看的网页：和 Markdown 同一份内容，深色，一个自带样式的 HTML 文件。

双击 复盘/最新.html 就能用浏览器打开，不用开服务，也不联网。颜色按 A 股习惯红涨绿跌。
9:26 竞价那次把今早的表插在 AUCTION_SLOT 的位置（见 daily.auction）。
"""
from __future__ import annotations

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
ALIGN = {'name': 'name', 'code': 'code', 'industry': 'ind', 'first_seal': 'c'}   # 其余列是数字，右对齐


def _e(v) -> str:
    return escape(str(v))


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
    if am is None or pm is None or pd.isna(am) or pd.isna(pm):
        return '—'
    return f'{_signed(am, report._yi)} / {_signed(pm, report._yi)}'


def _head(cols) -> str:
    return ''.join(f'<th scope="col" class="{ALIGN.get(key, "")}">{_e(title)}</th>' for title, key, _ in cols)


def _cells(r, cols) -> str:
    out = []
    for _, key, fn in cols:
        if not key:
            out.append(f'<td>{_flow(r)}</td>')
            continue
        cls = _sign(r[key]) if key in SIGNED else ALIGN.get(key, '')
        out.append(f'<td class="{cls}">{_e(fn(r))}</td>' if cls else f'<td>{_e(fn(r))}</td>')
    return ''.join(out)


def _frame(head: str, shown: str, rest: str = '', n_rest: int = 0, tid: str = '') -> str:
    """一张表；超过 report.SHOW 行的部分先收起，点按钮展开。"""
    more = button = ''
    if n_rest:
        label = f'展开其余 {n_rest} 只'
        more = f'<tbody id="{tid}" hidden>{rest}</tbody>'
        button = (f'<button type="button" class="more" data-more="{tid}" data-label="{label}" '
                  f'aria-controls="{tid}" aria-expanded="false">{label}</button>')
    return f'<div class="tbl"><table><thead><tr>{head}</tr></thead><tbody>{shown}</tbody>{more}</table></div>{button}'


def _table(df: pd.DataFrame, cols, tid: str) -> str:
    rows = [f'<tr>{_cells(r, cols)}</tr>' for _, r in df.iterrows()]
    show = report.SHOW
    return _frame(_head(cols), ''.join(rows[:show]), ''.join(rows[show:]), len(rows[show:]), tid)


def _section(sid: str, title: str, body: str, note: str = '') -> str:
    if not body:
        return ''
    small = f'<small>{note}</small>' if note else ''
    return f'<section id="{sid}"><h2>{_e(title)}{small}</h2>{body}</section>'


def _header(title: str, generated: datetime) -> str:
    return (f'<header class="top"><div><h1>{_e(title)}</h1>'
            '<p>只整理行情、缩小范围，不替你下单，也不预测涨跌</p></div>'
            f'<p class="meta">生成于 {generated:%m-%d %H:%M} · <a href="盘中.html">盘中</a></p></header>')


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
    if s.get('net_main') is not None:
        net = _signed(s['net_main'], lambda v: f'{v:+.0f}亿')
        split = (f"上午 {s['net_am']:+.0f} 亿，下午 {s['net_pm']:+.0f} 亿" if s.get('net_am') is not None
                 else '上午 / 下午要 11:35 那次运行成功才有')
    else:
        net, split = '—', '这天没有资金数据'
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
    rows = [(int(r['boards']), _cells(r, report.FIRST_COLS)) for _, r in df.iterrows()]
    shown, rest = rows[:report.SHOW], rows[report.SHOW:]

    def tiers(part, continued=False):
        out = []
        for b, group in groupby(part, key=lambda x: x[0]):
            group = list(group)
            note = '续' if continued else f'{counts[b]} 家'
            cls = 'tier peak' if b == top else 'tier'
            for i, (_, cells) in enumerate(group):
                lead = f'<th scope="rowgroup" rowspan="{len(group)}" class="{cls}"><b>{b}</b>板<small>{note}</small></th>'
                out.append(f'<tr class="first">{lead}{cells}</tr>' if i == 0 else f'<tr>{cells}</tr>')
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


def _lists(lists: dict) -> str:
    jump = ''.join(f'<a href="#l-{key}">{name}<b>{len(lists[key])}</b></a>' for key, _, name, _ in report.LISTS)
    out = [f'<nav class="jump" aria-label="三张名单">{jump}</nav>']
    for key, cols, name, how in report.LISTS:
        df = lists[key]
        body = _table(df, cols, f'l-{key}-more') if len(df) else '<p class="empty">今天没有。</p>'
        out.append(f'<div class="list" id="l-{key}"><h3>{name}<small>{len(df)} 只 · {how}</small></h3>{body}</div>')
    return ''.join(out)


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
         history: pd.DataFrame | None = None, rule_res: pd.DataFrame | None = None) -> str:
    title = f"{report._day(s['day'])} 主板复盘"
    ladder = lists['ladder']
    tiers = '、'.join(f'{int(b)} 板 {n} 家' for b, n in ladder['boards'].value_counts().sort_index(ascending=False).items())
    body = [_header(title, generated),
            AUCTION_SLOT,
            f'<p class="warn">注意：{_e(s["source"])}。</p>' if s.get('source') else '',
            _hero(s, ladder, trend),
            _section('ladder', '连板梯队', _ladder(ladder), tiers),
            _section('hot', '热点和主力资金', _hot(s)),
            _section('lists', '明天可以看的', _lists(lists), '名单只是把几千只缩到几十只，不是买入理由'),
            _section('trend', '近几个交易日', _trend(trend), '情绪在升温还是退潮'),
            _section('rules', '今天这种情绪下，历史上站得住的做法', _rules(rule_res, s['mood'])),
            _section('track', '这些名单以前怎么样', _track(track_summary, history)),
            _footer(generated)]
    return ('<!doctype html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f'<title>{_e(title)}</title>\n<style>{CSS}</style>\n</head>\n<body>\n<main class="wrap">\n'
            + '\n'.join(b for b in body if b) + f'\n</main>\n<script>{SCRIPT}</script>\n</body>\n</html>\n')


SCRIPT = """
document.addEventListener('click', e => {
  const b = e.target.closest('button[data-more]');
  if (!b) return;
  const t = document.getElementById(b.dataset.more);
  t.hidden = !t.hidden;
  b.setAttribute('aria-expanded', String(!t.hidden));
  b.textContent = t.hidden ? b.dataset.label : '收起';
});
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
@media (max-width:1240px){.days{flex-wrap:wrap}.days .k small{display:inline;margin-left:6px}.days a{margin-left:auto}
.days ol{flex-basis:100%;order:1}.days li{flex-direction:column}}
@media (max-width:1000px){.hero{grid-template-columns:1fr}.kpis{border-left:0;border-top:1px solid var(--line)}.two{grid-template-columns:1fr}}
@media (max-width:640px){.wrap{padding:16px 12px 48px}h1{font-size:19px}.kpis{grid-template-columns:repeat(2,minmax(0,1fr))}
.kpi{padding:12px 14px}.kpi b{font-size:21px}.mood strong{font-size:40px}.flows{grid-template-columns:1fr}
.days{padding:12px 10px}.days ol{gap:4px}.days li{padding:6px 2px;font-size:12.5px}.days .d small{display:none}
.trend th,.trend td{padding:6px 3px;font-size:12.5px}.trend tbody th{white-space:normal;word-break:keep-all;width:4em;padding-left:10px}
th,td{padding:7px 9px}td.name,th.name{position:sticky;left:0;z-index:1;background:var(--panel)}thead th.name{background:var(--panel2)}}
"""
