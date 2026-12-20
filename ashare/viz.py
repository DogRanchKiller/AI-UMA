"""网页里的 3D 视图：数据链路（哪一环断了就标红）和每天涨停、炸板、跌停家数的立体柱子。

不加依赖、不联网：浏览器自带的 canvas 2D 自己做透视投影，手机上也能跑。canvas 画不出来时，
下面那行报警和逐项清单是普通文字，照样能看。动画只在看得见时跑；系统设了「减少动态效果」就不转、不闪。

链路的状态只有四种：正常（蓝）、注意（黄：用了备用、或者到点了还没记录）、断了（红）、没用上（灰）。
红绿在这个站里是涨跌，所以正常用蓝，不用绿。东财快照没取到、备用的腾讯（＋新浪）取全了时，东财那个点照样标红，
顶上那行只报黄色的「用了备用」（节点上的 backup 是备用的名字），不算链路断了。
"""
from __future__ import annotations

import json
import math
import statistics
from html import escape

from . import assets, sources

# 柱子图里特别高的那几天截断画：某天最高那根超过各天最高那根中位数的 CLIP 倍，纵轴就按其余天里最高的数取整，
# 超出纵轴顶的柱子画断口、写实际数。至少 CLIP_DAYS 天有数才这样做。viz.js 的 clipAt、ticks 是同一个规则
CLIP, CLIP_DAYS = 2.5, 4


def nice_top(peak: float) -> float:
    """纵轴顶：大约四格，步长取 1、2、2.5、5 乘 10 的幂（10 以下不用 2.5），和 viz.js 的 ticks 一样。"""
    raw = max(peak, 1) / 4
    p = 10 ** math.floor(math.log10(raw))
    m = raw / p
    step = (1 if m <= 1 else 2 if m <= 2 else 2.5 if m <= 2.5 and p >= 10 else 5 if m <= 5 else 10) * max(1, p)
    return max(step, math.ceil(peak / step) * step)


def clip_top(days) -> float | None:
    """days 是每天几根柱子的数（None = 没取到）。要截断时返回纵轴顶，高过它的柱子截断画；不用截断时 None。"""
    tops = [max(v for v in vs if v is not None) for vs in days if any(v is not None for v in vs)]
    if len(tops) < CLIP_DAYS:
        return None
    limit = statistics.median(tops) * CLIP
    rest = [v for v in tops if v <= limit]
    if len(rest) == len(tops) or not rest or max(rest) <= 0:
        return None
    top = nice_top(max(rest))
    return top if max(tops) > top else None

WORD = {'ok': '正常', 'warn': '注意', 'err': '断了', 'idle': '没用上'}
RANK = {'ok': 0, 'idle': 1, 'warn': 2, 'err': 3}
TASK_STATE = {'ok': 'ok', 'skip': 'idle', 'error': 'err'}
TASK_WORD = {'ok': '完成', 'skip': '跳过', 'error': '出错'}

# 电脑端这条链：数据源 → 计划任务 → 结果。due 是交易日该跑完的北京时间，过了还没记录，页面上标「注意」
TASKS = (('auction', '竞价对照', '09:26', 15, (0, .35, -1.6)), ('midday', '午间资金', '11:35', 15, (0, .35, -.55)),
         ('close', '盘后复盘', '15:40', 30, (0, .35, .55)), ('note', '点评', '', 0, (0, .35, 1.6)))
# 收盘快照的来源不能证明竞价、午间走了哪一路。
EDGES = (('em', 'close'), ('qq', 'close'),
         ('pool', 'close'), ('ths', 'close'), ('auction', 'page'), ('midday', 'page'), ('close', 'page'),
         ('close', 'backup'), ('page', 'online'), ('note', 'online'))


def _task(key: str, st: dict | None) -> tuple[str, str, str]:
    if not st:
        return 'idle', '还没有记录', ''
    state = TASK_STATE.get(st.get('result'), 'warn')
    at = str(st.get('at') or '')
    msg = str(st.get('msg') or '')
    word = TASK_WORD.get(st.get('result'), '结果不明')
    if key == 'online' and state == 'ok' and msg.startswith('线上页已推送：'):
        msg = '线上页已推送'
    if st.get('note'):
        msg += f'（{st["note"]}）'
    if state == 'ok':
        result = msg.removeprefix('完成：') if msg != word else ''
    else:
        result = msg if msg.startswith(word) else word + (f'：{msg}' if msg else '')
    return state, f'{at[5:]} {result}'.strip(), at


