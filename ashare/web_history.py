"""历史摘要、数据链路和运行状态。"""
from __future__ import annotations

from datetime import datetime
import json
import re

from . import duel, paths, report, sources, user_picks, viz

HISTORY_TOC = (('days', '交易日回顾'), ('mine', '我的挑选'), ('duel', '人机选股'), ('links', '数据链路'), ('status', '运行状态'))
LOCAL_START, LOCAL_END = '<!--本机人机对账-->', '<!--本机人机对账结束-->'
SLOT_COLS = (('auction', '竞价', '9:26'), ('midday', '午间', '11:35'), ('close', '盘后', '15:40'))
STATUS_TASKS = (('auction', '竞价对照', '交易日 9:26'), ('midday', '午间资金', '11:35'),
                ('close', '盘后复盘', '15:40，18:00 补跑'), ('note', '点评', '11:35、15:50'),
                ('online', '线上页推送', '每次更新后'), ('backup', '数据备份', '盘后复盘之后'),
                ('checkup', '体检和规则实验', '手动'),
                ('live', '重出盘中页', '手动'), ('backfill', '补历史复盘', '手动'))
STATUS_TEXT = {'ok': ('完成', 'ok'), 'skip': ('跳过', 'skip'), 'error': ('出错', 'err'), 'pending': ('待发布','skip')}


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
            '<p class="note">表里是每项任务最后一次运行的结果。18:00 跳过重复整理，不代表 15:40 没完成。'
            '本页是生成时的快照，过了计划时间请先刷新，再核对上面的存档。</p>')


def _slots(slots: dict | None) -> str:
    """最近几个交易日每一档存下来没有（run_status.day_slots）。"""
    from .web import _e, _md

    if not slots or not slots.get('rows'):
        return ''
    head = ''.join(f'<th scope="col">{name}<small>{when}</small></th>' for _, name, when in SLOT_COLS)
    trs = []
    for r in slots['rows']:
        cells = ''.join(f'<td><span class="st {r[k]["state"]}">{_e(r[k]["text"])}</span>'
                        + (f'<small>{_e(r[k]["note"])}</small>' if r[k]['note'] else '') + '</td>' for k, _, _ in SLOT_COLS)
        trs.append(f'<tr data-day="{_e(r["day"])}"><td class="name">{_md(r["day"])}</td>{cells}</tr>')
    since = slots.get('since')
    old = not since or any(r['day'] < since for r in slots['rows'])
    return (f'<div class="tbl status-t slots"><table><thead><tr><th scope="col" class="name">交易日</th>{head}</tr></thead>'
            f'<tbody>{"".join(trs)}</tbody></table></div>'
            '<p class="note">「有」= 这一档的数存下来了，后面是存下的时刻。竞价只能在 9:25–9:30、午间只能在 11:30–13:00 取，'
            '过了补不回来。表格是生成时的快照。2026-12-18 起定时任务已停用，需手动刷新。'
            + ((f'{since[5:]} 以前' if since else '现在') + '还没有运行记录，只看文件在不在。' if old else '') + '</p>')


MINE_STATUS = {'paired': '已结算', 'none': '今晚不挑', 'late': '补记，不进统计', 'mismatch': '名单后来重出过，对不上，不进统计',
               'pending': '待结算', 'missing': '有票缺行情，不进统计', 'nopair': '同类没有别的票，没法比'}
MINE_NOTE = ('晚上在复盘页的名单里勾选，点「锁定今晚所选」会下载一个文件，电脑下一次盘后（15:40 或 18:00）从下载文件夹收进本机。'
             '收益和复盘页「这些名单以前怎么样」的「第 2 天收盘卖」同一个算法：次日开盘买，第 2 个交易日收盘卖，扣 0.3% 成本；'
             '开盘涨停买不进算 0，不递补。一只票在几张名单里时归到连板、首板、回调、突破里靠前的那张，和同一晚同一张里没挑的比。'
             '以次交易日 09:15 前最后一次锁定为准。09:15:00 起算补记；补记和名单版本不符的记录不进统计。')


def _mine_ret(p: dict) -> str:
    from .web import _signed

    if p['ret'] is None:
        return p['text']
    return '买不进（算 0）' if p['text'] else _signed(p['ret'] * 100, report._pctv)


