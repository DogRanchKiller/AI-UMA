"""`复盘/每日精选.html`：今晚选了什么、为什么、以往对账。数据全部由 `daily_picks.book()` 给。"""
from __future__ import annotations

from datetime import date

import pandas as pd

from . import exchange_calendar
from .daily_picks import MIN_NIGHTS, TEXTS
from .web import _doc, _e, _section, _sign, nav

TOC = (('k-now', '最近一期'), ('k-near', '分数排行'), ('k-track', '对账'), ('k-rule', '怎么选的'))
CSS = """
.pk-now{padding:22px 24px}
.pk-now .k{color:var(--text3);font-size:12px}
.pk-now strong{display:block;margin:4px 0 8px;font-size:32px;line-height:1.2;font-weight:600}
.pk-now p{color:var(--text2);font-size:14px;max-width:56em}
.pk-cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr));gap:14px;margin-top:14px}
.pk-card{padding:20px 22px}
.pk-head{display:flex;justify-content:space-between;align-items:flex-start;gap:12px}
.pk-head h3{margin:0;font-size:21px}
.pk-head h3 small{font-family:var(--mono)}
.pk-score{text-align:right;white-space:nowrap}
.pk-score b{display:block;font-size:23px;line-height:1.25;font-weight:600;color:var(--accent)}
.pk-score small{color:var(--text3);font-size:11.5px}
.pk-tags{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.pk-facts{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:12px;margin:16px 0 0;padding:14px 0;border:solid var(--hair);border-width:1px 0}
.pk-facts dt,.pk-why dt{color:var(--text3);font-size:11.5px}
.pk-facts dd{margin:3px 0 0;font-size:15px;font-weight:600}
.pk-why{margin:14px 0 0}
.pk-why dd{margin:2px 0 12px;font-size:14px;line-height:1.65;color:var(--text2)}
.pk-why dd:last-child{margin-bottom:0}
.pk-kpis{border:0;padding:20px 24px 0}
.pk-rule{margin:0;padding-left:1.3em;color:var(--text2);font-size:14px;line-height:1.75;max-width:56em}
.pk-rule li+li{margin-top:6px}
.pk-h{margin-top:22px}
.tbl td.name small{color:var(--text3)}
.wrap .pk-track{margin-top:14px}
@media (max-width:560px){.pk-now,.pk-card{padding:18px 16px}.pk-now strong{font-size:27px}.pk-kpis{padding:8px 16px 0}}
"""


def _pct(value, digits=2):
    return '—' if value is None or pd.isna(value) else f'{value*100:+.{digits}f}%'


def _cell(value):
    return f'<td class="{_sign(value)}">{_pct(value)}</td>'


def _score(value):
    return '没取到' if value is None else f'{value:+.2f}%'


def _yi(value):
    return '没取到' if value is None else f'{value/1e8:+.2f} 亿'


def _card(i, item, fact):
    tags = ''.join(f'<span class="pill">{_e(t)}</span>' for t in [*fact['lists'], fact['industry'] or '行业没取到'])
    pct = fact['pct']
    facts = ''.join(f'<div><dt>{k}</dt><dd class="{cls}">{v}</dd></div>' for k, v, cls in (
        ('收盘', '没取到' if fact['close'] is None else f"{fact['close']:g} 元", ''),
        ('当日涨跌', '没取到' if pct is None else f'{pct:+.2f}%', _sign(pct)),
        ('主力净流入', _yi(fact['net_main']), _sign(fact['net_main']))))
    why = ''.join(f'<dt>{title}</dt><dd>{_e(item[k])}</dd>' for k, title in TEXTS.items() if k in item)
    return (f'<article class="panel pk-card"><div class="pk-head"><div><h3>{i}. {_e(fact["name"])} <small>{item["code"][2:]}</small></h3>'
            f'<div class="pk-tags">{tags}</div></div><div class="pk-score"><b>{_score(fact["score"])}</b><small>规则预计收益</small></div></div>'
            f'<dl class="pk-facts">{facts}</dl>'
            + (f'<dl class="pk-why">{why}</dl>' if why else '<p class="note">这一晚没拿到 AI 说明，只有打分结果。</p>') + '</article>')


