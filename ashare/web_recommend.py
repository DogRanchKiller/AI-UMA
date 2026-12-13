"""明日页：把 recommend.build 的结果画成一个 HTML（单文件、本地生成）。

页面回答三件事：明天先看哪几只、每只为什么、这些理由历史上站不站得住。
样式只用 site.css 里的变量，额外几条在 assets/recommend.css；实时只读腾讯一个批量报价，见 assets/recommend.js。
"""
from __future__ import annotations

import json
import math
import re
from datetime import date, datetime
from html import escape

from . import assets, evidence, exchange_calendar, report

LABEL = report.LIST_TITLES | {'ladder': '连板'}
RCSS = assets.text('recommend.css')
RJS = assets.text('recommend.js')
TOC = (('pick', '先看这几只'), ('audit', '资金与口径核对'), ('env', '市场环境'), ('why', '为什么是它们'), ('track', '四榜的历史'),
       ('ledger', '往期候选表现'), ('notes', '口径与来源'))


def _e(v) -> str:
    return escape(str(v))


def _n(v, fmt='{:.2f}') -> str:
    return '—' if v is None else fmt.format(v)


def _signed(v, fmt='{:+.2f}%') -> str:
    if v is None:
        return '<span class="muted">—</span>'
    cls = 'up' if v > 0 else 'down' if v < 0 else 'muted'
    return f'<span class="{cls}">{fmt.format(v)}</span>'


def _yi(v) -> str:
    if v is None:
        return '—'
    return f'{v / 1e8:.2f} 亿' if abs(v) >= 1e8 else f'{v / 1e4:.0f} 万'


def _mark(ok) -> str:
    return {True: '<span class="ok" role="img" aria-label="符合">✓</span>',
            False: '<span class="no" role="img" aria-label="不符合">✗</span>'}.get(ok, '<span class="muted">—</span>')


def _head() -> str:
    return ('<header class="top"><div><h1>明日候选</h1>'
            '<p>沪深主板 · 盘后筛选 · 名单不是买入信号</p></div>'
            '<p class="meta">{}</p></header>')


def _concl(rec: dict) -> str:
    """顶部一句结论，模板生成，不写没有的话。"""
    env, c = rec['env'], rec['count']
    if not rec['items']:
        return '今天没有候选'
    head = (f'{c["all"]} 只中列出 {c["top"]} 只' if env['ok'] else
            f'市场环境：{env["warn"]}。以下列出 {c["top"]} 只供观察')
    risks = sum(1 for x in rec['items'] if x['risk_n'])
    missing = sum(1 for x in rec['items'] if x['none_n'])
    if risks:
        head += f'，其中 {risks} 只带风险标记'
    if missing:
        head += f'。{missing} 只缺部分核对数据'
    return head


def _pick(rec: dict) -> str:
    items = rec['items']
    if not items:
        return '<p class="note">没有可核对的候选。<a href="最新.html#lists">查看复盘名单</a></p>'
    rows = []
    for i, it in enumerate(items, 1):
        risk = '、'.join(x['k'] for x in it['risks'] if x['hit'])
        sub = f'<b>理由</b> {_e(it["reason"])}' + (f' · <b class="rc-risk-t">风险</b> {_e(risk)}' if risk else '')
        missing = f' · 缺 {it["none_n"]}' if it['none_n'] else ''
        rows.append(
            f'<tr class="rc-row"><td class="num">{i}</td>'
            f'<td class="name"><a href="#{_e(it["code"])}">{_e(it["name"])}</a> <small>{_e(it["code"][2:])}</small></td>'
            f'<td class="ind">{_e(it["list_label"])}</td>'
            f'<td class="num">{_n(it["close"])}</td>'
            f'<td class="num">{_signed(it["pct"])}</td>'
            f'<td class="num">{_n(it["net_ratio"] * 100 if it["net_ratio"] is not None else None, "{:+.1f}%")}</td>'
            f'<td class="num">{it["pass_n"]}/{len(it["checks"]) - it["none_n"]}{missing}</td>'
            f'<td class="rc-now" data-c="{_e(it["code"])}"><span class="muted">—</span></td></tr>'
            f'<tr class="rc-sub"><td colspan="8"><span class="rc-sub-in">{sub}</span></td></tr>')
    body = ('<div class="tbl tbl-rows"><table><thead><tr>'
            '<th scope="col" class="num">#</th><th scope="col" class="name">名称</th>'
            '<th scope="col" class="ind">名单</th><th scope="col" class="num">收盘</th>'
            '<th scope="col" class="num">涨幅</th><th scope="col" class="num">主力占比</th>'
            '<th scope="col" class="num">符合 / 可核</th><th scope="col" class="ind">现价</th>'
            f'</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'
            f'<p class="note" id="rc-live-tip">现价来自腾讯，交易时段每分钟更新。</p>')
    if rec['not_enough']:
        body += '<p class="note">可核对的候选不足 3 只。</p>'
    return body