def _mine_pick(p: dict, primary: str | None) -> str:
    from .web import _e

    out = [f'{_e(p["name"])} {_mine_ret(p)}']
    for key, label in (('plan', '我的'), ('auto', '自动')):
        plan = p.get(key)
        if not plan:
            continue
        main = primary == ('mine' if key == 'plan' else 'auto')
        fields = [user_picks.MOOD_FLOOR.get(plan.get('mood')), user_picks.PLAN_TRIGGERS.get(plan.get('trigger')),
                  f'{plan["price"]:.2f} 元' if plan.get('price') else '', user_picks.PLAN_GIVEUP.get(plan.get('giveup'))]
        out.append(f'<small><b>{label}{"（主）" if main else ""}</b> · {_e(" · ".join(filter(None, fields)))}</small>')
        if check := p.get(key + '_check'):
            out.append(f'<small class="plan-check">{_e(check)}</small>')
    return '<div class="mine-pick">' + ''.join(out) + '</div>'


def _mine(m: dict | None) -> str:
    """「我的挑选」（user_picks.review）：每晚挑了什么、后来怎样，满门槛才给平均差。"""
    from .web import _e, _md, _signed

    if not m:
        return (f'<p class="lead">{_e(MINE_NOTE)}</p><p class="empty">还没有锁定记录。</p>')
    out = [f'<p class="lead">{_e(MINE_NOTE)}</p>']
    if m['rejects']:
        out.append('<p class="warn">下载文件夹里有 ' + str(len(m['rejects'])) + ' 个文件没收：'
                   + '；'.join(f'{_e(k)}（{_e(v)}）' for k, v in m['rejects'].items()) + '。</p>')
    nights = m['nights']
    text = (f'收到 {len(nights)} 晚的锁定（今晚不挑 {m["none"]} 晚，补记 {m["late"]} 晚）；'
            f'能比的 {m["paired"]} 晚，挑的 {m["picks"]} 只已结算。')
    if m['diff'] is None:
        from .user_picks import MIN_NIGHTS, MIN_PICKS
        text += (f'满 {MIN_NIGHTS} 晚、{MIN_PICKS} 只以后才写「挑的比同类没挑的」平均多多少'
                 f'（还差 {max(0, MIN_NIGHTS - m["paired"])} 晚、{max(0, MIN_PICKS - m["picks"])} 只）。')
    else:
        text += (f'挑的比同一晚同类没挑的，平均每晚 {m["diff"] * 100:+.2f} 个百分点'
                 f'（{m["paired"]} 晚里 {m["above"]} 晚高、{m["below"]} 晚低）。只描述，不是检验。')
    if m['calls']:
        text += f'明天市场：我的版本猜了 {m["calls"]} 项，能判的 {m["judged"]} 项，对了 {m["hits"]} 项'
        text += (f'；这几项按近 60 个交易日的常见程度，随便猜同方向平均能对 {m["base"] * 100:.0f}%。'
                 if m['base'] is not None else '。')
    out.append(f'<p>{_e(text)}</p>')
    if m.get('paired_calls'):
        out.append(f'<p class="mine-compare">两版都判断且有结果的 {m["paired_calls"]} 项 · '
                   f'<b>我的命中 {m["mine_hits"]}</b> · <b>自动命中 {m["auto_hits"]}</b></p>')
    if any('primary' in n for n in nights):
        out.append('<p class="note">价格只核对次日是否触及，不代表成交。情绪用收盘读数，收益统一按开盘对照。</p>')
    trs = []
    for n in nights[:30]:
        at = n['locked_at'][11:16] if n['locked_at'][:10] == n['day'] else n['locked_at'][5:16].replace('T', ' ')
        lock = _e(at) + ('<small>补记</small>' if not n['on_time'] else '') + (
            f'<small>锁了 {n["relocks"] + 1} 次</small>' if n['relocks'] else '')
        if 'primary' in n:
            lock += '<small>' + ('自动为主' if n['primary'] == 'auto' else '我的为主') + '</small>'
        picks = '今晚不挑' if n['none'] else ''.join(_mine_pick(p, n.get('primary')) for p in n['picks'])
        others = ' · '.join(f'{_e(g["title"])} {g["n"]} 只 ' + (_signed(g['mean'] * 100, report._pctv) if g['mean'] is not None
                                                             else '待结算' if n['status'] == 'pending' else '—')
                            + (f'<small>{g["known"]} 只有结果</small>' if 0 < g['known'] < g['n'] else '')
                            for g in n['groups']) or '—'
        calls = '<br>'.join(_e(f'{label}{c["title"]} 猜{c["call"]} · {c["text"]}' + (
            '' if c['hit'] is None else ' · 对' if c['hit'] else ' · 不对') + (
            f' · 近 60 日{c["call"]}占 {c["base"] * 100:.0f}%' if c['base'] is not None else ''))
                            for key, label in (('market', '我的 · ' if 'primary' in n else ''), ('auto_market', '自动 · '))
                            for c in n.get(key) or []) or '—'
        trs.append(f'<tr><td class="name">{_md(n["day"])}</td><td class="code">{lock}</td><td class="ind msg">{picks}</td>'
                   f'<td class="ind msg">{others}</td><td class="ind msg">{calls}</td>'
                   f'<td class="c"><span class="st {"ok" if n["status"] == "paired" else "none"}">'
                   f'{_e(MINE_STATUS[n["status"]])}</span></td></tr>')
    out.append('<div class="tbl status-t mine"><table><thead><tr><th scope="col" class="name">信号日</th>'
               '<th scope="col" class="code">锁定</th><th scope="col" class="ind">挑的 · 第 2 天收盘卖</th>'
               '<th scope="col" class="ind">同类没挑的平均</th><th scope="col" class="ind">明天市场</th>'
               f'<th scope="col" class="c">状态</th></tr></thead><tbody>{"".join(trs)}</tbody></table></div>')
    if len(nights) > 30:
        out.append(f'<p class="note">只列最近 30 晚，一共 {len(nights)} 晚。</p>')
    return ''.join(out)


