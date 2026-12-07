"""盘中页 复盘/盘中.html：浏览器打开时自己取数，按固定规则判断盘面，不开服务、不加依赖。

三样数据都由浏览器直接去取，交易时间每分钟一次（共 6 个请求），午休、收盘以后、休市和切到别的标签页时不取：
- 主板主力资金：东财分时资金接口，2 个请求。主板 = 上证 + 深证 − 科创板 − 创业板：「上证指数 + 深证成指」的
  分时资金就是沪深两市全部，「科创综指 + 创业板综」是要减掉的两块。12-04 收盘这样算出 -425.0 亿，那天盘后快照
  逐只加总是 -425.1 亿（沪 -179.2、深 -245.9）；复盘里的 -420 亿去掉了 139 只 ST（它们合计 -5.2 亿）。
- 涨停、炸板、跌停：东财涨停池（push2ex）的三个池子，各 1 个请求，不翻页。
- 名单股：腾讯行情，1 个请求取全部（11-27 的 318 只一次取到）。腾讯没有个股主力资金。
9:25:05 集合竞价出结果后，名单股的行情先取一次（只有腾讯这 1 个请求，东财的 5 个照旧 9:30:05 开始）。
东财会对本机断开个别接口（12-05 下午 ulist.np、clist、fflow 先后被断），所以不加逐只或翻页的请求。

判断只描述盘面正在发生什么，不说买卖。「变化」只和这次打开页面以来记在内存里的数比，关掉就没了。
名单、上一个交易日的复盘摘要和 agent 的点评由 Python 写进页面（page(data)，见 daily.live_data）；
线上版（online=True，放在 GitHub Pages）不带这些，打开后读同目录的 data.json，输密码在浏览器里解密（见 online.py）。
"""
from __future__ import annotations

import json
from html import escape

from . import board, recap, report, viz, web

TURN = 20   # 亿：资金从这一段的最高（最低）点回头超过这么多才算转向
FLAT = 5    # 亿：30 分钟进出不到这么多算基本没动
BACK = 10   # 分钟：「变化」和大约这么久以前的那一次比

CFG = {'main': [[p, lo, hi] for p, _, lo, hi in board.RANGES],
       'mood': {'strong': list(recap.MOOD_STRONG), 'weak': list(recap.MOOD_WEAK)},
       'turn': TURN, 'flat': FLAT, 'back': BACK, 'trig_note': report.TRIGGER_NOTE}
TOC = (('now', '现在的盘面'), ('links', '数据链路'), ('comments', '点评'), ('flow', '主板主力资金'), ('pools', '涨停和炸板'),
       ('list', '名单股'), ('notes', '说明'))

NOTES = [
    '数据：主力资金来自东方财富的分时资金接口，涨停、炸板、跌停来自东财的涨停池，名单股的价格和买卖盘来自腾讯行情。'
    '打开页面时取一次，之后在交易时间每分钟取一次（一共 6 个请求）；午休、收盘以后、休市和切到别的标签页时不取。'
    '哪一样取不到，最上面会写原因，并把那一样逐步放慢重试，最慢 10 分钟一次。',
    '9:25 集合竞价出结果以后，名单股的行情先取一次（只有腾讯 1 个请求，东财照旧 9:30 开始）；'
    '9:25–9:30 名单表里的涨跌是竞价涨幅，另有一列竞价成交占昨日成交。',
    '「现在的盘面」上面一行是上证、深成、创业板指和两市成交额，和名单股在同一个腾讯请求里取，不多发请求。'
    '两市成交额是上证指数加深证成指两行的成交额，含 ST 和创业板，不是复盘里的主板成交额，只当大盘背景看。',
    '涨停和炸板下面的小图是这个页面打开以后每次取到的涨停、炸板、跌停家数，最多留 45 分钟，只在页面里、不存盘；'
    '切到后台或断网时中间没有数，线会断开，不补。',
    '只看沪深主板、去掉 ST。主力资金是两市的数减去科创板、创业板，这一项含 ST 股，复盘里的主力净额不含，'
    '所以收盘后两边会差几亿（12-04 这里 -425 亿，复盘 -420 亿）。资金图下面的「两市主力」含创业板、科创板，'
    '用来和别处看到的两市数对照。',
    '主力 = 超大单 + 大单，是东财按每笔成交的金额分的，不等于机构。主力、中单、小单加起来约等于 0：'
    '主力净卖出多少，中小单就净买入多少。',
    f'资金怎么判断：从这一段的最高（最低）点回头超过 {TURN} 亿才算转向；30 分钟进出不到 {FLAT} 亿算基本没动；'
    '最近 30 分钟是之前平均速度的 1.5 倍以上算加快，不到一半算放慢。',
    f'情绪和复盘用同一条规则，只是换成盘中到现在的数：昨天涨停的股今天平均涨 {recap.MOOD_STRONG[0]}% 以上、'
    f'且炸板率不超过 {recap.MOOD_STRONG[1]:.0%} 算偏强；平均涨跌低于 {recap.MOOD_WEAK[0]}%、或炸板率 '
    f'{recap.MOOD_WEAK[1]:.0%} 以上算偏弱；其余算一般。炸板率 = 炸板 ÷（涨停 + 炸板）。'
    '「昨天涨停的」就是名单里的连板和首板，名单不是上一个交易日选的、或者腾讯给到今天行情的不到九成时不算。'
    '平均涨跌按 0.01%、炸板率按 0.1% 舍入后再比，和复盘一样。',
    '名单股：现价在涨停价、卖盘是空的算封住；今天碰过涨停价、现在没封住算炸开；封单 = 买一的量 × 买一价。'
    '量比 = 今天每分钟的成交量 ÷ 过去 5 天每分钟的平均量。',
    f'「变化」只和这次打开页面以来记下的数比（大约 {BACK} 分钟前的那一次；页面开着不到 {BACK} 分钟，'
    '就和刚打开时比），只在内存里，关掉页面就没了。',
    '点评是 agent 在午休和收盘后各看一次写的，只描述盘面，不是买卖建议。',
    '盘中的这些数没有历史数据可以检验，不知道照着它买卖会不会更好。这里只描述盘面，不是买卖信号。',
    '接口都是东财、腾讯网页自己用的，没有公开文档，随时可能改；请求太频繁也可能被暂时拦住。',
]
ONLINE_NOTES = [
    '名单、点评和其余栏目是电脑推到网站上的：页面平时 5 分钟看一次网站上有没有新的一版，9:25–9:35 每分钟看一次（电脑 9:26 推竞价后的一版）。'
    '页面顶上写着线上这一版几点更新；交易日 9:40 以后还没有今天的新版，最上面会提示，但这一页看不出电脑那边为什么没推。',
]

HEADER = ('<header class="top"><div><h1>盘中</h1><p>沪深主板的资金、涨停炸板和昨天的名单，交易时间每分钟更新'
          ' · 只描述盘面，不是买卖信号</p></div><p class="meta">{meta}</p></header>\n')

GATE = """<form id="gate" class="panel gate" hidden><h2>输入密码</h2>
<p class="muted">名单和点评是加密的，输对密码才看得到。这台设备记住以后就不用再输。</p>
<label for="pw" class="sr">密码</label><div class="gate-row"><input id="pw" type="password" autocomplete="current-password" required>
<button type="submit" id="pw-go" class="btn">打开</button></div><p id="gate-msg" class="gate-msg" role="alert"></p></form>
"""

BODY = """<div id="status" class="status idle"><span class="dot" aria-hidden="true"></span><span id="status-text">正在取数…</span>
<span id="status-at" class="at"></span><button type="button" id="refresh" class="btn">现在刷新</button><ul id="status-errs" hidden></ul></div>
<noscript><p class="warn">这个页面要在浏览器里开着 JavaScript 才能取数。</p></noscript>
<section id="now"><h2>现在的盘面<small>按固定规则每分钟重算 · 只描述，不是买卖信号</small></h2>
<div id="idx" class="panel idx" hidden></div><dl id="judge" class="panel judge"></dl></section>
{links}
<section id="comments" hidden><h2>点评<small>agent 午休和收盘后各看一次 · 只描述盘面，不是买卖建议</small></h2>
<div id="comments-body" class="panel pad comments"></div></section>
<section id="flow"><h2>主板主力资金<small id="flow-note"></small></h2><div class="panel box">
<div id="kpis" class="lv-kpis"></div>
<div class="plot"><p id="tip" class="tip"></p><div id="chart" class="chart"></div></div>
<ul id="parts" class="parts"></ul></div></section>
<section id="pools"><h2>涨停和炸板<small id="pool-note"></small></h2><div class="panel box">
<div id="pool-kpis" class="lv-kpis"></div><div id="pool-trend" class="pool-trend" hidden></div><div id="pool-lines" class="pool-lines"></div></div></section>
<section id="list"><h2>名单股<small id="list-note"></small></h2><div id="list-body"></div></section>
"""


VIEW = """<div id="view" class="view" hidden><iframe id="view-f" title="栏目内容"></iframe>
<p id="view-msg" class="view-msg" role="status"></p></div>
"""