def _sources(row: dict | None, themes_ok: bool | None) -> list[dict]:
    row = row or {}
    day = row.get('day') or ''
    snap = row.get('snap') or ''
    source = sources.source_kind(snap)
    fallback = '腾讯行情'
    qq = ('idle', '备用：东财取不到时才用')
    if not snap:
        em = ('idle', '还没有收盘快照')
    elif source == '东财':
        if '腾讯补' in snap:
            em = ('warn', f'{day} 东财快照缺票，{snap}')
            qq = ('ok', f'{day} 补了东财缺的票')
        else:
            em = ('ok', f'{day} 收盘快照取自东财')
    elif snap in (sources.EM_SINA_SOURCE, sources.MIXED_SINA_SOURCE):
        mixed = snap == sources.MIXED_SINA_SOURCE
        fallback = '腾讯行情＋新浪资金' if mixed else '新浪资金'
        em = ('warn', f'{day} {snap}')
        qq = ('ok', f'{day} ' + ('腾讯补行情，' if mixed else '') + '新浪提供个股资金净额，不算主板合计')
    elif source in (sources.QQ_SOURCE, sources.SINA_SOURCE) or snap == '腾讯':
        em = ('err', f'{day} 东财快照没取到，改用{snap}')
        qq = ('ok', f'{day} 收盘快照用的腾讯（东财没取到）')
        if source == sources.SINA_SOURCE:
            fallback = '腾讯行情＋新浪资金'
            qq = ('ok', f'{day} 腾讯提供行情，新浪提供个股资金净额，不算主板合计')
    else:
        em = ('warn', f'{day} 快照来源待确认')
    kind = row.get('source_kind')
    if not day:
        pool = ('idle', '还没有复盘')
    elif kind == 'bars':
        pool = ('err', f'{day} 涨停池没取到，涨停、炸板按日线推算')
    elif kind == 'rebuilt':
        pool = ('warn', f'{day} 涨停池不完整，按下一个交易日的昨日涨停池重建')
    elif kind in ('ths', 'incomplete'):
        pool = ('warn', f'{day} {row.get("source") or "池子没取全"}')
    elif missing := [label for k, label in (('zt', '涨停'), ('zb', '炸板'), ('dt', '跌停'))
                     if k in row and row[k] is None]:
        pool = ('warn', f'{day} 没取到：{"、".join(missing)}家数')
    else:
        # source 里别的提示（资金没取到、日线缺天）不是池子的问题
        pool = ('ok', f'{day} 涨停、炸板、跌停池都取到了')
    ths = {True: ('ok', f'{day} 涨停原因和最强概念已存'), False: ('warn', f'{day} 题材没取到（不影响复盘）'),
           None: ('idle', '还没有记录')}[themes_ok]
    out = []
    for nid, label, (state, detail), z in (('em', '东财行情', em, -1.6), ('qq', fallback, qq, -.55),
                                           ('pool', '东财涨停池', pool, .55), ('ths', '同花顺题材', ths, 1.6)):
        out.append({'id': nid, 'label': label, 'state': state, 'detail': detail, 'pos': [-2.5, 0, z], 'kind': 'src'})
    if row.get('partial_snapshot') or '快照只取到' in (row.get('source') or ''):
        detail = f'{day} ' + (row.get('source') or '快照未取全，主板成交额和涨跌家数缺数')
        if em[0] == 'err':
            out[1].update(detail=detail, word='未取全')
        else:
            out[0].update(state='warn', detail=detail, word='未取全')
    elif em[0] == 'err':
        out[0]['backup'] = fallback
    elif source == '东财' and row.get('flow_total') and row.get('net_main') is None:
        out[0].update(state='warn', word='资金不全', detail=em[1] + '，主板资金合计没取到')
    return out