def shared(page):
    """线上打包和外部复制共用；已揭晓的独立名单只留本机。"""
    parts = page.split(LOCAL_START)
    return parts[0] + ''.join(part.partition(LOCAL_END)[2] for part in parts[1:])


def stable_shared(page):
    """只在核对批次时忽略打包后回写的两项结果及生成时间。"""
    page = re.sub(r'<p class="meta">生成于 \d\d-\d\d \d\d:\d\d</p>', '', page, count=1)
    page = re.sub(r'<tr><td class="name">(?:线上页推送|数据备份)<small>.*?</tr>', '', page, flags=re.S)
    marker = '<script type="application/json" class="v3-data">'
    links = page.partition('id="links-3d"')[2].partition(marker)[2].partition('</script>')[0]
    if not links:
        return page
    model = json.loads(links)
    label = '电脑端的数据链路：数据源、计划任务和结果，断了的标红'
    original = viz.block('links-3d', model, label)
    model.pop('generated',None)
    for node in model['nodes']:
        if node['id'] in ('online','backup'):
            node.update(state='idle',detail='')
    return page.replace(original, viz.block('links-3d', model, label), 1)


def _return(v):
    from .web import _signed

    if v is None:
        return '—'
    pct = round(v * 100, 2)
    return _signed(pct, lambda x: f'{x:+.2f}%') if pct else '0.00%'


def _duel_summary(stats):
    sides = (stats['mine'], stats['machine'])
    rows = [('个股胜率', [f'{s["win_rate"]:.1%}<small>{s["wins"]} / {s["n"]} 只</small>' for s in sides]),
            ('每晚平均收益', [_return(s['mean']) for s in sides]),
            ('收益领先', [f'{s["ahead"]} 晚' for s in sides])]
    body = ''.join(f'<tr><th scope="row" class="name">{k}</th><td>{a}</td><td>{b}</td></tr>' for k, (a, b) in rows)
    diff = stats['diff'] * 100
    gap = '双方每晚平均收益相同' if not diff else '每晚平均收益相差不到 0.01 个百分点'
    if abs(diff) >= .005:
        gap = f'我平均每晚比机器{"多" if diff > 0 else "少"} {abs(diff):.2f} 个百分点'
    return (f'<div class="tbl"><table class="duel-score"><thead><tr><th class="name" scope="col">可比 {stats["count"]} 晚</th>'
            f'<th scope="col">我</th><th scope="col">机器</th></tr></thead><tbody>{body}</tbody></table></div>'
            f'<p class="note">{gap} · 打平 {stats["ties"]} 晚</p>')