def page(data: dict | None = None, online: bool = False) -> str:
    """data：名单、复盘摘要、点评（见 daily.live_data）。online：线上版，不带 data，打开后输密码解密 data.json；
    其余栏目点开时取 pages.json，同一把密钥解开后放进 iframe。"""
    notes = ''.join(f'<li>{escape(n)}</li>' for n in NOTES + (ONLINE_NOTES if online else []))
    meta = '<span id="made"></span>'
    links = ('<section id="links"><h2>数据链路<small>这一页从哪里取数，哪一环断了标红</small></h2>'
             + viz.block('links-3d', viz.live_links(online), '盘中页的数据链路：三路行情和电脑端名单，断了的标红',
                         live=True) + '</section>')
    # 数据里的 < 全部转义，名称或点评里有 </script> 也不会提前结束脚本
    embed = '' if online else ('<script type="application/json" id="page-data">'
                               + json.dumps(data, ensure_ascii=False).replace('<', '\\u003c') + '</script>\n')
    return ('<!doctype html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n'
            f'{web.VIEWPORT}\n'
            + ('<meta name="robots" content="noindex">\n' if online else '') +
            f'<title>盘中</title>\n<style>{web.CSS}{viz.CSS}{CSS}</style>\n</head>\n<body>\n{web.nav("盘中", online, TOC)}'
            f'<main class="wrap" id="main">\n'
            f'{HEADER.format(meta=meta)}{GATE if online else ""}<div id="app"{" hidden" if online else ""}>\n{BODY.replace("{links}", links)}'
            f'<footer id="notes"><h2>说明</h2><ul>{notes}</ul></footer>\n</div>\n</main>\n{VIEW if online else ""}'
            f'{embed}<script>{web.NAV_SCRIPT}</script>\n{viz.tag()}'
            f'<script>const CFG = {json.dumps({**CFG, "online": online})};\n{SCRIPT}</script>\n</body>\n</html>\n')


# —— 页面脚本，分四段：取数、判断、显示、解密和启动 ——

SCRIPT_FETCH = r"""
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
const H8 = 8 * 3600e3, DAY = 86400e3, MIN = 60e3;
const WEEK = '日一二三四五六';
const SOURCES = {flow: ['资金', '东财'], pools: ['涨停池', '东财'], quotes: ['名单行情', '腾讯']};
const $ = id => document.getElementById(id);
// data：名单、复盘摘要、点评；flow / pools / quotes：三样数据各自的状态，hist 是这次打开页面以来记下的快照
const S = {data: null, key: null, box: null, dataAt: 0, ready: false, lock: 0, geo: null, hover: -1, open: {}};
for (const k in SOURCES) S[k] = {rows: [], data: null, day: '', at: 0, next: 0, fails: 0, error: '', busy: false, hist: []};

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
  return ms - t % MIN + MIN + 5e3;                             // 下一分钟的第 5 秒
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
    return (j && j.data && Array.isArray(j.data.klines)) ? j.data.klines : [];
  };
  const all = await part(ALL), growth = await part(GROWTH), rows = combine(all, growth);
  if (all.length && !rows.length) throw new Error('mismatch');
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

// 腾讯一个请求取全部名单股，GBK 编码。字段：3 现价 4 昨收 5 开盘 6 量（手）9/10 买一价/量 19/20 卖一价/量
// 30 时间 32 涨幅% 33/34 最高/最低 47/48 涨停价/跌停价 49 量比
async function loadQuotes() {
  const codes = [...new Set(allRows().map(r => r.code))];
  if (!codes.length) return {data: null, day: '', gone: new Set()};
  const text = await get(QQ + codes.concat(INDEX.map(x => x[0])).join(','), true), q = new Map(), idx = new Map();
  for (const line of text.split(';')) {
    const i = line.indexOf('="');
    if (i < 0) continue;
    // 空字段留成缺值，不当成 0
    const v = line.slice(i + 2).split('~'), n = k => v[k] === '' ? NaN : Number(v[k]);
    const key = line.slice(0, i).trim().replace(/^v_/, '');
    // 35 是「价格（点数）/量/成交额（元）」；37 是约整的万元，不用
    const a = String(v[35] || '').split('/')[2], amount = a && a.trim() ? Number(a) : NaN;
    if (INDEX.some(x => x[0] === key)) {
      const price = n(3);
      if (/^\d{14}$/.test(v[30] || '') && Number.isFinite(price)) idx.set(key, {price, pct: n(32), time: v[30], amount});
      continue;
    }
    if (v.length < 50 || !v[2]) continue;
    q.set(line.slice(0, i).trim().replace(/^v_/, ''), {name: clean(v[1]), price: n(3), pre: n(4), open: n(5), vol: n(6),
      bid: n(9), bidVol: n(10), askVol: n(20), time: v[30], pct: n(32), high: n(33), low: n(34), up: n(47), down: n(48),
      vr: n(49), amount});
  }
  if (!q.size) throw new Error('empty');
  let day = '';
  for (const r of q.values()) if (/^\d{14}$/.test(r.time) && r.time.slice(0, 8) > day) day = r.time.slice(0, 8);
  // 只留最新那天的报价，日期更早的（比如停牌前的）当作没给；今天改名成 ST 的记下来，名单里不再算它
  const gone = new Set();
  for (const [c, r] of q) {
    if (!String(r.time).startsWith(day)) q.delete(c);
    else if (!tradable(r.name)) { q.delete(c); gone.add(c); }
  }
  return {data: q, day: isoDay(day), gone, idx};
}

const LOADERS = {flow: loadFlow, pools: loadPools, quotes: loadQuotes};

function why(e, k) {
  const host = SOURCES[k][1];
  if (e && e.name === 'AbortError') return host + ' 10 秒没有响应';
  if (e && /^HTTP /.test(e.message)) return host + '返回 ' + e.message;
  if (e instanceof SyntaxError) return host + '返回的不是数据，可能改了接口';
  if (e && e.message === 'mismatch') return '两次取到的数对不上，算不出主板';
  if (e && /^dirty /.test(e.message)) return '东财这次给的' + e.message.slice(6) + '不完整（有重复或漏掉的票）';
  if (e && /^broken /.test(e.message)) return '东财这次给的' + e.message.slice(7) + '缺总数、名单或日期';
  if (e && /^nodata/.test(e.message)) return '东财没有返回' + (e.message.slice(7) || '涨停池');
  if (e && e.message === 'mixed') return '东财这次给的三个池子不是同一天的';
  if (e && e.message === 'empty') return '腾讯没有返回名单股的行情';
  return '连不上' + host + '（可能断网，或者' + host + '暂时拦了这台设备的请求）';
}

// 取数中、或者手动刷新后 60 秒内，按钮不能点：连点会超出每分钟 6 个请求，东财会拦
const lockButton = () => { $('refresh').disabled = Object.keys(LOADERS).some(k => S[k].busy) || Date.now() < S.lock; };

async function run(k) {
  const s = S[k];
  if (s.busy) return;
  s.busy = true;
  lockButton();
  try {
    const got = await LOADERS[k]();
    if (got.day !== s.day) s.hist = [];
    Object.assign(s, got, {fails: 0, error: '', at: Date.now()});
    // 切回前台补取过一次的，下一次至少隔 50 秒（不然紧接着又到整分钟点，一分钟里发两轮）；之后回到每分钟第 5 秒
    s.next = Math.max(nextAt(s.at, s.day, k), s.at + 50e3);
    remember(k);
  } catch (e) {
    s.fails += 1;
    s.error = why(e, k);
    // 取不到不等于休市：按手上没有数据排下一次，不然 9:35 以后断一次网就要等到下一个交易日
    s.next = Math.max(nextAt(Date.now(), '', k), Date.now() + Math.min(MIN * 2 ** (s.fails - 1), 10 * MIN));
  }
  s.busy = false;
  lockButton();
  render();
}

const refreshAll = () => { for (const k in LOADERS) run(k); };

// 每 5 秒看一眼到没到点：电脑睡眠、标签页切到后台再回来都能接上；后台时不取
function tick() {
  lockButton();
  if (document.hidden || !S.ready) return;
  const now = Date.now(), clock = bj(now), marketOpen = Object.keys(LOADERS).some(k => S[k].day === clock.day);
  const minute = Math.floor(now / MIN);
  if (minute !== S.statusMinute) { S.statusMinute = minute; statusBox(); }
  if (marketOpen && ['am','pm'].includes(phase(clock))) {
    for (const k in LOADERS) {
      const s = S[k];
      if (s.day && s.day < clock.day && !s.error && s.next > now + 10 * MIN)
        s.next = Math.max(now, s.at + 10 * MIN);
    }
  }
  for (const k in LOADERS) if (!S[k].busy && S[k].next && Date.now() >= S[k].next) run(k);
  if (CFG.online && S.key && Date.now() - S.dataAt > dataEvery(Date.now())) reloadData();
}

// 线上版多久重取一次 data.json：平时 5 分钟；周一到周五 9:25–9:35（电脑推竞价表）每分钟一次。
// 取的是 GitHub Pages 上的静态文件，不是行情接口，不占每分钟 6 个请求
function dataEvery(ms) {
  const now = bj(ms);
  return phase(now) !== 'closed' && now.min >= 565 && now.min < 575 ? MIN : 5 * MIN;
}
"""

