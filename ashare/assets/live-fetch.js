
'use strict';
const FLOW_API = 'https://push2.eastmoney.com/api/qt/stock/fflow/kline/get';
const FLOW_UT = 'b2884a393a59ad64002292a3e90d46a5';
const ALL = ['1.000001', '0.399001'];      // 上证指数 + 深证成指 = 沪深两市全部
const GROWTH = ['1.000680', '0.399102'];   // 科创综指 + 创业板综 = 要减掉的科创板、创业板
const POOL_API = 'https://push2ex.eastmoney.com/';
const POOL_UT = '7eea3edcaed734bea9cbfc24409ed989';
const POOLS = [['zt', 'getTopicZTPool', 'fbt:asc', '涨停池'], ['zb', 'getTopicZBPool', 'fbt:asc', '炸板池'],
               ['dt', 'getTopicDTPool', 'fund:asc', '跌停池']];
const QQ = 'https://qt.gtimg.cn/q=';
// 三个指数并进名单股那一个腾讯请求，不多发请求。只当大盘背景，不进名单、情绪和封单的计算
const INDEX = [['sh000001', '上证'], ['sz399001', '深成'], ['sz399006', '创业板指']];
// 上一交易日的两市分时成交额（腾讯指数五日分时，上证、深成各 1 个请求），每个交易日取到一次就不再取，只放内存
const BASE = 'https://web.ifzq.gtimg.cn/appstock/app/day/query?code=';
const H8 = 8 * 3600e3, DAY = 86400e3, MIN = 60e3;
// 东财会拦请求太多的设备：资金和池子每 2 分钟取一次，取不到时最慢 30 分钟再试；腾讯的名单行情每分钟一次，最慢 10 分钟
const EVERY = {flow: 2 * MIN, pools: 2 * MIN, quotes: MIN}, SLOWEST = {flow: 30 * MIN, pools: 30 * MIN, quotes: 10 * MIN};
const WEEK = '日一二三四五六';
const SOURCES = {flow: ['资金', '东财'], pools: ['涨停池', '东财'], quotes: ['名单行情', '腾讯']};
const $ = id => document.getElementById(id);
// data：名单、复盘摘要、点评；flow / pools / quotes：三样数据各自的状态，hist 是这次打开页面以来记下的快照
const S = {data: null, key: null, box: null, dataAt: 0, ready: false, lock: 0, geo: null, hover: -1, open: {}};
for (const k in SOURCES) S[k] = {rows: [], data: null, day: '', at: 0, next: 0, fails: 0, error: '', busy: false, hist: []};
S.base = {day: '', prev: '', sh: null, sz: null, tries: 0, at: 0, busy: false, error: ''};

function bj(ms) {
  const d = new Date(ms + H8);
  return {day: d.toISOString().slice(0, 10), wd: d.getUTCDay(), min: d.getUTCHours() * 60 + d.getUTCMinutes()};
}
const today = () => bj(Date.now()).day;

// 9:30 前 pre；上午取到 11:30 那一分钟出来（11:31）；下午取到 15:01
function phase(now) {
  if (now.wd === 0 || now.wd === 6) return 'closed';
  const m = now.min;
  return m < 570 ? 'pre' : m < 691 ? 'am' : m < 780 ? 'lunch' : m < 901 ? 'pm' : 'post';
}

// 下次自动取数的时刻（毫秒时间戳）。day 是手上数据的日期，k 是哪一样。页面一直开着也能接着用到下一个交易日。
// 名单行情（腾讯 1 个请求）在 9:25:05 先取一次集合竞价的结果，东财的资金和池子照旧 9:30:05 开始
function nextAt(ms, day, k) {
  const now = bj(ms), p = phase(now), t = (ms + H8) % DAY, open = ms - t + 570 * MIN + 5e3;
  const early = k === 'quotes' ? 5 * MIN : 0;
  const holiday = day && day < now.day && now.min >= 575;     // 过了 9:35 还是旧数据：今天休市
  if (p === 'closed' || p === 'post' || holiday) {
    let d = 1;
    while ([0, 6].includes(new Date(ms + H8 + d * DAY).getUTCDay())) d += 1;
    return open + d * DAY - early;                             // 下一个周一到周五的 9:30:05（名单行情 9:25:05）
  }
  if (p === 'pre') return ms < open - early ? open - early : open;
  if (p === 'lunch') return ms - t + 780 * MIN + 5e3;
  return ms - t % EVERY[k] + EVERY[k] + 5e3;                   // 下一个整分钟（东财的两样是整 2 分钟）的第 5 秒
}