def _env(rec: dict) -> str:
    env = rec['env']
    gates = ''.join(
        f'<li>{_mark(g["ok"])}<b>{_e(g["k"])}</b><span>{_e(g["v"])}</span><small>{_e(g["why"])}</small></li>'
        for g in env['gates'])
    hist = ''.join(
        f'<tr><td class="name">{_e(h["k"])}</td><td class="num">{_e(h["v"])}</td>'
        f'<td class="num">{_n(h["rank"], "{}%") if h["rank"] is not None else "—"}</td></tr>'
        for h in env['hist'])
    warn = f'<p class="rc-warn">{_e(env["warn"])}</p>' if env['warn'] else ''
    return (f'<ul class="rc-gates">{gates}</ul>{warn}'
            '<div class="tbl"><table><thead><tr><th scope="col" class="name">今天的数</th>'
            '<th scope="col" class="num">数值</th><th scope="col" class="num">历史分位</th></tr></thead>'
            f'<tbody>{hist}</tbody></table></div>'
            f'<p class="note">近 {env["days"]} 份复盘中，该项不高于今天的比例，缺数的日子不计。'
            + ('样本只有这么几天，这个位置很粗；' if env['days'] < 60 else '')
            + '它说明今天热不热，不说明明天涨不涨。</p>')


def _cutoff(rec, audit):
    if not rec['items']:
        return ''
    if not audit:
        return '<p class="note">仅列原记录。四榜档案缺失或与本批不符，未推断全榜同分数。</p>'
    items = audit[-1]['items']
    n = len(rec['items'])
    end = items[n - 1]
    same = [x for x in items if all(x[k] == end[k] for k in ('pass_n', 'risk_n', 'none_n'))]
    missing = sum(x['checks'][1]['ok'] is None for x in items)
    matched = sum(x['pass_n'] == end['pass_n'] for x in items)
    text = (f'符合 {end["pass_n"]} 项的有 {matched} 只。其中 {len(same)} 只与第 {n} 名同分'
            f'（风险命中 {end["risk_n"]} 项、缺 {end["none_n"]} 项）。')
    if n < len(items) and items[n] in same:
        text += '同分再看主力占比、封单额和代码。'
        if end['net_ratio'] is not None and items[n]['net_ratio'] is not None:
            text += f'第 {n}、{n+1} 名主力占比分别为 {end["net_ratio"]:.3%}、{items[n]["net_ratio"]:.3%}。'
    if missing:
        text += f'近三日东财净额：{len(items)} 只全缺。' if missing == len(items) else f'近三日东财净额缺 {missing} 只。'
    return f'<p class="rc-cut">{_e(text)} <a href="#audit">看资金与口径</a></p>'


def _verdict(v):
    return '—' if v is None else '符合' if v else '不符'


def _ma_line(x):
    values = ' / '.join(_n(v, '{:.4f}') for v in x['ma'])
    return (f'MA5 / 10 / 20：{values} 元。明日按分{_verdict(x["old"])}，同式未舍入{_verdict(x["precise"])}；'
            f'走势卡{_verdict(x["order"])}，因子{_verdict(x["factor"])}。')


