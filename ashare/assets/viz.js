
(() => {
'use strict';
const COLOR = {ok: '#64d2ff', warn: '#e8b339', err: '#ff453a', idle: '#6b7380', hub: '#7aa7ff',
               up: '#f6465d', mid: '#e8b339', down: '#0ecb81'};
// 画布上的字、地面格子和描边跟着系统的浅色 / 深色换；状态和涨跌的填充色两边一样
// 柱子图（fill 往下几项）照 Numbers 的立体柱形图：系统红橙绿，顶面提亮、侧面压暗，不描黑边；底板和后墙刻度线很淡
const INKS = {
  dark: {text: '#e8eaef', halo: 'rgba(11,13,17,.85)', dim: '#a7afbc', layer: 'rgba(167,175,188,.55)', err: '#ff6961',
         grid: [122, 167, 255, .16, .07], ring: '#fff', miss: 'rgba(167,175,188,.6)',
         fill: {up: '#ff453a', mid: '#ff9f0a', down: '#30d158'}, plate: 'rgba(255,255,255,.045)',
         edge: 'rgba(255,255,255,.16)', wall: 'rgba(255,255,255,.075)', value: '#d9dce3', axis: 'rgba(235,235,245,.5)'},
  light: {text: '#1d1d1f', halo: 'rgba(255,255,255,.9)', dim: '#6a6a6f', layer: 'rgba(60,60,67,.5)', err: '#d70015',
          grid: [0, 102, 204, .2, .09], ring: '#1d1d1f', miss: 'rgba(60,60,67,.4)',
          fill: {up: '#ff3b30', mid: '#ff9500', down: '#34c759'}, plate: 'rgba(0,0,0,.035)',
          edge: 'rgba(0,0,0,.14)', wall: 'rgba(0,0,0,.07)', value: '#3a3a3c', axis: 'rgba(60,60,67,.6)'}};
const lightQ = typeof matchMedia === 'function' ? matchMedia('(prefers-color-scheme: light)') : null;
let INK = INKS[lightQ && lightQ.matches ? 'light' : 'dark'];
const RANK = {ok: 0, idle: 1, warn: 2, err: 3};
const WORD = {ok: '正常', warn: '注意', err: '断了', idle: '没用上'};
const H8 = 8 * 3600e3;
const esc = s => String(s).replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
const rgb = hex => { const n = parseInt(hex.slice(1), 16); return [n >> 16, n >> 8 & 255, n & 255]; };
const rgba = (hex, a) => 'rgba(' + rgb(hex).join(',') + ',' + a + ')';
const tone = (hex, k) => 'rgb(' + rgb(hex).map(v => Math.max(0, Math.min(255, Math.round(v * k)))).join(',') + ')';
// 往白（k>0）或往黑（k<0）调：柱子的顶面、侧面用，颜色不发灰也不变荧光
const mix = (hex, k) => 'rgb(' + rgb(hex).map(v => Math.round(k > 0 ? v + (255 - v) * k : v * (1 + k))).join(',') + ')';
// 后墙刻度：大约四格，步长取 1、2、2.5、5 乘 10 的幂（家数小时不用 2.5）
function ticks(peak) {
  const raw = Math.max(peak, 1) / 4, p = Math.pow(10, Math.floor(Math.log10(raw))), m = raw / p;
  const step = (m <= 1 ? 1 : m <= 2 ? 2 : m <= 2.5 && p >= 10 ? 2.5 : m <= 5 ? 5 : 10) * Math.max(1, p);
  return {step, top: Math.max(step, Math.ceil(peak / step) * step)};
}
// 特别高的柱子截断（和 viz.py 的 clip_top 同一个规则）：至少 4 天有数，有的天最高那根超过各天最高那根中位数的
// 2.5 倍时，返回其余天里最高的数（纵轴按它取整），不用截断时 null
function clipAt(rows, n) {
  const tops = [];
  for (let i = 0; i < n; i++) {
    const vs = rows.map(r => r.values[i]).filter(v => v !== null && v !== undefined);
    if (vs.length) tops.push(Math.max(...vs));
  }
  if (tops.length < 4) return null;
  const s = tops.slice().sort((a, b) => a - b), h = s.length >> 1;
  const limit = (s.length % 2 ? s[h] : (s[h - 1] + s[h]) / 2) * 2.5, rest = s.filter(v => v <= limit);
  return rest.length < s.length && rest.length && rest[rest.length - 1] > 0 ? rest[rest.length - 1] : null;
}

// —— 链路的状态：到点没跑的任务标「注意」（不知道今天是不是休市，所以不标红）；线的颜色跟着两头的点走 ——
function prep(model, ms) {
  const d = new Date(ms + H8), day = d.toISOString().slice(0, 10), wd = d.getUTCDay();
  const min = d.getUTCHours() * 60 + d.getUTCMinutes();
  const nodes = model.nodes.map(n => Object.assign({}, n));
  for (const n of nodes) {
    if (!n.due || n.state === 'err' || wd === 0 || wd === 6) continue;
    const [h, m] = n.due.split(':').map(Number);
    const due = h * 60 + m + (n.grace || 20);
    if (min < due || (n.at && n.at.slice(0, 10) >= day)) continue;
    n.state = 'warn';
    const generated = model.generated;
    const old = generated && (generated.slice(0, 10) < day || (generated.slice(0, 10) === day &&
                Number(generated.slice(11, 13)) * 60 + Number(generated.slice(14)) < due));
    n.word = old ? '待刷新' : '待核对';
    n.detail = (old ? '本页生成较早，请刷新核对' : '本页未见今天 ' + n.due + ' 的记录，休市日除外') +
               (n.at ? '（上次 ' + n.at.slice(5) + '）' : '');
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

// 和 viz.alarm 一样：数据源断了、备用的取全了（backup 是备用的名字），点照样标红，这一行只报「用了备用」
function summary(nodes) {
  const own = nodes.filter(n => n.kind !== 'hub');
  const bad = own.filter(n => n.state === 'err' && !n.backup).map(n => n.label), warn = own.filter(n => n.state === 'warn').map(n => n.label);
  const spare = own.filter(n => n.state === 'err' && n.backup).map(n => n.label + '没取到，用了' + n.backup), more = warn.length + spare.length;
  if (bad.length) return ['err', '链路报警：' + bad.length + ' 处断了（' + bad.join('、') + '）' + (more ? '，另有 ' + more + ' 处要注意' : '')];
  if (more) return ['warn', spare.concat(warn.length ? [warn.length + ' 处要注意（' + warn.join('、') + '）'] : []).join('；')];
  const hub = nodes.find(n => n.kind === 'hub');
  if (hub && own.every(n => n.id === 'list' || n.state === 'idle')) return ['idle', hub.pause || '等待取数'];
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
    esc(n.word || WORD[n.state]) + (n.detail ? ' · ' + esc(n.detail) : '') + '</span></li>').join('');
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
    this.yaw = -0.14; this.pitch = 1.04; this.t0 = performance.now(); this.rest = 0; this.pick = null; this.marks = [];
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
    } else if (!this.model0) {
      this.yaw = -0.18; this.pitch = 0.3;    // 稍微从右上看：正面为主，看得到顶面和一点侧面，底边只斜一点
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
      // 柱子按整根算（顶到底这条竖线），点到柱身也行；链路的点按圆心算
      const d = m.y0 === undefined ? Math.hypot(m.x - x, m.y - y)
        : y >= m.y - 10 && y <= m.y0 + 6 ? Math.abs(m.x - x) : Math.min(Math.hypot(m.x - x, m.y - y), Math.hypot(m.x - x, m.y0 - y));
      if (d < Math.min(bd, m.r || 30)) { bd = d; best = m; }
    }
    this.pick = best && (!this.pick || this.pick.id !== best.id) ? best : null;
    this.say();
    this.kick();
  }
  say() {
    if (!this.cap) return;
    const m = this.pick && (this.view ? this.view.nodes.find(n => n.id === this.pick.id) : this.find(this.pick.id));
    this.cap.textContent = m ? (this.view ? m.label + ' · ' + (m.word || WORD[m.state]) + (m.detail ? ' · ' + m.detail : '') : m.text) : this.hint + (this.extra || '');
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
      this.yaw = this.homeYaw = this.home + Math.sin(this.sway) * (this.model.kind === 'links' ? 0.08 : 0.05);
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
    this.marks = [];
    if (this.model.kind === 'links') {
      const P = camera(w, h, this.yaw, this.pitch, this.R, 0.47, 0.91);
      this.floor(g, P);
      this.links(g, P, sec, w);
    } else this.bars(g, w, h);
  }
  // 柱子图上面那行图例：有柱子截断时写出纵轴顶，没有就藏起来（每帧都会调，没变就不动 DOM）
  cutNote(top) {
    const el = this.box.querySelector('.v3-cut');
    if (!el || el.dataset.top === String(top)) return;
    el.dataset.top = String(top);
    el.hidden = top === null;
    el.textContent = top === null ? '' : '带断口的超过 ' + top + ' 家，截短了画，顶上是实际数';
  }
  label(g, s, x, y, size, color, align, weight) {
    g.font = (weight || 400) + ' ' + size + 'px ' + this.font;
    g.textAlign = align || 'center';
    g.textBaseline = 'middle';
    g.fillStyle = color;
    g.fillText(s, x, y);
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
    const {nodes, edges} = this.view;
    for (const l of this.model.layers || []) {
      const p = P(l.pos);
      if (p.x > 26 && p.x < w - 26 && p.y < this.cv.clientHeight - 38) this.text(g, l.label, p.x, p.y, 11, INK.layer);
    }
    const items = [];
    for (const e of edges) {
      const a = P(e.a.pos), b = P(e.b.pos);
      items.push({z: (a.z + b.z) / 2 + 0.01, draw: () => this.edge(g, e, a, b, sec, P)});
    }
    for (const n of nodes) {
      const p = P(n.pos);
      items.push({z: p.z, draw: () => this.node(g, n, p, sec, w)});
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
  node(g, n, p, sec, w) {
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
    const size = w < 520 ? 10.5 : 11.5;
    const label = n.kind === 'out' ? n.label.split(' ')[0] : n.label;
    const inset = size * label.length / 2 + 4;
    this.text(g, label, Math.max(inset, Math.min(w - inset, p.x)), p.y + r + 10, size, n.state === 'err' ? INK.err : INK.text);
    this.marks.push({id: n.id, x: p.x, y: p.y});
  }
  // —— 柱子图：一天一组、三根并排站成一排（不会前排挡后排），站在一块底板上，后墙画刻度；整张图自己居中铺满画布 ——
  bars(g, w, h) {
    const m = this.model, small = w < 520;
    // 一组至少要 26 px（手机 30 px），天数多、画布窄时只画最近几天
    const room = Math.max(4, Math.floor((w - 60) / (small ? 30 : 26))), skip = Math.max(0, m.cols.length - room);
    const cols = m.cols.slice(skip), rows = m.rows.map(r => Object.assign({}, r, {values: r.values.slice(skip)}));
    const extra = skip ? ' · 只画最近 ' + cols.length + ' 天' : '';
    if (extra !== this.extra) { this.extra = extra; this.say(); }
    const n = cols.length, k = rows.length;
    let peak = 0;
    for (const r of rows) for (const v of r.values) if (v > peak) peak = v;
    // 特别高的几天截断画：纵轴按其余天里最高的取整，高过纵轴顶的柱子画到顶上面一点（roof）、中间留断口
    const base = clipAt(rows, n), {step, top} = ticks(base === null ? peak : base), over = peak > top;
    this.cutNote(over ? top : null);
    // 世界坐标：一组占 1 宽，柱子截面是正方形；高度按画布的宽高比定，铺满时不扁也不瘦
    const cw = 0.2, gap = 0.035, span = k * cw + (k - 1) * gap, H = Math.max(1.4, n * h / w * 0.82), D = 0.34;
    const roof = over ? H * 1.07 : H;
    // 底板左边多留一点，后墙的刻度数不被第一组柱子挡住；相机放远一些，近大远小不那么明显，底边不歪
    const xL = -n / 2 - 0.3, xR = n / 2 + 0.1, x0 = -n / 2, yOf = v => v / top * H;
    const C = camera(1, 1, this.yaw, this.pitch, Math.max(n / 2, H) * 1.8, 0.5, 1);
    let x1 = Infinity, x2 = -Infinity, y1 = Infinity, y2 = -Infinity;
    for (const x of [xL, xR]) for (const y of [0, roof]) for (const z of [-D, D]) {
      const q = C([x, y, z]);
      x1 = Math.min(x1, q.x); x2 = Math.max(x2, q.x); y1 = Math.min(y1, q.y); y2 = Math.max(y2, q.y);
    }
    const pad = {l: small ? 34 : 40, r: 10, t: 26, b: 44};
    const K = Math.min((w - pad.l - pad.r) / (x2 - x1), (h - pad.t - pad.b) / (y2 - y1));
    const ox = pad.l + (w - pad.l - pad.r - (x2 - x1) * K) / 2 - x1 * K, oy = pad.t + (h - pad.t - pad.b - (y2 - y1) * K) / 2 - y1 * K;
    const P = p => { const q = C(p); return {x: ox + q.x * K, y: oy + q.y * K, z: q.z, s: q.s}; };
    const line = (a, b, color, width) => {
      const p = P(a), q = P(b);
      g.strokeStyle = color; g.lineWidth = width || 1;
      g.beginPath(); g.moveTo(p.x, p.y); g.lineTo(q.x, q.y); g.stroke();
    };
    // 底板和后墙
    const plate = [[xL, 0, -D], [xR, 0, -D], [xR, 0, D], [xL, 0, D]].map(P);
    g.beginPath(); plate.forEach((p, i) => i ? g.lineTo(p.x, p.y) : g.moveTo(p.x, p.y)); g.closePath();
    g.fillStyle = INK.plate; g.fill();
    line([xL, 0, -D], [xR, 0, -D], INK.edge);
    for (let t = 0; t <= top + 1e-9; t += step) line([xL, yOf(t), D], [xR, yOf(t), D], t ? INK.wall : INK.edge);
    // 柱子：远的先画
    const items = [], pick = this.pick && this.pick.id, tops = [];
    rows.forEach((row, j) => row.values.forEach((v, i) => {
      const x = x0 + i + 0.5 - span / 2 + cw / 2 + j * (cw + gap), miss = v === null || v === undefined, cut = !miss && v > top;
      const hgt = miss ? H * 0.06 : cut ? roof : Math.max(H * 0.006, yOf(v)), id = (i + skip) + ':' + j, a = P([x, hgt, -cw / 2]), b = P([x, 0, -cw / 2]);
      const fill = INK.fill[row.color] || COLOR[row.color], sel = pick === id;
      // 截断的柱子分两段：下段到纵轴顶的 80%，上段从 88% 到 roof，中间的缝表示省掉了一截
      items.push({z: P([x, hgt / 2, 0]).z, draw: () => cut
        ? (this.box3(g, P, x, cw, H * 0.8, fill, false, sel, 0, hgt), this.box3(g, P, x, cw, hgt, fill, false, sel, H * 0.88))
        : this.box3(g, P, x, cw, hgt, fill, miss, sel)});
      this.marks.push({id, x: a.x, y: a.y, y0: b.y, r: Math.max(8, (P([x + cw / 2, 0, -cw / 2]).x - b.x) + 4),
                       text: cols[i] + ' ' + row.label + ' ' + (miss ? '没取到' : v + ' 家')});
      const back = P([x, hgt, cw / 2]);     // 数写在顶面后沿上方，宽画布上顶面高，写在前沿会压住顶面
      tops.push({i, id, x: back.x, y: back.y, text: miss ? '缺' : String(v)});
    }));
    items.sort((a, b) => b.z - a.z).forEach(it => it.draw());
    // 刻度数竖着对齐在整张图最左边（底板前角和所有柱子的左边），转起来也不会压到柱子上
    const lx = Math.min(plate[0].x, plate[3].x, ...this.marks.map(m => m.x - m.r)) - 4;
    for (let t = 0; t <= top + 1e-9; t += step) {
      this.label(g, String(Math.round(t * 10) / 10), lx, P([xL, yOf(t), D]).y, small ? 10 : 10.5, INK.axis, 'right');
    }
    // 柱顶的数：先写最近一天和点中的，其余从右往左，跟已经写了的挤在一起就不写
    const size = small ? 10 : 11, placed = [];
    g.font = '600 ' + size + 'px ' + this.font;
    tops.sort((a, b) => (b.id === pick) - (a.id === pick) || b.i - a.i);
    for (const t of tops) {
      const half = g.measureText(t.text).width / 2 + 2, box = [t.x - half, t.y - 9 - size / 2 - 1, t.x + half, t.y - 9 + size / 2 + 1];
      if (t.id !== pick && placed.some(q => box[0] < q[2] && box[2] > q[0] && box[1] < q[3] && box[3] > q[1])) continue;
      placed.push(box);
      this.label(g, t.text, t.x, t.y - 9, size, t.id === pick ? INK.text : INK.value, 'center', 600);
    }
    // 日期写在底板前沿下面，挤不下就隔几天写一个
    const every = Math.max(1, Math.ceil(n / Math.max(1, Math.floor((w - pad.l) / (small ? 44 : 52)))));
    for (let i = n - 1; i >= 0; i -= every) {
      const p = P([x0 + i + 0.5, 0, -D]);
      this.label(g, cols[i], p.x, p.y + 13, small ? 10 : 11, INK.dim);
    }
  }
  // 柱子从 y0 画到 hgt；正面的明暗按整根（0 到 full）算，截断柱的两段颜色接得上
  box3(g, P, x, cw, hgt, c, miss, picked, y0 = 0, full = hgt) {
    const X = [x - cw / 2, x + cw / 2], Z = [-cw / 2, cw / 2];
    const v = (i, y, k) => P([X[i], y, Z[k]]);
    const base = picked ? mix(c, 0.18) : c;
    const faces = [
      {pts: [v(0, hgt, 0), v(1, hgt, 0), v(1, hgt, 1), v(0, hgt, 1)], fill: mix(base, 0.3)},     // 顶
      {pts: [v(0, y0, 0), v(1, y0, 0), v(1, hgt, 0), v(0, hgt, 0)], fill: 'front'},            // 前
      {pts: [v(0, y0, 1), v(0, y0, 0), v(0, hgt, 0), v(0, hgt, 1)], fill: mix(base, -0.3)},   // 左
      {pts: [v(1, y0, 0), v(1, y0, 1), v(1, hgt, 1), v(1, hgt, 0)], fill: mix(base, -0.3)},   // 右
      {pts: [v(1, y0, 1), v(0, y0, 1), v(0, hgt, 1), v(1, hgt, 1)], fill: mix(base, -0.45)}]; // 后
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
        continue;
      }
      let fill = f.fill;
      if (fill === 'front') {      // 正面上亮下暗一点，像有顶光
        fill = g.createLinearGradient(0, v(1, full, 0).y, 0, v(0, 0, 0).y);
        fill.addColorStop(0, base); fill.addColorStop(1, mix(base, -0.16));
      }
      // 用同色细描一圈，盖住面和面之间抗锯齿留下的缝
      g.fillStyle = fill; g.fill();
      g.strokeStyle = fill; g.lineWidth = 0.5; g.stroke();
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

window.V3 = {show, prep, summary, clipAt, ticks};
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