async function get(url, gbk) {
  const ctl = new AbortController(), timer = setTimeout(() => ctl.abort(), 10e3);
  try {
    const r = await fetch(url, {signal: ctl.signal, cache: 'no-store'});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    return gbk ? new TextDecoder('gbk').decode(await r.arrayBuffer()) : await r.json();
  } finally {
    clearTimeout(timer);
  }
}

async function loadFlow() {
  const part = async pair => {
    const j = await get(FLOW_API + '?lmt=0&klt=1&secid=' + pair[0] + '&secid2=' + pair[1] +
      '&fields1=f1,f2,f3,f7&fields2=f51,f52,f53,f54,f55,f56&ut=' + FLOW_UT + '&_=' + Date.now());
    if (!j || (j.rc !== undefined && j.rc !== 0) || !Array.isArray(j.data?.klines)) throw new Error('flow-bad');
    return j.data.klines;
  };
  const all = await part(ALL), growth = await part(GROWTH), rows = combine(all, growth);
  if ((all.length || growth.length) && !rows.length) throw new Error('mismatch');
  return {rows, day: rows.length ? rows[rows.length - 1].day : ''};
}

// 每行「时间,主力,小单,中单,大单,超大单」（元，当天累计）；两市减去科创板、创业板，按分钟对齐
function combine(all, growth) {
  const sub = new Map(growth.map(s => [String(s).split(',')[0], String(s).split(',')]));
  const out = [];
  for (const s of all) {
    const p = String(s).split(','), q = sub.get(p[0]);
    if (!q || !/^\d{4}-\d\d-\d\d \d\d:\d\d$/.test(p[0])) continue;
    // 空字段 Number('') 是 0，会算出假的净流量：有一格空着这一分钟就不要
    if ([1, 2, 3, 4, 5].some(i => !String(p[i] ?? '').trim() || !String(q[i] ?? '').trim())) continue;
    const v = [1, 2, 3, 4, 5].map(i => (Number(p[i]) - Number(q[i])) / 1e8);
    if (v.some(x => !Number.isFinite(x))) continue;
    out.push({day: p[0].slice(0, 10), hm: p[0].slice(11), main: v[0], small: v[1], mid: v[2], big: v[3], huge: v[4],
              all: Number(p[1]) / 1e8});
  }
  return out;
}

const clean = n => String(n || '').replace(/\s+/g, '').replace(/Ａ/g, 'A').replace(/Ｂ/g, 'B');
// 和 board.tradable_name 一样：去掉 ST、退市整理和上市头几天的 N/C 新股
function tradable(name) {
  const n = clean(name);
  if (!n || n.toUpperCase().includes('ST') || n.includes('退')) return false;
  return !('NC'.includes(n[0]) && n.length > 1 && n.charCodeAt(1) > 127);
}
const isMain = code => /^(sh|sz)\d{6}$/.test(code) &&
  CFG.main.some(([p, lo, hi]) => code.startsWith(p) && lo <= Number(code.slice(2)) && Number(code.slice(2)) < hi);
const hhmm = v => (v = Number(v) || 0) ? String(Math.floor(v / 10000)).padStart(2, '0') + ':' +
  String(Math.floor(v / 100) % 100).padStart(2, '0') : '';
const isoDay = s => /^\d{8}$/.test(s) ? s.slice(0, 4) + '-' + s.slice(4, 6) + '-' + s.slice(6, 8) : '';

// 三个池子一个接一个取，不翻页。查今天的日期：还没开盘、休市时接口给的是最近一个交易日（qdate）
async function loadPools() {
  const date = today().replace(/-/g, ''), out = {};
  let day = '';
  for (const [k, ep, sort, name] of POOLS) {
    const j = await get(POOL_API + ep + '?ut=' + POOL_UT + '&dpt=wz.ztzt&Pageindex=0&pagesize=10000&sort=' + sort +
                        '&date=' + date + '&_=' + Date.now());
    // 一只都没有的池子也是 rc=0、有 data（tc=0、pool 是空数组）；出错的回包 rc 不是 0、没有 data，不能当成 0 只
    if (!j || j.rc !== 0 || !j.data) throw new Error('nodata ' + name);
    const d = j.data, rows = d.pool;
    // 缺总数或名单的回包也不能当成 0 只（和程序里 sources.pool 的标准一样）
    if (!Number.isInteger(d.tc) || !Array.isArray(rows)) throw new Error('broken ' + name);
    // 接口偶尔给出有重复、有漏的回包（行数照样等于自报的 tc），这种不认
    if (!(rows.length === d.tc && new Set(rows.map(r => r.m + '.' + r.c)).size === d.tc)) throw new Error('dirty ' + name);
    // 三个池子要是同一天的，不然涨停是今天的、跌停是昨天的；有票却说不清是哪天的也不认
    const qd = d.qdate ? isoDay(String(d.qdate)) : '';
    if (rows.length && !qd) throw new Error('broken ' + name);
    if (qd && day && qd !== day) throw new Error('mixed');
    if (qd) day = qd;
    out[k] = rows.map(r => ({code: (Number(r.m) === 1 ? 'sh' : 'sz') + r.c, name: clean(r.n), boards: Number(r.lbc) || 0,
                             fund: Number(r.fund) || 0, fbt: hhmm(r.fbt)}))
                 .filter(r => isMain(r.code) && tradable(r.name));
  }
  if (!day) throw new Error('nodata');
  return {data: out, day};
}