SCRIPT_JUDGE = r"""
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
const pill = m => '<span class="pill ' + (MOOD_CLASS[m] || '') + '">' + m + '</span>';
// 只平均有数的（腾讯偶尔给空涨幅）
function mean(xs) {
  const v = xs.filter(Number.isFinite);
  return v.length ? v.reduce((a, b) => a + b, 0) / v.length : NaN;
}
const LISTS = [['ladder', '连板'], ['first', '首板'], ['pullback', '涨停后回调'], ['breakout', '放量突破']];

const EPS = 1e-6;
// 名单股现在的状态：zt 封住涨停（涨停价上没有卖单）、zb 炸开（今天碰过涨停价、现在没封住）、dt 跌停、none 还没成交；
// unk 在涨停价上但腾讯没给卖一量，看不出封没封住
function state(q) {
  if (!traded(q)) return 'none';
  if (q.up > 0 && q.price >= q.up - EPS && Number.isNaN(q.askVol)) return 'unk';
  if (q.up > 0 && q.price >= q.up - EPS && !(q.askVol > 0)) return 'zt';
  if (q.down > 0 && q.price <= q.down + EPS) return 'dt';
  if (q.up > 0 && q.high >= q.up - EPS) return 'zb';
  return '';
}
const seal = q => state(q) === 'zt' ? q.bidVol * 100 * q.bid : 0;   // 元
function traded(q) { return !!q && q.vol > 0 && q.price > 0; }

// 今天盘中的池子和名单状态记一份（只在内存里），留 45 分钟，「变化」拿来比
function remember(k) {
  const s = S[k];
  if (k === 'flow' || !s.data || s.day !== bj(s.at).day) return;
  const set = rows => new Set(rows.map(r => r.code));
  const snap = k === 'pools' ? {zt: set(s.data.zt), zb: set(s.data.zb), dt: set(s.data.dt)}
                             : new Map([...s.data].map(([c, q]) => [c, {st: state(q), seal: seal(q)}]));
  s.hist.push({at: s.at, snap});
  while (s.at - s.hist[0].at > 45 * MIN) s.hist.shift();
}

// 拿来比的那一次：比最新这次早 BACK 分钟以上的最近一次；页面开着还不到 BACK 分钟时用最早的一次（至少早 3 分钟）
function base(k) {
  const s = S[k], h = s.hist, cur = h[h.length - 1];
  if (!cur || cur.at !== s.at) return null;        // 最新这次不是今天盘中的，不比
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
  if (!rows.length) return [f.error ? '取不到：' + esc(f.error) : f.at ? '东财还没有今天的分时资金。' : '正在取数…'];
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
  if (!p.data) return [p.error ? '取不到：' + esc(p.error) : '正在取数…'];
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
  if (!q.data) return [head + '：' + (q.error ? '行情取不到，' + esc(q.error) : '正在取行情…')];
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
  for (const r of uniqueRows()) {
    const was = b.snap.get(r.code), x = q.get(r.code);
    if (!was || !x) continue;
    const st = state(x);
    if (st === 'none' || was.st === 'none' || st === 'unk' || was.st === 'unk') continue;     // 没成交或这次缺数，看不出变化
    if (st === was.st) {
      const k = st === 'zt' && was.seal > 0 ? seal(x) / was.seal : 1;
      if (k <= 0.5 || k >= 2) ev.push([r.name, '封单 ' + wan(was.seal) + ' → ' + wan(seal(x)), k < 1 ? 'down' : 'up']);
    } else if (st === 'zt') ev.push([r.name, was.st === 'zb' ? '回封' : '封住涨停', 'up']);
    else if (was.st === 'zt') ev.push([r.name, st === 'dt' ? '从涨停打到跌停' : '炸开', 'down']);
    else if (st === 'dt') ev.push([r.name, '跌停', 'down']);
    else if (was.st === 'dt') ev.push([r.name, '打开跌停', 'up']);
    else if (st === 'zb' && was.st === '') ev.push([r.name, '冲到涨停没封住', 'mid']);
  }
  return {at: b.at, ev};
}

function changeLines() {
  const p = poolChanges(), l = listChanges();
  if (!p && !l) return null;
  const lines = [];
  if (p) lines.push('全市场新封涨停 ' + p.sealed + ' 只' + (p.resealed ? '（其中回封 ' + p.resealed + ' 只）' : '') +
                    '，新炸板 ' + p.broke + ' 只，新跌停 ' + p.fell + ' 只' + (p.opened ? '，打开跌停 ' + p.opened + ' 只' : '') + '。');
  if (l) lines.push(l.ev.length ? '名单里：' + l.ev.slice(0, 8).map(([name, t, c]) => esc(name) + ' <span class="' + c + '">' +
                    t + '</span>').join('；') + (l.ev.length > 8 ? '；另有 ' + (l.ev.length - 8) + ' 只有变化' : '') + '。'
                                  : '名单里没有封住、炸开、跌停的变化，封单也没有翻倍或减半的。');
  const at = [p, l].filter(Boolean).map(x => hm(x.at));
  lines[0] = '和 ' + at[0] + ' 比：' + lines[0];
  // 池子和名单行情各自拿更早的一次来比，两次不是同一分钟时名单那句另写
  if (at.length === 2 && at[1] !== at[0]) lines[1] = lines[1].replace(/^名单里/, '名单里（和 ' + at[1] + ' 比）');
  return lines;
}
"""

