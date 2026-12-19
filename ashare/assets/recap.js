
// 同步副本只带部分栏目，正文快捷入口跟随当前页面实际提供的导航。
for (const link of document.querySelectorAll('#mood [data-shortcut]')) {
  const page = document.querySelector(`.views a[data-v="${link.dataset.shortcut}"]`);
  if (!page) continue;
  link.href = page.getAttribute('href') + ({决策:'#risk', 发现:'#width-panel'}[link.dataset.shortcut] || '');
  link.hidden = link.parentElement.hidden = false;
}

// 晚间补充只出现在最新版。保留当晚的原文和个股链接，先露出观察对象。
const sector = document.querySelector('#mood .sf-title')?.parentElement;
if (sector) {
  const panel = document.createElement('details'), title = document.createElement('summary');
  const names = [...sector.querySelectorAll('.sf-pick b')].map(b => b.textContent.split(' · ')[0]);
  panel.className = 'sector-more';
  title.textContent = ['行业资金与趋势观察', ...names].join(' · ');
  panel.append(title, sector);
  document.querySelector('#mood .focus-industries').after(panel);
}

document.addEventListener('click', e => {
  const t5b = e.target.closest('[data-t5-more]');
  if (t5b) {
    const box = t5b.closest('.t5');
    const open = box.classList.toggle('open');
    t5b.setAttribute('aria-expanded', String(open));
    t5b.textContent = open ? '收起' : `展开其余 ${box.querySelectorAll('li').length - 3} 个题材`;
    return;
  }
  const b = e.target.closest('button[data-more]');
  if (!b) return;
  const t = document.getElementById(b.dataset.more);
  t.hidden = !t.hidden;
  b.setAttribute('aria-expanded', String(!t.hidden));
  b.textContent = t.hidden ? b.dataset.label : '收起';
});

// —— 名单：标签切换、按行业 / 资金 / 名称筛选、点表头排序。筛选时列出全部符合的，不筛时前 SHOW 行之外收起 ——
const SHOW = __SHOW__;
const LT = document.getElementById('lt');
const F = {tab: 'all', ind: '', flow: '', q: ''}, OPEN = {};
const num = s => (s === '' || s == null) ? NaN : Number(s);

function hit(tr) {
  const d = tr.dataset;
  if (F.picked && !PICKED.has(d.code)) return false;
  if (F.ind && d.ind !== F.ind) return false;
  if (F.q) {
    const q = F.q.trim().toLowerCase(), name = (tr.querySelector('td.name') || tr).textContent.toLowerCase();
    if (q && !name.includes(q) && !d.code.includes(q)) return false;
  }
  const net = num(d.net), am = num(d.am), pm = num(d.pm);
  switch (F.flow) {
    case 'in': return net > 0;
    case 'out': return net < 0;
    case 'riseOut': return num(d.change) > 0 && net < 0;
    case 'fallIn': return num(d.change) < 0 && net > 0;
    case 'in-out': return am > 0 && pm < 0;
    case 'out-in': return am < 0 && pm > 0;
  }
  return true;
}

function applyLists() {
  if (!LT) return;
  const filtered = !!(F.ind || F.flow || F.q.trim()), on = filtered || F.picked;
  let shown = 0, total = 0;
  document.getElementById('lt-copy').textContent = '';
  document.querySelectorAll('.list[data-list]').forEach(box => {
    const key = box.dataset.list, rows = [...box.querySelectorAll('tbody tr')];
    let n = 0;
    rows.forEach(tr => {
      const ok = hit(tr);
      if (ok) n++;
      tr.hidden = !ok || (!on && !OPEN[key] && n > SHOW);
    });
    const tab = document.getElementById('t-' + key);
    if (tab) tab.querySelector('b').textContent = on ? n + '/' + rows.length : rows.length;
    const none = box.querySelector('[data-none]'), more = box.querySelector('[data-rows]');
    if (none) none.hidden = n > 0 || !rows.length;
    if (more) {
      more.hidden = on || rows.length <= SHOW;
      more.setAttribute('aria-expanded', String(!!OPEN[key]));
      more.textContent = OPEN[key] ? '收起' : '展开其余 ' + (rows.length - SHOW) + ' 只';
    }
    box.hidden = key !== F.tab;
    if (key === F.tab) { shown = n; total = rows.length; }
  });
  document.querySelectorAll('#lt [role=tab]').forEach(t => {
    const active = t.dataset.tab === F.tab;
    t.setAttribute('aria-selected', String(active));
    t.tabIndex = active ? 0 : -1;
  });
  LT.querySelector('[data-f=reset]').hidden = !on;
  const add = LT.querySelector('[data-f=pick-matches]');
  add.hidden = !filtered || !shown || !!F.picked;
  add.textContent = `勾选符合条件的 ${shown} 只`;
  const only = LT.querySelector('[data-f=picked-only]');
  only.setAttribute('aria-pressed',String(!!F.picked));
  only.textContent = F.picked ? '显示全部' : '只看所选';
  const clear = LT.querySelector('.industry-clear');
  clear.hidden = !F.ind;
  clear.textContent = F.ind + ' ×';
  clear.setAttribute('aria-label', '清除行业筛选 ' + F.ind);
  document.querySelectorAll('.focus-industries button').forEach(b => {
    b.setAttribute('aria-pressed', String(F.ind === b.dataset.ind));
  });
  document.getElementById('lt-cnt').textContent = on ? '符合条件的 ' + shown + ' 只，这张名单一共 ' + total + ' 只' : '';
  const sorted = document.querySelector('#l-' + F.tab + ' th:is([aria-sort=ascending],[aria-sort=descending])');
  document.getElementById('lt-sort').textContent = sorted
    ? '按' + sorted.textContent + (sorted.getAttribute('aria-sort') === 'ascending' ? '升序' : '降序') : '';
}