const allRows = () => (S.data && Array.isArray(S.data.lists)) ? S.data.lists : [];
// 名单里今天改名成 ST 的（腾讯给的现名）不算
const listRows = () => allRows().filter(r => !(S.quotes.gone && S.quotes.gone.has(r.code)));
function uniqueRows() {
  const seen = new Set();
  return listRows().filter(r => !seen.has(r.code) && seen.add(r.code));
}

// 腾讯的时间是北京时间，和浏览器取到这一批的时刻分开记。拒绝会被日期函数自动进位的无效日期。
function quoteTime(t) {
  if (!/^\d{14}$/.test(t || '')) return NaN;
  const ms = Date.parse(isoDay(t.slice(0, 8)) + 'T' + t.slice(8, 10) + ':' + t.slice(10, 12) + ':' + t.slice(12) + '+08:00');
  return Number.isFinite(ms) && bj(ms).day === isoDay(t.slice(0, 8)) ? ms : NaN;
}

// 腾讯一个请求取全部名单股，GBK 编码。字段：3 现价 4 昨收 5 开盘 6 量（手）9/10 买一价/量 19/20 卖一价/量（手）
// 30 时间 32 涨幅% 33/34 最高/最低 47/48 涨停价/跌停价 49 量比
async function loadQuotes() {
  const listed = new Set(allRows().map(r => r.code));
  const codes = new Set([...listed, ...(S.watch?.codes || [])]);
  if (!codes.size) return {data: null, day: '', gone: new Set(), idx: new Map()};
  const requestedAt = Date.now(), seen = new Set(), duplicate = new Set();
  const text = await get(QQ + [...codes, ...INDEX.map(x => x[0])].join(','), true), q = new Map(), idx = new Map();
  for (const line of text.split(';')) {
    const i = line.indexOf('="');
    if (i < 0) continue;
    // 空字段留成缺值，不当成 0
    const v = line.slice(i + 2).split('~'), n = k => v[k]?.trim() && Number.isFinite(+v[k]) ? +v[k] : NaN;
    const size = k => { const x = n(k); return x >= 0 ? x : NaN; };
    const key = line.slice(0, i).trim().replace(/^v_/, '');
    if (seen.has(key)) duplicate.add(key);
    seen.add(key);
    const ts = quoteTime(v[30]);
    if (v[2] !== key.slice(2) || !Number.isFinite(ts)) continue;
    // 35 是「价格（点数）/量/成交额（元）」；37 是约整的万元，不用
    const a = String(v[35] || '').split('/')[2], amount = a?.trim() && Number.isFinite(+a) && +a >= 0 ? +a : NaN;
    if (INDEX.some(x => x[0] === key)) {
      const price = n(3);
      if (Number.isFinite(price) && price > 0) idx.set(key, {price, pct: n(32), time: v[30], amount});
      continue;
    }
    if (v.length < 50 || !codes.has(key)) continue;
    q.set(key, {name: clean(v[1]), price: n(3), pre: n(4), open: n(5), vol: size(6),
      bid: size(9), bidVol: size(10), ask: size(19), askVol: size(20), time: v[30], ts,
      pct: n(32), high: n(33), low: n(34), up: n(47), down: n(48),
      vr: n(49), amount, suspended: v[40] === 'S'});
  }
  if (!q.size) throw new Error('empty');
  let day = '', watchDay = '';
  for (const [c, r] of q) {
    const d = r.time.slice(0, 8);
    if (listed.has(c) && d > day) day = d;
    if (d > watchDay) watchDay = d;
  }
  day ||= watchDay;
  // 只留最新那天的报价，日期更早的（比如停牌前的）当作没给；今天改名成 ST 的记下来，名单里不再算它
  const gone = new Set(), excluded = new Set();
  for (const [c, r] of q) {
    if (!String(r.time).startsWith(day)) q.delete(c);
    else if (!tradable(r.name)) { q.delete(c); excluded.add(c); if (listed.has(c)) gone.add(c); }
  }
  return {data: q, day: isoDay(day), gone, idx, duplicate, excluded, requestedAt};
}