SCRIPT_VIEW = r"""
const srcKeys = () => Object.keys(LOADERS).filter(k => k !== 'quotes' || uniqueRows().length);

function statusBox() {
  const now = bj(Date.now()), p = phase(now), trading = p === 'am' || p === 'pm', keys = srcKeys();
  const latest = keys.map(k => S[k].day).filter(Boolean).sort().pop() || '', live = latest === now.day;
  let text;
  if (!latest) text = keys.some(k => S[k].busy) ? '正在取数…' : '还没取到数据';
  else if (live) text = trading ? '交易中，每分钟更新' : p === 'lunch' ? '午休 · 13:00 以后接着更新' :
                        p === 'pre' ? (auction(S.quotes) ? '集合竞价已出' : '还没开盘') + ' · 9:30 以后每分钟更新' : '已收盘';
  else if (p === 'pre' || (trading && now.min < 575)) {
    text = (p === 'pre' ? '还没开盘' : '等今天第一分钟的数据') + ' · 先显示 ' + md(latest) + ' 的数据';
  } else if (p === 'closed' || keys.some(k => S[k].day && S[k].at && bj(S[k].at).day === now.day && bj(S[k].at).min >= 575)) {
    // 周末，或者今天 9:35 以后取到了、给的还是旧数据
    text = '休市 · 显示最近一个交易日 ' + md(latest) + ' 的数据';
  } else text = '今天的数据还没取到 · 先显示 ' + md(latest) + ' 的数据';
  const errs = keys.filter(k => S[k].error).map(k => {
    const s = S[k], again = s.next - Date.now() <= 15 * MIN ? '，' + hm(s.next) + ' 自动再试' : '，可以按「现在刷新」再试';
    const got = s.at ? (bj(s.at).day === now.day ? '' : md(bj(s.at).day) + ' ') + hm(s.at) : '';
    return '<li>' + SOURCES[k][0] + '：' + esc(s.error) + again + (got ? '。显示的是 ' + got + ' 取到的数' : '') + '</li>';
  });
  if (CFG.online && S.dataError) errs.push('<li>名单和点评：' + esc(S.dataError) + '</li>');
  const stale = staleList(), late = sentLate();
  if (stale) errs.push('<li>复盘：' + stale + '</li>');
  if (late) errs.push('<li>线上：' + late + '</li>');
  $('status').className = 'status ' + (errs.length ? 'bad' : live && trading ? 'live' : 'idle');
  $('status-text').textContent = text;
  const at = Math.max(0, ...keys.map(k => S[k].at));
  $('status-at').textContent = at ? '更新于 ' + hms(at) : '';
  $('status-errs').innerHTML = errs.join('');
  $('status-errs').hidden = !errs.length;
  linksBox(stale, late);
}

// 线上这一版（Last-Modified）今天还没更新过：只在今天开市（今天的行情或池子已经取到）、过了 9:40 才说。
// 电脑停机、推送失败、网站没部署，手机上的页面照样能开、股价照样在跳；电脑那边为什么没推，这里看不出来
function sentLate() {
  const now = bj(Date.now());
  if (!CFG.online || !(S.sent > 0) || now.min < 580 || bj(S.sent).day >= now.day) return '';
  if (!Object.keys(LOADERS).some(k => S[k].day === now.day)) return '';
  return '这一版是 ' + stamp(S.sent) + ' 更新的，今天竞价后的新版还没到（电脑没开、推送失败或网站没部署都会这样）';
}

// 数据链路图：每一路取数的结果；名单过期（电脑端盘后没跑出来）或线上 data.json 解不开也算断
const LINK_RATE = {flow: '每分钟 2 个请求', pools: '每分钟 3 个请求', quotes: '每分钟 1 个请求'};
function linkState(k) {
  const s = S[k], now = bj(Date.now());
  if (k === 'quotes' && !uniqueRows().length) return ['idle', '名单是空的，没有要取的股票'];
  if (s.error) return ['err', s.error + (s.at ? '；显示的是 ' + (bj(s.at).day === now.day ? '' : md(bj(s.at).day) + ' ') + hm(s.at) + ' 取到的数' : '')];
  if (!s.at) return ['idle', s.busy ? '正在取数…' : '还没取到'];
  if (k === 'flow' && !(s.rows && s.rows.length)) return ['idle', '连上了，暂无可用的分时资金（开盘前是正常的）'];
  return ['ok', LINK_RATE[k] + ' · ' + hm(s.at) + ' 取到' + (s.day ? ' ' + md(s.day) + ' 的数' : '')];
}
function linksBox(stale, late) {
  const box = $('links-3d');
  if (!box || !window.V3) return;
  const model = JSON.parse(box.querySelector('script.v3-data').textContent);
  for (const n of model.nodes) {
    if (LOADERS[n.id]) [n.state, n.detail] = linkState(n.id);
    else if (n.id === 'list') {
      const d = S.data;
      [n.state, n.detail] = CFG.online && S.dataError ? ['err', S.dataError] : stale ? ['err', stale] : late ? ['err', late] :
        d && d.day ? ['ok', '名单是 ' + md(d.day) + ' 收盘选的' + (d.made ? '，生成于 ' + d.made : '') +
                            (CFG.online && S.sent > 0 ? '；线上这一版 ' + stamp(S.sent) + ' 更新' : '')] : ['idle', '还没有名单'];
    }
  }
  window.V3.show(box, model);
}

function judgeBox() {
  const rows = [['资金', flowLines()], ['情绪', moodLines()], ['名单', listLines()]], ch = changeLines(), p = phase(bj(Date.now()));
  if (ch) rows.push(['变化', ch]);
  else if ((p === 'am' || p === 'pm') && [S.pools.day, S.quotes.day].includes(today())) {
    rows.push(['变化', ['页面开着几分钟以后，这里写和大约 ' + CFG.back + ' 分钟前比有什么变化（只在这次打开的页面里比，不存盘）。']]);
  }
  $('judge').innerHTML = rows.map(([k, ls]) => '<div class="jrow"><dt>' + k + '</dt><dd>' +
    ls.map((l, i) => '<p' + (i ? ' class="sub"' : '') + '>' + l + '</p>').join('') + '</dd></div>').join('');
}

// 写收盘点评时看到的复盘数（seen，daily.add_note 记下的）和这天现在的复盘对不上：18:00 重做以后数变了，点评里的还是旧数
const SEEN = {mood: '情绪', zt: '涨停', zb: '炸板', dt: '跌停', zb_rate: '炸板率', y_zt_avg: '昨天涨停的今天平均'};
function redone(day, it) {
  const s = own(day), seen = it.seen;
  if (!s || !seen || typeof seen !== 'object') return '';
  const diff = Object.keys(SEEN).filter(k => k in seen && seen[k] !== s[k]);
  return diff.length ? '写这条点评以后复盘又更新过，' + diff.map(k => SEEN[k]).join('、') + '变了，以页面上的数为准。' : '';
}

function commentsBox() {
  const n = S.data && S.data.notes, items = n && Array.isArray(n.items) ? n.items : [];
  $('comments').hidden = !items.length;
  if (!items.length) return;
  const when = n.day === today() ? '今天' : md(n.day);
  $('comments-body').innerHTML = items.map(it => {
    const redo = redone(n.day, it);
    return '<article><h3>' + esc(it.slot) + '<small>' + when + ' ' + esc(it.at) + '</small></h3>' +
      (redo ? '<p class="redo">' + redo + '</p>' : '') +
      String(it.text).split(/\n+/).filter(s => s.trim()).map(s => '<p>' + esc(s) + '</p>').join('') + '</article>';
  }).join('');
}

function kpis() {
  const rows = S.flow.rows, last = rows[rows.length - 1];
  let items = [['主力净额', null, '9:30 起累计'], ['上午', null, '9:30–11:30'], ['下午', null, '13:00–15:00'], ['最近 30 分钟', null, '']];
  if (last) {
    // 上午、下午按 11:30 那一分钟分开，最近 30 分钟按交易分钟往回数；要用的那一分钟缺了就写 —，不拿别的分钟顶替
    const morning = last.hm <= '11:30', am = morning ? last : rowAt(rows, 120);
    const pm = !morning && am ? last.main - am.main : null;
    const back = rowAt(rows, tmin(last.hm) - 30);
    // 显示的是以前的交易日时，第一格写明日期，免得当成今天的
    const when = last.day === today() ? '9:30–' + last.hm + ' 累计' : md(last.day) + (last.hm === '15:00' ? ' 全天' : ' 到 ' + last.hm);
    items = [['主力净额', last.main, when],
             ['上午', am ? am.main : null, am ? '9:30–' + am.hm : '缺 11:30 的数'],
             ['下午', pm, morning ? '13:00 开始' : am ? '13:00–' + last.hm : '缺 11:30 的数'],
             ['最近 30 分钟', back ? last.main - back.main : null, back ? back.hm + '–' + last.hm : '缺 30 分钟前的数']];
  }
  $('kpis').innerHTML = items.map(([k, v, sub]) =>
    '<div class="kpi"><span class="k">' + k + '</span>' + val(v) + '<small>' + sub + '</small></div>').join('');
  $('flow-note').textContent = last ? (last.day === today() ? '' : md(last.day) + ' 的 · ') + '东财分时资金，数据到 ' + last.hm : '';
}

function parts() {
  const last = S.flow.rows[S.flow.rows.length - 1];
  const items = [['超大单', 'huge'], ['大单', 'big'], ['中单', 'mid'], ['小单', 'small']];
  $('parts').innerHTML = '<li class="k">' + (last ? '到 ' + last.hm + ' 各类单子净额' : '各类单子净额') + '</li>' +
    items.map(([k, f]) => '<li><span class="k">' + k + '</span>' + val(last ? last[f] : null) + '</li>').join('') +
    '<li class="all"><span class="k">两市主力（含创业板、科创板）</span>' + val(last ? last.all : null) + '</li>';
}

function slot(hm) {
  const m = Number(hm.slice(0, 2)) * 60 + Number(hm.slice(3, 5));
  return m <= 690 ? Math.max(0, m - 571) : Math.min(239, m - 781 + 120);
}

function chart() {
  const box = $('chart'), rows = S.flow.rows;
  if (!rows.length) {
    S.geo = null;
    box.innerHTML = '<p class="empty">还没有数据。</p>';
    tip(-1);
    return;
  }
  const W = Math.max(260, box.clientWidth), H = box.clientHeight || 260;
  const L = 50, R = 12, T = 12, B = 24, pw = W - L - R, ph = H - T - B;
  const vals = rows.map(r => r.main);
  let lo = Math.min(0, ...vals), hi = Math.max(0, ...vals);
  if (hi - lo < 10) { const c = (hi + lo) / 2; lo = c - 5; hi = c + 5; }
  const pad = (hi - lo) * 0.08;
  lo -= pad;
  hi += pad;
  const step = [5, 10, 20, 25, 50, 100, 200, 250, 500, 1000, 2000, 5000].find(s => (hi - lo) / s <= (H < 240 ? 4 : 5)) || 10000;
  const x = i => L + pw * i / 239, y = v => T + ph * (hi - v) / (hi - lo), f = n => n.toFixed(1), y0 = y(0);
  let g = '';
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) {
    const zero = Math.abs(v) < 1e-9;
    g += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + f(y(v)) + '" y2="' + f(y(v)) + '" class="' + (zero ? 'zero' : 'grid') + '"/>' +
         '<text x="' + (L - 8) + '" y="' + f(y(v) + 4) + '" class="ax end">' + (zero ? '0' : (v > 0 ? '+' : '') + v) + '</text>';
  }
  const noon = f(x(119.5));
  g += '<line x1="' + noon + '" x2="' + noon + '" y1="' + T + '" y2="' + (T + ph) + '" class="noon"/>';
  const narrow = W < 480;
  for (const [i, label, a] of [[0, '9:30', ''], [59, '10:30', 'mid'], [119.5, narrow ? '13:00' : '11:30/13:00', 'mid'],
                               [179, '14:00', 'mid'], [239, '15:00', 'end']]) {
    g += '<text x="' + f(x(i)) + '" y="' + (H - 6) + '" class="ax ' + a + '">' + label + '</text>';
  }
  // 曲线在 0 上面画红、下面画绿，穿过 0 的地方插一个点
  const pts = rows.map(r => [slot(r.hm), r.main]);
  const runs = [];
  let cur = null;
  pts.forEach(([i, v], k) => {
    const up = v >= 0;
    if (cur && cur.up !== up) {
      const [pi, pv] = pts[k - 1], xi = x(pi + (i - pi) * pv / (pv - v));
      cur.p.push([xi, y0]);
      runs.push(cur);
      cur = {up, p: [[xi, y0]]};
    }
    if (!cur) cur = {up, p: []};
    cur.p.push([x(i), y(v)]);
  });
  runs.push(cur);
  for (const r of runs) {
    const d = r.p.map((q, k) => (k ? 'L' : 'M') + f(q[0]) + ' ' + f(q[1])).join('');
    const c = r.up ? 'up' : 'down';
    g += '<path d="M' + f(r.p[0][0]) + ' ' + f(y0) + 'L' + d.slice(1) + 'L' + f(r.p[r.p.length - 1][0]) + ' ' + f(y0) +
         'Z" class="area ' + c + '"/><path d="' + d + '" class="line ' + c + '"/>';
  }
  const [li, lv] = pts[pts.length - 1];
  g += '<circle cx="' + f(x(li)) + '" cy="' + f(y(lv)) + '" r="3.5" class="now ' + (lv >= 0 ? 'up' : 'down') + '"/>' +
       '<line id="cur-line" y1="' + T + '" y2="' + (T + ph) + '" class="cur" visibility="hidden"/>' +
       '<circle id="cur-dot" r="3.5" class="cur-dot" visibility="hidden"/>';
  const last = rows[rows.length - 1];
  box.innerHTML = '<svg viewBox="0 0 ' + W + ' ' + H + '" role="img" aria-label="主板主力资金分时：9:30 到 ' + last.hm +
                  ' 累计 ' + yi(last.main) + '">' + g + '</svg>';
  S.geo = {L, pw, x, y};
  tip(S.hover);
}

// k = -1：显示最新一分钟；否则显示鼠标所在那一分钟
function tip(k) {
  const rows = S.flow.rows;
  if (!rows.length) {
    $('tip').innerHTML = '';
    return;
  }
  if (k >= rows.length) k = -1;
  const r = rows[k < 0 ? rows.length - 1 : k];
  $('tip').innerHTML = '<span>' + r.hm + ' 主力累计</span>' + val(r.main) +
    (k < 0 ? '<small>点或移到曲线上看每一分钟</small>' : '');
  const line = document.getElementById('cur-line'), dot = document.getElementById('cur-dot');
  if (!line || !S.geo) return;
  const cx = S.geo.x(slot(r.hm)).toFixed(1), show = k < 0 ? 'hidden' : 'visible';
  line.setAttribute('x1', cx);
  line.setAttribute('x2', cx);
  dot.setAttribute('cx', cx);
  dot.setAttribute('cy', S.geo.y(r.main).toFixed(1));
  line.setAttribute('visibility', show);
  dot.setAttribute('visibility', show);
}

// 大盘背景：三个指数和沪深两市成交额（腾讯指数口径：上证指数 + 深证成指两行相加，不是去 ST 主板）
function idxBox() {
  const el = $('idx'), m = S.quotes.idx;
  if (!m || !m.size) { el.hidden = true; return; }
  const cells = INDEX.map(([c, name]) => {
    const x = m.get(c);
    return '<span class="ix"><span class="k">' + name + '</span>' +
      (x ? '<b>' + x.price.toFixed(2) + '</b> ' + pc(x.pct) : '<span class="m">暂缺</span>') + '</span>';
  });
  const sh = m.get('sh000001'), sz = m.get('sz399001');
  // 两行同一天才相加；不在同一分钟的写「约」
  const both = sh && sz && Number.isFinite(sh.amount) && Number.isFinite(sz.amount) && sh.time.slice(0, 8) === sz.time.slice(0, 8);
  const sum = both ? sh.amount + sz.amount : NaN;
  cells.push('<span class="ix"><span class="k">两市成交</span>' + (both ? '<b>' + (sh.time.slice(0, 12) === sz.time.slice(0, 12) ? '' : '约 ') +
    (sum >= 1e12 ? (sum / 1e12).toFixed(2) + ' 万亿' : Math.round(sum / 1e8) + ' 亿') + '</b>' : '<span class="m">暂缺</span>') + '</span>');
  const x = sh || sz || m.values().next().value, day = isoDay(x.time.slice(0, 8));
  const when = day === today() ? '腾讯 ' + x.time.slice(8, 10) + ':' + x.time.slice(10, 12) + ':' + x.time.slice(12, 14) : md(day) + ' 的';
  el.innerHTML = cells.join('') + '<span class="m">' + when + (S.quotes.error ? '（这次没取到，显示的是上次的）' : '') +
    ' · 腾讯指数口径，不是去 ST 主板</span>';
  el.hidden = false;
}

// 涨停、炸板、跌停家数在本页打开以后的走势（内存里最近 45 分钟，不存盘，关掉页面就没了）
function poolTrend() {
  const el = $('pool-trend'), p = S.pools, h = p.hist || [];
  if (!h.length || p.day !== today()) { el.hidden = true; return; }
  el.hidden = false;
  const first = hm(h[0].at);
  if (h.length < 2) { el.innerHTML = '<p class="m">家数走势正在积累：本页 ' + first + ' 起观察，要再取一次才画得出</p>'; return; }
  const W = 600, H = 80, L = 0, R = 0, T = 6, B = 4, t0 = h[0].at, t1 = h[h.length - 1].at;
  const ser = [['zt', 'up', '涨停'], ['zb', 'mid', '炸板'], ['dt', 'down', '跌停']];
  const top = Math.max(5, ...h.map(x => Math.max(x.snap.zt.size, x.snap.zb.size, x.snap.dt.size)));
  const X = at => L + (W - L - R) * (t1 > t0 ? (at - t0) / (t1 - t0) : 1), Y = v => T + (H - T - B) * (1 - v / top);
  // 两次取数隔了 3 分钟以上（后台、断网、午休）就断开，不连成一条线冒充中间的数
  const path = k => h.map((x, i) => (i && x.at - h[i - 1].at <= 3 * MIN ? 'L' : 'M') +
    X(x.at).toFixed(1) + ' ' + Y(x.snap[k].size).toFixed(1)).join('');
  const last = h[h.length - 1].snap, line = (y, c) => '<line class="' + c + '" x1="' + L + '" x2="' + (W - R) + '" y1="' + y + '" y2="' + y + '"/>';
  el.innerHTML = '<p class="m">' + ser.map(([k, c, name]) => name + ' <b class="' + c + '">' + last[k].size + '</b>').join(' · ') +
    '　本页 ' + first + ' 起观察 · 最近 45 分钟</p>' +
    '<svg viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none" role="img" aria-label="涨停、炸板、跌停家数走势">' +
    line(Y(top), 'grid') + line(Y(0), 'zero') +
    ser.map(([k, c]) => '<path class="ln ' + c + '" d="' + path(k) + '"/>').join('') + '</svg>' +
    // 拉伸的 svg 里放字会变形，刻度写在外面
    '<div class="ax-row"><span>' + first + '</span><span>虚线是 ' + top + ' 家，底线是 0</span><span>' + hm(t1) + '</span></div>';
}

function poolBox() {
  const p = S.pools, d = p.data, r = d ? ref(p.day) : null;
  const zt = d ? d.zt.length : null, zb = d ? d.zb.length : null, dt = d ? d.dt.length : null;
  const rate = d && zt + zb ? zb / (zt + zb) : null;
  const sub = k => r && Number.isFinite(r[k]) ? md(r.day) + ' ' + (k === 'zb_rate' ? share(r[k]) : r[k]) : '';
  const items = [['涨停', zt, 'zt', 'up'], ['炸板', zb, 'zb', 'mid'], ['跌停', dt, 'dt', 'down'], ['炸板率', rate, 'zb_rate', '']];
  $('pool-kpis').innerHTML = items.map(([k, v, f, c]) => '<div class="kpi"><span class="k">' + k + '</span><b class="' + c + '">' +
    (v === null ? '—' : f === 'zb_rate' ? share(v) : v) + '</b><small>' + sub(f) + '</small></div>').join('');
  $('pool-note').textContent = d ? (p.day === today() ? '' : md(p.day) + ' 的 · ') + '东财涨停池 ' + hms(p.at) +
                                   (r ? ' · 小字是 ' + md(r.day) + ' 收盘' : '') : '';
  const lines = [];
  if (d) {
    const lad = d.zt.filter(x => x.boards >= 2).sort((a, b) => b.boards - a.boards || a.fbt.localeCompare(b.fbt)), groups = [];
    for (const x of lad) {
      const g = groups[groups.length - 1];
      if (g && g[0] === x.boards) g[1].push(x.name); else groups.push([x.boards, [x.name]]);
    }
    const names = ns => ns.slice(0, 8).map(esc).join('、') + (ns.length > 8 ? ' 等 ' + ns.length + ' 只' : '');
    lines.push('<b>' + (p.day === today() ? '现在封住的连板' : asOf(p) + '封住的连板') + '</b>' +
      (groups.length ? groups.map(([b, ns]) => '<span class="lb">' + b + ' 板</span>' + names(ns)).join('；') : '没有') +
      '；首板 ' + d.zt.filter(x => x.boards < 2).length + ' 只。');
    const y = yzt(p.day);
    if (y) {
      lines.push('<b>昨天涨停的 ' + y.n + ' 只</b>继续涨停 ' + y.sealed + ' 只（连板 ' + y.ladder[0] + '/' + y.ladder[1] +
                 '，首板 ' + y.first[0] + '/' + y.first[1] + '），平均 ' + pc(y.avg) + '，跌 5% 以上 ' + y.weak + ' 只。');
    }
  }
  $('pool-lines').innerHTML = lines.map(l => '<p>' + l + '</p>').join('') ||
    '<p class="empty">' + (p.error ? '取不到：' + esc(p.error) : '正在取数…') + '</p>';
}

const SHOW = 15;
const STATE_TAG = {zt: ['up', '封住'], zb: ['mid', '炸开'], dt: ['down', '跌停'], none: ['', '没成交'], unk: ['mid', '封板不明']};
const head = c => '<thead><tr><th class="name">名称</th><th class="code">代码</th><th>现价</th>' +
  (c.auc ? '<th>竞价涨幅</th><th>占昨日成交</th>' : '<th>涨跌</th>') + '<th class="c">状态</th><th>封单</th><th>封单变化</th><th>量比</th><th>开盘</th>' +
  (c.trig ? '<th>触发价 / 穿价</th><th class="c">到没到</th>' : '') + (c.why ? '<th class="why">涨停原因</th>' : '') + '</tr></thead>';
const p2 = v => Number.isFinite(v) ? v.toFixed(2) : '—';

// 今天用的触发价、穿价（单位：分），和冻结账本同一套整数算法；今天的昨收和名单收盘对不上（除权）就按昨收重算
const cents = v => Math.round(v * 100);
function trigNow(t, x) {
  if (!(t.cut > 0)) return null;
  if (!(t.dip_pct > 0 && t.cut_permille > 0 && x.pre > 0) || cents(x.pre) === cents(t.base)) {
    return {price: cents(t.price), cut: cents(t.cut), redo: false};
  }
  const price = Math.floor((cents(x.pre) * t.dip_pct + 50) / 100);
  return {price, cut: Math.floor((price * t.cut_permille + 500) / 1000), redo: true};
}

// 观察对象的触发价到没到，口径和复盘里的说明一样：开盘就低于触发价，或者最低到了穿价。
// when：now 名单是上一个交易日选的、行情是今天的；later 还没到名单的下一个交易日；stale 名单不是上一个交易日的
function reach(n, x, when) {
  if (when === 'later') return '<span class="m">次日看</span>';
  if (when === 'stale' || !n) return '—';
  if (x.open > 0 && cents(x.open) < n.price) return '<span class="pill hit" title="开盘 ' + p2(x.open) + '，低于触发价">已到</span>';
  if (x.low > 0 && cents(x.low) <= n.cut) return '<span class="pill hit" title="最低 ' + p2(x.low) + '，到了穿价">已到</span>';
  return '<span class="pill" title="最低 ' + p2(x.low) + '，穿价 ' + p2(n.cut / 100) + '">未到</span>';
}

function stockRow(r, x, b, c) {
  const st = state(x), was = b && b.snap.get(r.code), s = seal(x), live = traded(x), tag = x ? STATE_TAG[st] : null;
  let ch = s && was && was.st === 'zt' && was.seal > 0 ? (s / was.seal - 1) * 100 : NaN;
  if (Math.abs(ch) < 0.5) ch = NaN;                  // 没怎么变就空着
  const t = r.trigger && r.trigger.price > 0 ? r.trigger : null;
  const n = t && c.when === 'now' && live ? trigNow(t, x) : null, redo = n && n.redo;
  const trig = t ? '<td class="trig"' + (redo ? ' title="昨晚按收盘 ' + p2(t.base) + ' 算的是 ' + p2(t.price) + ' / ' + p2(t.cut) +
    '；今天除权，按昨收 ' + p2(x.pre) + ' 重算"' : '') + '>' + (redo ? p2(n.price / 100) + '<small> / ' + p2(n.cut / 100) + ' · 除权重算'
    : p2(t.price) + '<small> / ' + p2(t.cut)) + '</small></td><td class="c">' + reach(n, x, c.when) + '</td>' : '<td>—</td><td></td>';
  // 涨停原因只在加号后换行，不把一个词拆到两行
  const why = (r.reason ? esc(r.reason).split('+').map((p, i, a) => '<span>' + p + (i < a.length - 1 ? '+' : '') + '</span>').join('<wbr>') : '') +
    (r.top_concept ? (r.reason ? ' ' : '') + '<span class="tag">' + esc(r.top_concept) + '</span>' : '');
  return '<tr><td class="name">' + esc(r.name) + (r.list === 'ladder' && r.boards ? '<small>' + r.boards + ' 板</small>' : '') +
    '</td><td class="code">' + esc(r.code.slice(2)) + '</td>' +
    '<td>' + (live ? '<span class="' + (x.pct > 0 ? 'up' : x.pct < 0 ? 'down' : '') + '">' + p2(x.price) + '</span>' : '—') + '</td>' +
    '<td>' + (live ? pc(x.pct) : '—') + '</td>' +
    // 9:25–9:30：竞价成交 ÷ 名单那天的成交额（和复盘里竞价表的「占昨日成交」一样）；名单里没有成交额的写 —
    (c.auc ? '<td' + (live && x.amount > 0 ? ' title="竞价成交 ' + wan(x.amount) + (r.amount > 0 ? '，昨日成交 ' + wan(r.amount) : '') + '"' : '') +
      '>' + (live && x.amount > 0 && r.amount > 0 ? (x.amount / r.amount * 100).toFixed(1) + '%' : '—') + '</td>' : '') +
    '<td class="c">' + (tag ? '<span class="pill ' + tag[0] + '">' + tag[1] + '</span>' : '') + '</td>' +
    '<td>' + (s ? wan(s) : '') + '</td><td>' + (Number.isFinite(ch) ? pc(ch, 0) : '') + '</td>' +
    '<td>' + (live && x.vr > 0 ? x.vr.toFixed(2) : '—') + '</td>' +
    '<td>' + (live && x.pre > 0 && x.open > 0 ? pc((x.open / x.pre - 1) * 100) : '—') + '</td>' +
    (c.trig ? trig : '') +
    (c.why ? '<td class="why">' + why + '</td>' : '') + '</tr>';
}

function listBox() {
  const d = S.data, q = S.quotes, b = base('quotes'), body = $('list-body');
  if (!d || !listRows().length) {
    body.innerHTML = '<p class="empty">' + (!d ? '没有名单数据。' : d.day ? md(d.day) + ' 没有选出名单。' : '还没有复盘，没有名单。') + '</p>';
    $('list-note').textContent = '';
    return;
  }
  const same = q.data && !(q.day > d.day);
  $('list-note').textContent = md(d.day) + ' 收盘选的' + (q.at ? ' · 腾讯行情 ' + hms(q.at) + (auction(q) ? '（集合竞价）' : '') : '') +
    (same ? ' · 下面是它们 ' + asOf(q) + '的样子' : '') + (b ? ' · 封单变化和 ' + hm(b.at) + ' 比' : '');
  const when = !(q.data && q.day > d.day) ? 'later' : fresh() ? 'now' : 'stale';
  body.innerHTML = LISTS.map(([k, t]) => {
    const rows = listRows().filter(r => r.list === k).map(r => ({r, x: q.data ? q.data.get(r.code) : null}));
    if (!rows.length) return '';
    const key = o => traded(o.x) && Number.isFinite(o.x.pct) ? o.x.pct : -1e9;
    rows.sort((a, c) => key(c) - key(a));
    const open = S.open[k] || rows.length <= SHOW + 3, shown = open ? rows : rows.slice(0, SHOW);
    const note = rows.length + ' 只' + (k === 'ladder' ? ' · 板数是 ' + md(d.day) + ' 收盘时的' : '');
    const c = {when, auc: auction(q), trig: rows.some(o => o.r.trigger && o.r.trigger.price > 0),
               why: rows.some(o => o.r.reason || o.r.top_concept)};
    // 触发价是按哪条算的，再加上和复盘一样的口径说明（里面已经写了观察对象没通过检验，这里不再重复 trigger.note）
    const how = [...new Set(rows.filter(o => o.r.trigger && o.r.trigger.rule).map(o => '触发价按「' + o.r.trigger.rule + '」算。'))];
    const foot = c.trig ? '<p class="note">' + esc(how.join('') + CFG.trig_note) + '</p>' : '';
    return '<div class="list"><h3>' + t + '<small>' + note + '</small></h3><div class="tbl"><table>' + head(c) + '<tbody>' +
      shown.map(o => stockRow(o.r, o.x, b, c)).join('') + '</tbody></table></div>' +
      (open ? '' : '<button type="button" class="more" data-list="' + k + '">显示全部 ' + rows.length + ' 只</button>') + foot + '</div>';
  }).join('');
}

function render() {
  const d = S.data;
  // 线上版另写这一版几点更新（GitHub Pages 给的 Last-Modified）：名单、点评是哪天的，和网站最近一次更新分开看
  $('made').textContent = [d && d.day ? '名单 ' + md(d.day) + (d.made ? ' · 生成于 ' + d.made : '') : '',
                           CFG.online && S.sent > 0 ? '线上这一版 ' + stamp(S.sent) + ' 更新' : ''].filter(Boolean).join(' · ');
  statusBox();
  judgeBox();
  commentsBox();
  kpis();
  chart();
  parts();
  poolBox();
  poolTrend();
  idxBox();
  listBox();
}

const box = $('chart');
function point(e) {
  const rows = S.flow.rows;
  if (!rows.length || !S.geo) return;
  const i = (e.clientX - box.getBoundingClientRect().left - S.geo.L) / S.geo.pw * 239;
  let best = 0;
  rows.forEach((r, k) => { if (Math.abs(slot(r.hm) - i) < Math.abs(slot(rows[best].hm) - i)) best = k; });
  S.hover = best;
  tip(best);
}
box.addEventListener('pointermove', point);
box.addEventListener('pointerdown', point);
// 手指离开屏幕后读数留着，鼠标移出才回到最新一分钟
box.addEventListener('pointerleave', e => { if (e.pointerType === 'mouse') { S.hover = -1; tip(-1); } });
$('refresh').addEventListener('click', () => {
  S.lock = Date.now() + 60e3;
  refreshAll();
  if (CFG.online && S.key) reloadData();
});
$('list-body').addEventListener('click', e => {
  const b = e.target.closest('button.more');
  if (b) { S.open[b.dataset.list] = true; listBox(); }
});
document.addEventListener('visibilitychange', tick);
if (window.ResizeObserver) new ResizeObserver(() => requestAnimationFrame(chart)).observe(box);
"""