def _overlap(rows):
    repeated = []
    for key, label, indexes in (('breakout', '突破的新高、放量、上影', (6, 7, 8)), ('pullback', '回调的 10 日线位置', (6,))):
        items = [it for r in rows for it in r['items'] if it['lists'][0] == key]
        if not items:
            continue
        valid = [it for it in items if all(it['checks'][i]['ok'] is not None for i in indexes)]
        passed = sum(all(it['checks'][i]['ok'] for i in indexes) for it in valid)
        repeated.append(f'{label}：{len(items)} 股次中可核 {len(valid)}，符合 {passed}。')
    return ''.join(repeated)


def _audit(rows):
    if not rows:
        return '<p class="note">缺少可核对的同批快照、名单或日线。个股详情保留原记录。</p>'
    now = rows[-1]
    flows = list(now['flow'].values())
    comparable = sum(x['pm'] is not None for x in flows)
    source = flows[0]['source']
    status = '；'.join(dict.fromkeys(x['issue'] for x in flows if x['issue']))
    if status:
        status = f'（{status}）'
    count = sum(r['pairs'] for r in rows)
    ft = sum(x['ft'] is not None for x in flows)
    current = (f'{now["day"]} · 收盘来源：{source}。午间和收盘同源可拆 {comparable}/{len(flows)} 只{status}。'
               f'FTShare 同日日终有值 {ft}/{len(flows)} 只。')
    if now['daily']:
        current += f'当日日终可比 {now["daily"]} 只，异号 {now["daily_sign"]} 只，5% 判定改变 {now["daily_gate"]} 只。'
    else:
        current += '当日无可比的新浪与 FTShare 非零净额。'

    def compared(row):
        if not row['daily']:
            return '无可比日终净额'
        common = row['common']
        change = f'前八共有 {common}/{len(row["top"])} 只' if common is not None else '覆盖不全，未重排'
        segments = f'分段可比 {row["pairs"]}，至少一段异号 {row["changed"]}' if row['pairs'] else '不能按上下午配对'
        return (f'{segments}；日终可比 {row["daily"]}，全天异号 {row["daily_sign"]}，'
                f'5% 判定改变 {row["daily_gate"]}；{change}')

    history = []
    for r in rows:
        values = list(r['flow'].values())
        n = sum(x['pm'] is not None for x in values)
        issues = '、'.join(dict.fromkeys(x['issue'] for x in values if x['issue']))
        message = f'同源可拆 {n}/{len(values)}，{issues + "；" if issues else ""}{compared(r)}'
        history.append(f'<li><b>{_e(r["day"])}</b> {_e(message)}</li>')
    sample = (f'上下午和全天均能配对的 {count} 股次中，{sum(r["changed"] for r in rows)} 股次上下午方向组合不同，'
              f'{sum(r["sign"] for r in rows)} 股次全天异号，{sum(r["gate"] for r in rows)} 股次改变 5% 判定。') if count else '没有可比较方向的完整配对。'
    total = sum(r['valid'] for r in rows)
    diffs = sum(len(r['diff']) for r in rows)
    split = sum(r['split'] for r in rows)
    valid = [x for r in rows for x in r['averages'].values() if x['old'] is not None and x['order'] is not None]
    counts = '、'.join(str(sum(x[k] for x in valid)) for k in ('old', 'order', 'factor'))
    title = f'{split}/{total} 股次判定不同' if total else '暂无可比样本'
    examples = []
    for r in rows:
        for it in r['items']:
            code = it['code']
            x = r['averages'].get(code)
            if not x or x['old'] is None:
                continue
            if code in r['diff'] or (r is now and x['order'] is not None and x['old'] != x['order']):
                examples.append(f'<li><b>{r["day"][5:]} {_e(it["name"])}</b> 收 {_n(it["close"])} 元，{_ma_line(x)}</li>')
    changed = [f'{r["day"][5:]} 更换 {len(set(r["top"]) - set(r["exact_top"]))} 只' for r in rows
               if set(r['top']) != set(r['exact_top'])]
    sensitivity = ('、'.join(changed) if changed else '重建短名单成员未变') if total else '样本不足'
    return (f'<p class="rc-fact">{_e(current)}</p>'
            '<p class="note">明日看相邻三天东财净额合计为正；因子看每天都为正。新浪仅供同日比较，连续有值也不累计。</p>'
            f'<details class="rc-audit"><summary>换资金来源，前八会变吗？ · {count} 股次可分段配对</summary>'
            f'<p>{sample}</p><ul>{"".join(history)}</ul>'
            '<p>新浪按午间和收盘留档，FTShare 按 11:30 和 15:30 的大单加超大单净额。各自用日终减午间，不跨来源相减。'
            '同日同股、各段及全天都有非零值才分段配对。日终另看两家全天非零值；覆盖全榜才固定四榜、成交额和三日项，仅替换当日净额重排。不能据此判定哪家更准。</p></details>'
            '<details class="rc-audit"><summary>十项条件里，哪些和入榜依据重复？</summary>'
            f'<p>本期：{_overlap([now]) or "没有突破或回调样本。"}</p><p>含本期：{_overlap(rows) or "暂无样本。"}</p>'
            '<p>放量突破入榜已要求收盘越过盘中前高、量至少两倍、收在最高价附近；回调入榜已看 10 日线。'
            '这些条件重叠，主力占比还同时影响门槛和同分顺序。符合数不是胜率。</p></details>'
            f'<details class="rc-audit"><summary>三种均线多头 · {title}</summary>'
            '<p>明日：收盘 &gt; MA5 &gt; MA10，均线先舍入到分。走势卡：MA5 &gt; MA10 &gt; MA20。因子：收盘 &gt; MA5 &gt; MA10 &gt; MA20。后两项用未舍入值。</p>'
            f'<p>只看明日也检查多头且三种都可核的股票，依次符合 {counts} 股次。若仅把明日均线换成未舍入值，{diffs} 股次改变判断，{sensitivity}。'
            f'本期 {now["valid"]} 股次可比，三种定义有分歧 {now["split"]} 股次。</p><ul>{"".join(examples)}</ul></details>'
            f'<p class="note">离线回看 {rows[0]["day"]} 至 {now["day"]}，含本期共 {len(rows)} 个快照日。重建结果不代表当时已发出的名单。</p>')


