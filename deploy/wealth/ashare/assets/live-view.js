
const srcKeys = () => Object.keys(LOADERS).filter(k => k !== 'quotes' || allRows().length || S.watch?.codes.length);

// 首页和盘中页共用当前批次。资金、池子的接收时间不能替代名单报价时间。
function quoteStatus() {
  const [state, detail] = linkState('quotes', true);
  const q = S.quotes, now = bj(Date.now()), pause = PAUSE[phase(now)];
  const parts = [];
  if (pause) parts.push(phase(now) === 'pre' && now.min >= 565 && q.day === now.day ? '集合竞价' : pause);
  if (state === 'err') parts.push('报价更新失败');
  else if (state === 'warn') parts.push('报价待核对');
  else if (q.day && q.day < now.day) parts.push('上次行情');
  parts.push(detail);
  if (srcKeys().includes('quotes') && q.next > Date.now() && bj(q.next).day === now.day && !q.busy)
    parts.push((q.error ? '再试 ' : '下次取数 ') + hms(q.next));
  const text = parts.join(' · ');
  const at = $('status-at');
  if (at.textContent !== '名单行情 · ' + text) at.textContent = '名单行情 · ' + text;
  if (CFG.online && S.view === '今天') {
    const line = $('view-f').contentDocument?.getElementById('today-quotes');
    if (line) {
      const summary = (staleList() ? '名单日期待核 · ' : '') + text;
      if (line.textContent !== summary) line.textContent = summary;
      line.dataset.state = state;
    }
  }
}