SCRIPT_BOOT = r"""
// —— 线上版：data.json 用密码加密（online.seal），这里一步步对着解开 ——
const UTF8 = new TextEncoder(), KEY_STORE = 'ashare-live-key';
const b64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
const unb64 = b => btoa(String.fromCharCode(...b));
function cat(...xs) {
  const out = new Uint8Array(xs.reduce((n, x) => n + x.length, 0));
  let i = 0;
  for (const x of xs) { out.set(x, i); i += x.length; }
  return out;
}
const hmacKey = raw => crypto.subtle.importKey('raw', raw, {name: 'HMAC', hash: 'SHA-256'}, false, ['sign', 'verify']);
const hmac = async (k, msg) => new Uint8Array(await crypto.subtle.sign('HMAC', k, msg));

async function derive(pw, salt, iter) {
  const k = await crypto.subtle.importKey('raw', UTF8.encode(pw), 'PBKDF2', false, ['deriveBits']);
  return new Uint8Array(await crypto.subtle.deriveBits({name: 'PBKDF2', hash: 'SHA-256', salt: b64(salt), iterations: iter}, k, 256));
}

// 密钥不对、或者文件不完整时返回 null
async function unseal(box, raw) {
  const k = await hmacKey(raw);
  const encK = await hmacKey(await hmac(k, UTF8.encode('enc'))), macK = await hmacKey(await hmac(k, UTF8.encode('mac')));
  const nonce = b64(box.nonce), ct = b64(box.data);
  if (!(await crypto.subtle.verify('HMAC', macK, b64(box.tag), cat(nonce, ct)))) return null;
  const blocks = await Promise.all(Array.from({length: Math.ceil(ct.length / 32)}, (_, i) => {
    const n = new Uint8Array(4);
    new DataView(n.buffer).setUint32(0, i);
    return hmac(encK, cat(nonce, n));
  }));
  let plain = ct.map((b, i) => b ^ blocks[i >> 5][i & 31]);
  if (box.z === 'gzip') {     // pages.json 加密前先压缩过（iPhone 要 iOS 16.4 起才有 DecompressionStream）
    if (typeof DecompressionStream !== 'function') throw new Error('gzip');
    const s = new Blob([plain]).stream().pipeThrough(new DecompressionStream('gzip'));
    plain = new Uint8Array(await new Response(s).arrayBuffer());
  }
  return JSON.parse(new TextDecoder().decode(plain));
}

function savedKey() {
  try {
    const k = JSON.parse(localStorage.getItem(KEY_STORE));
    return k && typeof k.key === 'string' ? k : null;
  } catch (e) {
    return null;
  }
}

function saveKey(box, raw) {
  try {
    localStorage.setItem(KEY_STORE, JSON.stringify({salt: box.salt, iter: box.iter, key: unb64(raw)}));
  } catch (e) { /* 无痕模式存不下：这次照样能看，下次打开再输 */ }
}

async function fetchBox(name = 'data.json') {
  const r = await fetch(name + '?' + Date.now(), {cache: 'no-store'});
  if (!r.ok) throw new Error('HTTP ' + r.status);
  const box = await r.json();
  const isB64 = s => typeof s === 'string' && s.length % 4 === 0 && /^[A-Za-z0-9+\/]+={0,2}$/.test(s);
  if (!box || box.v !== 1 || !(Number.isInteger(box.iter) && box.iter > 0) || ![undefined, 'gzip'].includes(box.z) ||
      !['salt', 'nonce', 'data', 'tag'].every(k => isB64(box[k]))) throw new Error('format');
  box.sent = Date.parse(r.headers.get('Last-Modified') || '');     // 网站部署这一版的时间；没有这个头是 NaN
  return box;
}

function dataWhy(e) {
  if (e && /^HTTP /.test(e.message)) return 'data.json 取不到（' + e.message + '）';
  if (e instanceof SyntaxError || (e && e.message === 'format')) return 'data.json 的格式不对';
  return '连不上网站，取不到 data.json';
}

function take(box, data) {
  const codes = d => d && Array.isArray(d.lists) ? d.lists.map(r => r.code).join() : '';
  const changed = S.ready && codes(S.data) !== codes(data);
  const pagesChanged = !S.data || S.data.pages_v !== data.pages_v;   // pages_v：pages.json 内容的摘要
  Object.assign(S, {box, data, dataError: '', sent: box.sent});
  if (pagesChanged) S.pagesStale = true;
  if (changed) run('quotes');        // 换了一批名单（比如收盘后选出新的），马上取它们的行情
  if (pagesChanged && S.ready && S.view) route();   // 正看着别的栏目时换成新版
}

// 密码换过、或者记住的密钥解不开时回到密码框
function gate(msg) {
  Object.assign(S, {ready: false, key: null, keyFor: '', box: null, pages: null, view: ''});
  try { localStorage.removeItem(KEY_STORE); } catch (e) { /* 同上 */ }
  $('view').hidden = true;
  $('main').hidden = false;
  $('app').hidden = true;
  $('gate').hidden = false;
  $('gate-msg').textContent = msg;
}

// 取 data.json 并解开。返回 false 表示已经回到密码框
async function loadData() {
  S.dataAt = Date.now();
  try {
    const box = await fetchBox();
    if (S.keyFor !== box.salt + '/' + box.iter) { gate('密码换过了，请输入新密码。'); return false; }
    if (S.box && ['data', 'nonce', 'tag'].every(k => box[k] === S.box[k])) {
      Object.assign(S, {dataError: '', sent: box.sent});
      return true;
    }
    const data = await unseal(box, S.key);
    if (data) take(box, data);
    else if (S.box) S.dataError = '新的 data.json 校验不过，先用之前的';
    else { gate('记住的密码解不开，请重新输入。'); return false; }
  } catch (e) {
    S.dataError = dataWhy(e) + '，' + hm(Date.now() + dataEvery(Date.now())) + ' 自动再试';
  }
  return true;
}

async function reloadData() {
  if (S.dataBusy) return;
  S.dataBusy = true;
  const ok = await loadData();
  S.dataBusy = false;
  if (ok) render();
}

function start() {
  S.ready = true;
  if (CFG.online) { $('gate').hidden = true; $('app').hidden = false; route(); }
  render();
  refreshAll();
  if (!S.timer) S.timer = setInterval(tick, 5e3);
}

// —— 线上版的其余栏目：复盘、历史、体检、规则整页加密在 pages.json，第一次点开时取，解开后放进 iframe ——
const VIEWS = [...document.querySelectorAll('.site a[data-v]')].map(a => a.dataset.v);
let pagesLoad = null;

function viewName() {
  const m = /^#v=(.+)$/.exec(location.hash);
  let v = '盘中';
  try { if (m) v = decodeURIComponent(m[1]); } catch (e) { /* 手改坏的网址：回到盘中 */ }
  return VIEWS.includes(v) ? v : '盘中';
}

function pagesWhy(e) {
  if (e && e.message === 'HTTP 404') return '网站上还没有这一页，等下一次更新';
  if (e && e.message === 'tag') return 'pages.json 校验不过';
  if (e && e.message === 'old') return '栏目还是上一版的，网站正在更新，过一两分钟再试';
  if (e && e.message === 'gzip') return '这个浏览器太旧，解不开栏目（iPhone 要 iOS 16.4 以上）';
  return dataWhy(e).replace('data.json', 'pages.json');
}

// 同一时间只取一次；data.json 换过以后（S.pagesStale）下次点开栏目时重取
function getPages() {
  if (S.pages && !S.pagesStale) return Promise.resolve(S.pages);
  if (!pagesLoad) {
    pagesLoad = (async () => {
      const box = await fetchBox('pages.json');
      if (box.salt + '/' + box.iter !== S.keyFor) throw new Error('key');
      const got = await unseal(box, S.key);
      if (!got) throw new Error('tag');
      // 现在的格式是 {v, pages}，v 要和 data.json 的 pages_v 一样：网站更新到一半时，别把旧栏目当新的。
      // data.json 隔几分钟才重取一次（dataEvery），对不上时先重取它一次（旧的可能是它）
      const same = () => !got.pages || got.v === (S.data && S.data.pages_v);
      if (!same() && await loadData()) render();
      if (!same()) throw new Error('old');
      return Object.assign(S, {pages: got.pages || got, pagesStale: false}).pages;
    })().finally(() => { pagesLoad = null; });
  }
  return pagesLoad;
}

// 换版前记下正在读的地方：窗口顶上落在哪一节（带 id 的 section、footer）、往下读了多少；换版后回到同一节的同一处。
// 只记 scrollY 不够：9:26 复盘顶上多出竞价表，同一个 scrollY 就是别的内容了
function spot(w) {
  const secs = [...w.document.querySelectorAll('main section[id], main footer[id]')]
    .filter(e => e.getClientRects().length && e.getBoundingClientRect().top <= 1);
  const e = secs.pop();
  return {y: w.scrollY, id: e ? e.id : '', off: e ? -e.getBoundingClientRect().top : 0};
}
function back(w, k) {
  const e = k.id && w.document.getElementById(k.id);
  w.scrollTo(0, e ? e.getBoundingClientRect().top + w.scrollY + k.off : k.y);
}

async function route() {
  const v = S.ready ? viewName() : '盘中';
  document.querySelectorAll('.site a[data-v]').forEach(a => {
    if (a.dataset.v === v) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  const view = $('view'), f = $('view-f'), msg = $('view-msg');
  $('main').hidden = v !== '盘中';
  view.hidden = v === '盘中';
  if (v === '盘中') { document.title = '盘中'; return; }
  if (S.view === v && !S.pagesStale && !f.hidden) return;     // iframe 里就是这一页
  // iframe 里的页面自带栏目，显示时铺满窗口；取数中或取不到时让出外层的栏目，好切到别处
  const frame = on => { f.hidden = !on; view.classList.toggle('wait', !on); };
  const fail = text => {
    S.view = '';
    frame(false);
    msg.innerHTML = esc(text) + ' <button type="button" class="btn" id="view-retry">再试一次</button>';
  };
  // 有旧内容时先留着，取到新版再换；没有才显示「正在取」
  if (S.view !== v) { frame(false); msg.textContent = '正在取「' + v + '」…'; }
  let pages;
  try {
    pages = await getPages();
  } catch (e) {
    if (e.message === 'key') return gate('密码换过了，请输入新密码。');
    // 网站更新到一半：手上有上一版就接着显示，下次点开栏目再取
    if (e.message === 'old' && S.pages && S.pages[v]) {
      S.pagesStale = true;
      if (S.view === v && !f.hidden) return;
      pages = S.pages;
    } else {
      if (viewName() === v) fail(pagesWhy(e) + '。');
      return;
    }
  }
  if (viewName() !== v) return;      // 等的时候又点了别的栏目
  if (!pages[v]) return fail('网站上还没有「' + v + '」这一页，等下一次更新。');
  // 推送以后正看着的这一栏：内容没变就不重载；变了换成新版，再回到原来读的那一节（不然会跳回顶上）
  const same = S.view === v && !f.hidden;
  if (!same || f.srcdoc !== pages[v]) {
    const keep = same ? spot(f.contentWindow) : null;
    // 用 srcdoc：iPhone Safari 不显示 blob 网址的 iframe（白屏）。页内 #锚点、栏目链接由页面自己的 EMBED 脚本接管
    f.srcdoc = pages[v];
    if (keep) f.addEventListener('load', () => back(f.contentWindow, keep), {once: true});
  }
  frame(true);
  msg.textContent = '';
  S.view = v;
  document.title = v;
}

if (CFG.online) {
  addEventListener('hashchange', () => { if (S.ready) route(); });
  $('view').addEventListener('click', e => {
    if (e.target.id === 'view-retry') { S.pagesStale = true; route(); }
  });
}

async function boot() {
  if (!CFG.online) {
    const el = $('page-data');
    S.data = el ? JSON.parse(el.textContent) : null;
    return start();
  }
  if (!(window.isSecureContext && window.crypto && crypto.subtle)) {
    gate('这个浏览器解不了密：要用 https 打开，或者换一个新一点的浏览器。');
    $('pw').disabled = $('pw-go').disabled = true;      // 不然输了密码，解密那一步出错会报成「连不上网站」
    return;
  }
  const k = savedKey();
  if (!k) return gate('');
  Object.assign(S, {key: b64(k.key), keyFor: k.salt + '/' + k.iter});
  if (await loadData()) start();
}

$('gate') && $('gate').addEventListener('submit', async e => {
  e.preventDefault();
  const go = $('pw-go'), msg = $('gate-msg');
  go.disabled = true;
  msg.textContent = '正在解密…';
  try {
    const box = await fetchBox(), raw = await derive($('pw').value, box.salt, box.iter), data = await unseal(box, raw);
    if (!data) {
      msg.textContent = '密码不对。确认没输错的话，可能是网站上的数据文件坏了，过几分钟再试。';
    } else {
      Object.assign(S, {key: raw, keyFor: box.salt + '/' + box.iter, dataAt: Date.now()});
      saveKey(box, raw);
      take(box, data);
      $('pw').value = '';
      msg.textContent = '';
      start();
    }
  } catch (err) {
    msg.textContent = dataWhy(err) + '，过一会儿再试。';
  }
  go.disabled = false;
});

boot().catch(e => {
  $('status-text').textContent = '页面出错了：' + e.message;
  if (CFG.online) $('gate-msg').textContent = '页面出错了：' + e.message;
});
"""