def _duel_night(n, latest):
    from .web import _e

    def at(key):
        return _e(n[key][5:16].replace('T', ' '))

    label = duel.STATUS[n['status']]
    shown = 'stocks' in n
    if not shown:
        text = f'机器 {at("machine_at")} 锁定 · {at("cutoff")} 截止' if n.get('machine_at') else '未能配对'
        if n['status'] == 'mismatch':
            text = '两份资料不同，未揭晓'
        return (f'<div class="duel-night"><div class="duel-head"><b>{_e(n["day"])}</b><span>{label}</span></div>'
                f'<p class="note">{text}</p></div>')
    result = n['scores'].get('d2')
    if result:
        label = f'我 {_return(result["mine"]["mean"])}　机器 {_return(result["machine"]["mean"])}'
    extra = f' · 揭晓后补记 {n["extra"]} 次' if n['extra'] else ''
    body = [f'<details class="duel-night"{" open" if latest else ""}><summary><b>{_e(n["day"])}</b>　{label}</summary>',
            f'<p class="note">我 {n["mine"]} 只 · 机器 {n["machine"]} 只 · {at("revealed_at")} 已揭晓{extra}</p>',
            f'<p class="note">锁定：我 {at("human_at")}，机器 {at("machine_at")} · {_e(n["rule"])}</p>']
    for group, heading in (('both', '共同'), ('mine', '仅我'), ('machine', '仅机器')):
        stocks = [s for s in n['stocks'] if s['group'] == group]
        if not stocks:
            continue
        body.append(f'<h3>{heading}<small>{len(stocks)} 只</small></h3>')
        for s in stocks:
            ret = '开盘涨停 · 留现金 0%' if s['cash'] else '　'.join(
                f'{k} {_return(s[v])}' for k, v in (('次日', 'day1'), ('2 日', 'd2'), ('3 日', 'd3')))
            body.append(f'<div class="duel-stock"><div class="duel-head"><b>{_e(s["name"])} <small>{_e(s["code"][2:])}</small></b>'
                        f'<span>{ret}</span></div>')
            if s['reason']:
                body.append(f'<p>{_e(s["reason"])}</p>')
            if group == 'both':
                a, b = s['plan'] or {}, s['auto'] or {}
                differences = []
                for key, title, table in (('mood', '情绪', user_picks.MOOD_FLOOR), ('trigger', '触发', user_picks.PLAN_TRIGGERS),
                                          ('price', '参考价', None), ('giveup', '放弃', user_picks.PLAN_GIVEUP)):
                    if a.get(key) != b.get(key):
                        values = [table[p[key]] if table else f'{p[key]:.2f}' for p in (a, b) if p.get(key) is not None]
                        if len(values) == 2:
                            differences.append(f'{title}：我 {values[0]}，机器 {values[1]}')
                text = '；'.join(differences) or ('共同条件一致' if a.keys() & b.keys() else '没有共同填写的条件')
                body.append(f'<p>{_e(text)}</p>')
            body.append('</div>')
    return ''.join(body) + '</details>'


def _duel(data):
    if not data:
        return '<p class="empty">还没有人机选股记录。</p>'
    counts = ' · '.join(f'{title} {data["counts"][key]} 晚' for key, title in duel.STATUS.items()
                        if key != 'paired' and data['counts'][key])
    lead = f'共 {len(data["nights"])} 晚 · 第 2 天可比 {data["d2"]["count"]} 晚' + (' · ' + counts if counts else '')
    out = [f'<p class="lead">{lead}</p>']
    if data['counts']['waiting'] or data['counts']['ready']:
        out.append('<p class="note">本机收取：复盘/揭晓选股.cmd · 下次盘后也会自动收取。揭晓后再锁只作补记。</p>')
    if data['d2']['count']:
        out.append(_duel_summary(data['d2']))
    for k, label in (('day1', '次日浮盈 · 未扣费'), ('d3', '第 3 天 · 已扣费')):
        if data[k]['count']:
            out.append(f'<details class="duel-more"><summary>{label} · {data[k]["count"]} 晚</summary>'
                       f'{_duel_summary(data[k])}</details>')
    out.extend(_duel_night(n, i == 0) for i, n in enumerate(data['nights'][:30]))
    out.append('<details class="duel-more"><summary>统计口径</summary><p class="note">双方同版、准时、有选股，且该周期结果全齐才比较。'
               '个股胜率是正收益只数占比，按晚、按代码去重。每晚组内等权，再把各晚等权平均；分别记录领先和打平。'
               '次日开盘至第 2 或第 3 个交易日收盘，扣 0.3% 成本；开盘涨停留现金算 0，跌停卖不出顺延。'
               '次日只看未扣费浮盈。预案价格不代表成交。统计含全部可比晚，明细列最近 30 晚。</p></details>')
    return ''.join(out)