def _now(record):
    data, answer = record['packet'], record['answer']
    facts = {r[0]: dict(zip(data['columns'], r)) for r in data['candidates']}
    target = exchange_calendar.next_session(date.fromisoformat(data['date']))
    limit = record['rule']['threshold']*100
    n = len(answer['picks'])
    if n:
        big, text = f'选出 {n} 只', f'{target or "下一交易日（日历待核）"} 开盘买，开盘涨停就买不进，第 2 天收盘卖。'
    else:
        best = max((r[-1] for r in data['candidates'] if r[-1] is not None), default=None)
        big = '当晚没有股票入选'
        text = (f'分数最高的只有 {_score(best)}，没过 {limit:g}% 的线。' if best is not None else '四张名单里没有能打分的股票。')
    cards = ''.join(_card(i, item, facts[item['code']]) for i, item in enumerate(answer['picks'], 1))
    return _section('k-now', f"{data['date']} 收盘后", (
        f'<div class="panel pk-now"><span class="k">{record["at"][11:16]} 封存，之后不改</span><strong>{big}</strong><p>{_e(text)}</p>'
        + (f'<p>市场环境：{_e(answer["market"])}</p>' if answer['market'] else '') + '</div>'
        + (f'<div class="pk-cards">{cards}</div>' if cards else '')))


def _near(record):
    data = record['packet']
    rows = [dict(zip(data['columns'], r)) for r in data['candidates'] if r[-1] is not None]
    rows = sorted(rows, key=lambda r: (-r['score'], r['code']))[:10]
    if not rows:
        return ''
    limit = record['rule']['threshold']*100

    def state(r):
        return '选中' if r['code'] in data['chosen'] else '没过线' if r['score'] <= limit else '名额外'
    body = ''.join(f'<tr><td class="name">{_e(r["name"])} <small>{r["code"][2:]}</small></td><td class="c">{"、".join(r["lists"])}</td>'
                   f'<td>{_score(r["score"])}</td><td class="c">{state(r)}</td></tr>' for r in rows)
    return _section('k-near', '分数排行', '<div class="tbl"><table><thead><tr><th class="name">股票</th><th class="c">名单</th><th>预计收益</th>'
                    f'<th class="c">结果</th></tr></thead><tbody>{body}</tbody></table></div>'
                    f'<p class="note">当晚 {len(data["candidates"])} 只候选里分数最高的 {len(rows)} 只。没选中的只是列出来对照。</p>')


def _kpi(label, big, small, cls=''):
    return f'<div class="kpi"><span class="k">{label}</span><b class="{cls}">{big}</b><small>{small}</small></div>'


