
// —— 「分析所选」：勾了的票和标了已持有的票，按你 12-04 说的买卖规则逐条核对，数在 #advice（advice.py 算）。
// 「建仓 / 减仓」这些话只在这个面板里说。已持有的代码、成本、成数存在这个浏览器里，不分哪天，后面几天的页面接着用 ——
const ADV = JSON.parse((document.getElementById('advice') || {}).textContent || 'null');
const ADV_BOX = document.getElementById('adv');
const ADV_SIG = {shadow: '长上影', stall: '放量滞涨', prevlow: '破前低', below5: '破 5 日线', below10: '破 10 日线'};
const ADV_LIST = {ladder: '连板', first: '首板', pullback: '回调', breakout: '突破'};
const ADV_STOP = 0.93;
const advP = v => v == null ? '—' : v.toFixed(2);
const advYi = v => {
  const a = Math.abs(v);
  const amount = !a || a >= .005 ? v.toFixed(2) + ' 亿' : a >= .000001 ? (v * 1e4).toFixed(2) + ' 万' : (v * 1e8).toFixed(2) + ' 元';
  return `<span class="${cls(v)}">${v > 0 ? '+' : ''}${amount}</span>`;
};
const advNum = v => { const n = Number(v); return Number.isFinite(n) && n > 0 ? n : null; };
const advTag = (k, b) => k === 'ladder' && b ? b + ' 板' : ADV_LIST[k] || k;
const advHit = (px, stop) => px != null && px <= stop * (1 + 1e-9);   // 恰好碰到止损价也算（浮点误差），同 rules.sell

const ADV_ST = {stored: true, shown: [], watch: [], watchSaved: true};
function advLoad() {
  const out = {};
  let d = null;
  try { d = JSON.parse(localStorage.getItem(ADV_KEY)); } catch (err) { ADV_ST.stored = false; }
  if (!d || typeof d !== 'object' || Array.isArray(d)) return out;
  for (const [code, h] of Object.entries(d)) {
    if (!followCode(code) || !h || typeof h !== 'object') continue;
    const size = advNum(h.size);
    out[code] = {cost: advNum(h.cost), size: Number.isInteger(size) && size <= 10 ? size : null};
  }
  return out;
}
const ADV_HOLD = advLoad();
function advSave() {
  try { localStorage.setItem(ADV_KEY, JSON.stringify(ADV_HOLD)); ADV_ST.stored = true; } catch (err) { ADV_ST.stored = false; }
}

// 资金没数时说一声，不能当成没流出
const advNoFlow = x => !ADV.flow ? '；这天没有资金数据，主力没核对' : x.nm == null ? '；主力净额没取到，没核对' : '';

// 未持有：不在今天四张名单的不判。在的话逐条对卖出信号和主力：收盘涨停的不看长上影、放量滞涨、破 5 日线；
// 回调本来就在跌，主力净流出和破 5 日线照列、不算进判断（12-11 用户定）
function advBuy(x) {
  const t = x.t || [], s = x.s || [];
  if (!t.length) return {k: 'gray', v: '不在你今天的四种买点里', why: x.p ? '前几天在名单里，今天没进' : ''};
  const dip = t.includes('pullback'), bad = [];
  if (!dip && x.nm < 0) bad.push('主力净流出');
  if (!x.zt) {
    if (s.includes('shadow')) bad.push('长上影');
    if (s.includes('stall')) bad.push('放量滞涨');
    if (!dip && s.includes('below5')) bad.push('破 5 日线');
  }
  if (bad.length) return {k: 'warn', v: '先等等', why: '出现' + bad.join('、')};
  if (dip) return {k: 'ok', v: '可以考虑建仓', why: '回调没出现长上影、放量滞涨（主力净流出、破 5 日线回调不算）'};
  if (x.nm == null) return {k: 'gray', v: '资金待核对', why: '已知条件未触发提醒' + advNoFlow(x)};
  return {k: 'ok', v: '可以考虑建仓',
          why: (x.zt ? '收盘涨停' : '没出现长上影、放量滞涨、破 5 日线') + (x.nm > 0 ? '，主力净流入' : '')};
}