def _hist_chart(rows: list[dict]) -> str:
    """每天一根：上面红柱是涨停家数，下面绿柱是跌停家数，底下一格是当天情绪。"""
    from .web import MOOD_CLASS, _e

    if not rows:
        return ''
    w, top, bottom = 22, 120, 70
    # 特别高的几天截断画（规则见 viz.clip_top）：按 cap 定比例，高过 cap 的画满一格、挖一道斜缝，数字照写实际的
    cap = viz.clip_top([[r.get('zt'), r.get('dt')] for r in rows])
    peak = cap or max(max(r.get('zt') or 0 for r in rows), max(r.get('dt') or 0 for r in rows), 1)
    width = w * len(rows)
    g = []
    for i, r in enumerate(rows):
        x = i * w + 3
        zt, dt = r.get('zt'), r.get('dt')
        cut_up, cut_down = bool(cap) and zt is not None and zt > cap, bool(cap) and dt is not None and dt > cap
        hz = top - 16 if cut_up else (zt or 0) / peak * (top - 16)
        hd = bottom - 6 if cut_down else (dt or 0) / peak * (bottom - 6)
        mood = MOOD_CLASS.get(r.get('mood'), 'gray')
        # 没取到的那天画虚线空框、写「缺」，和真的 0 家分开（手机上没有悬停提示可看）
        up = (f'<rect class="up" x="{x}" y="{top - hz:.1f}" width="{w - 6}" height="{hz:.1f}" rx="2"/>'
              + (_gap(x, w - 6, top - .82 * hz) if cut_up else '')
              + f'<text x="{x + (w - 6) / 2}" y="{top - hz - 3:.1f}">{zt}</text>' if zt is not None else
              f'<rect class="miss" x="{x}" y="{top - 24}" width="{w - 6}" height="24" rx="2"/>'
              f'<text x="{x + (w - 6) / 2}" y="{top - 27}">缺</text>')
        down = (f'<rect class="down" x="{x}" y="{top + 1}" width="{w - 6}" height="{hd:.1f}" rx="2"/>'
                + (_gap(x, w - 6, top + 1 + .82 * hd) + f'<text class="cutv" x="{x + (w - 6) / 2}" y="{top + 11}">{dt}</text>'
                   if cut_down else '') if dt is not None else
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
            + (f'<i class="cut"></i>带断口的超过 {cap:g} 家，截短了画，数字是实际家数' if cap else '')
            + '</p></div>')


def _gap(x, bw, y) -> str:
    """截断的柱子在 y 处挖一道往右上斜的缝（和面板同色）。"""
    return (f'<polygon class="gap" points="{x - 1},{y + 4:.1f} {x + bw + 1},{y + 1:.1f} '
            f'{x + bw + 1},{y - 4:.1f} {x - 1},{y - 1:.1f}"/>')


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
        source = sources.source_kind(snap)
        if source == sources.SINA_SOURCE:
            brief = {sources.EM_SINA_SOURCE: '东财＋新浪', sources.MIXED_SINA_SOURCE: '东财及腾讯＋新浪'}.get(snap, '腾讯＋新浪')
        elif source == '东财':
            brief = '东财及腾讯' if '腾讯补' in snap else '东财'
        else:
            brief = '腾讯' if source == sources.QQ_SOURCE or snap == '腾讯' else '待确认' if snap else '—'
        data = (brief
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
            '表里的主板主力净额只用东财汇总；「＋新浪」表示只在名单里显示新浪个股净额。「池子重建」= 东财涨停池那天不完整，按下一个交易日的昨日涨停名单补的，没有首封时间和炸板次数；'
            '「日线推算」= 涨停池没取到，涨停按日线推算；炸板池没取到则不报家数。「同花顺池子」= 东财的池子没取到，用的同花顺的同名池子'
            '（同花顺的跌停池没有封单、末封时间和连续跌停天数）。鼠标停上去看原话。'
            '「复盘」只有生成过网页的日子才能打开（线上版只放最新一天）。</p>')


