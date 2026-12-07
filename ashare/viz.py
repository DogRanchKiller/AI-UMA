"""网页里的 3D 视图：数据链路（哪一环断了就标红）和每天涨停、炸板、跌停家数的立体柱子。

不加依赖、不联网：浏览器自带的 canvas 2D 自己做透视投影，手机上也能跑。canvas 画不出来时，
下面那行报警和逐项清单是普通文字，照样能看。动画只在看得见时跑；系统设了「减少动态效果」就不转、不闪。

链路的状态只有四种：正常（蓝）、注意（黄：用了备用、或者到点了还没记录）、断了（红）、没用上（灰）。
红绿在这个站里是涨跌，所以正常用蓝，不用绿。
"""
from __future__ import annotations

import json
from html import escape

WORD = {'ok': '正常', 'warn': '注意', 'err': '断了', 'idle': '没用上'}
RANK = {'ok': 0, 'idle': 1, 'warn': 2, 'err': 3}
TASK_STATE = {'ok': 'ok', 'skip': 'idle', 'error': 'err'}
TASK_WORD = {'ok': '完成', 'skip': '跳过', 'error': '出错'}

# 电脑端这条链：数据源 → 计划任务 → 结果。due 是交易日该跑完的北京时间，过了还没记录，页面上标「注意」
TASKS = (('auction', '竞价对照', '09:26', 15, (0, .35, -1.6)), ('midday', '午间资金', '11:35', 15, (0, .35, -.55)),
         ('close', '盘后复盘', '15:40', 30, (0, .35, .55)), ('note', '点评', '', 0, (0, .35, 1.6)))
EDGES = (('em', 'auction'), ('em', 'midday'), ('em', 'close'), ('qq', 'auction'), ('qq', 'midday'), ('qq', 'close'),
         ('pool', 'close'), ('ths', 'close'), ('auction', 'page'), ('midday', 'page'), ('close', 'page'),
         ('close', 'backup'), ('page', 'online'), ('note', 'online'))


def _task(key: str, st: dict | None) -> tuple[str, str, str]:
    if not st:
        return 'idle', '还没有记录', ''
    state = TASK_STATE.get(st.get('result'), 'warn')
    at = str(st.get('at') or '')
    msg = str(st.get('msg') or '')
    word = TASK_WORD.get(st.get('result'), '结果不明')
    return state, f'{at[5:]} {word}' + (f'：{msg}' if msg and msg != '完成' else ''), at


def _sources(row: dict | None, themes_ok: bool | None) -> list[dict]:
    row = row or {}
    day = row.get('day') or ''
    snap = row.get('snap') or ''
    if not snap:
        em = ('idle', '还没有收盘快照')
    elif snap.startswith('东财'):
        em = (('warn', f'{day} 东财快照缺票，{snap}') if '腾讯补' in snap else ('ok', f'{day} 收盘快照取自东财'))
    else:
        em = ('err', f'{day} 东财快照没取到，改用{snap}')
    qq = (('ok', f'{day} 收盘快照用的腾讯（东财没取到）') if snap.startswith('腾讯')
          else ('ok', f'{day} 补了东财缺的票') if '腾讯补' in snap
          else ('idle', '备用：东财取不到时才用'))
    if '新浪' in snap:
        qq = ('ok', f'{day} 腾讯提供行情，新浪提供个股资金净额，不算主板合计')
    kind = row.get('source_kind')
    if not day:
        pool = ('idle', '还没有复盘')
    elif kind == 'bars':
        pool = ('err', f'{day} 涨停池没取到，涨停、炸板按日线推算')
    elif kind == 'rebuilt':
        pool = ('warn', f'{day} 涨停池不完整，按下一个交易日的昨日涨停池重建')
    elif kind in ('ths', 'incomplete'):
        pool = ('warn', f'{day} {row.get("source") or "池子没取全"}')
    else:
        # source 里别的提示（资金没取到、日线缺天）不是池子的问题
        pool = ('ok', f'{day} 涨停、炸板、跌停池都取到了')
    ths = {True: ('ok', f'{day} 涨停原因和最强概念已存'), False: ('warn', f'{day} 题材没取到（不影响复盘）'),
           None: ('idle', '还没有记录')}[themes_ok]
    out = []
    fallback = '腾讯行情＋新浪资金' if '新浪' in snap else '腾讯行情'
    for nid, label, (state, detail), z in (('em', '东财行情', em, -1.6), ('qq', fallback, qq, -.55),
                                           ('pool', '东财涨停池', pool, .55), ('ths', '同花顺题材', ths, 1.6)):
        out.append({'id': nid, 'label': label, 'state': state, 'detail': detail, 'pos': [-2.5, 0, z], 'kind': 'src'})
    return out