// 复制当前标签下符合筛选的全部代码（含收起的行），6 位、一行一个，可以直接粘进看盘软件的自选股
async function copyCodes() {
  const box = document.getElementById('l-' + F.tab), msg = document.getElementById('lt-copy');
  const codes = box ? [...box.querySelectorAll('tbody tr')].filter(hit).map(tr => tr.dataset.code.slice(2)) : [];
  if (!codes.length) { msg.textContent = '这张名单没有符合条件的，没复制'; return; }
  copyText(codes, msg);
}

// —— 勾选：看完一只顺手勾上，跨名单同一只票一起勾，「复制所选」按勾的先后一次复制。
// 草稿按复盘日存在这个浏览器里（localStorage），刷新不丢；「锁定今晚所选」下载一个文件，电脑下一次盘后收进本机，历史页对账 ——
const UNI = JSON.parse((document.getElementById('universe') || {}).textContent || 'null');
const PICK_DAY = UNI?.day || document.getElementById('card-review')?.dataset.day;
const PICKED = new Set(), IN_UNI = new Set(UNI ? Object.values(UNI.lists).flat() :
  [...document.querySelectorAll('#l-all tr[data-code]')].map(row=>row.dataset.code));
const KEY = PICK_DAY ? pickList.key(PICK_DAY,!UNI) : '';
const DRAFT = {locks: [], market: {}, note: '', plans: {}, suggested: {}, primary: 'mine', stored: true};
const AUTO = JSON.parse(document.getElementById('plan-auto')?.textContent || 'null');
const DUEL = JSON.parse(document.getElementById('duel-seal')?.textContent || 'null');
// 建仓预案的选项由 web.py 的 #plan-enums 给（和 user_picks 的表定义同一份），价格提示读 #advice
const PLAN_ENUMS = JSON.parse((document.getElementById('plan-enums') || {}).textContent || 'null')
  || {mood: {}, trigger: {}, giveup: {}};
const PLAN_ADV = (() => {
  try { return JSON.parse((document.getElementById('advice') || {}).textContent || 'null'); } catch (err) { return null; }
})();
const PLAN_LIST = document.getElementById('lock-plans');
function planClean(p) {
  if (!p || typeof p !== 'object') return null;
  const out = {};
  for (const key of ['mood', 'trigger', 'giveup']) {
    if (typeof p[key] === 'string' && Object.hasOwn(PLAN_ENUMS[key], p[key])) out[key] = p[key];
  }
  if (out.trigger !== 'open' && Number.isFinite(p.price) && p.price >= .01 && p.price <= 99999.99) out.price = p.price;
  return Object.keys(out).length ? out : null;
}
function saveDraft() {
  if (!KEY) return;
  try {
    localStorage.setItem(KEY, JSON.stringify(!UNI ? {picks:[...PICKED]} : {id: UNI.id, picks: [...PICKED], locks: DRAFT.locks, market: DRAFT.market,
                                              plans: DRAFT.plans, suggested: DRAFT.suggested, note: DRAFT.note, primary: DRAFT.primary}));
    DRAFT.stored = true;
  } catch (err) { DRAFT.stored = false; }       // 隐私模式、禁了存储：照样能勾，只是刷新就没了
}
function loadDraft() {
  if (!KEY) return;
  let d = null;
  try { d = JSON.parse(localStorage.getItem(KEY)); } catch (err) { DRAFT.stored = false; }
  if (!d || typeof d !== 'object') return;
  // 名单重出过时，不在这版名单里的票不恢复
  (Array.isArray(d.picks) ? d.picks : []).forEach(c => { if (IN_UNI.has(c)) PICKED.add(c); });
  if (!UNI) return;
  if (Array.isArray(d.locks)) DRAFT.locks = d.locks.filter(x => x && typeof x.at === 'string' && Array.isArray(x.codes));
  if (d.market && typeof d.market === 'object' && !Array.isArray(d.market)) DRAFT.market = d.market;
  if (d.primary === 'auto') DRAFT.primary = 'auto';
  if (d.suggested && typeof d.suggested === 'object') DRAFT.suggested = d.suggested;
  if (d.plans && typeof d.plans === 'object' && !Array.isArray(d.plans)) {
    for (const [code, plan] of Object.entries(d.plans)) if (/^s[hz]\d{6}$/.test(code) && planClean(plan)) DRAFT.plans[code] = planClean(plan);
  }
  if (typeof d.note === 'string') DRAFT.note = d.note;
}