// 已持有：先看止损（盘中最低碰到成本 -7%），再看收盘涨停（连板接着拿），最后看你说的卖出信号
function advHold(x, h) {
  const s = x.s || [], cost = h.cost, stop = cost * ADV_STOP;
  if (cost && advHit(x.l, stop)) {
    return {k: 'stop', v: '到止损了', why: advHit(x.c, stop) ? '收盘比成本 ' + pc((x.c / cost - 1) * 100)
      : `盘中最低 ${advP(x.l)}，碰到了成本 -7%（${advP(stop)}）`};
  }
  const noCost = cost ? '' : '；没填成本，止损没核对';
  if (x.zt) return {k: 'ok', v: '可以继续拿', why: '收盘涨停' + noCost};
  const bad = ['shadow', 'stall', 'prevlow', 'below5'].filter(k => s.includes(k)).map(k => ADV_SIG[k]);
  if (x.nm < 0) bad.push('主力净流出');
  if (bad.length) return {k: 'warn', v: '考虑减仓', why: '出现' + bad.join('、') + noCost};
  if (x.nm == null) return {k: 'gray', v: '资金待核对', why: '已知条件未触发提醒' + advNoFlow(x) + noCost};
  return {k: 'ok', v: '可以继续拿', why: '没出现你的卖出信号' + noCost};
}

function advRows(x, h, changes) {
  const rows = [];
  if (h && h.cost) {
    const r = (x.c / h.cost - 1) * 100;
    rows.push(['成本', `${advP(h.cost)} → ${advP(x.c)}，<span class="${cls(r)}">${pc(r)}</span>` + (h.size ? ` · ${h.size} 成仓` : '')]);
    rows.push(['止损', `-7% ${advP(h.cost * ADV_STOP)} · -10% ${advP(h.cost * .9)}`
      + (h.size ? `；${h.size} 成仓碰到时约亏账户 ${(h.size * .7).toFixed(1)}% / ${h.size.toFixed(1)}%` : '')]);
  } else if (h) rows.push(['成本', '在上面填成本，才算浮盈亏和止损价']);
  const now = (x.t || []).map(k => advTag(k, x.b)).join('、');
  const old = (x.p || []).map(([d, k, b]) => d + ' ' + advTag(k, b)).join(' · ');
  rows.push(['名单', [now ? '今天 ' + now : '今天不在', old && '前几天 ' + old].filter(Boolean).join('；')]);
  const am = x.am != null ? '上午 ' + advYi(x.am) : '', pm = x.pm != null ? '下午 ' + advYi(x.pm) : '';
  rows.push(['资金', !ADV.flow ? '这天没有资金数据' : x.nm == null ? '没取到'
    : '主力 ' + advYi(x.nm) + (am || pm ? `（${[am, pm].filter(Boolean).join(' · ')}）` : '')]);
  const s = x.s || [];
  rows.push(['信号', s.length ? s.map(k => '<span class="pill">' + esc(k === 'shadow' && x.sh != null ? `长上影 ${x.sh.toFixed(1)}%`
    : k === 'stall' && x.vx != null ? `放量滞涨 量 ${x.vx.toFixed(1)} 倍` : ADV_SIG[k] || k) + '</span>').join('') : x.partial ? '日线不足，部分未核对' : '没有']);
  if (x.tr && !changes) {
    const [o, r20, hi] = x.tr;
    rows.push(['走势', [o && '均线' + esc(o), r20 != null && `近 20 日 <span class="${cls(r20)}">${pc(r20)}</span>`,
                       hi != null && (hi >= 0 ? '收在近 60 日最高' : '离近 60 日最高 ' + pc(hi))].filter(Boolean).join(' · ')]);
  }
  return '<dl class="adv-rows">' + rows.map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('') + '</dl>';
}