def pipeline(status: dict, row: dict | None, themes_ok: bool | None) -> dict:
    """历史页的「数据链路」。status 是 data/status.json，row 是最近一次复盘那天（daily.history_rows 的最后一行）。"""
    nodes = _sources(row, themes_ok)
    for key, label, due, grace, pos in TASKS:
        state, detail, at = _task(key, status.get(key))
        nodes.append({'id': key, 'label': label, 'state': state, 'detail': detail, 'pos': list(pos), 'kind': 'task',
                      'at': at, 'due': due, 'grace': grace})
    close = next(n for n in nodes if n['id'] == 'close')
    day = (row or {}).get('day')
    page = (('err', f'盘后出错，最新复盘还是 {day} 的') if close['state'] == 'err' and day else
            ('warn', f'{day} 已整理，网页还没写出来（发布中断，下次盘后会补）') if day and (row.get('page') is False or row.get('published') is False) else
            ('ok', f'复盘/最新.html 是 {day} 的') if day else ('idle', '还没有复盘'))
    on_state, on_detail, _ = _task('online', status.get('online'))
    bk_state, bk_detail, _ = _task('backup', status.get('backup'))
    for nid, label, (state, detail), z in (('page', '本机网页', page, -1.05), ('online', '线上页 ashare-live', (on_state, on_detail), 0),
                                           ('backup', '私库备份 ashare-data', (bk_state, bk_detail), 1.05)):
        nodes.append({'id': nid, 'label': label, 'state': state, 'detail': detail, 'pos': [2.5, .7, z], 'kind': 'out'})
    layers = [{'label': '数据源', 'pos': [-2.5, -.45, -2.5]}, {'label': '计划任务', 'pos': [0, -.1, -2.5]},
              {'label': '结果', 'pos': [2.5, .25, -2]}]
    return {'kind': 'links', 'nodes': nodes, 'edges': [list(e) for e in EDGES], 'layers': layers}