// 上一交易日每分钟的累计成交额（元）。day 是报价的日期（YYYYMMDD）。腾讯给最近五个交易日，
// 里面有 day 这一天，比它早的最近一天才算上一交易日；没有 day 就核实不了相邻，不拿更早的一天来比
async function loadBase(day) {
  const part = async code => {
    const j = await get(BASE + code);
    if (!(j && j.code === 0 && j.data && j.data[code] && Array.isArray(j.data[code].data))) throw new Error('base-bad');
    const days = j.data[code].data;
    if (!days.some(d => d && d.date === day)) throw new Error('base-day');
    const prev = days.filter(d => d && /^\d{8}$/.test(d.date) && d.date < day && Array.isArray(d.data))
                     .sort((a, b) => a.date < b.date ? 1 : -1)[0];
    if (!prev) throw new Error('base-day');
    const m = new Map();
    for (const s of prev.data) {
      // 每项「时分 点数 累计量 累计成交额」，空的或不是数的这一分钟不要
      const p = String(s).split(' '), a = p[3] && p[3].trim() ? Number(p[3]) : NaN;
      if (/^\d{4}$/.test(p[0]) && a > 0) m.set(p[0], a);
    }
    return {prev: prev.date, m};
  };
  const sh = await part('sh000001'), sz = await part('sz399001');
  if (sh.prev !== sz.prev) throw new Error('base-mixed');
  return {prev: sh.prev, sh: sh.m, sz: sz.m};
}
const BASE_WHY = {'base-bad': '腾讯分时的回包不对，可能改了接口', 'base-day': '腾讯还没有今天的分时',
                  'base-mixed': '腾讯给的沪深上一交易日对不上'};

// 报价到了 9:30 以后（集合竞价没有可比的分钟），这个交易日还没有上一日的分时就去取；失败隔 5 分钟再试，一天最多 3 次
function wantBase() {
  const m = S.quotes.idx, b = S.base, sh = m && m.get('sh000001'), sz = m && m.get('sz399001');
  if (!sh || !sz || b.busy) return;
  const day = sh.time.slice(0, 8);
  if (sz.time.slice(0, 8) !== day || sh.time.slice(8, 12) < '0930') return;
  if (b.day !== day) Object.assign(b, {day, prev: '', sh: null, sz: null, tries: 0, at: 0, error: ''});
  if (b.prev || b.tries >= 3 || Date.now() - b.at < 5 * MIN) return;
  Object.assign(b, {busy: true, tries: b.tries + 1, at: Date.now()});
  return loadBase(day).then(got => { if (b.day === day) Object.assign(b, got, {error: ''}); },
                            e => { b.error = BASE_WHY[e && e.message] || why(e, 'quotes'); })
    .finally(() => { b.busy = false; idxBox(); });
}

const LOADERS = {flow: loadFlow, pools: loadPools, quotes: loadQuotes};

function why(e, k) {
  const host = SOURCES[k][1];
  if (e && e.name === 'AbortError') return host + ' 10 秒没有响应';
  if (e && /^HTTP /.test(e.message)) return host + '返回 ' + e.message;
  if (e instanceof SyntaxError) return host + '返回的不是数据，可能改了接口';
  if (e && e.message === 'mismatch') return '两次取到的数对不上，算不出主板';
  if (e && e.message === 'flow-bad') return '东财资金回包失败或缺少分时数据';
  if (e && /^dirty /.test(e.message)) return '东财这次给的' + e.message.slice(6) + '不完整（有重复或漏掉的票）';
  if (e && /^broken /.test(e.message)) return '东财这次给的' + e.message.slice(7) + '缺总数、名单或日期';
  if (e && /^nodata/.test(e.message)) return '东财没有返回' + (e.message.slice(7) || '涨停池');
  if (e && e.message === 'mixed') return '东财这次给的三个池子不是同一天的';
  if (e && e.message === 'empty') return '腾讯没有返回名单股的行情';
  return '连不上' + host + '（可能断网，或者' + host + '暂时拦了这台设备的请求）';
}