def _evidence(it, now):
    key = it['lists'][0]
    repeat = {'breakout': '新高、放量、上影与突破入榜依据重叠，不是三份独立证据。',
              'pullback': '仍在 10 日线上已是回调入榜要求。'}.get(key, '')
    missing = sum(r['hit'] is None for r in it['risks'])
    text = f'可核 {len(it["checks"])-it["none_n"]}/{len(it["checks"])} 项。{repeat}风险命中 {it["risk_n"]} 项，另有 {missing} 项未核。'
    lines = [text]
    if now:
        flow = now['flow'][it['code']]
        def money(v):
            return '—' if v is None else '0' if v == 0 else f'{v/1e4:+,.2f} 万' if abs(v) >= 100 else f'{v:+.2f} 元'
        lines.append(f'{flow["source"]} · {flow["summary"]}。')
        if flow['pm'] is not None:
            lines.append(f'本机上午 {money(flow["am"])}，下午 {money(flow["pm"])}。')
        if flow['ft'] is not None:
            lines.append(f'FTShare 上午 {money(flow["ft_am"])}，下午 {money(flow["ft_pm"])}，日终 {money(flow["ft"])}。')
        x = now['averages'].get(it['code'])
        if x and x['old'] is not None:
            lines.append(_ma_line(x))
    return ''.join(f'<p class="rc-fact">{_e(line)}</p>' for line in lines)


def _checks(it: dict) -> str:
    groups = {}
    for c in it['checks']:
        groups.setdefault(c['g'], []).append(c)
    out = []
    for name, rows in groups.items():
        labels = {'均线多头': '收盘站上顺排的 5、10 日线', '近 3 日主力净额': '东财近 3 日合计', '距 60 日高': '距近 60 根盘中高点'}
        lis = ''.join(f'<li>{_mark(c["ok"])}<span class="k">{_e(labels.get(c["k"], c["k"]))}</span>'
                      f'<span class="v">{_e(c["v"])}</span><small>{_e(c["why"])}</small></li>' for c in rows)
        out.append(f'<div class="rc-g"><p class="rc-g-h">{_e(name)}</p><ul>{lis}</ul></div>')
    return ''.join(out)