// 明天哪些价位会改判断：没持有的给买的时候看的价，持有的给你说过的卖点
function advNext(x, h) {
  let title, items;
  if (h) {
    title = '明天看这几个价（你说过的卖点）';
    items = [x.l != null && `跌破今天最低 ${advP(x.l)}（破前低）`, x.m5n != null && `收盘低于 ${advP(x.m5n)}（破 5 日线）`,
             h.cost && `碰到 ${advP(h.cost * ADV_STOP)}（成本 -7%）`, '冲高回落留长上影、放量不涨'];
  } else if ((x.t || []).length) {
    title = '明天要买的话';
    const gap = x.l != null && x.l < x.c ? `比收盘低 ${((1 - x.l / x.c) * 100).toFixed(1)}%` : '今天收在最低';
    items = [x.lu != null && `开盘就涨停（${advP(x.lu)}）买不进`,
             x.dp != null && `回落 3% 挂 ${advP(x.dp)}`
               + (x.l != null && x.dp < x.l ? `：比今天最低 ${advP(x.l)} 还低，挂到这里成交时已经破前低` : ''),
             `按今天收盘算，-7% 是 ${advP(x.c * ADV_STOP)}、-10% 是 ${advP(x.c * .9)}`,
             x.l != null && `跌破 ${advP(x.l)}（今天最低，${gap}）就是破前低`,
             x.m5n != null && `收盘低于 ${advP(x.m5n)} 就破 5 日线`];
  } else return '';
  return `<div class="adv-next"><p>${title}</p><ul>${items.filter(Boolean).map(t => '<li>' + t + '</li>').join('')}</ul></div>`;
}

function advBody(code) {
  let x = ADV.stocks[code];
  const h = ADV_HOLD[code];
  if (!x || x.c == null) return `<p class="adv-v adv-gray"><b>没有这只票的数</b>：${esc(ADV.day)} 没有可核实的主板行情，无法核对信号和止损。</p>`;
  if (x.d) return `<p class="adv-v adv-gray"><b>缺当日行情</b>：最近报价为 ${esc(x.d)}，无法核对 ${esc(ADV.day)} 的信号和止损。</p>`;
  const changes = ADV.changes?.[code];
  // 原规则按个股已有日线滚动，停牌会跳过市场交易日。面板只核对连续窗口能证实的项目。
  if (ADV.changes) {
    const [ma5, ma10, , , low, previous, volume] = changes || [];
    const usable = {below5: ma5 != null, below10: ma10 != null, prevlow: low != null && previous != null, stall: volume != null};
    if (Object.values(usable).includes(false)) {
      x = {...x, partial: true, tr: null, m5n: usable.below5 ? x.m5n : null, s: (x.s || []).filter(k => usable[k] !== false)};
    }
  }
  const detail = changeDetail(changes, esc) + advRows(x, h, changes);
  if (!h && !PICKED.has(code)) return detail;
  const r = h ? advHold(x, h) : advBuy(x);
  if (x.partial && !x.zt && r.k === 'ok') return '<p class="adv-v adv-gray"><b>日线待核对</b>：连续行情不足，部分条件无法比较。</p>' + detail;
  return `<p class="adv-v adv-${r.k}"><b>${r.v}</b>${r.why ? '：' + esc(r.why) : ''}</p>` + detail + advNext(x, h);
}

function advPosHtml(code) {
  const h = ADV_HOLD[code];
  if (!h) return '';
  const opts = '<option value="">不填</option>' + Array.from({length: 10}, (_, i) =>
    `<option value="${i + 1}"${h.size === i + 1 ? ' selected' : ''}>${i + 1} 成</option>`).join('');
  return `<label>成本<input type="text" inputmode="decimal" data-k="cost" value="${h.cost == null ? '' : h.cost}" placeholder="买入价" autocomplete="off"></label>`
    + `<label>仓位<select data-k="size">${opts}</select></label>`;
}

