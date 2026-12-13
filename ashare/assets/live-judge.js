
const esc = s => String(s).replace(/[&<>"']/g, c => '&#' + c.charCodeAt(0) + ';');
function yi(v) {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  const a = Math.abs(v);
  if (a < 0.05) return '0.0亿';
  return (v > 0 ? '+' : '-') + (a >= 1000 ? a.toFixed(0) : a.toFixed(1)) + '亿';
}
const tone = v => !Number.isFinite(v) || Math.abs(v) < 0.05 ? '' : v > 0 ? 'up' : 'down';
const val = v => '<b class="' + tone(v) + '">' + yi(v) + '</b>';
const md = d => d.slice(5) + ' 周' + WEEK[new Date(d + 'T00:00:00Z').getUTCDay()];
const hms = ms => new Date(ms + H8).toISOString().slice(11, 19);
const hm = ms => hms(ms).slice(0, 5);
const stamp = ms => bj(ms).day.slice(5) + ' ' + hm(ms);        // 「12-07 18:06」，和 data.json 里 made 的写法一样
// 不是今天的数据时写清是哪一刻的：取数时那天已经收盘就写「收盘」，不然写当时取数的时刻（比如页面在后台放了一夜、今天还没取到）
const asOf = s => md(s.day) + (bj(s.at).day > s.day || bj(s.at).min >= 900 ? ' 收盘' : ' ' + hm(s.at) + ' 时');
const abs1 = v => (Math.abs(v) >= 1000 ? Math.abs(v).toFixed(0) : Math.abs(v).toFixed(1)) + ' 亿';
const way = v => v > 0 ? '流入' : '流出';
const amt = v => Math.abs(v) < CFG.flat ? '基本没动' : way(v) + ' ' + abs1(v);
const pc = (v, d = 2) => Number.isFinite(v) ? '<span class="' + (v > 0 ? 'up' : v < 0 ? 'down' : '') + '">' +
  (v > 0 ? '+' : '') + v.toFixed(d) + '%</span>' : '—';
const share = v => v === null || v === undefined || !Number.isFinite(v) ? '—' : Math.round(v * 100) + '%';
const wan = v => v >= 1e8 ? (v / 1e8).toFixed(2) + '亿' : Math.round(v / 1e4) + '万';
const MOOD_CLASS = {'偏强': 'up', '一般': 'mid', '偏弱': 'down'};
const PAUSE = {closed: '休市', pre: '还没开盘', lunch: '午休', post: '已收盘'};
const waiting = k => !S[k].busy && PAUSE[phase(bj(Date.now()))] ? '等待交易时段' : '正在取数…';
const pill = m => '<span class="pill ' + (MOOD_CLASS[m] || '') + '">' + m + '</span>';
// 只平均有数的（腾讯偶尔给空涨幅）
function mean(xs) {
  const v = xs.filter(Number.isFinite);
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : NaN;
}
const LISTS = [['ladder', '连板'], ['first', '首板'], ['pullback', '涨停后回调'], ['breakout', '放量突破']];

const EPS = 1e-6;
// 名单股现在的状态：zt 封住涨停（涨停价上没有卖单）、zb 炸开（今天碰过涨停价、现在没封住）、dt 跌停、none 还没成交；
// unk 在涨停价上但卖一量缺失或价量矛盾，看不出封没封住；missing 缺成交量或价格
function state(q) {
  if (!traded(q)) return q && q.vol !== 0 ? 'missing' : 'none';
  if (q.up > 0 && q.price >= q.up - EPS) {
    if (q.askVol === 0) return q.ask > 0 ? 'unk' : 'zt';
    if (!(q.askVol > 0)) return 'unk';
  }
  if (q.down > 0 && q.price <= q.down + EPS) return 'dt';
  if (q.up > 0 && q.high >= q.up - EPS) return 'zb';
  return '';
}
// 只有涨停价上的买一才能算封单（元）。封住但买一缺数时不算成零、也不报封单减半。
function seal(q) {
  if (state(q) !== 'zt') return 0;
  return q.bidVol > 0 && Math.abs(q.bid - q.up) < EPS ? q.bidVol * 100 * q.bid : NaN;
}
function traded(q) { return !!q && q.vol > 0 && q.price > 0; }

// 盘口只对比本次和紧邻一次的同股报价。取数、报价都不能断档；午休、集合竞价和盘后只列截面。
const BOOK_GAP = 90e3;
function bookSession(ms) {
  const {min, wd} = bj(ms);
  if (wd === 0 || wd === 6) return '休市';
  return min < 565 ? '开盘前' : min < 570 ? '开盘集合竞价' : min <= 690 ? '上午' :
         min < 780 ? '午休' : min < 897 ? '下午' : min < 900 ? '收盘集合竞价' : '已收盘';
}

function bookSnapshot(code) {
  const q = S.quotes, x = q.data?.get(code), now = Date.now(), session = bookSession(now);
  if (!x) return {why: q.error ? '这次没取到名单行情' : q.at ? '这次没有这只股票的报价' : '还没取到这只股票的报价'};
  if (q.error) return {x, why: '这次取数失败，显示上次快照'};
  if (q.duplicate?.has(code)) return {why: '本次报价重复，无法确认盘口'};
  if (x.suspended) return {x, why: '停牌'};
  if (x.ts > now || x.ts > q.at) return {x, why: '报价晚于本机时间'};
  if (bj(x.ts).day !== bj(now).day) return {x, why: '不是今天的报价'};
  if (session !== '上午' && session !== '下午') return {x, why: session + '，只看快照'};
  if (now - x.ts > BOOK_GAP || bookSession(x.ts) !== session) return {x, why: '报价已过时'};
  if (!traded(x)) return {x, why: x.vol === 0 ? '尚无成交' : '缺成交量或现价'};
  const p = q.previous, prev = p?.data.get(code);
  if (!prev) return {x, why: '等下一次连续报价再比较'};
  if (x.ts <= prev.ts) return {x, why: x.ts === prev.ts ? '报价时间未更新' : '报价时间回退'};
  if (p.duplicate?.has(code) || prev.suspended || !traded(prev) || bookSession(prev.ts) !== session ||
      Math.floor(x.ts / MIN) !== Math.floor(prev.ts / MIN) + 1 || prev.ts > p.at || p.at - prev.ts > BOOK_GAP ||
      q.at <= p.at || q.at - p.at > BOOK_GAP || x.ts - prev.ts > BOOK_GAP) return {x, why: '上次报价不连续'};
  if (x.vol < prev.vol || x.amount < prev.amount) return {x, why: '累计成交数据回退'};
  return {x, prev};
}

// 今天盘中的池子和名单状态记一份（只在内存里），留 45 分钟，「变化」拿来比
function remember(k) {
  const s = S[k];
  if (k === 'flow' || !s.data || s.day !== bj(s.at).day) return;
  const set = rows => new Set(rows.map(r => r.code));
  const snap = k === 'pools' ? {zt: set(s.data.zt), zb: set(s.data.zb), dt: set(s.data.dt)}
                             : new Map([...s.data].map(([c, q]) => [c, {st: state(q), seal: seal(q), ts: q.ts}]));
  s.hist.push({at: s.at, snap});
  while (s.at - s.hist[0].at > 45 * MIN) s.hist.shift();
}

// 拿来比的那一次：比最新这次早 BACK 分钟以上的最近一次；页面开着还不到 BACK 分钟时用最早的一次（至少早 3 分钟）
function base(k) {
  const s = S[k], h = s.hist, cur = h[h.length - 1];
  if (!cur || cur.at !== s.at || (k === 'quotes' && s.error)) return null;
  let pick = null;
  for (const x of h) if (cur.at - x.at >= CFG.back * MIN - 30e3) pick = x;
  return pick || (cur.at - h[0].at >= 3 * MIN ? h[0] : null);
}

const days = () => (S.data && Array.isArray(S.data.days)) ? S.data.days : [];
const own = day => days().find(s => s.day === day) || null;     // 这天自己的复盘（收盘整理过才有）
function ref(day) {                                             // 拿来比的：这天之前最近的一次复盘
  let r = null;
  for (const s of days()) if (s.day < day && (!r || s.day > r.day)) r = s;
  return r;
}

// 名单股的行情是不是今天 9:25–9:30 取的：这几分钟给的是集合竞价的结果（开盘价、竞价成交），9:30 以后才连续成交
const auction = q => !!q.data && q.day === bj(q.at).day && bj(q.at).min >= 565 && bj(q.at).min < 570;

// 名单是不是上一个交易日选的：名单里记的收盘价和腾讯给的昨收，八成以上对得上就算
function fresh() {
  const q = S.quotes, d = S.data;
  if (!q.data || !d || !(q.day > d.day)) return false;
  let n = 0, ok = 0;
  for (const r of uniqueRows()) {
    const x = q.data.get(r.code);
    if (!x || !(r.close > 0) || !(x.pre > 0)) continue;
    n += 1;
    if (Math.abs(x.pre - r.close) < 0.006) ok += 1;
  }
  return n > 0 && ok >= n * 0.8;
}

// 复盘（名单、情绪对照）过期了没有：最近一个交易日收盘、16:30 以后还没换成那天的，或者今天开盘后看出名单不是上一个交易日的
function staleList() {
  const d = S.data, p = S.pools, now = bj(Date.now());
  if (!d || !d.day) return '';
  if (p.day && d.day < p.day && (p.day < now.day || now.min >= 990)) {
    return md(p.day) + ' 收盘后的复盘还没生成，名单和情绪对照还是 ' + md(d.day) + ' 的';
  }
  if (S.quotes.data && S.quotes.day > d.day && !fresh()) {
    return '名单是 ' + md(d.day) + ' 收盘选的，不是上一个交易日的，上一个交易日的复盘可能没生成';
  }
  return '';
}

const ofList = k => S.quotes.data ? listRows().filter(r => r.list === k).map(r => S.quotes.data.get(r.code)).filter(traded) : [];
// 这几张名单一共几只、腾讯给了几只今天的行情
function cover(keys) {
  const codes = new Set(listRows().filter(r => !keys || keys.includes(r.list)).map(r => r.code));
  const q = S.quotes.data;
  return {n: codes.size, got: q ? [...codes].filter(c => q.has(c)).length : 0};
}
const COVER = 0.9;   // 腾讯给的行情不到九成时，不拿这组股票判断情绪

// 昨天涨停的（名单里的连板和首板）今天怎么样；名单不是上一个交易日的、行情和池子不是同一天、行情缺太多时不算
function yzt(day) {
  const q = S.quotes;
  if (!q.data || q.day !== day || !fresh()) return null;
  const c = cover(['ladder', 'first']);
  if (c.got < c.n * COVER) return null;
  const ladder = ofList('ladder'), first = ofList('first'), all = ladder.concat(first);
  if (!all.length) return null;
  const up = xs => xs.filter(x => state(x) === 'zt').length;
  return {n: all.length, avg: mean(all.map(x => x.pct)), sealed: up(all), weak: all.filter(x => x.pct <= -5).length,
          ladder: [up(ladder), ladder.length], first: [up(first), first.length]};
}

function yWhy(day) {
  const q = S.quotes;
  if (!listRows().length) return '没有名单';
  if (!q.data) return q.error ? '名单股行情没取到' : '名单股行情还没取到';
  if (q.day !== day) return '名单股行情和涨停池不是同一天的';
  if (!fresh()) return '名单不是上一个交易日选的，算不出昨天涨停的今天怎么样';
  const c = cover(['ladder', 'first']);
  if (!c.n) return '昨天没有涨停股';
  if (c.got < c.n * COVER) return '昨天涨停的 ' + c.n + ' 只，腾讯只给了 ' + c.got + ' 只今天的行情，先不判断';
  return '昨天涨停的 ' + c.n + ' 只今天都还没有成交';
}

function moodOf(avg, rate) {
  if (!Number.isFinite(avg) || rate === null) return '不明';
  // 和盘后复盘一样按显示的精度判断：平均涨跌到 0.01%，炸板率到 0.1%
  avg = Math.round(avg * 100) / 100;
  rate = Math.round(rate * 1000) / 1000;
  const [sa, sr] = CFG.mood.strong, [wa, wr] = CFG.mood.weak;
  if (avg >= sa && rate <= sr) return '偏强';
  if (avg < wa || rate >= wr) return '偏弱';
  return '一般';
}

// 第几个交易分钟：9:30 是 0，9:31 是 1 … 11:30 是 120，13:01 是 121 … 15:00 是 240
const tmin = hm => hm <= '09:30' ? 0 : slot(hm) + 1;
// 第 m 个交易分钟那一行；0 是开盘前（累计 0）。两个接口分钟对不上、这一分钟被丢掉时返回 null
const rowAt = (rows, m) => m <= 0 ? {hm: '09:30', main: 0} : rows.find(r => tmin(r.hm) === m) || null;

// 之字形：从这一段的最高（最低）点回头超过 TURN 亿才算转向。返回最后这一段的方向（0 = 还没走出来）和起点
function lastLeg(rows) {
  let dir = 0, start = 0, ext = 0, hi = 0, lo = 0;
  rows.forEach((r, i) => {
    const v = r.main;
    if (!dir) {
      if (v > rows[hi].main) hi = i;
      if (v < rows[lo].main) lo = i;
      if (v - rows[lo].main >= CFG.turn) { dir = 1; start = lo; ext = i; }
      else if (rows[hi].main - v >= CFG.turn) { dir = -1; start = hi; ext = i; }
    } else if (dir * (v - rows[ext].main) >= 0) {
      ext = i;
    } else if (Math.abs(v - rows[ext].main) >= CFG.turn) {
      dir = -dir; start = ext; ext = i;
    }
  });
  return {dir, start};
}

// 每样判断返回几句话，第一句是主要的
function flowLines() {
  const f = S.flow, rows = f.rows;
  // 取不到的原因状态条里已经写了，这里不再重复
  if (!rows.length) return [f.error ? '没取到（原因见上）' : f.at ? '东财还没有今天的分时资金。' : waiting('flow')];
  const n = rows.length, last = rows[n - 1], old = last.day !== today(), lines = [];
  const head = (old ? md(last.day) + (last.hm === '15:00' ? ' 全天' : ' 到 ' + last.hm) : '到 ' + last.hm) +
               ' 主力累计 ' + val(last.main) + '：';
  // 9:30 开盘前是 0，从 0 算起，第一分钟就大进大出也看得出来
  const pts = [{hm: '09:30', main: 0}, ...rows], leg = lastLeg(pts);
  if (!leg.dir) {
    const vs = pts.map(r => r.main);
    lines.push(head + '进出都不大，一直在 ' + yi(Math.min(...vs)) + ' 到 ' + yi(Math.max(...vs)) + ' 之间。');
  } else if (leg.start === 0) {
    lines.push(head + '开盘起一直净' + way(leg.dir) + '。');
  } else {
    const from = pts[leg.start];
    lines.push(head + from.hm + ' 起转为净' + way(leg.dir) + '，此后' + way(leg.dir) + ' ' + abs1(last.main - from.main) + '。');
  }
  const back = tmin(last.hm) >= 45 ? rowAt(rows, tmin(last.hm) - 30) : null;
  if (back) {
    const recent = last.main - back.main, before = back.main / tmin(back.hm) * 30;
    const tag = old ? '最后 30 分钟' : '最近 30 分钟';
    let s;
    if (Math.abs(recent) < CFG.flat) s = tag + '基本没动（' + yi(recent) + '）';
    else if (Math.abs(before) < CFG.flat) s = tag + amt(recent) + '，之前基本没动';
    else if (Math.sign(before) !== Math.sign(recent)) s = tag + '转为' + amt(recent) + '（之前平均每 30 分钟' + amt(before) + '）';
    else {
      const k = Math.abs(recent) / Math.abs(before);
      s = tag + amt(recent) + '，' + (k >= 1.5 ? '比之前快' : k <= 0.5 ? '比之前慢' : '和之前差不多') +
          '（之前平均每 30 分钟' + amt(before) + '）';
    }
    lines.push(s + '。');
  }
  const am = rowAt(rows, 120);
  if (am && tmin(last.hm) - 120 >= 10) {
    const pm = last.main - am.main, tag = old ? '下午' : '下午到现在', a = am.main;
    if (Math.abs(pm) < CFG.flat) lines.push(tag + '基本没动（上午' + amt(a) + '）。');
    else if (Math.abs(a) >= CFG.flat && Math.sign(pm) !== Math.sign(a)) lines.push('下午和上午反着来：上午' + amt(a) + '，' + tag + amt(pm) + '。');
    else lines.push(tag + (Math.abs(a) >= CFG.flat ? '接着' : '') + amt(pm) + '（上午' + amt(a) + '）。');
  }
  return lines;
}

function moodLines() {
  const p = S.pools;
  if (!p.data) return [p.error ? '没取到（原因见上）' : waiting('pools')];
  const d = p.data, zt = d.zt.length, zb = d.zb.length, dt = d.dt.length, rate = zt + zb ? zb / (zt + zb) : null;
  const done = own(p.day), r = ref(p.day), lines = [];
  if (done) {
    lines.push(pill(done.mood) + md(p.day) + ' 收盘（复盘）：' + (Number.isFinite(done.y_zt_avg) ? '昨天涨停的今天平均 ' +
               pc(done.y_zt_avg) + '，' : '') + (Number.isFinite(done.zb_rate) ? '炸板率 ' + share(done.zb_rate) : '炸板家数没取到') + '。');
  } else {
    const y = yzt(p.day);
    lines.push(pill(moodOf(y ? y.avg : NaN, rate)) + (y ? '昨天涨停的 ' + y.n + ' 只今天平均 ' + pc(y.avg) + '，' : '') +
               '炸板率 ' + share(rate) + (y ? '。' : '（' + yWhy(p.day) + '）。'));
  }
  const cmp = (v, k) => v + (r && Number.isFinite(r[k]) ? '<span class="m">（' + (k === 'zb_rate' ? share(r[k]) : r[k]) + '）</span>' : '');
  lines.push('涨停 ' + cmp(zt, 'zt') + ' · 炸板 ' + cmp(zb, 'zb') + ' · 跌停 ' + cmp(dt, 'dt') + ' · 炸板率 ' +
             cmp(share(rate), 'zb_rate') + (r ? '，括号里是 ' + md(r.day) + ' 收盘' : ''));
  return lines;
}

function listLines() {
  const d = S.data, q = S.quotes, rows = uniqueRows();
  if (!d) return ['没有名单数据。'];
  if (!rows.length) return [d.day ? md(d.day) + ' 没有选出名单。' : '还没有复盘，没有名单。'];
  const head = rows.length + ' 只（' + LISTS.map(([k, t]) => [t, listRows().filter(r => r.list === k).length])
    .filter(x => x[1]).map(x => x[0] + ' ' + x[1]).join('、') + '）' +
    (q.gone && q.gone.size ? '（另有 ' + q.gone.size + ' 只今天改名成了 ST，不算）' : '');
  if (!q.data) return [head + '：' + (q.error ? '行情没取到（原因见上）' : waiting('quotes'))];
  if (!(q.day > d.day)) return [head + '是 ' + md(d.day) + ' 收盘选的，下一个交易日开盘后在这里看它们的表现。'];
  const xs = rows.map(r => q.data.get(r.code)).filter(traded), n = st => xs.filter(x => state(x) === st).length;
  const c = cover(null), auc = auction(q);
  const lines = [head + (fresh() ? '' : '，是 ' + md(d.day) + ' 收盘选的，不是上一个交易日的') +
                 (c.got < c.n ? '，腾讯只给了 ' + c.got + ' 只今天的行情' : '') + (auc ? '：竞价高开 ' : '：涨 ') +
                 xs.filter(x => x.pct > 0).length + (auc ? '、低开 ' : '、跌 ') + xs.filter(x => x.pct < 0).length + '，平均 ' +
                 pc(mean(xs.map(x => x.pct))) + '。'];
  lines.push(auc ? '竞价涨停 ' + n('zt') + ' 只，竞价跌停 ' + n('dt') + ' 只。'
                 : '封住涨停 ' + n('zt') + ' 只，炸开 ' + n('zb') + ' 只，跌停 ' + n('dt') + ' 只；量比 2 以上 ' +
                   xs.filter(x => x.vr >= 2).length + ' 只。');
  const per = LISTS.map(([k, t]) => {
    const part = ofList(k);
    if (!part.length) return '';
    return t + ' ' + part.length + ' 只' + (k === 'ladder' || k === 'first'
      ? (auc ? '竞价涨停 ' : fresh() ? '继续涨停 ' : '现在封住涨停 ') + part.filter(x => state(x) === 'zt').length + ' 只'
      : '平均 ' + pc(mean(part.map(x => x.pct))));
  }).filter(Boolean);
  if (per.length) lines.push(per.join('；') + '。');
  return lines;
}

function poolChanges() {
  const b = base('pools'), d = S.pools.data;
  if (!b) return null;
  const t = b.snap, sealed = d.zt.filter(r => !t.zt.has(r.code)), dt = new Set(d.dt.map(r => r.code));
  return {at: b.at, sealed: sealed.length, resealed: sealed.filter(r => t.zb.has(r.code)).length,
          broke: d.zb.filter(r => !t.zb.has(r.code)).length, fell: d.dt.filter(r => !t.dt.has(r.code)).length,
          opened: [...t.dt].filter(c => !dt.has(c)).length};
}

function listChanges() {
  const b = base('quotes'), q = S.quotes.data;
  if (!b) return null;
  const ev = [];
  let compared = 0;
  for (const r of uniqueRows()) {
    const was = b.snap.get(r.code), x = q.get(r.code);
    if (!was || !traded(x) || !(x.ts > was.ts)) continue;
    const st = state(x);
    if (['none', 'missing', 'unk'].includes(was.st) || st === 'unk') continue;
    compared++;
    if (st === was.st) {
      const k = st === 'zt' && was.seal > 0 ? seal(x) / was.seal : 1;
      if (k <= 0.5 || k >= 2) ev.push([r.name, '封单 ' + wan(was.seal) + ' → ' + wan(seal(x)), k < 1 ? 'down' : 'up']);
    } else if (st === 'zt') ev.push([r.name, was.st === 'zb' ? '回封' : '封住涨停', 'up']);
    else if (was.st === 'zt') ev.push([r.name, st === 'dt' ? '从涨停打到跌停' : '炸开', 'down']);
    else if (st === 'dt') ev.push([r.name, '跌停', 'down']);
    else if (was.st === 'dt') ev.push([r.name, '打开跌停', 'up']);
    else if (st === 'zb' && was.st === '') ev.push([r.name, '冲到涨停没封住', 'mid']);
  }
  return compared ? {at: b.at, ev} : null;
}

function changeLines() {
  const p = poolChanges(), l = listChanges();
  if (!p && !l) return null;
  const lines = [];
  if (p) lines.push('全市场新封涨停 ' + p.sealed + ' 只' + (p.resealed ? '（其中回封 ' + p.resealed + ' 只）' : '') +
                    '，新炸板 ' + p.broke + ' 只，新跌停 ' + p.fell + ' 只' + (p.opened ? '，打开跌停 ' + p.opened + ' 只' : '') + '。');
  if (l) lines.push(l.ev.length ? '名单里：' + l.ev.slice(0, 8).map(([name, t, c]) => esc(name) + ' <span class="' + c + '">' +
                    t + '</span>').join('；') + (l.ev.length > 8 ? '；另有 ' + (l.ev.length - 8) + ' 只有变化' : '') + '。'
                                  : '名单里可比的报价中，没看到封板、跌停状态变化或封单翻倍、减半。');
  const at = [p, l].filter(Boolean).map(x => hm(x.at));
  lines[0] = '和 ' + at[0] + ' 比：' + lines[0];
  // 池子和名单行情各自拿更早的一次来比，两次不是同一分钟时名单那句另写
  if (at.length === 2 && at[1] !== at[0]) lines[1] = lines[1].replace(/^名单里/, '名单里（和 ' + at[1] + ' 比）');
  return lines;
}