def _why(rec: dict, now=None) -> str:
    items = rec['items']
    if not items:
        return ''
    blocks = []
    for i, it in enumerate(items, 1):
        card = it['card'] or {}
        desc = card.get('desc') or {}
        risk = [x for x in it['risks'] if x['hit']]
        risk_html = ''
        if risk:
            risk_html = ('<div class="rc-risk"><p class="rc-g-h">风险</p><ul>'
                         + ''.join(f'<li>{_e(x["k"])}<small>{_e(x["note"])}</small></li>' for x in risk)
                         + '</ul></div>')
        missing = [c['k'] for c in it['checks'] if c['ok'] is None]
        disagree = [c for c in it['checks'] if c['ok'] is False]
        dissent = ''
        if disagree:
            dissent = ('<p class="rc-dissent">不符合：'
                       + '、'.join(f'{_e(c["k"])}（{_e(c["v"])}）' for c in disagree)
                        + '。</p>')
        if missing:
            dissent += f'<p class="rc-dissent">缺数据：{_e("、".join(missing))}。</p>'
        blocks.append(
            f'<details class="rc-item" id="{_e(it["code"])}"{" open" if i == 1 else ""}>'
            f'<summary><span class="rc-idx">{i}</span><span class="rc-name"><b>{_e(it["name"])}</b>'
            f'<small>{_e(it["code"][2:])}</small></span>'
            f'<small>{_e(it["list_label"])} · 符合 {it["pass_n"]} · 不符 {it["fail_n"]} · 缺 {it["none_n"]}</small></summary>'
            '<div class="rc-body">'
            f'{_chart(card, it["code"], it["name"], it["pct"])}'
            '<dl class="rc-kv">'
            f'<div><dt>{_e(rec["day"][5:])} 收盘</dt><dd>{_n(it["close"])}</dd></div>'
            f'<div><dt>涨幅</dt><dd>{_signed(it["pct"])}</dd></div>'
            f'<div><dt>换手</dt><dd>{_n(it["turnover"], "{:.2f}%")}</dd></div>'
            f'<div><dt>成交额</dt><dd>{_yi(it["amount"])}</dd></div>'
            f'<div><dt>主力净额</dt><dd>{_yi(it["net_main"])}</dd></div>'
            f'<div><dt>封单</dt><dd>{_yi(it["seal_fund"])}</dd></div>'
            f'<div><dt>连板</dt><dd>{_n(it["boards"], "{:.0f}")}</dd></div>'
            f'<div><dt>近 20 日</dt><dd>{_signed(desc.get("r20"))}</dd></div>'
            f'</dl>'
            f'{_evidence(it, now)}{risk_html}{dissent}<div class="rc-checks">{_checks(it)}</div>'
            f'<p class="note">按本次收盘价折算：回落 3% 为 {_n(it["dip"])} 元，涨停价 {_n(it["limit"])} 元。'
            f'<a href="最新.html#stock-{_e(it["code"])}">在复盘中查看{_e(it["name"])}</a> · '
            f'<a href="决策.html#overview/{_e(it["code"])}">查看{_e(it["name"])}的决策页</a></p>'
            '</div></details>')
    return ''.join(blocks)