function statusBox() {
  const now = bj(Date.now()), p = phase(now), trading = p === 'am' || p === 'pm', keys = srcKeys();
  const latest = keys.map(k => S[k].day).filter(Boolean).sort().pop() || '', live = latest === now.day;
  let text;
  if (!latest) text = keys.some(k => S[k].busy) ? '正在取数…' : PAUSE[p] ? PAUSE[p] + ' · 行情暂停自动更新' : '还没取到数据';
  else if (live) text = trading ? '交易中，名单每分钟、资金和池子每 2 分钟更新' : p === 'lunch' ? '午休 · 13:00 以后接着更新' :
                        p === 'pre' ? (auction(S.quotes) ? '集合竞价已出' : '还没开盘') + ' · 9:30 开始更新' : '已收盘';
  else if (p === 'pre' || (trading && now.min < 575)) {
    text = (p === 'pre' ? '还没开盘' : '等今天第一分钟的数据') + ' · 先显示 ' + md(latest) + ' 的数据';
  } else if (p === 'closed') text = '休市 · 显示 ' + md(latest) + ' 的数据';
  else text = '今天的数据还没取到 · 先显示 ' + md(latest) + ' 的数据';
  const errs = keys.filter(k => S[k].error).map(k => {
    const s = S[k], again = s.next - Date.now() <= 15 * MIN ? '，' + hm(s.next) + ' 自动再试' : '，可以按「现在刷新」再试';
    const got = s.at ? (bj(s.at).day === now.day ? '' : md(bj(s.at).day) + ' ') + hm(s.at) : '';
    return '<li>' + SOURCES[k][0] + '：' + esc(s.error) + again + (got ? '。显示的是 ' + got + ' 取到的数' : '') + '</li>';
  });
  const states = Object.fromEntries(keys.map(k => [k, linkState(k)]));
  const behind = keys.filter(k => states[k][0] === 'warn');
  if (behind.length) errs.push('<li>请核对数据覆盖和时点：' + behind.map(k => SOURCES[k][0]).join('、') + '</li>');
  if (CFG.online && S.dataError) errs.push('<li>名单和点评：' + esc(S.dataError) + '</li>');
  const stale = staleList(), late = sentLate();
  if (stale) errs.push('<li>复盘：' + stale + '</li>');
  if (late) errs.push('<li>线上：' + late + '</li>');
  if (errs.length) errs.push('<li class="go"><a href="#links">看数据链路</a></li>');
  $('status').className = 'status ' + (errs.length ? 'bad' : live && trading ? 'live' : 'idle');
  $('status-text').textContent = text;
  quoteStatus();
  $('status-errs').innerHTML = errs.join('');
  $('status-errs').hidden = !errs.length;
  linksBox(stale, late, states);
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
const LINK_RATE = {flow: '每 2 分钟 2 个请求', pools: '每 2 分钟 3 个请求', quotes: '每分钟 1 个请求'};
// 和 loadQuotes 用同一范围。只看最新一笔，会把同一批的缺报和旧报价盖住。
function quoteCoverage(s, opened, late) {
  const codes = new Set([...allRows().map(r => r.code), ...(S.watch?.codes || [])]);
  const count = {缺报: 0, 重复: 0, 无效: 0, 滞后: 0, 尚无成交: 0, 停牌: 0, 名称排除: 0}, times = [];
  for (const code of codes) {
    const x = s.data?.get(code);
    if (s.duplicate?.has(code)) count.重复 += 1;
    else if (s.excluded?.has(code)) count.名称排除 += 1;
    else if (!x) count.缺报 += 1;
    else if (x.suspended) count.停牌 += 1;
    else if (x.vol === 0) count.尚无成交 += 1;
    else if (!traded(x) || !Number.isFinite(x.ts) || x.ts > s.at) count.无效 += 1;
    else {
      times.push(x.ts);
      if (late(x.ts)) count.滞后 += 1;
    }
  }
  const total = codes.size - count.停牌 - count.名称排除, good = times.length - count.滞后;
  const parts = [total ? `可用 ${good}/${total}` : '无适用股票'];
  for (const [key, n] of Object.entries(count)) if (n) parts.push(`${key} ${n}`);
  if (times.length) {
    const first = Math.min(...times), last = Math.max(...times);
    parts.push('报价 ' + hms(first) + (first === last ? '' : '–' + hms(last)));
  }
  const incomplete = good + (opened ? 0 : count.尚无成交) < total;
  return {state: incomplete ? 'warn' : good ? 'ok' : 'idle', detail: parts.join(' · ')};
}
function linkState(k, compact = false) {
  const s = S[k], ms = Date.now(), now = bj(ms), p = phase(now);
  if (k === 'quotes' && !allRows().length && !S.watch?.codes.length) return ['idle', '名单是空的，没有要取的股票'];
  if (s.error) return ['err', s.error + (s.at ? '；显示的是 ' + (bj(s.at).day === now.day ? '' : md(bj(s.at).day) + ' ') + hm(s.at) + ' 取到的数' : '')];
  if (!s.at) return ['idle', s.busy ? '正在取数…' : PAUSE[p] ? '等待交易时段' : '还没取到'];
  const opened = p !== 'closed' && now.min >= 575 && srcKeys().some(key => S[key].day === now.day);
  if (k === 'flow' && !s.rows.length) return [opened ? 'warn' : 'idle', '连上了，暂无可用的分时资金'];
  const fetched = (bj(s.at).day === now.day ? hms(s.at) : stamp(s.at)) + ' 取到';
  // 午休不计入延迟。交易中超过两个刷新周期才提示；池子没有行情分钟，只核对取数时间。
  const tradingTime = t => {
    const clock = (t + H8) % DAY;
    return Math.min(clock, 690 * MIN) + Math.max(0, Math.min(clock, 900 * MIN) - 780 * MIN);
  };
  const late = t => opened && s.day === now.day && tradingTime(ms) - tradingTime(t) > EVERY[k] * 2;
  let asOf = s.day ? md(s.day) : '日期不明', time = s.at, state = 'ok';
  if (k === 'flow') {
    const last = s.rows[s.rows.length - 1];
    asOf += ' ' + last.hm;
    time = Date.parse(last.day + 'T' + last.hm + ':00+08:00');
  } else if (k === 'quotes') {
    const coverage = quoteCoverage(s, opened, late);
    state = coverage.state;
    asOf += ' · ' + coverage.detail;
  }
  const detail = asOf + ' · ' + fetched;
  if (!s.day || s.day > now.day || !Number.isFinite(time) || time > ms) return ['warn', '时点待核对 · ' + detail];
  if (p !== 'closed' && now.min >= 575 && s.day < now.day)
    return ['warn', (opened ? '仍是旧数据' : '未见今日数据，休市日除外') + ' · ' + detail];
  if (state !== 'ok') return [state, detail];
  if (late(time)) return ['warn', '数据已落后 · ' + detail];
  return ['ok', compact ? detail : detail + ' · ' + LINK_RATE[k]];
}
function linksBox(stale, late, states = {}) {
  const box = $('links-3d');
  if (!box || !window.V3) return;
  const model = JSON.parse(box.querySelector('script.v3-data').textContent);
  for (const n of model.nodes) {
    if (n.kind === 'hub') {
      const pause = PAUSE[phase(bj(Date.now()))];
      if (pause && !srcKeys().some(k => S[k].busy)) n.pause = pause + ' · 行情尚未取数';
    } else if (LOADERS[n.id]) {
      [n.state, n.detail] = states[n.id] || linkState(n.id);
      if (n.state === 'idle') n.word = S[n.id].busy ? '取数中' : '等待';
    } else if (n.id === 'list') {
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
  const last = own(S.data?.day);
  const paused = last && PAUSE[p] && !['flow','pools','quotes'].some(k => S[k].at || S[k].error || S[k].busy);
  $('now-title').textContent = paused ? md(last.day) + ' 收盘' : '现在的盘面';
  if (paused) {
    const num = key => Number.isFinite(last[key]) ? last[key] : '—';
    const recap = viewLinks.find(a => a.dataset.v === '复盘');
    $('judge').innerHTML = `<div class="close-stats"><div><span>接力情绪</span><b>${esc(last.mood || '—')}</b></div>
      <div><span>涨停</span><b class="up">${num('zt')}</b></div><div><span>炸板</span><b>${num('zb')}</b></div>
      <div><span>跌停</span><b class="down">${num('dt')}</b></div></div>
      <div class="close-links">${recap ? `<a href="${esc(recap.href)}">查看复盘</a>` : ''}
      <a href="#list">名单股 · ${uniqueRows().length} 只</a></div>`;
    return;
  }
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
  const html = items.map(it => {
    const redo = redone(n.day, it);
    const lines = String(it.text).split(/\n+/).filter(s => s.trim()).map(s => '<p>' + esc(s) + '</p>');
    return '<article><h3>' + esc(it.slot) + '<small>' + when + ' ' + esc(it.at) + '</small></h3>' +
        (redo ? '<p class="redo">' + redo + '</p>' : '') +
        (lines.shift() || '') + (lines.length ? '<details><summary>完整点评</summary>' + lines.join('') + '</details>' : '') + '</article>';
  }).join('');
  if (html !== S.commentHTML) $('comments-body').innerHTML = S.commentHTML = html;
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
  // 两行同一天才相加；不在同一分钟的写「约」，也不和上一交易日比
  const both = sh && sz && Number.isFinite(sh.amount) && Number.isFinite(sz.amount) && sh.time.slice(0, 8) === sz.time.slice(0, 8);
  const sum = both ? sh.amount + sz.amount : NaN, same = both && sh.time.slice(0, 12) === sz.time.slice(0, 12);
  cells.push('<span class="ix"><span class="k">两市成交</span>' + (both ? '<b>' + (same ? '' : '约 ') +
    (sum >= 1e12 ? (sum / 1e12).toFixed(2) + ' 万亿' : Math.round(sum / 1e8) + ' 亿') + '</b>' + (same ? vsBase(sh.time, sum) : '')
    : '<span class="m">暂缺</span>') + '</span>');
  const x = sh || sz || m.values().next().value, day = isoDay(x.time.slice(0, 8));
  const when = day === today() ? '腾讯 ' + x.time.slice(8, 10) + ':' + x.time.slice(10, 12) + ':' + x.time.slice(12, 14) : md(day) + ' 的';
  el.innerHTML = cells.join('') + '<span class="m">' + when + (S.quotes.error ? '（这次没取到，显示的是上次的）' : '') +
    ' · 腾讯指数口径，不是去 ST 主板</span>';
  el.hidden = false;
}

// 和上一交易日同一分钟的两市成交额比（time 是报价时间，两市已在同一分钟）：上一交易日这一分钟两市都有数才比；
// 午休按 11:30，收盘以后按 15:00，也就是全天比全天
function vsBase(time, sum) {
  const b = S.base;
  if (b.day !== time.slice(0, 8)) return '';
  if (!b.prev) return b.tries >= 3 && !b.busy ? '<small class="m">上一交易日同一时刻没取到（' + esc(b.error) + '）</small>' : '';
  let hm = time.slice(8, 12);
  if (hm > '1130' && hm < '1300') hm = '1130';
  if (hm > '1500') hm = '1500';
  const base = b.sh.get(hm) + b.sz.get(hm);
  if (hm < '0930' || !(base > 0)) return '';
  const r = Math.round((sum / base - 1) * 1000) / 10;
  return '<small class="m">比 ' + isoDay(b.prev).slice(5) + (hm === '1500' ? ' 全天' : ' 同一时刻') +
    (r === 0 ? '持平' : (r > 0 ? '多 ' : '少 ') + Math.abs(r).toFixed(1) + '%') + '</small>';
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
    '<p class="empty">' + (p.error ? '取不到：' + esc(p.error) : waiting('pools')) + '</p>';
}

const SHOW = 15;
const STATE_TAG = {zt: ['up', '封住'], zb: ['mid', '炸开'], dt: ['down', '跌停'], none: ['', '没成交'], unk: ['mid', '封板不明'],
                   missing: ['', '行情不全']};
const head = c => '<thead><tr><th class="name">名称</th><th class="code">代码</th><th>现价</th>' +
  (c.auc ? '<th>竞价涨幅</th><th>占昨日成交</th>' : '<th>涨跌</th>') + '<th class="c">状态</th><th>封单</th><th>封单变化</th><th>量比</th><th>开盘</th>' +
  (c.trig ? '<th>触发价 / 穿价</th><th class="c">到没到</th>' : '') + (c.why ? '<th class="why">涨停原因</th>' : '') + '</tr></thead>';
const p2 = v => Number.isFinite(v) ? v.toFixed(2) : '—';

// 当前委托按档位列，变化只比较相同价格上的量。换价、缺档和涨停卖一空档不能算作挂单增减。
const bookNum = (v, unit, sign = false) => Number.isFinite(v) ?
  (sign && v > 0 ? '+' : '') + v.toLocaleString('zh-CN', {maximumFractionDigits: 2}) + ' ' + unit : '—';
const bookRow = (k, v) => '<div><dt>' + k + '</dt><dd>' + v + '</dd></div>';
const bookSides = [['买一', 'bid', 'bidVol'], ['卖一', 'ask', 'askVol']];
function bookContent(code) {
  const {x, prev, why} = bookSnapshot(code);
  if (!x) return '<p class="muted">' + why + '</p>';
  const when = ms => (bj(ms).day === today() ? '' : bj(ms).day + ' ') + hms(ms);
  const tag = STATE_TAG[state(x)], fund = seal(x);
  const lag = Math.floor((S.quotes.at - x.ts) / 1000);
  const delay = lag < 0 ? '' : lag < 60 ? '（相差 ' + lag + ' 秒）' : '（相差 ' + Math.floor(lag / 60) + ' 分 ' + lag % 60 + ' 秒）';
  const spread = x.bid > 0 && x.ask > x.bid && x.bidVol > 0 && x.askVol > 0 ? p2(x.ask - x.bid) + ' 元' : '—';
  let html = '<p class="book-when"><span>腾讯报价 ' + when(x.ts) + '</span><span>' + when(S.quotes.at) + ' 取到' + delay + '</span></p>' +
    '<p class="book-last">' + (traded(x) ? '<b>' + p2(x.price) + ' 元</b> ' + pc(x.pct) : '') +
    (tag ? '<span class="pill ' + tag[0] + '">' + tag[1] + '</span>' : '') + '</p>' +
    '<table><thead><tr><th>档位</th><th>委托价</th><th>委托量</th></tr></thead><tbody>' +
    bookSides.map(([name, price, vol]) => '<tr><th scope="row">' + name + '</th><td>' +
      (x[price] > 0 ? p2(x[price]) + ' 元' : x[price] === 0 && x[vol] === 0 ? '无挂单' : '—') + '</td><td>' +
      bookNum(x[vol], '手') + '</td></tr>').join('') + '</tbody></table>' +
    '<dl>' + bookRow('买卖价差', spread) + (state(x) === 'zt' ? bookRow('涨停封单', bookNum(fund, '元')) : '') + '</dl>';
  if (!prev) return html + '<p class="book-why">' + why + '，暂无可比变化。</p>';
  html += '<h3>与 ' + hms(prev.ts) + ' 比<small>间隔 ' + (x.ts - prev.ts) / 1000 + ' 秒</small></h3><dl>';
  for (const [name, price, vol] of bookSides) {
    if (!(prev[price] > 0 && x[price] > 0 && prev[vol] > 0 && x[vol] > 0)) html += bookRow(name + '变化', '—');
    else if (x[price] !== prev[price]) html += bookRow(name + '换价', p2(prev[price]) + ' → ' + p2(x[price]) + ' 元');
    else html += bookRow(name + '同价挂单', bookNum(x[vol] - prev[vol], '手', true));
  }
  if (state(x) === 'zt' || state(prev) === 'zt') {
    const before = seal(prev);
    html += bookRow('封单变化', before > 0 && fund > 0 && prev.bid === x.bid ? bookNum(fund - before, '元', true) : '—');
  }
  return html + bookRow('区间成交', bookNum(x.vol - prev.vol, '手') + ' · ' + bookNum(x.amount - prev.amount, '元')) +
    '</dl><p class="muted">两次快照只能看到挂单量之差，无法判断变化原因。</p>';
}

function bookBox() {
  const b = S.book, body = $('book-body');
  const html = listRows().some(r => r.code === b.code) ? bookContent(b.code) : '<p class="muted">这只股票已不在名单中。</p>';
  if (html !== b.html) body.innerHTML = b.html = html;
}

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
  let ch = s && was && x.ts > was.ts && was.st === 'zt' && was.seal > 0 ? (s / was.seal - 1) * 100 : NaN;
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
    '</td><td class="code">' + esc(r.code.slice(2)) + '<button type="button" class="book-open" id="book-' + esc(r.list + '-' + r.code) +
    '" data-book="' + esc(r.code) + '" aria-haspopup="dialog" aria-label="' + esc(r.name + ' ' + r.code.slice(2)) + ' 盘口快照">盘口</button></td>' +
    '<td>' + (live ? '<span class="' + (x.pct > 0 ? 'up' : x.pct < 0 ? 'down' : '') + '">' + p2(x.price) + '</span>' : '—') + '</td>' +
    '<td>' + (live ? pc(x.pct) : '—') + '</td>' +
    // 9:25–9:30：竞价成交 ÷ 名单那天的成交额（和复盘里竞价表的「占昨日成交」一样）；名单里没有成交额的写 —
    (c.auc ? '<td' + (live && x.amount > 0 ? ' title="竞价成交 ' + wan(x.amount) + (r.amount > 0 ? '，昨日成交 ' + wan(r.amount) : '') + '"' : '') +
      '>' + (live && x.amount > 0 && r.amount > 0 ? (x.amount / r.amount * 100).toFixed(1) + '%' : '—') + '</td>' : '') +
    '<td class="c">' + (tag ? '<span class="pill ' + tag[0] + '">' + tag[1] + '</span>' : '') + '</td>' +
    '<td>' + (s ? wan(s) : st === 'zt' || st === 'unk' ? '—' : '') + '</td><td>' + (Number.isFinite(ch) ? pc(ch, 0) : '') + '</td>' +
    '<td>' + (live && x.vr > 0 ? x.vr.toFixed(2) : '—') + '</td>' +
    '<td>' + (live && x.pre > 0 && x.open > 0 ? pc((x.open / x.pre - 1) * 100) : '—') + '</td>' +
    (c.trig ? trig : '') +
    (c.why ? '<td class="why">' + why + '</td>' : '') + '</tr>';
}

function listBox() {
  const d = S.data, q = S.quotes, b = base('quotes'), body = $('list-body');
  if (S.book) bookBox();
  if (!d || !listRows().length) {
    body.innerHTML = '<p class="empty">' + (!d ? '没有名单数据。' : d.day ? md(d.day) + ' 没有选出名单。' : '还没有复盘，没有名单。') + '</p>';
    $('list-note').textContent = '';
    return;
  }
  const same = q.data && !(q.day > d.day);
  $('list-note').textContent = md(d.day) + ' 收盘选的' + (q.at ? ' · 腾讯行情 ' + hms(q.at) + (auction(q) ? '（集合竞价）' : '') + ' 取到' : '') +
    (q.error && q.at ? ' · 这次没取到，显示上次快照' : '') +
    (same ? ' · 下面是它们 ' + asOf(q) + '的样子' : '') + (b ? ' · 封单变化和 ' + hm(b.at) + ' 比' : '');
  const when = !(q.data && q.day > d.day) ? 'later' : fresh() ? 'now' : 'stale';
  const focused = document.activeElement?.id;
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
    return '<div class="list"><h3>' + t + '<small>' + note + '</small></h3><div class="tbl" data-scroll-label="' + t + '名单，可横向滚动"><table>' + head(c) + '<tbody>' +
      shown.map(o => stockRow(o.r, o.x, b, c)).join('') + '</tbody></table></div>' +
      (open ? '' : '<button type="button" class="more" data-list="' + k + '">显示全部 ' + rows.length + ' 只</button>') + foot + '</div>';
  }).join('');
  if (focused?.startsWith('book-') && !S.book) $(focused)?.focus({preventScroll: true});
}