def _track(records, nights):
    done = [n for n in nights if n['done']]
    empty = sum(not r['answer']['picks'] for r in records)
    enough = len(done) >= MIN_NIGHTS
    mine, pool = ((sum(n[k] for n in done)/len(done) for k in ('mine', 'pool')) if enough else (None, None))
    wait = f'满 {MIN_NIGHTS} 晚才给'
    html = ('<div class="panel"><div class="kpis pk-kpis">'
            + _kpi('已结算', f'{len(done)}<small class="of"> 晚</small>', f'另有空仓 {empty} 晚')
            + _kpi('精选平均每晚', _pct(mine), f'{sum(n["mine"] > 0 for n in done)} 晚赚钱' if enough else wait, _sign(mine))
            + _kpi('同晚候选平均', _pct(pool), f'{sum(n["mine"] > n["pool"] for n in done)} 晚精选更好' if enough else wait, _sign(pool))
            + '</div></div>')
    rows = []
    for record, night in reversed(list(zip(records, nights))[-30:]):
        names = {r[0]: r[1] for r in record['packet']['candidates']}
        if not night['rows']:
            rows.append(f'<tr><td class="name">空仓</td><td class="c">{night["day"][5:]}</td><td>—</td><td class="c">—</td>' + '<td>—</td>'*3 + '</tr>')
        for r in night['rows']:
            row = {} if r['row'] is None else r['row']
            rows.append(f'<tr><td class="name">{_e(names[r["code"]])} <small>{r["code"][2:]}</small></td><td class="c">{night["day"][5:]}</td>'
                        f'{_cell(row.get("d2"))}<td class="c">{r["state"]}</td>'
                        + ''.join(_cell(row.get(k)) for k in ('gap', 'day1', 'd3')) + '</tr>')
    html += ('<div class="tbl pk-track"><table><thead><tr><th class="name">股票</th><th class="c">日期</th><th>第 2 天</th><th class="c">结果</th><th>次日开盘</th>'
             '<th>当天收盘</th><th>第 3 天</th></tr></thead>'
             f'<tbody>{"".join(rows)}</tbody></table></div>'
             '<p class="note">最近 30 晚。成绩按第 2 天收盘卖算，已扣 0.3% 成本；买不进按 0 算，停牌的那晚不比较。</p>')
    return _section('k-track', '对账', html)


def _rule(model):
    h = model['history']
    loss = [y for y, (_, mean) in h['years'].items() if mean < 0]
    return _section('k-rule', '怎么选的', (
        '<ol class="pk-rule">'
        '<li>当晚连板、首板、回调、突破四类股票，用量价、位置和市场环境打分，估计「次日开盘买、第 2 天收盘卖」能赚多少。</li>'
        f'<li>预计收益超过 {model["threshold"]*100:g}% 才选，最多 {model["top"]} 只，其余晚上空仓。只看收益，不限制回撤。</li>'
        '<li>股票由规则定，AI 只写理由、反面证据和放弃的情况。对账按规则算，不看 AI 写的放弃条件。</li></ol>'
        '<h3 class="pk-h">历史检验</h3><div class="panel"><div class="kpis pk-kpis">'
        + _kpi('平均每晚', _pct(h['mean']), f'{h["nights"]} 晚，{h["win"]*100:.0f}% 赚钱', _sign(h['mean']))
        + _kpi('合计', _pct(h['total'], 0), '资金分两份轮流买', _sign(h['total']))
        + _kpi('最大回撤', _pct(-h['drawdown'], 0), '只记录，不作限制', 'down')
        + _kpi('去掉最好的 5%', _pct(h['trimmed']), '收益多靠少数几晚', _sign(h['trimmed']))
        + '</div></div><p class="note">2020 到 2026 年，每年只用以前的数据算系数。'
        + (f'{"、".join(loss)} 年是亏的。' if loss else '')
        + '1% 这条线是看过历史结果后定的，成绩会偏好看；真假要靠上面的对账。</p>'))


def page(records, nights, bad, model):
    # 不写生成时间：线上版按内容判断要不要重推，内容没变就不该变。
    body = ['<header class="top"><div><h1>每日精选</h1><p>每晚按收益打分选 0 到 2 只，先封存再看结果</p></div></header>',
            f'<p class="warn">没有证据表明这样选能赚钱。历史检验不等于以后的收益，对账满 {MIN_NIGHTS} 晚前看不出好坏。</p>']
    if bad:
        body.append(f'<p class="warn">原件核对不符，未计入：{"、".join(bad)}。</p>')
    if records:
        body += [_now(records[-1]), _near(records[-1]), _track(records, nights)]
    else:
        body.append(_section('k-now', '最近一期', '<div class="panel pk-now"><strong>还没有精选</strong><p>收盘资料出齐后自动生成第一份。</p></div>'))
    body.append(_rule(model))
    shown = ''.join(body)
    toc = [t for t in TOC if f'id="{t[0]}"' in shown]
    return _doc('每日精选', nav('每日精选', toc=toc) + '<main class="wrap">\n' + '\n'.join(body) + '\n</main>\n', css=CSS)