def history_page(rows: list[dict], status: dict, generated: datetime, themes_ok: bool | None = None,
                 slots: dict | None = None, mine: dict | None = None, match: dict | None = None) -> str:
    """复盘/历史.html：数据链路、运行状态、我的挑选、每天的情绪和涨停跌停、能打开的历史复盘。
    themes_ok：最近一次复盘那天的题材文件在不在（None = 不知道）；slots 见 run_status.day_slots，mine 见 user_picks.review。"""
    from . import assets, plan_review
    from .web import _doc, _json, _section, nav

    span = f'{rows[0]["day"]} 到 {rows[-1]["day"]}，{len(rows)} 个交易日' if rows else '还没有'
    last = rows[-1] if rows else {}
    links = viz.pipeline(status or {}, last, themes_ok, slots)
    links['generated'] = generated.strftime('%Y-%m-%d %H:%M')
    if last:
        parts = [f'复盘 {last["day"]}']
        if last.get('flow_count') is not None and last.get('flow_total') is not None:
            parts.append(f'个股资金 {last["flow_count"]}/{last["flow_total"]} 只')
        if last.get('flow_source') == '新浪' or sources.source_kind(last.get('snap') or '') == sources.SINA_SOURCE:
            parts.append('主板净额 —（新浪不合计）')
        elif last.get('net_main') is not None:
            parts.append(f'主板净额 {last["net_main"]:+.2f} 亿')
        else:
            parts.append('主板净额 —（没取到）')
        links['context'] = ' · '.join(parts)
    research = ('<p><a class="local" href="因子研究.html">因子研究中心</a>　'
                '<span class="note">同日对照 · 市场环境 · 人机归因</span></p>'
                if (paths.REPORTS / '因子研究.html').is_file() else '')
    review = ''
    if rows and paths.HOME == paths.ROOT:
        batches = plan_review.recent([r['day'] for r in rows], generated)
        if batches:
            review = ('<div id="plan-history" class="plan-review"></div>'
                      f'<style>{assets.text("plan-review.css")}</style>'
                      f'<script>{assets.text("plan-review.js")}\nplanReview.history({_json(batches)});</script>')
    body = [f'<header class="top"><div><h1>历史复盘</h1><p>{span}</p></div>'
            f'<p class="meta">生成于 {generated:%m-%d %H:%M}</p></header>',
            _section('days', '每天的情绪', _hist_chart(rows) + _hist_table(rows)
                     + '<details class="history-3d"><summary>查看立体走势</summary>'
                     + viz.block('days-3d', viz.bars(rows), '每天涨停、炸板、跌停家数，立体柱子') + '</details>' if rows else
                     '<p class="empty">还没有整理过的交易日。</p>'),
            _section('mine', '我的挑选', LOCAL_START + review + _mine(mine) + LOCAL_END, '晚上锁定的票后来怎么样'),
            LOCAL_START + _section('duel', '人机选股', research + _duel(match), '次日开盘至第 2 天收盘 · 已扣费') + LOCAL_END,
            _section('links', '数据链路', viz.block('links-3d', links, '电脑端的数据链路：数据源、计划任务和结果，断了的标红'),
                     '蓝为正常，黄为注意，红为断线，灰为未使用'),
            _section('status', '运行状态', _slots(slots) + _status(status or {}))]
    return _doc('历史和运行状态', nav('历史', toc=HISTORY_TOC) + '<main class="wrap hist-wrap">\n' + '\n'.join(body) + '\n</main>\n'
                + viz.tag(), '''(() => {
  const now = new Date(Date.now()+8*3600e3).toISOString().slice(0,16);
  const ends = ['09:30','13:00','15:40'];
  document.querySelectorAll('.slots tr[data-day]').forEach(row => {
    row.querySelectorAll('td:not(.name)').forEach((cell,i) => {
      const label = cell.querySelector('.st.none');
      if (label && row.dataset.day+'T'+ends[i] <= now) {
        label.textContent = '快照已过期';
        label.className = 'st skip';
      }
    });
  });
})();''')