def pipeline(status: dict, row: dict | None, themes_ok: bool | None, slots: dict | None = None) -> dict:
    """历史页的「数据链路」。status 是 data/status.json，row 是最近一次复盘那天（daily.history_rows 的最后一行）。"""
    nodes = _sources(row, themes_ok)
    row = row or {}
    day = row.get('day')
    latest = row.get('latest_day', day)
    saved = next((r for r in (slots or {}).get('rows', []) if r['day'] == day), {})
    for key, label, due, grace, pos in TASKS:
        st = status.get(key) or {}
        state, detail, at = _task(key, st)
        # 18:00 补跑会覆盖 15:40 的成功记录。只在同日复盘和网页都已落地时认作完成。
        if (key == 'close' and day and at[:10] == day and st.get('result') == 'skip'
                and st.get('msg') == f'{day} 已经整理过' and row.get('page') and row.get('published') and latest == day):
            start = saved.get('close', {}).get('note', '')
            state, detail = 'ok', f'{day[5:]} {start} 已整理，{at[11:]} 跳过重复整理'.replace('  ', ' ')
        elif (key in ('auction', 'midday') and st.get('result') == 'skip' and st.get('msg') != '今天不是交易日'
              and not (day and at[:10] == day and saved.get(key, {}).get('state') == 'ok')):
            state = 'warn'
        word = '已完成' if state == 'ok' else '已跳过' if state == 'idle' and at else WORD[state]
        nodes.append({'id': key, 'label': label, 'state': state, 'detail': detail, 'pos': list(pos), 'kind': 'task',
                      'at': at, 'due': due, 'grace': grace, 'word': word})
    close = next(n for n in nodes if n['id'] == 'close')
    page = (('err', f'盘后出错，最近的复盘摘要是 {day} 的') if close['state'] == 'err' and day else
            ('warn', f'{day} 已整理，网页还没写出来（发布中断，下次盘后会补）') if day and (row.get('page') is False or row.get('published') is False) else
            ('warn', f'摘要是 {day} 的，最新.html 的复盘日期未核实') if day and not latest else
            ('warn', f'摘要是 {day} 的，最新.html 的复盘日期为 {latest}') if day and latest != day else
            ('ok', f'复盘/最新.html 是 {day} 的') if day else ('idle', '还没有复盘'))
    on_state, on_detail, _ = _task('online', status.get('online'))
    bk_state, bk_detail, _ = _task('backup', status.get('backup'))
    for nid, label, (state, detail), z in (('page', '本机网页', page, -1.05), ('online', '线上页 ashare-live', (on_state, on_detail), 0),
                                           ('backup', '私库备份 ashare-data', (bk_state, bk_detail), 1.05)):
        nodes.append({'id': nid, 'label': label, 'state': state, 'detail': detail, 'pos': [2.5, .7, z], 'kind': 'out'})
    if status.get('market-links'):
        state, detail, _ = _task('market-links', status['market-links'])
        nodes.append(dict(id='market-links', label='多源试采', state=state, detail=detail,
                          pos=[2.5, .7, 2.1], kind='out'))
    layers = [{'label': '数据源', 'pos': [-2.5, -.45, -2.5]}, {'label': '计划任务', 'pos': [0, -.1, -2.5]},
              {'label': '结果', 'pos': [2.5, .25, -2]}]
    return {'kind': 'links', 'nodes': nodes, 'edges': [list(e) for e in EDGES], 'layers': layers}


LIVE = (('flow', '东财资金', '每 2 分钟 2 个请求', [-2.2, 0, -0.95]), ('pools', '东财涨停池', '每 2 分钟 3 个请求', [-2.2, 0, 1.5]),
        ('quotes', '腾讯行情', '每分钟 1 个请求', [2.2, 0, -0.95]), ('list', '电脑端复盘', '名单和情绪对照', [2.2, 0, 1.5]))


def live_links(online: bool) -> dict:
    """盘中页的链路：浏览器自己取的三路行情，加上电脑端（线上版是 data.json）给的名单。
    这里只是打开页面那一刻的样子，之后由盘中页脚本按取数结果改状态。"""
    nodes = [{'id': 'page', 'label': '本页', 'state': 'ok', 'detail': '', 'pos': [0, .7, 0], 'kind': 'hub'}]
    for nid, label, detail, pos in LIVE:
        if nid == 'list' and online:
            label, detail = '名单和点评', '线上 data.json，输对密码才解得开'
        nodes.append({'id': nid, 'label': label, 'state': 'idle', 'detail': detail + ' · 正在取数…', 'pos': pos,
                      'kind': 'src'})
    return {'kind': 'links', 'nodes': nodes, 'edges': [[nid, 'page'] for nid, *_ in LIVE], 'layers': []}