function advItem(code) {
  const x = ADV.stocks[code], name = x ? x.n : code.slice(2);
  const id = CARDS[code] ? `<button type="button" class="stock-name" data-adv-card="${code}">${esc(name)}</button>` : esc(name);
  const day = x && x.c != null ? ` · ${(x.d || ADV.day).slice(5)} 收 ${advP(x.c)} <span class="${cls(x.pct)}">${pc(x.pct)}</span>`
    + (x.zt ? ' · 涨停' : '') + (x.d ? ` · ${ADV.day.slice(5)} 没有新行情` : '') : '';
  const seg = ['未持有', '已持有'].map((t, i) => `<label><input type="radio" name="adv-${code}" value="${i}"`
    + `${!!ADV_HOLD[code] === !!i ? ' checked' : ''}><span>${t}</span></label>`).join('');
  return `<article class="adv-it" data-adv="${code}"><div class="adv-hd"><div><h3>${id}</h3>`
    + `<p class="muted">${code.slice(2)}${x && x.i ? ' · ' + esc(x.i) : ''}${day}</p></div>`
    + `<div class="adv-actions"><button type="button" class="more" data-adv-follow="${code}">${ADV_ST.watch.includes(code) ? '取消关注' : '加入关注'}</button>`
    + `<span class="seg" role="radiogroup" aria-label="${esc(name)}">${seg}</span></div></div>`
    + `<div class="adv-pos">${advPosHtml(code)}</div><div class="adv-body">${advBody(code)}</div>`
    + (document.querySelector('.views a[data-v="决策"]') ? `<p class="note local"><a href="决策.html#risk/${code}">试算这只的仓位与组合风险</a></p>` : '') + '</article>';
}

function advSub() {
  const held = Object.keys(ADV_HOLD);
  const mine = personalStocks(ADV.day, ADV.bookDates);
  document.getElementById('adv-sub').textContent = `${ADV.day.slice(5)} 收盘 · 勾选 ${PICKED.size} · 手动标记 ${held.length} · 关注 ${ADV_ST.watch.length}`
    + (ADV_ST.stored ? '' : ' · 持仓未保存') + (ADV_ST.watchSaved ? '' : ' · 关注未保存')
    + (mine.held.size ? ` · 账本持仓 ${mine.held.size} 只（见简报「我的股票」，不自动改标记）` : '')
    + (mine.warnings.length ? ' · ' + mine.warnings.join('；') : '');
  document.getElementById('adv-watch').innerHTML = trackedRows(held, ADV_ST.watch, code => {
    const x = ADV.stocks[code];
    return {name: x?.n, pct: x?.d ? null : x?.pct, decimals: 1, values: ADV.changes?.[code]};
  }, esc);
}

function advRender() {
  document.getElementById('adv-list').innerHTML = ADV_ST.shown.length ? ADV_ST.shown.map(advItem).join('')
    : '<p class="empty">还没有勾选、关注或持仓的股票。</p>';
  advSub();
}

function advSyncWatch(codes) {
  ADV_ST.watch = codes;
  const list = document.getElementById('adv-list');
  // 只追加新关注的详情，避免重建其他股票正在编辑的成本输入框。
  for (const code of codes) {
    if (ADV_ST.shown.includes(code)) continue;
    list.querySelector('.empty')?.remove();
    ADV_ST.shown.push(code);
    list.insertAdjacentHTML('beforeend', advItem(code));
  }
  for (const b of list.querySelectorAll('[data-adv-follow]')) {
    b.textContent = codes.includes(b.dataset.advFollow) ? '取消关注' : '加入关注';
  }
  advSub();
}

// 和 board.RANGES 一样只认沪深主板；页面里有的票也认名称
function advFind(q) {
  const m = /^(sh|sz)?(\d{6})$/i.exec(q);
  if (!m) return Object.keys(ADV.stocks).find(c => ADV.stocks[c].n === q) || null;
  const n = Number(m[2]);
  const mk = n >= 600000 && n < 602000 || n >= 603000 && n < 604000 || n >= 605000 && n < 606000 ? 'sh' : n < 4000 ? 'sz' : '';
  return mk && (!m[1] || m[1].toLowerCase() === mk) ? mk + m[2] : null;
}

function advOpen() {
  if (ADV_ST.watchSaved) {
    try { ADV_ST.watch = followCodes(JSON.parse(localStorage.getItem(FOLLOW_KEY))); }
    catch { ADV_ST.watchSaved = false; }
  }
  ADV_ST.shown = [...new Set([...Object.keys(ADV_HOLD), ...PICKED, ...ADV_ST.watch])];
  document.getElementById('adv-add-st').textContent = '';
  advRender();
  if (typeof ADV_BOX.showModal === 'function') ADV_BOX.showModal(); else ADV_BOX.setAttribute('open', '');
  ADV_BOX.scrollTop = 0;
}