def _chart(card: dict, code: str, name: str, close_pct=None) -> str:
    """每只只带一份日线。缺列不能向左或向右猜日期，短窗口也沿用完整历史算出的均线。"""
    dates = card.get('d') or []
    if card.get('stale') or not dates or len(dates) != len(card.get('c') or []):
        return '<p class="note">没有日期与收盘价对应的日线。</p>'
    series = {'d': [d if isinstance(d, str) and re.fullmatch(r'[0-9]{2}-[0-9]{2}', d) else '—'
                    for d in dates[-60:]]}
    for key in ('o', 'h', 'l', 'c', 'v', 'pct', 'zt', 'ma5', 'ma10', 'ma20'):
        line = card.get(key) or []
        series[key] = [v if isinstance(v, (int, float)) and math.isfinite(v) else None
                       for v in line[-60:]] if len(line) == len(dates) else []
    closes = [v for v in series['c'] if v is not None]
    if not closes:
        return '<p class="note">这只没有可用的日线。</p>'
    # 历史卡片涨幅只留一位小数，当天直接用名单的两位数值。
    series['closePct'] = close_pct
    data = json.dumps(series, separators=(',', ':'), allow_nan=False)
    n = len(series['d'])
    ranges = [w for w in (10, 20) if w < n and any(series['c'][-w:])] + [n]
    control = f'<small>近 {n} 日</small>'
    if len(ranges) > 1:
        radios = ''.join(f'<label><input type="radio" name="rc-days-{_e(code)}" value="{w}"'
                         f'{" checked" if w == n else ""}><span>{w} 日</span></label>' for w in ranges)
        control = f'<div class="seg rc-range" role="radiogroup" aria-label="{_e(name)}走势区间">{radios}</div>'
    desc = card.get('desc') or {}
    return (f'<figure class="rc-chart" hidden><figcaption><b>前复权日 K</b>{control}</figcaption>'
            '<div class="rc-read"></div>'
            f'<div class="rc-plot" tabindex="0" role="slider" aria-label="{_e(name)}逐日量价" '
            f'aria-valuemin="1" aria-valuemax="{n}" aria-valuenow="{n}"></div>'
            '<p class="rc-chart-meta"><span class="rc-limit"></span>'
            f'<span>量比（5 日 / 20 日）{_n(desc.get("vol"))}</span></p>'
            f'<script type="application/json" class="rc-series">{data}</script></figure>'
            f'<noscript><p class="note">近 {n} 日前复权收盘价 {min(closes):.2f} 至 {max(closes):.2f} 元。</p></noscript>')


def _track(rec: dict) -> str:
    tr = rec['track']
    rows = tr['rows']
    if not rows:
        return '<p class="note">还没有可算的跟踪结果。</p>'
    body = []
    for r in rows:
        label = r['label'] or ('随机对照' if r['list'] is None else LABEL.get(r['list'], r['list']))
        diff = r.get('diff')
        body.append(
            f'<tr><td class="name">{_e(label)}</td><td class="num">{_n(r["days"], "{:.0f}")}</td>'
            f'<td class="num">{_n(r["n"], "{:.0f}")}</td>'
            f'<td class="num">{_signed(r["rule"])}</td><td class="num">{_n(r["win"], "{:.0f}%")}</td>'
            f'<td class="num">{_signed(diff)}</td></tr>')
    return ('<div class="tbl"><table><thead><tr><th scope="col" class="name">名单</th>'
            '<th scope="col" class="num">天数</th><th scope="col" class="num">股次</th>'
            '<th scope="col" class="num">按规则的做法</th><th scope="col" class="num">胜率</th>'
            '<th scope="col" class="num">比随机</th></tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>'
            f'<p class="note">和复盘页「跟踪」一节同一张表（{tr["signal_days"]} 个信号日），口径见说明。'
            '「比随机」是同一批日子和随机对照的配对差，样本少的时候正数也不代表有效。</p>')


def _ledger(rec: dict) -> str:
    lg = rec['ledger']
    if not lg['n']:
        return '<p class="note">还没有前向记录。下次收盘后，在这里核对之前候选的第 1、2、3 天表现。</p>'
    stats = (f'<p class="rc-stats">累计 {lg["n"]} 股次，买不进 {lg["blocked"]} 次，已有 {lg["days"]} 个信号日有浮盈记录。'
             '下表列最近 24 股次。</p>')
    rows = ''.join(
        f'<tr><td class="name">{_e(r["ref"][5:])} {_e(r["name"])}</td><td class="ind">{_e(r["list"])}</td>'
        f'<td class="num">{"买不进" if r["blocked"] else _signed(r["day1"])}</td>'
        f'<td class="num">{_signed(r["d2"])}</td><td class="num">{_signed(r["d3"])}</td></tr>'
        for r in reversed(lg['rows']))
    warn = '' if lg['enough'] else '<p class="note">样本不足 10 天，只列数。</p>'
    return (stats + warn + '<div class="tbl"><table><thead><tr><th scope="col" class="name">出名单那天</th>'
            '<th scope="col" class="ind">名单</th><th scope="col" class="num">首日浮盈</th>'
            '<th scope="col" class="num">第 2 天</th><th scope="col" class="num">第 3 天</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>')