SCRIPT = SCRIPT_FETCH + SCRIPT_JUDGE + SCRIPT_VIEW + SCRIPT_BOOT

CSS = """
.view{position:fixed;top:0;right:0;bottom:0;left:0;z-index:6;background:var(--bg)}
.view.wait{top:45px}
@media (min-width:1240px){.view.wait{top:0;left:var(--side)}}
.view iframe{display:block;width:100%;height:100%;border:0}
.view-msg{position:absolute;top:24px;left:0;right:0;text-align:center;color:var(--text2);font-size:14px}
.view-msg:empty{display:none}
.status{display:flex;align-items:center;flex-wrap:wrap;gap:6px 12px;margin-top:16px;padding:10px 14px;border:1px solid transparent;
border-radius:10px;background:var(--panel);color:var(--text2);font-size:13px}
.status .dot{width:8px;height:8px;border-radius:50%;background:var(--text3);flex:none}
.status.live .dot{background:var(--accent);box-shadow:0 0 0 3px var(--accent-bg)}
.status.bad{border-color:rgba(255,159,10,.4);background:var(--mid-bg);color:#ffd48a}
.status.bad .dot{background:var(--mid)}
.status .at{color:var(--text3);font-size:12px}
.status ul{flex-basis:100%;margin:0;padding-left:20px;display:grid;gap:2px;font-size:12.5px}
.btn{margin-left:auto;background:var(--fill);border:0;color:var(--accent);border-radius:999px;padding:5px 12px;
font:inherit;font-size:13px;cursor:pointer}
.btn:hover{border-color:var(--text3)}
.btn:disabled{opacity:.5;cursor:default}
.gate{margin-top:16px;padding:18px 20px;max-width:440px}
.gate h2{margin-bottom:6px}
.gate .muted{margin-top:0}
.gate-row{display:flex;gap:8px;margin-top:14px}
.gate input{flex:1;min-width:0;background:var(--bg);border:1px solid var(--line2);border-radius:8px;color:var(--text);
padding:8px 12px;font:inherit;font-size:16px}
.gate .btn{margin-left:0;padding:8px 16px;font-size:14px}
.gate-msg{min-height:1.5em;margin-top:8px;color:var(--mid);font-size:13px}
.box{overflow:hidden}
.judge{margin:0}
.jrow{display:grid;grid-template-columns:3.5em minmax(0,1fr);gap:4px 14px;padding:12px 18px;border-top:1px solid var(--line);line-height:1.7}
.jrow:first-child{border-top:0}
.jrow dt{color:var(--text3);font-size:13px}
.jrow dd{margin:0;display:grid;gap:3px}
.jrow dd p.sub{color:var(--text2);font-size:13px}
.jrow .pill{margin-right:8px}
.m{color:var(--text3);font-size:12.5px}
.comments{display:grid;gap:14px}
.comments article+article{padding-top:14px;border-top:1px solid var(--line)}
.comments h3{margin-bottom:6px}
.comments p{color:var(--text2);max-width:64em;line-height:1.7}
.comments p+p{margin-top:6px}
.comments p.redo{color:var(--mid);font-size:13px}
.lv-kpis{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:1px;background:var(--line);border-bottom:1px solid var(--line)}
.plot{padding:12px 16px 10px}
.tip{display:flex;flex-wrap:wrap;align-items:baseline;gap:2px 10px;min-height:24px;color:var(--text2);font-size:13px}
.tip b{font-size:15px;font-weight:600}
.tip small{color:var(--text3);font-size:12px}
.chart{height:280px;margin-top:4px;touch-action:pan-y}
.chart svg{display:block;width:100%;height:100%;overflow:visible}
.chart .grid{stroke:var(--line);stroke-dasharray:2 3}
.chart .zero{stroke:var(--line2)}
.chart .noon{stroke:var(--line2);stroke-dasharray:4 3}
.chart .ax{fill:var(--text3);font-size:11px;font-family:var(--sans)}
.chart .ax.mid{text-anchor:middle}.chart .ax.end{text-anchor:end}
.chart .area{stroke:none;fill-opacity:.14}.chart .area.up{fill:var(--up)}.chart .area.down{fill:var(--down)}
.chart .line{fill:none;stroke-width:1.8;stroke-linejoin:round;stroke-linecap:round}
.chart .line.up{stroke:var(--up)}.chart .line.down{stroke:var(--down)}
.chart .now{stroke:var(--panel);stroke-width:2}.chart .now.up{fill:var(--up)}.chart .now.down{fill:var(--down)}
.chart .cur{stroke:var(--text2);stroke-dasharray:2 2}
.chart .cur-dot{fill:var(--text);stroke:var(--panel);stroke-width:1.5}
.parts{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 22px;margin:0;padding:10px 18px 12px;list-style:none;
border-top:1px solid var(--line);font-size:13px}
.parts li{display:flex;gap:8px;align-items:baseline}
.parts .k{color:var(--text3)}
.parts .all{margin-left:auto}
.pool-lines{display:grid;gap:8px;padding:12px 18px 14px;color:var(--text2);font-size:13.5px}
.idx{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 18px;padding:12px 18px;margin-bottom:12px;font-size:13.5px}
.idx .ix{display:inline-flex;gap:6px;align-items:baseline;white-space:nowrap}.idx .k{color:var(--text3);font-size:12.5px}.idx b{font-weight:600}
.pool-trend{padding:10px 18px 4px;border-bottom:1px solid var(--line)}.pool-trend b{font-weight:600}.pool-trend b.mid{color:var(--mid)}
.pool-trend svg{display:block;width:100%;height:80px;margin-top:6px}
.pool-trend .grid{stroke:var(--line2);stroke-dasharray:2 3;vector-effect:non-scaling-stroke}.pool-trend .zero{stroke:var(--line2);vector-effect:non-scaling-stroke}
.pool-trend .ax-row{display:flex;justify-content:space-between;gap:8px;color:var(--text3);font-size:11px;padding:2px 0 6px}
.pool-trend .ln{fill:none;stroke-width:1.8;vector-effect:non-scaling-stroke;stroke-linejoin:round}
.pool-trend .ln.up{stroke:var(--up)}.pool-trend .ln.mid{stroke:var(--mid)}.pool-trend .ln.down{stroke:var(--down)}
.pool-lines b{color:var(--text);font-weight:600;margin-right:8px}
.lb{display:inline-block;margin:0 6px 0 2px;padding:0 7px;border-radius:6px;background:var(--up-bg);color:var(--up);font-size:12px;font-weight:600}
td.name small{margin-left:6px;color:var(--up);font-size:11.5px;font-weight:600}
.pill.hit{background:var(--accent-bg);color:var(--accent)}
@media (max-width:640px){.lv-kpis{grid-template-columns:repeat(2,minmax(0,1fr))}.chart{height:220px}.plot{padding:10px 8px 8px}
.parts{padding:10px 12px 12px;gap:4px 16px}.parts .all{margin-left:0}.btn{margin-left:0}
.jrow{grid-template-columns:2.4em minmax(0,1fr);gap:4px 10px;padding:12px 14px}.pool-lines{padding:12px 14px}.gate{padding:16px 14px}}
.view{padding:env(safe-area-inset-top,0px) env(safe-area-inset-right,0px) env(safe-area-inset-bottom,0px) env(safe-area-inset-left,0px)}
@media (max-width:640px){
.view{background:linear-gradient(0deg,#121213 env(safe-area-inset-bottom,0px),var(--bg) 0)}
.view.wait{top:0;bottom:calc(var(--tab) + env(safe-area-inset-bottom,0px));padding-bottom:0}}
@media (prefers-color-scheme:light){
.status.bad{border-color:rgba(156,91,0,.35);color:#6b3500}}
@media (max-width:640px) and (prefers-color-scheme:light){
.view{background:linear-gradient(0deg,#fafafa env(safe-area-inset-bottom,0px),var(--bg) 0)}}
"""
