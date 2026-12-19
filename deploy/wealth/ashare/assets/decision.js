(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const data = JSON.parse($('desk-data').textContent);
  $('desk-data').textContent = '';
  const {day, stocks, dates, breadth: b} = data;
  const codes = Object.keys(stocks);
  const esc = v => String(v ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;').replaceAll("'", '&#39;');
  const num = v => v == null ? '—' : v.toFixed(2);
  const signed = (v, unit = '%') => v == null ? '—' : `<span class="${v > 0 ? 'up' : v < 0 ? 'down' : ''}">${v > 0 ? '+' : ''}${num(v)}${unit}</span>`;
  const valid = code => Object.hasOwn(stocks, code);
  const {methods} = planRules;
  const keyPrefix = 'ashare.decision.v1.';
  function notice(text) {
    $('desk-message').textContent = text;
    $('desk-message').hidden = !text;
  }
  function load(key, fallback) {
    try { return JSON.parse(localStorage.getItem(key)) ?? fallback; }
    catch { notice('无法读取此浏览器中的部分记录，请检查本机存储。'); return fallback; }
  }
  // 账本和研究记录都是整本替换。保留本页首次读到的版本，避免旧窗口覆盖更新。
  const originals = new Map();
  function read(key, fallback) {
    if (key !== 'journal' && key !== 'plans') return load(keyPrefix + key, fallback);
    let raw;
    try {
      if (!originals.has(key)) originals.set(key, localStorage.getItem(keyPrefix + key));
      raw = originals.get(key);
      return raw === null ? fallback : JSON.parse(raw);
    } catch {
      notice('无法读取本机账本或研究记录，请检查浏览器存储。');
      return raw;
    }
  }
  function save(key, value) {
    try {
      if ((key === 'journal' || key === 'plans') && originals.get(key) !== localStorage.getItem(keyPrefix + key)) {
        notice('其他页面已更改记录，本次未覆盖。请刷新后核对再试。');
        return false;
      }
      const raw = JSON.stringify(value);
      localStorage.setItem(keyPrefix + key, raw);
      if (originals.has(key)) originals.set(key, raw);
      return true;
    }
    catch { notice('浏览器未能保存这次修改，请先导出记录。'); return false; }
  }
  const mine = personalStocks(day, data.bookDates);
  const marks = load(ADV_KEY, {});
  const holdings = Object.fromEntries([...mine.marked].map(c => [c, marks[c]]));
  const markLabel = c => !holdings[c] ? '' : window.desk?.tradeHistory?.(c).length &&
    !window.desk.account()?.positions.some(p => p.code === c) ? '已清仓，标记待核' : '手动标持仓';
  let watch = mine.followed;
  const tracked = () => {
    const account = window.desk?.account;
    const held = account ? (account()?.positions || []).map(p => p.code) : [...mine.held];
    return [...new Set([...held, ...Object.keys(holdings), ...watch])].filter(valid);
  };
  if (mine.warnings.length) notice(mine.warnings.join('；'));
  window.addEventListener('storage', e => {
    if (personalKey(e.key, day)) notice('其他页面已更新个人记录，请刷新后核对。');
  });
  const views = [...document.querySelectorAll('.desk-tabs a')];
  const marketViews = ['study','allocation','journal','lab','insights'];
  document.getElementById('lab-period')?.addEventListener('change', e => {
    for (const table of document.querySelectorAll('#lab [data-period]')) {
      table.hidden = table.dataset.period !== e.target.value;
    }
  });
  $('desk-switch').onchange = e => { location.hash = views.find(a => a.dataset.view === e.target.value).hash; };
  const initial = tracked()[0] || data.candidates.find(c => valid(c) && data.feed.reports[c]) || codes[0];
  const desk = window.desk = {...data, code:initial, methods, esc, read, save, go, holdings, tracked};
  const metric = (title, value) => `<div><span>${title}</span><b>${value}</b></div>`;

  function graph(q) {
    const prices = q.series;
    const latest = prices.at(-1);
    if (!(latest > 0) || prices.filter(p => p > 0).length < 2) return '<p class="empty">可比日线不足</p>';
    const scaled = prices.map(p => p == null ? null : p * q.close / latest);
    const valid = scaled.filter(p => p != null);
    const lo = Math.min(...valid), hi = Math.max(...valid);
    const y = v => 94 - (v - lo) * 78 / (hi - lo || 1);
    const x = i => 6 + i * 326 / (prices.length - 1);
    const d = scaled.map((v, i) => v == null ? '' : `${scaled[i-1] == null ? 'M' : 'L'}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(' ');
    const line = [...new Set([lo, hi])].map(v => `<path d="M6 ${y(v)}H332" class="grid"/><text x="388" y="${y(v)+4}" text-anchor="end">${num(v)}</text>`).join('');
    return `<svg role="img" viewBox="0 0 392 126" aria-label="${prices.length} 个交易日收盘走势，最高 ${num(hi)}，最低 ${num(lo)}">
      ${line}<path class="curve" d="${d}"/><circle cx="332" cy="${y(q.close)}" r="4"/>
      <text x="6" y="118">${esc(dates[0].slice(5))}</text><text x="332" y="118" text-anchor="end">${esc(day.slice(5))}</text></svg>`;
  }

  function trail() {
    const code = desk.code, el = $('desk-trail');
    const saved = load(FOLLOW_KEY, {})?.saved;
    const matches = Array.isArray(saved) ? saved.filter(s => Array.isArray(s?.yes) && s.yes.includes(code)) : [];
    const versions = read('plans', []);
    const plans = Array.isArray(versions) ? versions.filter(p => p?.code === code) : [];
    const account = desk.account(), trades = desk.tradeHistory(code);
    const lots = account?.positions.filter(p => p.code === code) || [];
    const qty = lots.reduce((n,p)=>n+p.qty,0), locked = lots.reduce((n,p)=>n+(p.date === day ? p.qty : 0),0);
    const frozen = account?.pending[code] || 0, mark = account?.marks[code];
    const position = desk.ledgerError ? '账本待核' : qty ? `账本 ${qty} 股` : trades.length ? '账本已清仓' : '账本未记成交';
    const tags = [watch.includes(code) && '已关注', markLabel(code), plans.length && `研究 ${plans.length} 版`, position];
    const timeline = data.tracking.map(({day:date,auction,samples,through,uncovered}) => {
      const draft = load('ashare-picks:'+date, {});
      const picked = Array.isArray(draft?.picks) && draft.picks.includes(code);
      const a = auction[code], sample = samples[code];
      const price = a === undefined ? '竞价缺档或无效' : a === null ? '竞价与日线待核' : `竞价 ${num(a)} 元`;
      const label = sample && `${sample[2]?'轮巡':'固定'} ${sample[0]}/${sample[1]} 档 · 截至 ${esc(through)}`;
      const coverage = !through ? '无跟踪档' : !sample ? '未采样' :
        (window.top === window ? `<a href="盘中跟踪.html#${date}/${code}">${label}</a>` : label) +
        (uncovered ? `，其后 ${uncovered} 档未覆盖` : '');
      return `<p><b>${date.slice(5)}</b>　${price} · ${coverage}${picked ? ' · 复盘已勾选（草稿）' : ''}</p>`;
    });
    el.innerHTML = `<summary>我的记录　${tags.filter(Boolean).join(' · ')}</summary>` +
      (matches.length ? `<p>发现页保存的筛选命中 ${matches.length} 次 · 最近保存 ${esc(matches[0].day)} ${esc(matches[0].title)}</p>` : '') +
      (plans.length ? `<p>最近研究 · ${esc(plans.at(-1).asof)} ${esc(plans.at(-1).method)} · ${esc(plans.at(-1).state)} · ${esc(plans.at(-1).reason)}</p>` : '') +
      (qty ? `<p>账本收盘 ${mark == null ? '待核' : num(mark)+' 元'} · T+1 锁定 ${locked} 股 · 待卖 ${frozen} 股 · 可再报卖 ${qty-locked-frozen} 股</p>` : '') +
      trades.slice(-3).reverse().map(t=>`<p>${esc(t)}</p>`).join('') +
      `<div class="actions"><a class="more" href="#plans/${code}">研究记录</a><a class="more" href="#journal/${code}">成交与持仓</a><a class="more" href="#risk/${code}">试算仓位</a></div>` +
      timeline.join('') + `<p>关注、勾选和持仓标记只读当前浏览器。持股按个人流水重放，试算和 D1 模拟另算。</p>` +
      (window.top === window ? `<p>后台按首采文件和行情档回看。关注变更需到<a href="盘中.html">盘中页交接代码</a>，固定名单不代表个人已交接。<a href="历史.html#mine/${code}">核对本股锁定文件与原预案</a></p>` :
        '<p>请在本机盘中页交接关注代码，在本机历史页核对锁定文件与原预案。</p>');
  }

  function overview() {
    const q = stocks[desk.code], f = data.flows[desk.code];
    const flow = f?.net;
    const relative = value => signed(value, ' 个百分点');
    const flat = level => Math.abs(q.close / level - 1) <= 1e-8;
    const title = q.new60 == null ? '不足 61 个连续交易日，收盘新高待核' :
      q.new60 ? '收盘创 60 日新高' : `收盘${flat(q.high60) ? '持平' : '低于'}前 60 日最高收盘`;
    const interpretation = q.cross == null ? '' : q.cross ? '越过前 20 日盘中高点' :
      flat(q.high20) ? '持平前 20 日盘中高点' : '仍低于前 20 日盘中高点';
    const width = (count, label) => `<div><span>${label}</span><meter min="0" max="${b.n}" value="${count}"></meter><b>${(100 * count / b.n).toFixed(1)}%</b></div>`;
    const personal = tracked();
    const focus = [...new Set([...personal, ...data.top])].filter(valid);
    $('overview').innerHTML = `<details id="desk-trail"></details>${desk.simStock(desk.code)}<div class="desk-plot">
      <div><h2>${title}${interpretation ? `，<span>${interpretation}</span>` : ''}</h2><p>前 60 日最高收盘 <b>${num(q.high60)}</b><br>前 20 日盘中最高 <b>${num(q.high20)}</b></p>
      <a href="发现.html#stock/${desk.code}">查看日、周、月 K 线</a></div>
      <figure>${graph(q)}<figcaption>前复权收盘 · 缺日断开</figcaption></figure></div>
      <div class="metrics desk-returns">${[20,60,120,250].map(n => metric(`${n} 日涨跌`, signed(q['r'+n]))).join('')}</div>
      <div class="desk-shortcuts actions"><a class="more pri" href="#insights/${desk.code}/trend">综合研究</a><button type="button" class="more" data-open="plans">记录研究理由</button>
      <button type="button" class="more" data-open="risk">试算仓位</button><button type="button" class="more" data-open="company">查公告与估值</button></div>
      <div id="plan-review"></div><div class="desk-pair">
        <div><h3>个股与同行</h3><dl>${[
          ['20 日相对其他同行', relative(q.peer20)], ['20 日相对主板', relative(q.market20)],
          ['MA20 / MA60', `${num(q.ma20)} / ${num(q.ma60)}`], ['14 日平均真实波幅', q.atr == null ? '—' : num(q.atr) + ' 元'],
          [esc(f?.source || '当日') + '主力净额', flow == null ? '未核' : Math.abs(flow) >= 1e8 ? signed(flow / 1e8, ' 亿') : signed(flow / 1e4, ' 万')]
        ].map(([key, value]) => `<div><dt>${key}</dt><dd>${value}</dd></div>`).join('')}</dl>
        <p class="note">${esc(f?.summary || '没有可对照的资金记录。')}</p></div>
        <div><h3>主板宽度 <small>连续 61 日 · ${b.n ?? 0} 只</small></h3>
        ${b.n ? `<div class="desk-bars">${width(b.above20, '站上 20 日线')}${width(b.above60, '站上 60 日线')}</div>
        <p>站上 20 日线的 ${b.above20} 只中，${b.fall20} 只近 20 日仍下跌。</p>
        <p class="note">前 60 日收盘新高 ${b.high60} 只，${b.out60 == null ? '四榜未核' : `其中 ${b.out60} 只不在四榜`}；新低 ${b.low60} 只。</p>` : '<p>连续样本不足。</p>'}
        <a href="发现.html">查看全市场和行业</a></div></div>
      ${focus.length ? `<details><summary>当前浏览器的持仓、关注及当日候选</summary><div class="actions">${focus.map(c =>
        `<button class="more" data-stock="${c}">${esc(stocks[c].name)} · ${markLabel(c) || (watch.includes(c) ? '关注' : personal.includes(c) ? '账本持仓' : '候选')}</button>`).join('')}</div></details>` : ''}
      <details><summary>指标口径与数据覆盖</summary><p>收盘新高比较此前 60 天收盘；盘中前高比较此前 20 天最高价。两者均不含当天。相对涨跌用同期收益减对应组中位数。区间涨幅和均线位置是两件事。</p>
      <p>走势卡的均线多头是 MA5 &gt; MA10 &gt; MA20；明日候选是收盘 &gt; MA5 &gt; MA10；因子研究还要求 MA10 &gt; MA20。<span class="local">历史版本和当前精度对照见<a href="明日.html">明日候选</a>。</span></p>
      ${data.errors.map(s => `<p class="note">${esc(s)}</p>`).join('')}</details>`;
  }

  function stockHeader() {
    const {code} = desk, q = stocks[code];
    $('desk-stock').innerHTML = `<div><h2>${esc(q.name)} <small>${code.slice(2)} · ${esc(q.industry || '行业待核')}</small></h2>
      <p>${esc(q.lists == null ? '名单未核' : q.lists || '四榜之外')}${holdings[code] ? ' · ' + markLabel(code) : ''}</p></div>
      <div class="desk-close"><b>${num(q.close)}</b> ${signed(q.pct)}</div>
      <button class="more" id="desk-watch" aria-pressed="${watch.includes(code)}">${watch.includes(code) ? '取消关注' : '加入关注'}</button>`;
    $('desk-watch').onclick = () => {
      const result = toggleFollow(watch, code);
      watch = result.codes;
      if (!result.saved) notice('浏览器没能保存关注，本次修改只在当前页面有效。');
      stockHeader();
      overview();
      trail();
      document.dispatchEvent(new CustomEvent('desk:view', {detail:desk.view}));
      $('desk-watch').focus();
    };
  }

  function update() {
    const [view, target] = location.hash.substring(1).split('/');
    const selected = views.find(a => a.dataset.view === view) || views[0];
    const prev = desk.code;
    if (target && valid(target)) desk.code = target;
    else if (target) notice('这只股票没有当日有效行情，当前显示的是下面标明的股票。');
    const first = !desk.view;
    desk.view = selected.dataset.view;
    $('desk-switch').value = desk.view;
    const summary = desk.view === 'overview' && !target;
    $('desk-brief').hidden = !summary;
    $('daily-desk').hidden = !summary;
    $('auto-research').hidden = desk.view !== 'plans';
    const individual = !summary && !marketViews.includes(desk.view);
    $('desk-stock').hidden = !individual;
    for (const a of views) {
      const active = a === selected;
      $(a.dataset.view).hidden = !active || summary;
      if (active) a.setAttribute('aria-current','page'); else a.removeAttribute('aria-current');
      if (a.dataset.view === 'overview') a.href = '#overview';
      else if (a.dataset.view === 'insights') a.href = valid(target) ? `#insights/${target}/trend` : '#insights';
      else a.href = `#${a.dataset.view}/${desk.code}`;
    }
    if (first || desk.code !== prev || (desk.view === 'overview' && !summary)) {
      stockHeader();
      overview();
      trail();
    }
    if (first || desk.code !== prev) {
      document.dispatchEvent(new CustomEvent('desk:stock', {detail:desk.code}));
    }
    document.dispatchEvent(new CustomEvent('desk:view', {detail:desk.view}));
    if (!first) window.scrollTo({top:0,behavior:'instant'});
  }
  function go(view, code = desk.code) {
    if (!valid(code)) { notice('当日快照中没有这只股票。'); return; }
    const hash = `#${view}/${code}`;
    if (hash === location.hash) update(); else location.hash = hash;
  }
  const query = $('desk-query'), results = $('desk-results');
  function search() {
    const term = query.value.trim().toLowerCase();
    const hits = term ? codes.filter(c => c.includes(term) || stocks[c].name.toLowerCase().includes(term)) : tracked();
    results.innerHTML = hits.length ? hits.slice(0, 9).map(c => `<button type="button" data-stock="${c}"><b>${esc(stocks[c].name)}</b> ${c.slice(2)}<span>${num(stocks[c].close)}</span></button>`).join('') : (term ? '<p>当日主板快照中未找到</p>' : '');
    results.hidden = !results.innerHTML;
    return hits;
  }
  function choose(code) {
    results.hidden = true;
    query.value = '';
    if (desk.view === 'insights') {
      const key = location.hash.split('/')[2];
      location.hash = `#insights/${code}/${['trend','flow','fundamentals','cases','methods'].includes(key) ? key : 'trend'}`;
      return;
    }
    go(marketViews.includes(desk.view) ? 'overview' : desk.view, code);
  }
  query.addEventListener('input', search);
  query.addEventListener('focus', search);
  $('desk-search').onsubmit = e => {
    e.preventDefault();
    const hits = search();
    const term = query.value.trim().toLowerCase();
    const exact = hits.find(c => c === term || c.slice(2) === term || stocks[c].name.toLowerCase() === term);
    if (exact || hits.length === 1) choose(exact || hits[0]);
    else if (hits.length) results.insertAdjacentHTML('afterbegin', `<p>匹配 ${hits.length} 只，请选择股票或补全代码。</p>`);
  };
  document.addEventListener('keydown', e => { if (e.key === 'Escape') results.hidden = true; });
  document.addEventListener('click', e => {
    if (!e.target.closest('.desk-find')) results.hidden = true;
    const btn = e.target.closest('#desk-results [data-stock], #overview [data-stock]');
    if (btn) choose(btn.dataset.stock);
    const link = e.target.closest('#overview [data-open]');
    if (link) go(link.dataset.open);
  });
  window.addEventListener('hashchange', update);
  window.addEventListener('load', () => {
    if (location.hash === '#plans') window.scrollTo({top:0,behavior:'instant'});
  });
  document.addEventListener('DOMContentLoaded', update);
})();