def _notes(rec: dict) -> str:
    missing = '、'.join(rec.get('pool_missing') or []) or '无'
    src = rec.get('source') or ''
    items = [
        f'行情与资金：{_e(src)}。首封、封单和开板次数：涨停池（{_e(rec["zt_source"])}）。现价：腾讯。',
        '新浪资金仅作同日个股比较，不累加三日。均线、近期涨幅和高点来自复权日线，量比为近 5 日均量比此前 20 日均量。',
        f'今天缺的池子：{_e(missing)}。缺的项写 —，不算通过也不算不通过。',
        '这份页面没有接公告、新闻、龙虎榜和研报，所以理由里不会出现消息面。',
        '按符合项从多到少，依次看风险少、缺数少、主力占比高、封单额高、代码靠前。最多 8 只，市场环境另列。',
        '主力占比既用于 5% 门槛，也用于同分排序。风险只检查四项，三日净额缺失不属于其中的数据不全；公告、估值和账户集中度未核。',
        '短名单按次日开盘对照，停牌或开盘涨停算买不进。首日为未扣费浮盈，第 2、3 天扣 0.3%，封跌停顺延。',
        f'名单生成于 {_e(rec["made"])}。' + ('已记入前向跟踪。' if rec['forward'] else '补看，不计前向结果。'),
    ]
    return '<ul>' + ''.join(f'<li>{t}</li>' for t in items) + '</ul>'


def page(rec: dict, generated: datetime | None = None, online: bool = False) -> str:
    from .web import _doc, nav

    generated = generated or datetime.now()
    day = date.fromisoformat(rec['day'])
    audit = evidence.audit(rec, generated)
    expected = exchange_calendar.next_session(day)
    target = rec['target']
    if not expected or exchange_calendar.is_session(day) is None:
        calendar = '交易所日历未覆盖，目标交易日待核。'
        target = ''
    elif not exchange_calendar.is_session(day) or target != str(expected):
        calendar = '原记录日期与交易所日历不符，目标交易日待核。'
        target = ''
    else:
        calendar = f'目标交易日 {target} · 按上交所 {expected.year} 年休市安排，个股停复牌另核。'
    live = {'day': rec['day'], 'target': target, 'codes': [it['code'] for it in rec['items']]}
    data = json.dumps(live, ensure_ascii=False).replace('<', '\\u003c')
    body = (f'<main class="wrap rc">\n'
            + _head().format(generated.strftime('%m-%d %H:%M')) + '\n'
            + f'<p class="rc-concl">{_e(_concl(rec))}</p>\n'
            + f'<section id="pick"><h2><span class="h2-t">先看这几只</span><small>{_e(report._day(rec["day"]))} 收盘</small></h2>'
            + f'<p class="note">{_e(calendar)}</p>' + _pick(rec) + _cutoff(rec, audit) + '</section>\n'
            + '<section id="audit"><h2><span class="h2-t">资金与口径核对</span><small>同日比较，不改原榜</small></h2>'
            + _audit(audit) + '</section>\n'
            + f'<section id="env"><h2><span class="h2-t">市场环境</span><small>三个条件与历史分位</small></h2>'
            + _env(rec) + '</section>\n'
            + f'<section id="why"><h2><span class="h2-t">为什么是它们</span><small>每只 10 项，点开看</small></h2>'
            + _why(rec, audit[-1] if audit else None) + '</section>\n'
            + f'<section id="track"><h2><span class="h2-t">四榜的历史</span><small>全部名单，非短名单成绩</small></h2>'
            + _track(rec) + '</section>\n'
            + f'<section id="ledger"><h2><span class="h2-t">往期候选表现</span><small>按当晚实际发出的短名单跟踪</small></h2>'
            + _ledger(rec) + '</section>\n'
            + f'<footer id="notes"><h2>口径与来源</h2>{_notes(rec)}'
            + f'<p class="note">{_e(rec["note"])}</p></footer>\n</main>\n'
            + f'<script type="application/json" id="rc-data">{data}</script>\n')
    title = f'明日候选 {day.month}月{day.day}日'
    return _doc(title, nav('明日', online, TOC) + body, RJS, css=RCSS)