// —— 建仓预案：勾了的票一只一行，填「前提 / 触发 / 价格 / 放弃」。锁定时写进文件（schema 2），
// 第二天 9:26 的竞价表按竞价价和涨幅标出能事前核的结果；前提（明天市场）要收盘后才知道，这里不猜 ——
function planOpts(sel, table, value) {
  sel.append(Object.assign(document.createElement('option'), {value: '', textContent: '不填'}));
  for (const [v, text] of Object.entries(table)) {
    sel.append(Object.assign(document.createElement('option'), {value: v, textContent: text}));
  }
  sel.value = value || '';
}
function planName(code, a) {
  if (a.n) return a.n;
  const el = document.querySelector('tr[data-code="' + code + '"] .stock-name');
  return el ? el.textContent : code.slice(2);
}
function renderPlans() {
  if (!PLAN_LIST) return;
  PLAN_LIST.replaceChildren();
  if (!PICKED.size) {
    const p = document.createElement('p');
    p.className = 'note';
    p.textContent = '今晚不挑个股，仅记录市场判断。';
    PLAN_LIST.append(p);
    return;
  }
  const adv = PLAN_ADV && PLAN_ADV.stocks ? PLAN_ADV.stocks : {};
  for (const code of PICKED) {
    const a = adv[code] || {}, cur = planClean(DRAFT.plans[code]) || {};
    const row = document.createElement('div');
    row.className = 'plan-row';
    row.dataset.editorCode = code;
    row.setAttribute('role', 'group');
    row.setAttribute('aria-label', planName(code, a) + '的预案');
    row.append(planHeading(code, a));
    const field = (label, key, table) => {
      const wrap = document.createElement('label');
      wrap.className = 'plan-f';
      wrap.append(Object.assign(document.createElement('span'), {textContent: label}));
      const sel = document.createElement('select');
      sel.dataset.pk = key;
      planOpts(sel, table, cur[key]);
      wrap.append(sel);
      return wrap;
    };
    const price = document.createElement('label');
    price.className = 'plan-f';
    price.append(Object.assign(document.createElement('span'), {textContent: '价格'}));
    const inp = document.createElement('input');
    Object.assign(inp, {type: 'number', step: '0.01', min: '0.01', max: '99999.99', inputMode: 'decimal', placeholder: '元'});
    inp.dataset.pk = 'price';
    inp.value = cur.price == null ? '' : cur.price;
    inp.disabled = cur.trigger === 'open';
    price.append(inp);
    row.append(field('情绪前提', 'mood', PLAN_ENUMS.mood), field('触发', 'trigger', PLAN_ENUMS.trigger), price,
               field('放弃', 'giveup', PLAN_ENUMS.giveup));
    PLAN_LIST.append(row);
  }
}
function savePlan(row) {
  const code = row.dataset.editorCode, p = {};
  row.querySelectorAll('[data-pk]').forEach(el => {
    if (el.dataset.pk === 'price') p.price = el.value === '' ? null : Number(el.value);
    else p[el.dataset.pk] = el.value;
  });
  const clean = planClean(p);
  if (clean) DRAFT.plans[code] = clean; else delete DRAFT.plans[code];
  saveDraft();
}
if (PLAN_LIST) {
  PLAN_LIST.addEventListener('input', e => {
    if (e.target.dataset.pk !== 'price') return;
    const row = e.target.closest('.plan-row');
    delete DRAFT.suggested[row.dataset.editorCode];
    if (e.target.validity.valid) savePlan(row);
  });
  PLAN_LIST.addEventListener('change', e => {
    const row = e.target.closest('.plan-row');
    if (!row) return;
    if (e.target.dataset.pk === 'trigger') {
      // 换了触发方式、价格还空着：先用「分析所选」里的价位垫一下（回落 3% / 涨停价 / 5 日线）
      const code = row.dataset.editorCode, a = PLAN_ADV?.stocks?.[code] || {};
      const inp = row.querySelector('input[data-pk=price]');
      const guess = {dip: a.dp, board: a.lu, ma5: a.m5n}[e.target.value];
      if (!inp.value || inp.valueAsNumber === DRAFT.suggested[code]) {
        inp.value = !a.d && Number.isFinite(guess) ? guess.toFixed(2) : '';
        if (inp.value) DRAFT.suggested[code] = inp.valueAsNumber;
        else delete DRAFT.suggested[code];
      }
      inp.disabled = e.target.value === 'open';
      if (e.target.value === 'open') inp.value = '';
    }
    if (row.querySelector('input').validity.valid) savePlan(row);
  });
}
function planHeading(code, a) {
  const title = document.createElement('h3');
  title.className = 'plan-name';
  title.append(planName(code, a), Object.assign(document.createElement('small'), {
    textContent: code.slice(2) + (a.c && !a.d ? ' · 收盘 ' + a.c.toFixed(2) : ' · 缺当日日线')
  }));
  return title;
}
function comparison() {
  const plans = {}, reasons = {};
  for (const c of [...PICKED].sort()) if (AUTO.plans[c]) {
    plans[c] = AUTO.plans[c];
    reasons[c] = AUTO.reasons[c];
  }
  return {primary: DRAFT.primary, plans, reasons, market: AUTO.market, note: AUTO.note};
}
function showVersion(mode) {
  const mine = mode === 'mine', both = mode === 'compare';
  LOCK.querySelectorAll('[data-mode]').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.mode === mode)));
  const pane = document.getElementById('lock-readonly');
  PLAN_LIST.hidden = document.getElementById('lock-inputs').hidden = !mine;
  pane.hidden = mine;
  pane.replaceChildren();
  if (mine) return;
  const add = (tag, text, cls = '') => {
    const el = Object.assign(document.createElement(tag), {className: cls, textContent: text});
    pane.append(el);
    return el;
  };
  const table = (rows, label) => {
    const t = add('table', '', 'plan-compare');
    t.setAttribute('aria-label', label);
    for (const [i, values] of [['项目', '我的版本', '自动版本'], ...rows].entries()) {
      const row = t.insertRow();
      values.forEach((value, col) => {
        if (col === 1 && !both) return;
        const cell = document.createElement(i && col ? 'td' : 'th');
        if (!i || !col) cell.scope = i ? 'row' : 'col';
        cell.textContent = value || '—';
        if (both && col === 2 && i && value && values[1] && value !== values[1]) cell.className = 'plan-diff';
        row.append(cell);
      });
    }
  };
  const display = (key, value) => key === 'price' ? value?.toFixed(2) : PLAN_ENUMS[key][value];
  const keys = {mood: '情绪', trigger: '触发', price: '参考价', giveup: '放弃'};
  for (const code of PICKED) {
    const a = PLAN_ADV?.stocks?.[code] || {}, own = DRAFT.plans[code] || {}, auto = AUTO.plans[code] || {};
    pane.append(planHeading(code, a));
    if (both || AUTO.plans[code]) table(Object.entries(keys).map(([k, label]) =>
      [label, display(k, own[k]), display(k, auto[k])]), planName(code, a) + '的预案');
    const missing = !a.c || a.d ? '缺当日日线' : a.t?.includes('breakout') && !a.l ? '缺前低' : '缺参考价';
    add('p', AUTO.reasons[code] || missing + '，自动版留空。', 'plan-basis');
    const fill = {...auto, ...own};
    if (own.trigger && own.trigger !== auto.trigger && !own.price) delete fill.price;
    if (Object.keys(fill).some(k => own[k] == null)) {
      const copy = add('button', '用自动版补齐我的空项', 'more');
      copy.type = 'button';
      copy.onclick = () => {
        if (!own.price && fill.price) DRAFT.suggested[code] = fill.price;
        DRAFT.plans[code] = planClean(fill);
        saveDraft(); renderPlans(); showVersion('mine');
        PLAN_LIST.querySelector('[data-editor-code="' + code + '"] select').focus();
      };
    }
  }
  add('h3', '明天市场', 'plan-name');
  const call = {up: '升', flat: '平', down: '降'};
  table([...LOCK.querySelectorAll('[data-metric]')].map(el => {
    const k = el.dataset.metric;
    return [el.firstChild.firstChild.textContent, call[DRAFT.market[k]], call[AUTO.market[k]]];
  }), '明天市场');
  add('p', AUTO.note, 'plan-basis');
  if (Object.keys(AUTO.market).some(k => !DRAFT.market[k])) {
    const fill = add('button', '补齐我的市场空项', 'more');
    fill.type = 'button';
    fill.onclick = () => {
      const market = {...AUTO.market, ...DRAFT.market};
      LOCK.querySelectorAll('input[type=radio]').forEach(r => { r.checked = (market[r.name.slice(3)] || '') === r.value; });
      updateDraft(); showVersion('mine');
      LOCK.querySelector('input[type=radio]:checked').focus();
    };
  }
  if (both && DRAFT.note) add('p', '我的备注：' + DRAFT.note, 'plan-basis');
}
function planState(p, data, adv) {
  const price = num(data.p), pct = num(data.pct), limit = data.limit === '1';
  if (!Number.isFinite(price) || price <= 0) return ['wait', '待盘中', '没有有效竞价价'];
  if (p.giveup === 'gap') {
    if (!Number.isFinite(pct)) return ['wait', '待盘中', '缺竞价涨幅'];
    if (pct < -3) return ['off', '放弃', '竞价涨幅 ' + pct.toFixed(2) + '%'];
  }
  if (p.giveup === 'prevlow') {
    if (!Number.isFinite(adv.l) || adv.d) return ['wait', '待盘中', '缺前低'];
    if (price < adv.l) return ['off', '放弃', '已低于前低 ' + adv.l.toFixed(2)];
  }
  if ((p.giveup === 'one_word' || p.trigger === 'board') && !data.limit) return ['wait', '待盘中', '缺涨停价对照'];
  if (p.giveup === 'one_word' && limit) return ['wait', '待盘中', '开在涨停价，尚不能确认全天一字板'];
  if (!p.trigger) return ['wait', '待核对', '未填触发方式'];
  if (p.trigger === 'open') return ['ok', '满足', '已取得竞价价 ' + price.toFixed(2)];
  if (p.trigger === 'board') {
    if (!limit) return ['wait', '未满足', '没开在涨停价'];
    if (p.price && price !== p.price) return ['wait', '待核对', '涨停价与预案价格不同'];
    return ['ok', '满足', '开在涨停价，不代表成交'];
  }
  const want = p.price;
  if (!Number.isFinite(want)) return ['wait', '待填价', '价格还没填'];
  if (p.trigger === 'ma5') {
    return price >= want ? ['ok', '满足', '在 ' + want.toFixed(2) + ' 的 5 日线上'] : ['wait', '未满足', '低于 ' + want.toFixed(2) + ' 的 5 日线'];
  }
  return price <= want ? ['wait', '到价', '已到 ' + want.toFixed(2) + '，等盘中穿价']
                       : ['wait', '未到价', '还在 ' + want.toFixed(2) + ' 上面'];
}
function lockCutoff() {
  const auction = document.getElementById('auction');
  return Date.parse(auction ? auction.dataset.day + 'T09:15:00+08:00' : LOCK.dataset.cutoff);
}
function timelyLock() {
  const cut = lockCutoff();
  return DRAFT.locks.filter(x => Date.parse(x.at) < cut).sort((a,b) => Date.parse(a.at) - Date.parse(b.at)).at(-1);
}
function duelState() {
  if (!DUEL) return;
  const state = document.getElementById('duel-state');
  const intro = document.getElementById('duel-lock-state');
  if (DUEL.revealed) {
    state.textContent = intro.textContent = '本晚已揭晓 · 再锁只作补记';
    return;
  }
  const cut = lockCutoff(), last = timelyLock();
  const end = new Date(cut + 8 * 3600e3).toISOString().slice(5, 10) + ' 09:15';
  const expired = Date.now() >= cut;
  const info = '机器 ' + lockTime(DUEL.at) + ' 已锁定';
  intro.textContent = info + ' · ' + (expired ? '本次仅补记' : end + ' 截止');
  if (last?.commit === DUEL.commit) {
    state.textContent = '电脑揭晓：复盘/揭晓选股.cmd';
  } else if (expired) {
    state.textContent = '已过 ' + end + ' · 本次仅补记';
  } else if (last) {
    state.textContent = '旧稿没有本版校验码 · 请核对后重新锁定';
  } else {
    state.textContent = info + ' · ' + end + ' 截止';
  }
}
function markPlans() {
  const auction = document.getElementById('auction');
  if (!auction || !UNI) return;
  const lock = timelyLock();
  auction.querySelectorAll('[data-plan-code]').forEach(tag => {
    const code = tag.dataset.planCode;
    const locked = lock && lock.id === UNI.id && lock.codes.includes(code);
    tag.replaceChildren();
    const versions = locked ? lock : PICKED.has(code) ? {plans: DRAFT.plans, comparison: AUTO} : null;
    const first = (locked ? lock.comparison?.primary : DRAFT.primary) === 'auto';
    for (const auto of [first, !first]) {
      const p = planClean((auto ? versions?.comparison : versions)?.plans?.[code]);
      if (!p) continue;
      const st = planState(p, tag.closest('tr').dataset, PLAN_ADV?.stocks?.[code] || {});
      const label = (locked ? (auto === first ? '主·' : '') : '草稿·') + (auto ? '自动' : '我的');
      const item = Object.assign(document.createElement('span'), {className: st[0], textContent: label + '：' + st[1]});
      item.title = (locked ? lockTime(lock.at) + ' 锁定 · ' : '') + st[2] + (p.mood ? '；情绪前提待收盘核对' : '');
      tag.append(item);
    }
    tag.hidden = !tag.childElementCount;
  });
}