if (ADV && ADV_BOX) {
  window.addEventListener('storage', e => {
    if (ADV_BOX.open && e.key === 'ashare.decision.v1.journal') advSub();
    if (e.key !== FOLLOW_KEY || !ADV_BOX.open || !ADV_ST.watchSaved) return;
    let store;
    try { store = JSON.parse(e.newValue); } catch { return; }
    advSyncWatch(followCodes(store));
  });
  document.querySelectorAll('[data-f=advice]').forEach(b => b.addEventListener('click', advOpen));
  ADV_BOX.addEventListener('click', e => {
    if (e.target === ADV_BOX || e.target.closest('[data-close]')) { ADV_BOX.close(); return; }
    const follow = e.target.closest('[data-adv-follow]');
    if (follow) {
      const code = follow.dataset.advFollow;
      const result = toggleFollow(ADV_ST.watch, code);
      ADV_ST.watchSaved = result.saved;
      advSyncWatch(result.codes);
      return;
    }
    const tracked = e.target.closest('[data-tracked]');
    if (tracked) {
      const item = ADV_BOX.querySelector(`[data-adv="${tracked.dataset.tracked}"]`);
      item.scrollIntoView({block: 'start'});
      item.querySelector('[data-adv-follow]').focus({preventScroll: true});
      return;
    }
    const b = e.target.closest('[data-adv-card]');
    if (!b || !DLG) return;
    // 个股卡叠在面板上面，「上一只 / 下一只」在面板里的票之间切
    C.list = ADV_ST.shown.filter(c => CARDS[c]);
    C.i = Math.max(0, C.list.indexOf(b.dataset.advCard));
    show(b.dataset.advCard);
    if (!DLG.open) DLG.showModal();
  });
  ADV_BOX.addEventListener('change', e => {
    const it = e.target.closest('[data-adv]'), code = it && it.dataset.adv;
    if (!code) return;
    if (e.target.type === 'radio') {
      if (e.target.value === '1') ADV_HOLD[code] = ADV_HOLD[code] || {cost: null, size: null};
      else delete ADV_HOLD[code];
      it.querySelector('.adv-pos').innerHTML = advPosHtml(code);
    } else if (e.target.dataset.k === 'size' && ADV_HOLD[code]) ADV_HOLD[code].size = advNum(e.target.value);
    else return;
    advSave();
    it.querySelector('.adv-body').innerHTML = advBody(code);
    advSub();
  });
  ADV_BOX.addEventListener('input', e => {
    const it = e.target.closest('[data-adv]'), code = it && it.dataset.adv;
    if (!code || e.target.dataset.k !== 'cost' || !ADV_HOLD[code]) return;
    ADV_HOLD[code].cost = advNum(e.target.value.trim());
    advSave();
    it.querySelector('.adv-body').innerHTML = advBody(code);
    if (!ADV_ST.stored) advSub();
  });
  document.getElementById('adv-add').addEventListener('submit', e => {
    e.preventDefault();
    const input = document.getElementById('adv-code'), msg = document.getElementById('adv-add-st');
    const q = input.value.trim(), code = q && advFind(q);
    if (!q) { msg.textContent = '请输入主板代码或股票名称'; return; }
    if (!code) { msg.textContent = '没认出来：填 6 位沪深主板代码（60、000–003 开头），或者页面里有的名称'; return; }
    const hold = e.submitter?.name === 'hold';
    if (hold && !ADV_HOLD[code]) {
      ADV_HOLD[code] = {cost: null, size: null};
      advSave();
    }
    ADV_ST.shown = [code, ...ADV_ST.shown.filter(c => c !== code)];
    advRender();
    input.value = '';
    const name = ADV.stocks[code]?.n || code.slice(2);
    msg.textContent = hold ? `${name} 已标为持仓` : `正在查看 ${name}`;
    const first = document.getElementById('adv-list').firstElementChild;
    if (first.getBoundingClientRect().top > ADV_BOX.getBoundingClientRect().bottom - 150) first.scrollIntoView({block: 'start'});
  });
}