// 取数中、或者手动刷新后 2 分钟内，按钮不能点：连点会超出东财每 2 分钟 5 个请求，东财会拦
const lockButton = () => { $('refresh').disabled = Object.keys(LOADERS).some(k => S[k].busy) || Date.now() < S.lock; };

async function run(k, manual = false) {
  const s = S[k];
  if (s.busy) return;
  s.busy = true;
  lockButton();
  try {
    const got = await LOADERS[k]();
    // 盘口只和紧邻的上一次成功回包比。失败、换日、上次没这只股，都不能往前找一条顶替。
    if (k === 'quotes') s.previous = !s.error && s.data && got.day === s.day ? {at: s.at, data: s.data, duplicate: s.duplicate} : null;
    if (got.day !== s.day) s.hist = [];
    Object.assign(s, got, {fails: 0, error: '', at: Date.now()});
    // 切回前台补取过一次的，下一次至少隔一轮少 10 秒（不然紧接着又到整点，一轮里发两次）；之后回到整点的第 5 秒
    s.next = Math.max(nextAt(s.at, s.day, k), s.at + EVERY[k] - 10e3);
    remember(k);
    if (k === 'quotes' && (manual || (!document.hidden && ['am', 'pm'].includes(phase(bj(s.at)))))) wantBase();
  } catch (e) {
    s.fails += 1;
    s.error = why(e, k);
    // 取不到不等于休市：按手上没有数据排下一次，不然 9:35 以后断一次网就要等到下一个交易日
    s.next = Math.max(nextAt(Date.now(), '', k), Date.now() + Math.min(EVERY[k] * 2 ** (s.fails - 1), SLOWEST[k]));
  }
  s.busy = false;
  lockButton();
  if (k === 'quotes') S.watch?.observe(s);
  render();
}

// 只有用户点「现在刷新」才跳过时段限制。
const refreshAll = () => { for (const k in LOADERS) run(k, true); };

// 启动、切回前台、线上换名单都走这里。休眠前排的时间可能已过，须按此刻的北京时间重新核对。
function autoRun(k, now = Date.now()) {
  const s = S[k];
  if (s.busy || s.next > now) return;
  const p = phase(bj(now)), t = (now + H8) % DAY;
  if (p === 'closed' || p === 'post' || p === 'lunch') {
    s.next = nextAt(now, '', k);
    return;
  }
  const first = (p === 'pm' ? 780 : p === 'pre' && k === 'quotes' ? 565 : 570) * MIN + 5e3;
  if (t < first) s.next = now - t + first;
  else if (document.hidden) s.next = now;
  else run(k);
}

// 每 5 秒看一眼到没到点：电脑睡眠、标签页切到后台再回来都能接上；后台时不取
function tick(event) {
  lockButton();
  const resumed = event?.type === 'visibilitychange' && !document.hidden;
  if (CFG.online && resumed) S.shownAt = Date.now();
  if (document.hidden || !S.ready) return;
  if (upgrade()) return;          // 线上页正在换新版（live-boot.js）：这一轮不再取数
  const now = Date.now(), clock = bj(now), marketOpen = Object.keys(LOADERS).some(k => S[k].day === clock.day);
  if (S.book) bookBox();
  const minute = Math.floor(now / MIN);
  if (minute !== S.statusMinute) { S.statusMinute = minute; statusBox(); S.watch?.render(); briefView(); }
  else if (S.quotes.at && ['am', 'pm'].includes(phase(clock))) quoteStatus();
  if (marketOpen && ['am','pm'].includes(phase(clock))) {
    for (const k in LOADERS) {
      const s = S[k];
      if (s.day && s.day < clock.day && !s.error && s.next > now + 10 * MIN)
        s.next = Math.max(now, s.at + 10 * MIN);
    }
  }
  for (const k in LOADERS) if (S[k].next) autoRun(k, now);
  // 切回前台优先核对已发布的栏目索引，行情仍由 autoRun 按各自的时间表采集。
  const resume = resumed && ['am', 'pm'].includes(phase(clock));
  if (CFG.online && S.key && now - S.dataAt > (resume ? MIN : dataEvery(now))) reloadData();
}

// 线上版多久重取一次 data.json：平时 5 分钟；周一到周五 9:25–9:35（电脑推竞价表）每分钟一次。
// 取的是 GitHub Pages 上的静态文件，不是行情接口，不算在东财、腾讯的请求里
function dataEvery(ms) {
  const now = bj(ms);
  return phase(now) !== 'closed' && now.min >= 565 && now.min < 575 ? MIN : 5 * MIN;
}