const sameSet = (a, b) => a.length === b.length && [...a].sort().join() === [...b].sort().join();
const lockTime = at => (at.slice(0, 10) === UNI.day ? '' : at.slice(5, 10) + ' ') + at.slice(11, 16);
function syncPicked() {
  document.querySelectorAll('.pick-cb').forEach(cb => { cb.checked = PICKED.has(cb.closest('tr').dataset.code); });
  document.querySelectorAll('[data-auction-code]').forEach(tag => { tag.hidden = !PICKED.has(tag.dataset.auctionCode); });
  const bar = document.getElementById('lt-picked');
  if (!bar) return;
  bar.hidden = !PICKED.size && !UNI;
  bar.classList.toggle('idle', !PICKED.size && !DRAFT.locks.length);
  document.getElementById('lt-picked-n').textContent = PICKED.size ? '已选 ' + PICKED.size + ' 只' : '还没勾';
  bar.querySelectorAll('[data-f=copy-picked], [data-f=clear-picked], [data-f=picked-only]').forEach(b => { b.hidden = !PICKED.size; });
  for (const a of bar.querySelectorAll('a[data-f]')) {
    a.hidden = !PICK_DAY || !PICKED.size;
    if (!a.hidden) a.href = (a.dataset.f==='research'?'AI研究':'决策')+'.html'+pickList.hash(PICK_DAY,!UNI,!DRAFT.stored && PICKED);
  }
  if (F.picked) { F.picked = !!PICKED.size; applyLists(); }
  const st = document.getElementById('lt-picked-st'), go = bar.querySelector('[data-f=lock]');
  if (UNI) {
    const available = PICKED.size ? [...PICKED].some(c => AUTO.plans[c]) : Object.keys(AUTO.market).length > 0;
    document.querySelector('#lock-primary option[value=auto]').disabled = !available;
    if (!available) DRAFT.primary = 'mine';
  }
  const last = DRAFT.locks[DRAFT.locks.length - 1];
  if (st) {
    let text = '', cls = '';
    if (last && last.id === UNI.id && (!DUEL?.commit || last.commit === DUEL.commit) && sameSet([...PICKED], last.codes)
        && last.note === DRAFT.note && JSON.stringify(last.market) === JSON.stringify(DRAFT.market)
        && last.codes.every(c => JSON.stringify(last.plans?.[c]) === JSON.stringify(DRAFT.plans[c]))
        && JSON.stringify(last.comparison) === JSON.stringify(comparison())) {
      if (Date.parse(last.at) >= lockCutoff()) {
        const prior = timelyLock();
        text = lockTime(last.at) + ' 补记，已发起下载' + (prior ? ' · 对账以 ' + lockTime(prior.at) + ' 锁定为准' : '')
          + (document.getElementById('auction') ? '' : '（暂按下个工作日算）');
        cls = 'mid';
      } else {
        text = lockTime(last.at) + (last.codes.length ? ' 已锁定' : ' 已锁定「今晚不挑」')
          + (DRAFT.primary === 'auto' ? ' · 自动为主' : ' · 我的为主') + '，已发起下载';
        cls = 'ok';
      }
    } else if (last) {
      text = last.id === UNI.id && (!DUEL?.commit || last.commit === DUEL.commit)
        ? '已修改，待重新锁定' : '旧版锁定，请核对后重新锁定';
      cls = 'mid';
    } else if (PICKED.size) text = !KEY || !DRAFT.stored ? '仅本页临时勾选，刷新会丢失' : UNI ? '草稿，本浏览器已存，刷新不丢' : '事后清单已存本机，不计入锁定和成绩';
    else if (!DRAFT.stored) text = '本机存储异常，刷新后请核对清单';
    st.textContent = text;
    st.className = 'picked-st ' + cls;
  }
  if (go) {
    go.hidden = !UNI;
    go.textContent = last ? '再锁一次' : '锁定今晚所选';
  }
  duelState();
  markPlans();
}
document.addEventListener('change', e => {
  const cb = e.target.closest('.pick-cb');
  if (!cb) return;
  const code = cb.closest('tr').dataset.code;
  if (cb.checked) PICKED.add(code); else PICKED.delete(code);
  saveDraft();
  syncPicked();
});