LIVE = (('flow', '东财资金', '每分钟 2 个请求', [-2.2, 0, -0.95]), ('pools', '东财涨停池', '每分钟 3 个请求', [-2.2, 0, 1.5]),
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
    return ''.join(f'<li class="s-{n["state"]}"><span class="d"></span><span><strong>{escape(n["label"])}</strong> {WORD[n["state"]]}'
                   f'{" · " + escape(n["detail"]) if n.get("detail") else ""}</span></li>'
                   for n in model.get('nodes', []) if n.get('kind') != 'hub')


def alarm(model: dict) -> tuple[str, str]:
    """(状态, 报警那一行)。页面脚本会按当前时间再算一次（到点没跑的任务），这里是生成时的样子。"""
    nodes = [n for n in model.get('nodes', []) if n.get('kind') != 'hub']
    bad = [n['label'] for n in nodes if n['state'] == 'err']
    warn = [n['label'] for n in nodes if n['state'] == 'warn']
    if bad:
        return 'err', f'链路报警：{len(bad)} 处断了（{"、".join(bad)}）' + (f'，另有 {len(warn)} 处要注意' if warn else '')
    if warn:
        return 'warn', f'{len(warn)} 处要注意（{"、".join(warn)}）'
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
    tip = hint or ('拖动可以转 · 点一个圆看详情' if links else '拖动可以转 · 点一根柱子看数')
    return (f'<div class="panel v3" id="{vid}"{" data-live=\"1\"" if live else ""}>{top}<div class="v3-stage">'
            f'<canvas tabindex="0" role="img" aria-label="{escape(label)}"></canvas>'
            f'<p class="v3-cap" aria-live="polite">{escape(tip)}</p></div>'
            + (f'<ul class="v3-list">{_items(model)}</ul>' if links else '')
            + f'<script type="application/json" class="v3-data">{_json(model)}</script></div>')


def tag() -> str:
    return f'<script>{SCRIPT}</script>\n'


SCRIPT = r"""
(() => {
'use strict';
const COLOR = {ok: '#64d2ff', warn: '#e8b339', err: '#ff453a', idle: '#6b7380', hub: '#7aa7ff',
               up: '#f6465d', mid: '#e8b339', down: '#0ecb81'};
// 画布上的字、地面格子和描边跟着系统的浅色 / 深色换；状态和涨跌的填充色两边一样
const INKS = {
  dark: {text: '#e8eaef', halo: 'rgba(11,13,17,.85)', dim: '#a7afbc', layer: 'rgba(167,175,188,.55)', err: '#ff6961',
         grid: [122, 167, 255, .16, .07], ring: '#fff', miss: 'rgba(167,175,188,.6)', seam: 'rgba(0,0,0,.25)', row: {}},
  light: {text: '#1d1d1f', halo: 'rgba(255,255,255,.9)', dim: '#6a6a6f', layer: 'rgba(60,60,67,.5)', err: '#d70015',
          grid: [0, 102, 204, .2, .09], ring: '#1d1d1f', miss: 'rgba(60,60,67,.4)', seam: 'rgba(0,0,0,.15)',
          row: {up: '#d70015', mid: '#9c5b00', down: '#1a7f37'}}};
const lightQ = typeof matchMedia === 'function' ? matchMedia('(prefers-color-scheme: light)') : null;
let INK = INKS[lightQ && lightQ.matches ? 'light' : 'dark'];
const RANK = {ok: 0, idle: 1, warn: 2, err: 3};
const WORD = {ok: '正常', warn: '注意', err: '断了', idle: '没用上'};
const H8 = 8 * 3600e3;
const esc = s => String(s).replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
const rgb = hex => { const n = parseInt(hex.slice(1), 16); return [n >> 16, n >> 8 & 255, n & 255]; };
const rgba = (hex, a) => 'rgba(' + rgb(hex).join(',') + ',' + a + ')';
const tone = (hex, k) => 'rgb(' + rgb(hex).map(v => Math.max(0, Math.min(255, Math.round(v * k)))).join(',') + ')';

// —— 链路的状态：到点没跑的任务标「注意」（不知道今天是不是休市，所以不标红）；线的颜色跟着两头的点走 ——
function prep(model, ms) {
  const d = new Date(ms + H8), day = d.toISOString().slice(0, 10), wd = d.getUTCDay();
  const min = d.getUTCHours() * 60 + d.getUTCMinutes();
  const nodes = model.nodes.map(n => Object.assign({}, n));
  for (const n of nodes) {
    if (!n.due || n.state === 'err' || wd === 0 || wd === 6) continue;
    const [h, m] = n.due.split(':').map(Number);
    if (min < h * 60 + m + (n.grace || 20) || (n.at && n.at.slice(0, 10) >= day)) continue;
    n.state = 'warn';
    n.detail = '今天 ' + n.due + ' 该跑，到现在没有记录' + (n.at ? '（上次 ' + n.at.slice(5) + '）' : '') + '；休市日不用管';
  }
  const by = Object.fromEntries(nodes.map(n => [n.id, n]));
  const worse = (a, b) => RANK[a] >= RANK[b] ? a : b;
  const edges = (model.edges || []).filter(([a, b]) => by[a] && by[b]).map(([a, b]) => {
    const A = by[a], B = by[b];
    // 数据源出去的线只看数据源；任务到结果的线看两头里差的那个
    const state = A.kind === 'src' || A.kind === 'hub' ? (A.kind === 'hub' ? B.state : A.state) : worse(A.state, B.state);
    return {a: A, b: B, state};
  });
  return {nodes, edges};
}

function summary(nodes) {
  const own = nodes.filter(n => n.kind !== 'hub');
  const bad = own.filter(n => n.state === 'err').map(n => n.label), warn = own.filter(n => n.state === 'warn').map(n => n.label);
  if (bad.length) return ['err', '链路报警：' + bad.length + ' 处断了（' + bad.join('、') + '）' + (warn.length ? '，另有 ' + warn.length + ' 处要注意' : '')];
  if (warn.length) return ['warn', warn.length + ' 处要注意（' + warn.join('、') + '）'];
  if (own.length && own.every(n => n.state === 'idle')) return ['idle', '等待取数'];
  return ['ok', '链路正常'];
}

// 报警行和逐项清单是普通文字：画布出不来时也照样更新
function words(box, model) {
  const view = prep(model, Date.now());
  const [state, text] = summary(view.nodes), al = box.querySelector('.v3-alarm'), ul = box.querySelector('.v3-list');
  if (al) { al.className = 'v3-alarm s-' + state; al.textContent = text; }
  if (ul) ul.innerHTML = items(view.nodes);
  return view;
}

function items(nodes) {
  return nodes.filter(n => n.kind !== 'hub').map(n => '<li class="s-' + n.state + '"><span class="d"></span><span><strong>' + esc(n.label) + '</strong> ' +
    WORD[n.state] + (n.detail ? ' · ' + esc(n.detail) : '') + '</span></li>').join('');
}

// —— 透视投影：绕竖轴转 yaw、再绕横轴转 pitch，相机在 dist 远处 ——
function camera(w, h, yaw, pitch, R, mid, zoom) {
  const cy = Math.cos(yaw), sy = Math.sin(yaw), cp = Math.cos(pitch), sp = Math.sin(pitch), dist = R * 3.2;
  const focal = Math.min(w * 0.5, h * 0.86) * zoom * dist / R;
  return p => {
    const x = p[0] * cy - p[2] * sy, z = p[0] * sy + p[2] * cy;
    // 相机在斜上方：远处（z 大）的点在屏幕上更靠上，高处的点离相机更近
    const y = p[1] * cp + z * sp, z2 = z * cp - p[1] * sp, depth = dist + z2, s = focal / depth;
    return {x: w / 2 + x * s, y: h * mid - y * s, z: depth, s: s / focal * dist};
  };
}

const still = typeof matchMedia === 'function' && matchMedia('(prefers-reduced-motion: reduce)').matches;
const scenes = new Map(), plain = new Map();

class Scene {
  constructor(box) {
    this.box = box;
    this.cv = box.querySelector('canvas');
    this.ctx = this.cv.getContext('2d');
    this.cap = box.querySelector('.v3-cap');
    this.hint = this.cap ? this.cap.textContent : '';
    this.yaw = -0.4; this.pitch = 0.8; this.t0 = performance.now(); this.rest = 0; this.pick = null; this.marks = [];
    this.visible = true; this.raf = 0; this.last = 0;
    this.font = getComputedStyle(document.body).fontFamily;
    this.bind();
  }
  set(model) {
    this.model0 = this.model;
    this.model = model;
    if (model.kind === 'links') {
      this.view = words(this.box, model);
      this.R = 3.1;
    } else {
      this.R = 3.4;
      if (!this.model0) this.yaw = -0.28;
    }
    if (this.pick && !this.find(this.pick.id)) this.pick = null;
    this.say();
    this.kick();
  }
  find(id) { return this.marks.find(m => m.id === id); }
  bind() {
    const cv = this.cv;
    let drag = null;
    cv.addEventListener('pointerdown', e => {
      drag = {x: e.clientX, y: e.clientY, yaw: this.yaw, pitch: this.pitch, moved: 0, touch: e.pointerType !== 'mouse'};
      if (cv.setPointerCapture) cv.setPointerCapture(e.pointerId);
    });
    cv.addEventListener('pointermove', e => {
      if (!drag) return;
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      drag.moved = Math.max(drag.moved, Math.abs(dx) + Math.abs(dy));
      this.yaw = drag.yaw + dx * 0.009;
      // 手机上竖着划是翻页，只有鼠标能上下转
      if (!drag.touch) this.pitch = Math.max(0.12, Math.min(1.25, drag.pitch + dy * 0.006));
      this.rest = performance.now() + 9e3;
      this.kick();
    });
    const end = e => {
      if (!drag) return;
      if (drag.moved < 6) this.tap(e);
      drag = null;
    };
    cv.addEventListener('pointerup', end);
    cv.addEventListener('pointercancel', () => { drag = null; });
    cv.addEventListener('keydown', e => {
      const k = {ArrowLeft: -0.2, ArrowRight: 0.2}[e.key];
      if (k === undefined) return;
      e.preventDefault();
      this.yaw += k;
      this.rest = performance.now() + 9e3;
      this.kick();
    });
    if (window.IntersectionObserver) {
      new IntersectionObserver(es => { this.visible = es[es.length - 1].isIntersecting; this.kick(); }).observe(this.box);
    }
    document.addEventListener('visibilitychange', () => this.kick());
    if (window.ResizeObserver) new ResizeObserver(() => this.kick()).observe(this.box);
  }
  tap(e) {
    const r = this.cv.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
    let best = null, bd = 30;
    for (const m of this.marks) {
      const d = Math.hypot(m.x - x, m.y - y);
      if (d < bd) { bd = d; best = m; }
    }
    this.pick = best && (!this.pick || this.pick.id !== best.id) ? best : null;
    this.say();
    this.kick();
  }
  say() {
    if (!this.cap) return;
    const m = this.pick && this.find(this.pick.id);
    this.cap.textContent = m ? m.text : this.hint;
    this.cap.classList.toggle('on', !!m);
  }
  kick() {
    if (!this.raf) this.raf = requestAnimationFrame(t => { this.raf = 0; this.frame(t); });
  }
  moving() { return !still && this.visible && !document.hidden; }
  frame(t) {
    if (!this.model) return;
    // 自己转是在当前角度左右慢慢摆（约 ±7°），不整圈转：整圈转时近处的点会转到画布下沿外面
    if (this.moving() && t > this.rest) {
      if (this.home === undefined || this.homeYaw !== this.yaw) { this.home = this.yaw; this.sway = 0; }
      this.sway += Math.min(64, t - (this.last || t)) * 0.0004;
      this.yaw = this.homeYaw = this.home + Math.sin(this.sway) * 0.12;
    }
    this.last = t;
    this.draw((t - this.t0) / 1000);
    // 动起来时大约 30 帧一秒就够，省电
    if (this.moving()) setTimeout(() => this.kick(), 33);
  }
  draw(sec) {
    const cv = this.cv, w = cv.clientWidth, h = cv.clientHeight, dpr = Math.min(2, window.devicePixelRatio || 1);
    if (!w || !h) return;
    if (cv.width !== Math.round(w * dpr) || cv.height !== Math.round(h * dpr)) {
      cv.width = Math.round(w * dpr); cv.height = Math.round(h * dpr);
    }
    const g = this.ctx;
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, w, h);
    const links = this.model.kind === 'links', P = camera(w, h, this.yaw, this.pitch, this.R, links ? 0.5 : 0.56, (links ? 1 : 0.72) * (w < 520 ? (links ? 0.82 : 1.3) : 1));
    this.marks = [];
    this.floor(g, P);
    if (this.model.kind === 'links') this.links(g, P, sec, w);
    else this.bars(g, P, w);
  }
  text(g, s, x, y, size, color, align) {
    g.font = (size || 12) + 'px ' + this.font;
    g.textAlign = align || 'center';
    g.textBaseline = 'middle';
    g.lineWidth = 3;
    g.strokeStyle = INK.halo;
    g.strokeText(s, x, y);
    g.fillStyle = color || INK.text;
    g.fillText(s, x, y);
  }
  floor(g, P) {
    const R = this.R, y = this.model.kind === 'links' ? -0.45 : 0, [cr, cg, cb, axis, rest] = INK.grid;
    g.lineWidth = 1;
    for (let i = -R; i <= R + 1e-6; i += R / 4) {
      for (const [a, b] of [[[i, y, -R], [i, y, R]], [[-R, y, i], [R, y, i]]]) {
        const p = P(a), q = P(b);
        g.strokeStyle = 'rgba(' + cr + ',' + cg + ',' + cb + ',' + (Math.abs(i) < 1e-6 ? axis : rest) + ')';
        g.beginPath(); g.moveTo(p.x, p.y); g.lineTo(q.x, q.y); g.stroke();
      }
    }
  }
  links(g, P, sec, w) {
    const {nodes, edges} = this.view, small = w < 520;
    for (const l of this.model.layers || []) {
      const p = P(l.pos);
      this.text(g, l.label, p.x, p.y, 11, INK.layer);
    }
    const items = [];
    for (const e of edges) {
      const a = P(e.a.pos), b = P(e.b.pos);
      items.push({z: (a.z + b.z) / 2 + 0.01, draw: () => this.edge(g, e, a, b, sec, P)});
    }
    for (const n of nodes) {
      const p = P(n.pos);
      items.push({z: p.z, draw: () => this.node(g, n, p, sec, small)});
    }
    items.sort((x, y) => y.z - x.z).forEach(it => it.draw());
  }
  edge(g, e, a, b, sec, P) {
    const c = COLOR[e.state], bad = e.state === 'err', move = this.moving();
    g.save();
    g.lineWidth = (bad ? 2.4 : e.state === 'idle' ? 1 : 1.8) * Math.max(0.6, a.s);
    g.strokeStyle = rgba(c, bad ? (move ? 0.55 + 0.4 * Math.sin(sec * 6) : 0.9) : e.state === 'idle' ? 0.35 : 0.55);
    if (bad || e.state === 'idle') { g.setLineDash(bad ? [7, 6] : [3, 5]); g.lineDashOffset = move ? -sec * 18 : 0; }
    g.beginPath(); g.moveTo(a.x, a.y); g.lineTo(b.x, b.y); g.stroke();
    g.restore();
    if (bad) {
      const mx = (a.x + b.x) / 2, my = (a.y + b.y) / 2, r = 4;
      g.strokeStyle = COLOR.err; g.lineWidth = 2;
      g.beginPath(); g.moveTo(mx - r, my - r); g.lineTo(mx + r, my + r); g.moveTo(mx + r, my - r); g.lineTo(mx - r, my + r); g.stroke();
    } else if (e.state === 'ok' || e.state === 'warn') {
      // 线上流动的小点：数据正在这条线上过
      const k = e.state === 'ok' ? 3 : 1, speed = e.state === 'ok' ? 0.32 : 0.16;
      for (let i = 0; i < k; i++) {
        const u = move ? (sec * speed + i / k + (e.a.pos[2] + 3) * 0.13) % 1 : (i + 0.5) / k;
        const p = P(e.a.pos.map((v, j) => v + (e.b.pos[j] - v) * u));
        g.fillStyle = rgba(c, 0.95);
        g.beginPath(); g.arc(p.x, p.y, 2.2 * Math.max(0.7, p.s), 0, 6.283); g.fill();
      }
    }
  }
  node(g, n, p, sec, small) {
    const hub = n.kind === 'hub', c = hub ? COLOR.hub : COLOR[n.state], r = (hub ? 13 : 9.5) * p.s;
    const picked = this.pick && this.pick.id === n.id;
    if (n.state === 'err' || picked) {
      const pulse = this.moving() && n.state === 'err' ? 0.5 + 0.5 * Math.sin(sec * 5) : 0.6;
      g.fillStyle = rgba(c, 0.12 + 0.22 * pulse);
      g.beginPath(); g.arc(p.x, p.y, r * (1.9 + 0.5 * pulse), 0, 6.283); g.fill();
    }
    const grd = g.createRadialGradient(p.x - r * 0.35, p.y - r * 0.4, r * 0.1, p.x, p.y, r);
    grd.addColorStop(0, tone(c, 1.45)); grd.addColorStop(0.55, c); grd.addColorStop(1, tone(c, 0.45));
    g.fillStyle = grd;
    g.beginPath(); g.arc(p.x, p.y, r, 0, 6.283); g.fill();
    if (picked) { g.strokeStyle = INK.ring; g.lineWidth = 1.5; g.stroke(); }
    const size = small ? 10.5 : 11.5;
    this.text(g, n.label, p.x, p.y + r + 10, size, n.state === 'err' ? INK.err : INK.text);
    this.marks.push({id: n.id, x: p.x, y: p.y, text: n.label + ' · ' + WORD[n.state] + (n.detail ? ' · ' + n.detail : '')});
  }
  bars(g, P, w) {
    const m = this.model, cols = m.cols.length, rows = m.rows.length, R = this.R;
    let peak = 1;
    for (const r of m.rows) for (const v of r.values) if (v > peak) peak = v;
    const sx = Math.min(0.62, (2 * R - 0.6) / cols), sz = Math.min(1.1, (2 * R * 0.7) / rows);
    const bw = sx * 0.62, bd = sz * 0.5, H = R * 0.6, small = w < 520;
    const x0 = -(cols - 1) * sx / 2, z0 = -(rows - 1) * sz / 2;
    const items = [], pick = this.pick && this.pick.id;
    m.rows.forEach((row, j) => row.values.forEach((v, i) => {
      const x = x0 + i * sx, z = z0 + j * sz, miss = v === null || v === undefined, hgt = miss ? 0.18 : Math.max(0.02, v / peak * H);
      const id = i + ':' + j, top = P([x, hgt, z]);
      items.push({z: P([x, hgt / 2, z]).z, draw: () => this.box3(g, P, x, z, bw, bd, hgt, COLOR[row.color], miss, pick === id)});
      this.marks.push({id, x: top.x, y: top.y, text: m.cols[i] + ' ' + row.label + ' ' + (miss ? '没取到' : v + ' 家')});
    }));
    items.sort((a, b) => b.z - a.z).forEach(it => it.draw());
    // 日期写在最前面一排的前边，名单多时隔几天写一个
    const step = Math.max(1, Math.ceil(cols / (small ? 3 : 10)));
    for (let i = 0; i < cols; i += step) {
      const p = P([x0 + i * sx, 0, z0 - sz * 0.8]);
      this.text(g, m.cols[i], p.x, p.y, small ? 10 : 11, INK.dim);
    }
    m.rows.forEach((row, j) => {
      const p = P([x0 - Math.max(sx * 1.1, 0.95), 0, z0 + j * sz]);
      this.text(g, row.label, p.x, p.y, small ? 10.5 : 11.5, INK.row[row.color] || COLOR[row.color]);
    });
    // 柱子少时把数写在柱顶；多了只写点中的那根
    for (const mk of this.marks) {
      const [i, j] = mk.id.split(':').map(Number), v = m.rows[j].values[i];
      if (cols <= 8 || mk.id === pick) this.text(g, v === null || v === undefined ? '没取到' : String(v), mk.x, mk.y - 9, small ? 10 : 11, INK.text);
    }
  }
  box3(g, P, x, z, bw, bd, hgt, c, miss, picked) {
    const X = [x - bw / 2, x + bw / 2], Z = [z - bd / 2, z + bd / 2];
    const v = (i, y, k) => P([X[i], y, Z[k]]);
    const faces = [
      {pts: [v(0, hgt, 0), v(1, hgt, 0), v(1, hgt, 1), v(0, hgt, 1)], k: 1.25},   // 顶
      {pts: [v(0, 0, 1), v(1, 0, 1), v(1, hgt, 1), v(0, hgt, 1)], k: 0.95},       // 前
      {pts: [v(0, 0, 0), v(0, 0, 1), v(0, hgt, 1), v(0, hgt, 0)], k: 0.7},        // 左
      {pts: [v(1, 0, 1), v(1, 0, 0), v(1, hgt, 0), v(1, hgt, 1)], k: 0.7},        // 右
      {pts: [v(1, 0, 0), v(0, 0, 0), v(0, hgt, 0), v(1, hgt, 0)], k: 0.8}];       // 后
    // 凸的盒子：远的面先画、近的面盖上去，不用判断正反面
    for (const f of faces) f.z = f.pts.reduce((n, q) => n + q.z, 0) / 4;
    faces.sort((a, b) => b.z - a.z);
    for (const f of faces) {
      const p = f.pts;
      g.beginPath(); g.moveTo(p[0].x, p[0].y);
      for (let i = 1; i < 4; i++) g.lineTo(p[i].x, p[i].y);
      g.closePath();
      if (miss) {
        g.setLineDash([3, 3]); g.strokeStyle = INK.miss; g.lineWidth = 1; g.stroke(); g.setLineDash([]);
      } else {
        g.fillStyle = tone(c, f.k * (picked ? 1.2 : 1)); g.fill();
        g.strokeStyle = INK.seam; g.lineWidth = 0.6; g.stroke();
      }
    }
  }
}

function show(box, model) {
  if (!box || !model) return;
  let s = scenes.get(box);
  if (!s) {
    const cv = box.querySelector('canvas');
    if (!cv || !cv.getContext || !cv.getContext('2d')) {
      box.classList.add('v3-off');
      if (model.kind === 'links') words(box, model);
      plain.set(box, model);
      return;
    }
    s = new Scene(box);
    scenes.set(box, s);
  }
  s.set(model);
}

window.V3 = {show, prep, summary};
// 页面开着时系统换了浅色 / 深色：换一套字色，重画一帧（不动的画面不会自己重画）
if (lightQ && lightQ.addEventListener) lightQ.addEventListener('change', () => {
  INK = INKS[lightQ.matches ? 'light' : 'dark'];
  for (const s of scenes.values()) s.kick();
});
for (const box of document.querySelectorAll('.v3')) {
  const el = box.querySelector('script.v3-data');
  try { if (el) show(box, JSON.parse(el.textContent)); } catch (e) { box.classList.add('v3-off'); }
}
// 链路图要按现在的时间看「到点没跑」：页面开着时每分钟重算一次
setInterval(() => {
  for (const [box, s] of scenes) if (s.model && s.model.kind === 'links' && !box.dataset.live) s.set(s.model);
  for (const [box, m] of plain) if (m.kind === 'links' && !box.dataset.live) words(box, m);
}, 60e3);
})();
"""

CSS = """
.v3{position:relative;overflow:hidden;background:radial-gradient(130% 100% at 50% 0%,#232326 0%,var(--panel) 62%)}
.v3-stage{position:relative}
.v3 canvas{display:block;width:100%;height:380px;touch-action:pan-y;cursor:grab;outline:0}
.v3 canvas:active{cursor:grabbing}
.v3 canvas:focus-visible{box-shadow:inset 0 0 0 2px var(--accent);border-radius:12px}
.v3-off canvas{display:none}
.v3-cap{position:absolute;left:14px;right:14px;bottom:10px;margin:0;font-size:12px;color:var(--text3);pointer-events:none}
.v3-cap.on{color:var(--text);background:rgba(44,44,46,.9);border:1px solid var(--line2);border-radius:8px;padding:6px 10px}
.v3-alarm{display:flex;gap:8px;align-items:baseline;margin:0;padding:10px 16px;font-size:13px;font-weight:600;border-bottom:1px solid var(--line)}
.v3-alarm::before{content:"";flex:none;width:8px;height:8px;border-radius:50%;background:currentColor;transform:translateY(-1px)}
.v3-alarm.s-ok{color:#64d2ff}.v3-alarm.s-idle{color:#8e95a0}
.v3-alarm.s-warn{color:var(--mid);background:var(--mid-bg)}
.v3-alarm.s-err{color:#ff6961;background:rgba(255,69,58,.13);border-bottom-color:rgba(255,69,58,.45)}
@media (prefers-reduced-motion:no-preference){.v3-alarm.s-err::before{animation:v3-blink 1.1s steps(2,start) infinite}}
@keyframes v3-blink{to{visibility:hidden}}
.v3-list{list-style:none;margin:0;padding:10px 16px 14px;display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:6px 20px;font-size:12.5px;border-top:1px solid var(--line)}
.v3-list li{display:flex;gap:8px;align-items:baseline;min-width:0;color:var(--text2)}
.v3-list .d{flex:none;width:8px;height:8px;border-radius:50%;background:var(--c);transform:translateY(-1px)}
.v3-list strong{font-weight:600;color:var(--text)}
.v3-list .s-ok{--c:#64d2ff}.v3-list .s-warn{--c:var(--mid)}.v3-list .s-idle{--c:#6b7380}
.v3-list .s-err{--c:#ff453a}.v3-list .s-err strong{color:#ff6961}
@media (max-width:640px){.v3 canvas{height:280px}.v3-list{grid-template-columns:minmax(0,1fr)}}
@media (prefers-color-scheme:light){
.v3{background:radial-gradient(130% 100% at 50% 0%,#f3f5fa 0%,var(--panel) 62%)}
.v3-cap.on{background:rgba(255,255,255,.94)}
.v3-alarm.s-ok{color:#0071a4}.v3-alarm.s-idle{color:var(--text3)}
.v3-alarm.s-err{color:#d70015;background:rgba(215,0,21,.07);border-bottom-color:rgba(215,0,21,.3)}
.v3-list .s-err strong{color:#d70015}}
"""
