"""历史摘要、数据链路和运行状态。"""
from __future__ import annotations

from datetime import datetime

from . import report, viz

HISTORY_TOC = (('links', '数据链路'), ('status', '运行状态'), ('days', '每天的情绪'))
STATUS_TASKS = (('auction', '竞价对照', '交易日 9:26'), ('midday', '午间资金', '11:35'),
                ('close', '盘后复盘', '15:40，18:00 补跑'), ('note', '点评', '11:35、15:50'),
                ('online', '线上页推送', '每次更新后'), ('backup', '数据备份', '盘后复盘之后'),
                ('checkup', '体检和规则实验', '手动'),
                ('live', '重出盘中页', '手动'), ('backfill', '补历史复盘', '手动'))
STATUS_TEXT = {'ok': ('完成', 'ok'), 'skip': ('跳过', 'skip'), 'error': ('出错', 'err')}


def _status(status: dict) -> str:
    from .web import _e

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
    from .web import MOOD_CLASS, _e

    if not rows:
        return ''
    w, top, bottom = 22, 120, 70
    peak = max(max(r.get('zt') or 0 for r in rows), max(r.get('dt') or 0 for r in rows), 1)
    width = w * len(rows)
    g = []
    for i, r in enumerate(rows):
        x = i * w + 3
        zt, dt = r.get('zt'), r.get('dt')
        hz, hd = (zt or 0) / peak * (top - 16), (dt or 0) / peak * (bottom - 6)
        mood = MOOD_CLASS.get(r.get('mood'), 'gray')
        # 没取到的那天画虚线空框、写「缺」，和真的 0 家分开（手机上没有悬停提示可看）
        up = (f'<rect class="up" x="{x}" y="{top - hz:.1f}" width="{w - 6}" height="{hz:.1f}" rx="2"/>'
              f'<text x="{x + (w - 6) / 2}" y="{top - hz - 3:.1f}">{zt}</text>' if zt is not None else
              f'<rect class="miss" x="{x}" y="{top - 24}" width="{w - 6}" height="24" rx="2"/>'
              f'<text x="{x + (w - 6) / 2}" y="{top - 27}">缺</text>')
        down = (f'<rect class="down" x="{x}" y="{top + 1}" width="{w - 6}" height="{hd:.1f}" rx="2"/>' if dt is not None else
                f'<rect class="miss" x="{x}" y="{top + 1}" width="{w - 6}" height="16" rx="2"/>'
                f'<text x="{x + (w - 6) / 2}" y="{top + 28}">缺</text>')
        g.append(f'<g><title>{_e(r["day"])} {_e(r.get("mood") or "")}：涨停 {report._num(zt, "{:.0f}", "没取到")}，'
                 f'跌停 {report._num(dt, "{:.0f}", "没取到")}</title>{up}{down}'
                 f'<rect class="m {mood}" x="{x}" y="{top + bottom + 4}" width="{w - 6}" height="6" rx="3"/></g>')
    step = max(1, len(rows) // 6)
    labels = ''.join(f'<text class="d" x="{i * w + w / 2}" y="{top + bottom + 24}">{rows[i]["day"][5:]}</text>'
                     for i in range(0, len(rows), step))
    return (f'<div class="panel pad hchart"><svg viewBox="0 0 {width} {top + bottom + 30}" style="max-width:{len(rows) * 40}px" '
            f'role="img" aria-label="每天涨停、跌停家数和情绪"><line x1="0" x2="{width}" y1="{top + .5}" y2="{top + .5}"/>'
            f'{"".join(g)}{labels}</svg><p class="legend"><i class="up"></i>涨停家数<i class="down"></i>跌停家数'
            '<i class="m"></i>情绪（红偏强、黄一般、绿偏弱）'
            + ('<i class="miss"></i>虚线框 = 那天没取到，不是 0 家' if any(r.get('zt') is None or r.get('dt') is None for r in rows) else '')
            + '</p></div>')


SOURCE_KIND = {'rebuilt': '池子重建', 'bars': '日线推算', 'ths': '同花顺池子', 'incomplete': '池子不全'}


def _hist_table(rows: list[dict]) -> str:
    from .web import MOOD_CLASS, TAGS, _e, _md, _signed

    head = ''.join(f'<th scope="col"{f" class={c}" if c else ""}>{t}</th>' for t, c in (
        ('日期', 'name'), ('情绪', 'c'), ('涨停', ''), ('跌停', ''), ('炸板率', ''), ('昨涨停今日', ''), ('晋级率', ''),
        ('最高板', ''), ('主力净额', ''), ('名单', ''), ('快照', 'ind'), ('复盘', 'c')))
    trs = []
    for r in reversed(rows):
        lists = r.get('lists') or {}
        n = '/'.join(report._num(lists.get(k, 0 if lists else None), '{:.0f}') for k in TAGS)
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
            '「日线推算」= 涨停池没取到，涨停按日线推算；炸板池没取到则不报家数。「同花顺池子」= 东财的池子没取到，用的同花顺的同名池子'
            '（同花顺的跌停池没有封单、末封时间和连续跌停天数）。鼠标停上去看原话。'
            '「复盘」只有生成过网页的日子才能打开（线上版只放最新一天）。</p>')


def history_page(rows: list[dict], status: dict, generated: datetime, themes_ok: bool | None = None) -> str:
    """复盘/历史.html：数据链路、运行状态、每天的情绪和涨停跌停、能打开的历史复盘。
    themes_ok：最近一次复盘那天的题材文件在不在（None = 不知道）。"""
    from .web import _doc, _section, nav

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
    return _doc('历史和运行状态', nav('历史', toc=HISTORY_TOC) + '<main class="wrap hist-wrap">\n' + '\n'.join(body) + '\n</main>\n'
                + viz.tag())