const LOCK = document.getElementById('lock');
function openLock() {
  if (!UNI || !LOCK) return;
  duelState();
  LOCK.querySelector('[data-lock-go]').textContent = PICKED.size ? '锁定并下载' : '确认不挑并下载';
  document.getElementById('lock-sub').textContent = UNI.day + ' 收盘 · ' + (PICKED.size ? '已选 ' + PICKED.size + ' 只' : '今晚不挑');
  document.getElementById('lock-primary').value = DRAFT.primary;
  LOCK.querySelectorAll('input[type=radio]').forEach(r => { r.checked = (DRAFT.market[r.name.slice(3)] || '') === r.value; });
  document.getElementById('lock-text').value = DRAFT.note;
  renderPlans();
  showVersion(DRAFT.primary);
  if (typeof LOCK.showModal === 'function') LOCK.showModal(); else LOCK.setAttribute('open', '');
  LOCK.scrollTop = 0;
}
function updateDraft() {
  const market = {};
  LOCK.querySelectorAll('input[type=radio]:checked').forEach(r => { if (r.value) market[r.name.slice(3)] = r.value; });
  DRAFT.market = market;
  DRAFT.note = document.getElementById('lock-text').value.trim().slice(0, 500);
  saveDraft();
}
function doLock() {
  const invalid = LOCK.querySelector('input:invalid');
  if (invalid) { invalid.reportValidity(); return; }
  updateDraft();
  const {market, note} = DRAFT;
  const plans = {};
  for (const c of PICKED) {
    const clean = planClean(DRAFT.plans[c]);
    if (clean) plans[c] = clean;
  }
  // 时间按北京时间写，带时区；以这个浏览器的时钟为准
  const at = new Date(Date.now() + 8 * 3600e3).toISOString().slice(0, 19) + '+08:00';
  const rec = {schema: 2, kind: 'ashare-picks', day: UNI.day, universe: {id: UNI.id, lists: UNI.lists},
               picks: [...PICKED], none: !PICKED.size, market, plans, comparison: comparison(), note, locked_at: at};
  if (DUEL?.commit) rec.duel = DUEL;
  const a = document.createElement('a');
  a.href = URL.createObjectURL(new Blob([JSON.stringify(rec, null, 1)], {type: 'application/json'}));
  a.download = 'ashare-picks-' + UNI.day + '-' + at.slice(11, 19).replace(/:/g, '') + '.json';
  document.body.appendChild(a);
  a.click();
  a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 60e3);
  DRAFT.locks.push({at, id: UNI.id, commit: DUEL?.commit, codes: rec.picks, plans, comparison: rec.comparison, market, note});
  saveDraft();
  syncPicked();
  LOCK.close();
}
if (LOCK) {
  document.getElementById('lock-primary').addEventListener('change', e => {
    DRAFT.primary = e.target.value;
    saveDraft();
  });
  LOCK.addEventListener('close', syncPicked);
  LOCK.addEventListener('input', e => {
    if (e.target.matches('textarea,input[type=radio]')) updateDraft();
  });
  LOCK.addEventListener('click', e => {
    const mode = e.target.closest('[data-mode]');
    if (mode) {
      const invalid = LOCK.querySelector('input:invalid');
      if (invalid) { invalid.reportValidity(); return; }
      showVersion(mode.dataset.mode);
    }
    if (e.target === LOCK || e.target.closest('[data-close]')) LOCK.close();
    if (e.target.closest('[data-lock-go]')) doLock();
  });
}
loadDraft();