def bars(rows: list[dict], last: int = 30) -> dict | None:
    """每天三根柱：涨停（红）、炸板（黄）、跌停（绿）。没取到的那天画成虚线空框，不当 0。"""
    rows = rows[-last:]
    if not rows:
        return None
    series = [('涨停', 'up', 'zt'), ('炸板', 'mid', 'zb'), ('跌停', 'down', 'dt')]
    return {'kind': 'bars', 'cols': [r['day'][5:] for r in rows],
            'rows': [{'label': label, 'color': color, 'values': [r.get(k) for r in rows]} for label, color, k in series]}


def worst(model: dict) -> str:
    return max((n['state'] for n in model.get('nodes', [])), key=RANK.get, default='ok')


def _json(model) -> str:
    # 名称和说明里的 < 全部转义，</script> 不会提前结束脚本
    return json.dumps(model, ensure_ascii=False, separators=(',', ':')).replace('<', '\\u003c')


def _items(model: dict) -> str:
    return ''.join(f'<li class="s-{n["state"]}"><span class="d"></span><span><strong>{escape(n["label"])}</strong> {escape(n.get("word") or WORD[n["state"]])}'
                   f'{" · " + escape(n["detail"]) if n.get("detail") else ""}</span></li>'
                   for n in model.get('nodes', []) if n.get('kind') != 'hub')


def alarm(model: dict) -> tuple[str, str]:
    """(状态, 报警那一行)。页面脚本会按当前时间再算一次（到点没跑的任务），这里是生成时的样子。"""
    nodes = [n for n in model.get('nodes', []) if n.get('kind') != 'hub']
    bad = [n['label'] for n in nodes if n['state'] == 'err' and not n.get('backup')]
    spare = [f'{n["label"]}没取到，用了{n["backup"]}' for n in nodes if n['state'] == 'err' and n.get('backup')]
    warn = [n['label'] for n in nodes if n['state'] == 'warn']
    if bad:
        more = len(warn) + len(spare)
        return 'err', f'链路报警：{len(bad)} 处断了（{"、".join(bad)}）' + (f'，另有 {more} 处要注意' if more else '')
    if spare or warn:
        return 'warn', '；'.join(spare + ([f'{len(warn)} 处要注意（{"、".join(warn)}）'] if warn else []))
    hub = next((n for n in model.get('nodes', []) if n.get('kind') == 'hub'), None)
    if hub and all(n['id'] == 'list' or n['state'] == 'idle' for n in nodes):
        return 'idle', hub.get('pause') or '等待取数'
    if nodes and all(n['state'] == 'idle' for n in nodes):
        return 'idle', '等待取数'
    return 'ok', '链路正常'


def block(vid: str, model: dict | None, label: str, hint: str = '', live: bool = False) -> str:
    """一个 3D 视图。链路图上面一行报警、下面逐项清单；柱子图只有画布和说明。
    live：状态由页面脚本自己更新（盘中页），不按「到点没跑」重算。"""
    if not model:
        return ''
    links = model['kind'] == 'links'
    top = ''
    if links:
        state, text = alarm(model)
        top = f'<p class="v3-alarm s-{state}" role="status">{escape(text)}</p>'
        if model.get('context'):
            top += f'<p class="v3-context">{escape(model["context"])}</p>'
    tip = hint or ('拖动可以转 · 点一个圆看详情' if links else '拖动可以转 · 点一根柱子看数')
    if not links:    # 柱子图的图例写成网页文字，不画在立体图里；有柱子截断时页面脚本填 .v3-cut 那一项
        top = ('<p class="v3-legend">' + ''.join(f'<span class="{escape(r["color"])}">{escape(r["label"])}</span>'
                                                 for r in model['rows']) + '<span class="v3-cut" hidden></span></p>')
    return (f'<div class="panel v3{"" if links else " v3-bars"}" id="{vid}"{" data-live=\"1\"" if live else ""}>{top}<div class="v3-stage">'
            f'<canvas tabindex="0" role="img" aria-label="{escape(label)}"></canvas>'
            f'<p class="v3-cap" aria-live="polite">{escape(tip)}</p></div>'
            + (f'<ul class="v3-list">{_items(model)}</ul>' if links else '')
            + f'<script type="application/json" class="v3-data">{_json(model)}</script></div>')


def tag() -> str:
    return f'<script>{SCRIPT}</script>\n'


SCRIPT = assets.text('viz.js')

CSS = assets.text('viz.css')