function render() {
  const d = S.data;
  // 线上版另写这一版几点更新（GitHub Pages 给的 Last-Modified）：名单、点评是哪天的，和网站最近一次更新分开看
  const made = d?.brief && d.made?.startsWith(d.day.slice(5) + ' ') ? d.made.slice(6) : d?.made;
  const published = CFG.online && S.sent > 0;
  const sameDay = d?.brief && published && bj(S.sent).day === d.day;
  $('made').textContent = [d && d.day ? '名单 ' + md(d.day) + (made ? ' · 生成于 ' + made : '') : '',
                           sameDay ? '更新于 ' + hm(S.sent) : published ? '线上这一版 ' + stamp(S.sent) + ' 更新' : ''].filter(Boolean).join(' · ');
  if (CFG.online) {
    const offline = window.navigator?.onLine === false;
    $('sync').hidden = !S.cached && !S.dataError && !offline;
    $('sync-state').textContent = (offline ? '当前离线' : S.dataError ? '更新失败' : '正在更新') +
      ` · 显示 ${d?.day || ''} 保存的简报`;
    $('sync-retry').hidden = !S.dataError && !offline;
    if (typeof twilight !== 'undefined') twilight.sync();
  }
  statusBox();
  briefView();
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
  S.lock = Date.now() + EVERY.flow;
  refreshAll();
  if (CFG.online && S.key) reloadData();
});
$('list-body').addEventListener('click', e => {
  const b = e.target.closest('button.more');
  if (b) { S.open[b.dataset.list] = true; listBox(); }
  const btn = e.target.closest('button[data-book]');
  if (!btn) return;
  const r = listRows().find(r => r.code === btn.dataset.book);
  if (!r) return;
  S.book = {code: r.code, opener: btn.id};
  $('book-title').innerHTML = esc(r.name) + '<small>' + esc(r.code.slice(2)) + ' · 盘口快照</small>';
  bookBox();
  $('book').showModal();
});
$('book').addEventListener('click', e => {
  if (e.target === $('book') || e.target === $('book-close')) $('book').close();
});
$('book').addEventListener('close', () => {
  // 行情刷新会重建表格，原按钮可能已被替换。
  const btn = $(S.book.opener);
  S.book = null;
  btn?.focus({preventScroll: true});
});
document.addEventListener('visibilitychange', tick);
if (window.ResizeObserver) new ResizeObserver(() => requestAnimationFrame(chart)).observe(box);