async function copyText(codes, msg) {
  const text = codes.join('\n');
  let ok = false;
  try { await navigator.clipboard.writeText(text); ok = true; } catch (err) {
    // 线上版在 iframe 里、或者浏览器不给剪贴板权限时，退回老办法
    const t = document.createElement('textarea');
    t.value = text; t.readOnly = true; t.className = 'sr';
    document.body.appendChild(t); t.select();
    try { ok = document.execCommand('copy'); } catch (err2) { ok = false; }
    t.remove();
  }
  msg.textContent = ok ? '已复制 ' + codes.length + ' 只的代码，一行一个' : '浏览器不让复制，请手动选：' + codes.join(' ');
}

function setFilter(k, v) {
  F[k] = v;
  const el = LT.querySelector('[data-f=' + k + ']');
  if (el && el.value !== v) el.value = v;
  applyLists();
}

function resetFilters() {
  F.picked = false;
  for (const key of ['ind', 'flow', 'q']) LT.querySelector('[data-f=' + key + ']').value = F[key] = '';
  applyLists();
}

if (LT) {
  LT.addEventListener('click', e => {
    if (e.target.closest('.industry-clear')) {
      setFilter('ind', '');
      document.getElementById('t-' + F.tab).focus({preventScroll:true});
    }
    const t = e.target.closest('[data-tab]');
    if (t) { F.tab = t.dataset.tab; applyLists(); }
    if (e.target.closest('[data-f=reset]')) {
      resetFilters();
      LT.querySelector('[data-f=q]').focus();
    }
    if (e.target.closest('[data-f=copy]')) copyCodes();
    if (e.target.closest('[data-f=pick-matches]')) {
      for (const row of document.querySelectorAll(`#l-${F.tab} tbody tr[data-code]:not([hidden])`)) PICKED.add(row.dataset.code);
      saveDraft();
      syncPicked();
    }
    if (e.target.closest('[data-f=picked-only]')) {
      const only = !F.picked;
      F.tab = 'all';
      resetFilters();
      F.picked = only;
      applyLists();
    }
    if (e.target.closest('[data-f=copy-picked]')) copyText(Array.from(PICKED, c => c.slice(2)), document.getElementById('lt-copy'));
    if (e.target.closest('[data-f=clear-picked]')) {
      PICKED.clear();
      saveDraft();
      syncPicked();
      document.getElementById('lt-copy').textContent = '';
    }
    if (e.target.closest('[data-f=lock]')) openLock();
  });
  LT.addEventListener('keydown', e => {
    const t = e.target.closest('[role=tab]');
    if (!t || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
    e.preventDefault();
    const tabs = [...LT.querySelectorAll('[role=tab]')], i = tabs.indexOf(t);
    const next = e.key === 'Home' ? tabs[0] : e.key === 'End' ? tabs[tabs.length - 1]
      : tabs[(i + (e.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length];
    next.focus(); next.click();
  });
  LT.querySelectorAll('select[data-f]').forEach(el => el.addEventListener('change', () => setFilter(el.dataset.f, el.value)));
  LT.querySelector('input[data-f]').addEventListener('input', e => setFilter('q', e.target.value));
  applyLists();
  const locate = (hash = location.hash) => {
    const match = hash.match(/^#stock-(s[hz]\d{6})$/);
    if (!match) return;
    F.tab = 'all';
    for (const key of ['ind', 'flow']) LT.querySelector('[data-f=' + key + ']').value = F[key] = '';
    setFilter('q', match[1].slice(2));
    const delta = document.querySelector('.list-delta details');
    if (delta) delta.open = false;
    const target = document.querySelector('#l-all tr[data-code="' + match[1] + '"] .stock-name') || LT.querySelector('[data-f=q]');
    target.focus({preventScroll: true});
    target.scrollIntoView({block: 'center', inline: 'nearest'});
  };
  addEventListener('hashchange', () => locate());
  document.querySelector('.list-delta')?.addEventListener('click', e => {
    const hash = e.target.closest('a')?.hash;
    if (hash && (hash === location.hash || document.documentElement.classList.contains('embed'))) locate(hash);
  });
  locate();
}
syncPicked();

document.addEventListener('click', e => {
  const more = e.target.closest('[data-rows]');
  if (more) { const k = more.closest('.list').dataset.list; OPEN[k] = !OPEN[k]; applyLists(); return; }
  const jump = e.target.closest('button[data-jump]');
  if (jump && LT) {
    F.tab = jump.dataset.jump;
    resetFilters();
    document.getElementById('t-' + F.tab).focus({preventScroll: true});
    document.getElementById('lists').scrollIntoView({block: 'start'});
    return;
  }
  const ind = e.target.closest('button[data-ind]');
  if (ind && LT) {
    F.tab = 'all';
    if (ind.closest('.focus-industries')) {
      for (const key of ['flow','q']) LT.querySelector('[data-f=' + key + ']').value = F[key] = '';
    }
    setFilter('ind', ind.getAttribute('aria-pressed') === 'true' ? '' : ind.dataset.ind);
    document.getElementById('t-all').focus({preventScroll: true});
    document.getElementById('lists').scrollIntoView({block: 'start'});
    return;
  }
  const b = e.target.closest('button[data-sort]');
  if (!b) return;
  const th = b.closest('th'), table = th.closest('table'), body = table.tBodies[0], i = Number(b.dataset.sort);
  const dir = th.getAttribute('aria-sort') === 'descending' ? 'ascending' : 'descending';
  table.querySelectorAll('thead th').forEach(x => x.setAttribute('aria-sort', 'none'));
  th.setAttribute('aria-sort', dir);
  const val = tr => tr.cells[i].dataset.v ?? '';
  const sign = dir === 'ascending' ? 1 : -1;
  const rows = [...body.rows].sort((a, c) => {
    const x = val(a), y = val(c), nx = num(x), ny = num(y);
    if (x === '' || y === '') return (x === '') - (y === '');          // 空的总在最后
    if (!isNaN(nx) && !isNaN(ny)) return (nx - ny) * sign;
    return x.localeCompare(y, 'zh-CN') * sign;
  });
  rows.forEach(tr => body.appendChild(tr));
  applyLists();
});

// —— 最新.html 过期提示：复盘日之后又有工作日过了 16:30（北京时间），复盘还没换。存档页（日期.html）不提示 ——
(() => {
  const el = document.getElementById('stale');
  if (!el || /\d{4}-\d{2}-\d{2}\.html$/.test(decodeURIComponent(location.pathname))) return;
  const DAY = 86400e3, now = new Date(Date.now() + 8 * 3600e3), today = now.toISOString().slice(0, 10);
  const late = now.getUTCHours() * 60 + now.getUTCMinutes() >= 990;
  const wk = d => d.slice(5) + ' 周' + '日一二三四五六'[new Date(d + 'T00:00:00Z').getUTCDay()];
  const holidays = /*休市安排*/{};
  let n = 0, unknown = false;
  for (let t = Date.parse(el.dataset.day + 'T00:00:00Z') + DAY; ; t += DAY) {
    const d = new Date(t), iso = d.toISOString().slice(0, 10);
    if (iso > today || (iso === today && !late)) break;
    if ([0, 6].includes(d.getUTCDay())) continue;
    const periods = holidays[d.getUTCFullYear()], md = (d.getUTCMonth()+1)*100+d.getUTCDate();
    if (!periods) unknown = true;
    if (!periods?.some(([start,end]) => start <= md && md <= end)) n += 1;
  }
  if (!n) return;
  el.innerHTML = '这是 ' + wk(el.dataset.day) + ' 收盘的复盘。' + (unknown ? '后续交易日历待核。' : '之后已过 '+n+' 个交易日收盘。')
    + '去<a href="历史.html" data-v="历史">历史页</a>看运行状态。';
  el.hidden = false;
})();
