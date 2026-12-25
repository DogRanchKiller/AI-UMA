// 仓位试算只读工作台的行情、计划和成交；示例和成交副本均不写回草稿。
;(() => {
  const d = window.desk, root = document.getElementById('risk');
  const esc = v => d.esc(String(v ?? ''));
  const empty = v => v == null || v === '';
  const sum = (xs, f) => xs.reduce((s, x) => s + f(x), 0);
  const money = n => n == null ? '—' : (n / 100).toLocaleString('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2});
  const pct = (v, base) => v == null || !(base > 0) ? '—' : (100 * v / base).toFixed(2) + '%';
  const diff = (a, b) => a == null || b == null ? '—' : (b > a ? '+' : '') + money(b - a);
  const stock = c => d.stocks[c] || {};
  const name = c => c === 'demo' ? '假设个股' : (stock(c).name || c);
  const minPrice = (p, bp) => Math.max(1, Math.round(p * (10000 - bp) / 10000));

  const fee = tradeFee;
  function number(v, label, {whole = false, positive = false, optional = false, max = Infinity} = {}) {
    if (optional && empty(v)) return null;
    const x = Number(v), n = whole ? x : Math.round(x * 100);
    if (empty(v) || !Number.isSafeInteger(n) || n < (positive ? 1 : 0) || x > max ||
        (!whole && Math.abs(x * 100 - n) > 1e-6)) {
      throw Error(`请核对${label}（${positive ? '大于' : '不小于'} 0${max === Infinity ? '' : '，最多 ' + max}${whole ? '，仅整数' : '，最多两位小数'}）。`);
    }
    return n;
  }
  const price = (v, label) => number(v, label, {positive:true});
  const option = (v, label) => number(v, label, {optional:true});
  const rate = (v, label) => number(v, label, {optional:true, max:100});

  // 部分卖出按先买先卖拆成本，保留未卖批次的剩余买费，避免逐股取整。
  function reduceLots(lots, qty, px, charge) {
    let basis = 0, left = qty;
    for (const l of lots) {
      if (!left || !l.qty) continue;
      const take = Math.min(l.qty, left), part = Math.round(l.fee * take / l.qty);
      basis += take * l.price + part;
      l.qty -= take;
      l.fee -= part;
      left -= take;
    }
    return qty * px - charge - basis;
  }

  function book(s, code) {
    const cash = option(s.cash, '现金'), keep = option(s.keep, '保留现金') ?? 0;
    const peak = empty(s.peak) ? null : price(s.peak, '历史净值峰值');
    const stop = rate(s.stop, '暂停回撤'), resume = rate(s.resume, '恢复回撤');
    if (resume != null && (stop == null || resume >= stop)) throw Error('恢复回撤须低于暂停回撤。');
    const fall = rate(s.fall, '统一计划跌幅'), gap = rate(s.gap, '统一压力跌幅');
    const limits = {
      total:option(s.total, '账户计划上限'), severe:option(s.severe, '账户压力上限'),
      sector:option(s.sector, '行业计划上限'), theme:option(s.theme, '驱动计划上限'),
      weight:rate(s.weight, '单股权重'), slots:number(s.slots, '持股只数', {whole:true, optional:true})
    };
    const map = new Map();
    for (const c of new Set([code, ...s.rows.map(r => r.code)])) {
      const t = s.by[c] || {}, label = name(c);
      const mark = empty(t.mark) ? stock(c).close : t.mark;
      const px = empty(mark) ? null : price(mark, label + '现价');
      const target = (v, bp, key) => !empty(v) ? price(v, label + key) :
        bp == null || !px ? null : minPrice(px, bp);
      const plan = target(t.exit, fall, '计划退出价'), stress = target(t.stress, gap, '压力退出价');
      if (plan && stress && stress > plan) throw Error(`${label}压力价比计划退出价高，请核对。`);
      const industry = stock(c).industry;
      map.set(c, {code:c, px, plan, stress, sector:industry && industry !== '—' ? industry : '',
        theme:(t.driver || '').trim(), blocked:!!t.blocked, lots:[], pending:0, reserve:0,
        sold:0, frozen:s.pending?.[c] || 0, realized:0});
    }
    let balance = cash;
    // 期初批次和买单先入账。成交日期是试算日的买入，不能拿来匹配当日卖单。
    for (const r of s.rows.filter(r => r.type !== 'sell').concat(s.rows.filter(r => r.type === 'sell'))) {
      const p = map.get(r.code), tag = name(r.code), lot = r.type === 'lot', sell = r.type === 'sell';
      const qty = number(r.qty, tag + '股数', {whole:true, positive:true});
      const done = lot ? qty : number(r.done, tag + '已成交股数', {whole:true});
      if (done > qty || (r.type === 'buy' && qty % 100)) throw Error(`${tag}成交不能超过委托；买单须为 100 股的整数倍。`);
      const date = lot ? r.date : d.day;
      if (!date || date > d.day) throw Error(`${tag}请填不晚于 ${d.day} 的买入日。`);
      const px = price(r.price, tag + '价格'), actual = done && !empty(r.fill) ? price(r.fill, tag + '成交价') : px;
      const amount = done * actual, rest = (qty - done) * px;
      if (!Number.isSafeInteger(amount + rest)) throw Error('数量或金额过大，请核对。');
      const charge = option(r.fee, tag + '成交费用') ?? fee(amount, sell);
      if (!done && charge) throw Error(`${tag}尚无成交，不能填成交费用。`);
      if (sell) {
        const free = sum(p.lots, l => l.date < d.day ? l.qty : 0) - p.frozen;
        if (qty > free || (qty % 100 && qty % 100 !== free % 100))
          throw Error(`${tag}可再报卖 ${free} 股。当天买的不能卖，零股余额应一次报完。`);
        p.realized += reduceLots(p.lots, done, actual, charge);
        p.sold += done;
        p.frozen += qty - done;
      } else {
        if (done) p.lots.push({qty:done, price:actual, fee:charge, date});
        p.lots.sort((a, b) => a.date.localeCompare(b.date));
        p.pending += qty - done;
        // 同一笔部分成交买单，剩余冻结按整单费减已记费用，最低佣金不重复扣。
        if (rest) p.reserve += rest + Math.max(0, fee(amount + rest) - charge);
      }
      if (!lot && balance != null) balance += (sell ? amount : -amount) - charge;
    }
    const all = [...map.values()];
    for (const p of all) {
      p.qty = sum(p.lots, l => l.qty);
      p.locked = sum(p.lots, l => l.date === d.day ? l.qty : 0);
      if (p.frozen > p.qty - p.locked) throw Error(`${name(p.code)}待卖数量超过可卖持仓，请核对成交副本中的批次。`);
      p.free = p.blocked ? 0 : p.qty - p.locked - p.frozen;
      p.cost = sum(p.lots, l => l.price * l.qty + l.fee);
      p.raw = sum(p.lots, l => l.price * l.qty);
      if ((p.qty || p.pending) && !p.px) throw Error(`${name(p.code)}缺收盘价，请在持仓情景补现价。`);
    }
    const equity = balance == null ? null : balance + sum(all, p => p.qty * p.px);
    const reserved = sum(all, p => p.reserve), available = balance == null ? null : balance - reserved - keep;
    const dd = equity != null && peak ? Math.max(0, 1 - equity / peak) : null;
    const paused = (stop != null && (dd == null || dd * 10000 + 1e-8 >= stop)) ||
      (s.paused && (dd == null || resume == null || dd * 10000 > resume + 1e-8));
    return {all, focus:map.get(code), equity, balance, reserved, available, dd, paused, limits};
  }

  // 未成交买单按全部成交预占风险；待卖只冻结可卖量，不冲减成本、持股或损失。
  function exposure(p, buy = 0, px = 0) {
    const qty = p.qty + p.pending + buy, value = qty ? p.px * (p.qty + p.pending) + px * buy : 0;
    const cost = p.cost + p.reserve + px * buy + fee(px * buy);
    const loss = v => !qty ? 0 : v == null ? null : cost - v * qty + fee(v * qty, true);
    return {...p, shares:qty, value, basis:cost, planLoss:loss(p.plan), stressLoss:loss(p.stress),
      limitLoss:loss(p.px && minPrice(minPrice(p.px, 1000), 1000))};
  }
  function aggregate(rows) {
    const risk = key => rows.some(r => r[key] == null) ? null : sum(rows, r => Math.max(0, r[key]));
    return {value:sum(rows, r => r.value), cost:sum(rows, r => r.basis), plan:risk('planLoss'),
      stress:risk('stressLoss'), limit:risk('limitLoss')};
  }
  function groups(rows, key) {
    const map = new Map();
    for (const r of rows) {
      if (!map.has(r[key])) map.set(r[key], []);
      map.get(r[key]).push(r);
    }
    return [...map].map(([label, list]) => ({label, count:list.length, ...aggregate(list)}))
      .sort((a,b) => b.value - a.value);
  }
  // 含费成本算盈亏，现价到退出价算风险。原仓浮盈不能抵掉新一笔的损失。
  function ledgerBudget(b, acc, t, issues) {
    const equity = Math.min(Math.round(acc.equity * 100), b.equity);
    const ceiling = bp => equity > 0 ? Math.floor(equity * bp / 10000) : 0;
    const reasons = [...issues];
    if (!(equity > 0)) reasons.push('账本净资产待核');
    if (!acc.peak || b.dd == null) reasons.push('缺峰值，回撤未核');
    else if (Math.min(acc.equity / acc.peak, 1 - b.dd) <= .93 + 1e-12 || s.paused)
      reasons.push('回撤暂停，恢复须本人确认');
    let used = 0, single = 0;
    for (const p of b.all) {
      if (!p.qty && !p.pending) continue;
      if (!p.plan || (p.qty && p.plan >= p.px)) {
        reasons.push(`${name(p.code)}原仓风险距离待核`);
        used = null;
        if (p === b.focus) single = null;
        continue;
      }
      const held = (p.px - p.plan) * p.qty + fee(p.plan * p.qty, true);
      const pending = Math.max(0, p.reserve - p.plan * p.pending) + fee(p.plan * p.pending, true);
      if (used != null) used += held + pending;
      if (p === b.focus) single = held + pending;
    }
    return {reasons, used, single, trade:ceiling(50), stock:Math.min(ceiling(150), option(t.risk,'单股计划上限') ?? Infinity,
      option(reference(b.focus.code)?.risk,'计划最大损失') ?? Infinity),
      portfolio:Math.min(ceiling(200), b.limits.total ?? Infinity)};
  }
  function trial(b, t) {
    const p = b.focus, sell = t.side === 'sell', qty = number(t.qty, '试算股数', {whole:true, optional:true}) ?? 0;
    const px = empty(t.entry) ? p.px : price(t.entry, '试算价格');
    if (!px) throw Error('请补试算价或现价。');
    const risk = option(t.risk, '单股计划上限'), cap = option(t.cap, '单股压力上限');
    const extra = option(t.extra, '本次新增压力上限');
    const base = b.all.map(x => exposure(x)), before = exposure(p), limits = b.limits;
    const others = base.filter(r => r.code !== p.code && r.shares);
    const remaining = aggregate(others);
    const bucket = key => aggregate(others.filter(r => r[key] === p[key]));
    const sector = bucket('sector'), theme = bucket('theme');
    function checks(q) {
      const x = exposure(p, q, px), why = [];
      if (b.available == null) why.push('未填现金');
      else if (px * q + fee(px * q) > b.available) why.push('可用现金不足');
      if (b.paused && !b.budget?.reasons.length) why.push(b.dd == null ? '缺峰值，回撤未核' : '达到回撤暂停条件');
      if (!p.px) why.push('未填现价');
      if (p.blocked) why.push('已标记无法交易');
      if (!b.budget && risk == null && cap == null && extra == null) why.push('未填个股损失上限');
      if (!p.plan || !p.stress) why.push('退出情景未填全');
      if (p.plan >= px) why.push('计划退出价须低于试算价，不能据此反推股数');
      const limit = (max, used, loss, label) => {
        if (max == null) return;
        if (used == null || loss == null) why.push(`${label}缺退出价`);
        else if (used + Math.max(0, loss) > max) why.push(`${label}超限`);
      };
      limit(risk, 0, x.planLoss, '单股计划');
      limit(cap, 0, x.stressLoss, '单股压力');
      if (b.budget) {
        const v = b.budget, loss = (px - p.plan) * q + fee(px * q) + fee(p.plan * q, true);
        why.push(...v.reasons);
        limit(v.trade, 0, loss, '单笔计划');
        limit(v.stock, v.single, loss, '单股累计');
        limit(v.portfolio, v.used, loss, '组合计划');
      }
      if (extra != null && p.stress) {
        const separate = (px - p.stress) * q + fee(px * q) + fee(p.stress * q, true);
        if (separate > extra) why.push(`新增 ${q} 股单独卖出，损失 ${money(separate)} 元，超过 ${money(extra)} 元上限`);
      }
      limit(limits.total, remaining.plan, x.planLoss, '账户计划');
      limit(limits.severe, remaining.stress, x.stressLoss, '账户压力');
      for (const [key, g, label] of [['sector', sector, '行业'], ['theme', theme, '驱动']]) {
        if (limits[key] != null && (!p[key] || others.some(r => !r[key]))) why.push(`${label}未核全`);
        else limit(limits[key], g.plan, x.planLoss, label);
      }
      if (limits.slots != null && others.length + 1 > limits.slots) why.push('持股只数超限');
      if (limits.weight != null && (!b.equity || x.value > b.equity * limits.weight / 10000)) why.push('单股权重超限');
      return why;
    }
    let lo = 0, hi = Math.max(0, Math.floor(b.available / (100 * px)));
    if (!sell) while (lo < hi) {
      const n = Math.ceil((lo + hi) / 2);
      if (checks(100 * n).length) hi = n - 1;
      else lo = n;
    }
    const max = sell ? p.free : lo * 100;
    let q = empty(t.qty) ? max : qty;
    const cannotSell = sell && (q > max || (q % 100 && q % 100 !== max % 100));
    if (!sell && q % 100) throw Error('试算买入股数须为 100 的整数倍。');
    if (cannotSell) q = 0;
    const charge = fee(px * q, sell), cashChange = (sell ? px * q : -px * q) - charge;
    let after, realized = 0;
    if (sell) {
      const lots = p.lots.map(l => ({...l}));
      realized = reduceLots(lots, q, px, charge);
      after = exposure({...p, qty:p.qty - q, cost:p.cost - cashChange + realized, lots});
    } else after = exposure(p, q, px);
    const rows = [after, ...others].filter(r => r.shares).sort((a,b) => b.value - a.value);
    const why = [];
    if (sell) {
      if (p.blocked) why.push('无法交易，仍保留全部风险');
      else if (cannotSell) why.push(`只能试卖可用的 ${max} 股以内，零股余额须一次报完。本次按未卖出算。`);
    } else if (q || empty(t.qty)) why.push(...checks(q || 100));
    return {px, q, sell, max, before, after, rows, realized, charge, cashChange, why,
      prior:aggregate(base), total:aggregate(rows), next:sell ? [] : checks(max + 100)};
  }

  // 概览与单股试算共用分币、整手、卖出费用和 T+1 口径，不借用草稿或演示账户。
  d.batchRisk = (cfg, codes = d.candidates) => {
    const state = {...blank(), cash:cfg.cash, fall:cfg.fall, gap:cfg.gap};
    const cap = price(cfg.cap, '单股压力上限');
    const cash = price(cfg.cash, '情景资金');
    if (!(rate(cfg.fall, '计划跌幅') > 0 && rate(cfg.gap, '压力跌幅') >= rate(cfg.fall, '计划跌幅')))
      throw Error('计划跌幅须大于 0，压力跌幅不能更小。');
    const rows = new Map();
    for (const c of codes) {
      if (!(stock(c).close > 0)) continue;
      const b = book(state, c), one = exposure(b.focus, 100, b.focus.px);
      const a = trial(b, {cap:cfg.cap});
      rows.set(c, {one, max:a.max, cost:a.after.basis, loss:a.after.stressLoss, next:a.next.join('、')});
    }
    const basket = canTop && top.every(c => rows.has(c)) ? aggregate(top.map(c => rows.get(c).one)) : null;
    return {rows, cap, cash, basket};
  };
  function accountCopy(acc) {
    const by = Object.fromEntries(Object.entries(acc.marks || {}).map(([code,mark]) => [code,{mark}]));
    return {...blank(), by, cash:acc.cash, peak:acc.peak, pending:{...acc.pending}, sourceEquity:acc.equity,
      rows:acc.positions.map(r => ({...r,type:'lot'}))};
  }
  d.accountRisk = (acc, cfg) => {
    if (!acc.positions.length) return null;
    const state = {...accountCopy(acc), fall:cfg.fall, gap:cfg.gap};
    const b = book(state, state.rows[0].code);
    if (acc.equity == null || Math.round(acc.equity * 100) !== b.equity) throw Error('账本净值和行情估值未对齐，请核对收盘价。');
    const rows = b.all.map(p => {
      const before = exposure(p), focused = {...b,focus:p};
      const add = trial(focused,{cap:cfg.cap,qty:100});
      const cut = p.free ? trial(focused,{side:'sell',qty:Math.min(100,p.free)}) : null;
      return {before,add,cut};
    });
    return {rows, total:aggregate(rows.map(r => r.before)),equity:b.equity};
  };

  function pair(a, b) {
    const x = stock(a).series || [], y = stock(b).series || [], dates = d.dates || [];
    const obs = [];
    for (let i = Math.max(1, dates.length - 20); i < dates.length; i++) {
      if (![x[i-1], x[i], y[i-1], y[i]].every(v => v > 0)) continue;
      obs.push([x[i] / x[i-1] - 1, y[i] / y[i-1] - 1, dates[i]]);
    }
    const n = obs.length, mx = sum(obs, v => v[0]) / n, my = sum(obs, v => v[1]) / n;
    const scale = Math.sqrt(sum(obs, v => (v[0]-mx)**2) * sum(obs, v => (v[1]-my)**2));
    const corr = n >= 10 && scale > 0 ? sum(obs, v => (v[0]-mx)*(v[1]-my)) / scale : null;
    const both = obs.filter(v => v[0] < 0 && v[1] < 0).sort((u,v) => u[0]+u[1]-v[0]-v[1]);
    return {n, corr, days:both.length, worst:both[0]};
  }

  const blank = () => ({day:d.day, rows:[], by:{}});
  const local = d.read('sizing', null);
  let draft = Array.isArray(local?.rows) && local.by ? local : blank(), latest;
  let s = draft, code = d.code, mode = '', notice = '', saved = true;
  let ledger = null, manual = false, previous = null, plans = new Map(), batch = {}, effective;
  const setting = c => s.by[c] ||= {};
  const copyMode = '成交持仓副本';
  function loadAccount(acc) {
    const prior = ledger ? s : draft;
    ledger = acc;
    mode = acc ? copyMode : '';
    s = draft;
    if (!acc) return;
    // 只继承试算参数，余额、峰值、持仓和待卖按新账本重取，避免重复计算成交。
    s = {...accountCopy(acc), by:{}};
    if (prior !== draft && prior.day !== d.day) return;
    for (const key of ['keep','fall','gap','slots','weight','total','severe','sector','theme','stop','resume','paused'])
      s[key] = prior[key];
    for (const [c,t] of Object.entries(prior.by)) {
      if (prior!==draft) s.by[c] = {...t};
      else s.by[c] = {blocked:t.blocked,cap:t.cap,risk:t.risk,driver:t.driver};
    }
  }
  function activePlans() {
    const saved = latest?.plans ?? d.read('plans', []), result = new Map();
    if (!Array.isArray(saved)) return result;
    const now = new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai'}).format(new Date());
    const versions = new Map();
    for (const r of saved) {
      if (r?.code && (!r.asof || r.asof <= now)) versions.set(r.code + r.method, r);
    }
    for (const p of versions.values()) {
      if (['已结束','已失效'].includes(p.state)) continue;
      if (!result.has(p.code)) result.set(p.code, []);
      const reason = p.imported ? '补录计划待核' : p.day !== d.day ? '非同日行情' : p.due && p.due <= now ? '到期待核' :
        ![p.entry,p.exit,p.risk].some(Number.isFinite) ? '缺试算参数' : '';
      result.get(p.code).push({...p, reasonForReview:reason});
    }
    return result;
  }
  function reference(c) {
    const list = plans.get(c) || [];
    return list.length === 1 && !list[0].reasonForReview ? list[0] : null;
  }
  // 自动值不写进草稿。改价、切股、更新计划后重新推导，保留手填的 0。
  function resolve() {
    if (previous) return s;
    const out = {...s, by:{}, fall:empty(s.fall) ? batch.fall ?? 7 : s.fall, gap:empty(s.gap) ? batch.gap ?? 10 : s.gap};
    if (ledger && empty(s.stop)) out.stop = 7;
    for (const c of new Set([code,...s.rows.map(r=>r.code)])) {
      const t = out.by[c] = {...s.by[c]}, plan = reference(c);
      if (empty(t.mark)) t.mark = ledger?.marks?.[c] ?? stock(c).close;
      if (empty(t.entry)) t.entry = t.side !== 'sell' && plan?.entry > 0 ? plan.entry : t.mark;
      const base = Math.round((c === code && t.side !== 'sell' && !s.rows.some(r=>r.code===c) ? t.entry : t.mark) * 100);
      if (empty(t.exit)) t.exit = plan?.exit > 0 ? plan.exit : base > 0 ? minPrice(base,Math.round(out.fall*100))/100 : null;
      if (empty(t.stress) && base > 0) t.stress = Math.min(t.exit ?? Infinity, minPrice(base,Math.round(out.gap*100))/100);
      if (empty(t.risk)) t.risk = plan?.risk;
      if (empty(t.cap)) t.cap = batch.cap;
    }
    return out;
  }
  const top = (d.top || []).slice(0, 8);
  const canTop = new Set(top).size === 8 && top.every(c => stock(c).close > 0);
  function sample(which) {
    previous ||= {s, mode, ledger};
    ledger = null;
    s = {...blank(), cash:20000, peak:20000};
    if (which === 'top') {
      mode = `${d.day} 前八各一手`;
      code = top[0];
      s.initial = s.cash;
      s.fall = 7;
      s.gap = 10;
      s.rows = top.map(c => ({type:'buy', code:c, price:stock(c).close, qty:100, done:100}));
      setting(code).qty = 0;
    } else {
      code = 'demo';
      mode = which === 'start' ? '20 元建仓' : which === 'add' ? '21 元加仓' : '17 元补仓';
      const old = d.dates?.filter(v => v < d.day).at(-1);
      if (which !== 'start') {
        s.cash = 17994.98;
        s.rows.push({code, type:'lot', qty:100, price:20, date:old || d.day});
      }
      s.by[code] = which === 'start' ? {mark:20, exit:18.8, stress:17, risk:400, cap:400} :
        which === 'add' ? {mark:21, exit:19.5, stress:17, risk:200, cap:400, qty:100} :
          {mark:17, exit:12, stress:12, extra:400, qty:100};
    }
  }
  function restore() {
    s = previous.s;
    mode = previous.mode;
    ledger = previous.ledger;
    previous = null;
    code = d.code;
  }

  const button = (id, text, pri = false) => `<button type="button" class="more${pri ? ' pri' : ''}" data-size-action="${id}">${esc(text)}</button>`;
  const note = text => `<p class="note">${esc(text)}</p>`;
  const metrics = list => `<div class="metrics">${list.map(([label,v]) => `<div><span>${esc(label)}</span><b>${esc(v)}</b></div>`).join('')}</div>`;
  const table = (cols, rows) => `<div class="tbl" tabindex="0" role="region" aria-label="${esc(cols[0])}"><table><thead><tr>${cols.map(c => `<th scope="col">${esc(c)}</th>`).join('')}</tr></thead><tbody>${rows.map(row => `<tr>${row.map((v,i) => i ? `<td>${esc(v)}</td>` : `<th class="name" scope="row">${esc(v)}</th>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  function field(scope, key, label, type = 'number', placeholder = '') {
    const obj = scope === 'account' ? effective : typeof scope === 'number' ? s.rows[scope] : effective.by[scope] || {};
    const attr = `data-scope="${esc(scope)}" data-key="${key}"`;
    const val = key === 'entry' && empty(obj[key]) ? obj.mark || stock(scope).close : obj[key];
    if (Array.isArray(type)) return `<label>${label}<select ${attr}>${type.map(([k, v]) =>
      `<option value="${k}"${val === k ? ' selected' : ''}>${v}</option>`).join('')}</select></label>`;
    if (type === 'checkbox') return `<label class="sz-check"><input ${attr} type="checkbox"${val ? ' checked' : ''}> ${label}</label>`;
    const numeric = type === 'number' || type === 'int';
    return `<label>${label}<input ${attr} type="${numeric ? 'number' : type}" value="${esc(val)}" placeholder="${esc(placeholder)}"${numeric ? ` min="0" step="${type === 'int' ? '1' : '0.01'}" inputmode="${type === 'int' ? 'numeric' : 'decimal'}"` : ''}${type === 'date' ? ` max="${d.day}"` : ''}></label>`;
  }
  const acct = (...args) => field('account', ...args);
  function scenarios(c) {
    return field(c, 'mark', '现价', 'number', stock(c).close || '需补价') +
      field(c, 'exit', '计划退出价', 'number', '或用统一跌幅') + field(c, 'stress', '压力退出价', 'number', '或用统一跌幅') +
      field(c, 'driver', '共同驱动', 'text', '同一因素填同名') + field(c, 'blocked', '停牌或封死，无法交易', 'checkbox');
  }
  function row(r, i) {
    const f = (...args) => field(i, ...args), lot = r.type === 'lot';
    return `<div class="sz-row"><h3>${esc(name(r.code))} · ${lot ? '持仓批次' : r.type === 'sell' ? '当日卖单' : '当日买单'} ${i+1}
      <small>${esc(r.code === 'demo' ? '' : r.code)}</small></h3><div class="fields">
      ${lot ? f('date', '买入日', 'date') : ''}${f('qty', lot ? '剩余股数' : '委托股数', 'int')}${f('price', lot ? '买入单价' : '委托价')}
      ${lot ? '' : f('done', '已成交股数', 'int') + f('fill', '成交均价', 'number', '同委托价')}
      ${f('fee', lot ? '剩余买费（元）' : '已成交费用（元）', 'number', '按项目费率')}</div>
      <div class="actions">${button('remove:'+i, '移除此行')}</div></div>`;
  }

  function form() {
    if (!mode && !manual && d.account && !latest) {
      const acc = d.account();
      if (acc) loadAccount(acc);
    }
    const conflicts = !manual && !previous && (latest?.conflicts ?? (ledger && d.ledgerConflicts?.()));
    if (conflicts?.length) {
      root.innerHTML = `<h2>仓位与账户风险</h2><div id="sz-result" role="status"><p class="sz-alert">${esc(conflicts.join('。'))}。净资产与风险预算待核，暂停账本试算。</p>
        <div class="actions"><a href="#journal">核对我的账本</a>${button('restore','还原我的草稿',true)}</div></div>`;
      return;
    }
    plans = previous ? new Map() : activePlans();
    batch = d.read('batch', null) || {};
    effective = resolve();
    const t = setting(code), h = !mode && d.holdings?.[code];
    const sampleMode = !!previous;
    if (d.view === 'risk') document.getElementById('desk-stock').hidden = sampleMode;
    const choices = plans.get(code) || [];
    const rest = [...new Set(s.rows.map(r => r.code))].filter(c => c !== code);
    root.innerHTML = `<h2>仓位与账户风险<small>${esc(ledger ? '账本自动试算 · ' + d.day : mode ? '临时试算 · ' + mode : '本机草稿 · ' + d.day)}</small></h2>
      <div class="actions">${mode ? button('restore',sampleMode ? '返回试算' : '还原我的草稿',true) : button('account','读取成交持仓')}
        ${button('start','20 元建仓示例')}${button('add','加仓示例')}${button('dip','补仓示例')}${canTop ? button('top','前八各一手') : ''}</div>
      <p class="note" id="sz-status" role="status"></p>
      ${s.day !== d.day ? `<div class="actions">${button('renew',`已核对持仓、现金与委托，转为 ${d.day} 假设`)}</div>` : ''}
      ${Object.entries(s.pending || {}).map(([c,n]) => note(`${name(c)}：账本待卖 ${n} 股已冻结。`)).join('')}
      <div class="panel pad"><div id="sz-result" aria-live="polite"></div>
        <h3>${esc(name(code))} <small>${esc(mode && code === 'demo' ? '独立假设' : code + ' · ' + (stock(code).industry || '行业未核'))}</small></h3>
        <div class="fields sz-inputs">${field(code,'side','试算动作',[['buy','建仓 / 加仓'],['sell','减仓 / 清仓']])}
        ${field(code,'entry','试算成交价','number',t.mark || stock(code).close || '请填价格')}
        ${field(code,'qty','试算股数','int','留空按上限')}${acct('cash','现金余额（元）','number','未计下方当日委托')}
        ${field(code,'exit','计划退出价','number','或用统一跌幅')}${field(code,'stress','压力退出价','number','跳空后能卖的价格')}
        ${field(code,'risk','单股计划上限（元）')}${field(code,'cap','单股压力上限（元）')}</div>
        <div class="actions">${choices.map((p,i) => p.reasonForReview ? '' : button('plan:'+i,`带入${p.method || '本股'}计划`)).join('')}${button('lot','录入持仓批次')}${button('buy','加入买单')}${button('sell','加入卖单')}</div>
        ${h ? note(`已标持有：成本 ${h.cost ?? '未填'}，仓位 ${h.size ? h.size+' 成' : '未填'}。录入批次时只带成本，请补股数和日期。`) : ''}
        ${note('价格、损失上限按元填。试算股数留空自动取上限，填 0 只看原仓。加入委托默认未成交；请勿重复录入持仓或扣款。')}
        <div id="sz-detail"></div>
      </div>
      <details class="panel pad"${t.extra != null || t.mark != null || t.blocked ? ' open' : ''}><summary>现价、驱动与账户约束</summary>
        <div class="fields">${field(code,'mark','本股现价','number',stock(code).close || '需补价')}${field(code,'driver','本股驱动','text','同一因素填同名')}
          ${field(code,'extra','本次新增压力上限（元）')}${field(code,'blocked','停牌或封死，无法交易','checkbox')}
          ${acct('fall','统一计划跌幅（%）')}${acct('gap','统一压力跌幅（%）')}${acct('keep','须保留现金（元）')}
          ${acct('slots','最多持股只数','int')}${acct('weight','单股净值占比上限（%）')}
          ${acct('total','账户计划上限（元）')}${acct('severe','账户压力上限（元）')}
          ${acct('sector','每行业计划上限（元）')}${acct('theme','每驱动计划上限（元）')}
          ${acct('peak','历史净值峰值（元）')}${acct('stop','暂停新增回撤（%）')}${acct('resume','恢复回撤（%）')}${acct('paused','已暂停，等恢复','checkbox')}</div>
        ${note('手填个股价优先，清空后恢复自动参考。统一跌幅按原仓现价或新仓试算价计算。账本按当前回撤核对，历史暂停与恢复状态须本人核实。')}</details>
      <div class="panel pad"><h3>总账户 · 假设试算成交后</h3><div id="sz-total"></div></div>
      <details class="panel pad" id="sz-rows"${s.rows.length <= 2 && s.rows.length ? ' open' : ''}><summary>持仓和当日委托 · ${s.rows.length} 行</summary>
        ${note(`截至 ${d.day}。现金已扣持仓成本，尚未扣下列买单、未加下列卖单。已成交部分按实收付，未成交买单预占现金与风险，待卖不释放。`)}
        ${s.rows.map(row).join('') || note('用上方按钮录入当前股票，再切换股票继续录入。')}</details>
      ${rest.length ? `<details class="panel pad"><summary>其余持仓的价格与驱动 · ${rest.length} 只</summary>${rest.map(c =>
        `<div class="sz-row"><h3>${esc(name(c))} <small>${esc(stock(c).industry || '行业未核')}</small></h3><div class="fields">${scenarios(c)}</div></div>`).join('')}</details>` : ''}
      <details class="panel pad"><summary>费用、成交时点与损失口径</summary>
        ${note('佣金万 2.5，每单至少 5 元；过户费 0.001%，卖出另收印花税 0.05%。各项四舍五入到分，持仓每批按一单估费，可按交割单改。部分成交同一单只计一次最低佣金，余量预留整单费差。')}
        ${note('同股按先买先卖，最终退出假设各批已可卖且合成一单。今日新增最早下个交易日才可卖。盘后价仅作试算，不代表能倒回成交；跳空或连续跌停时可能一直卖不掉。')}
        ${note('单股损失从含费成本起算，负数为赚；合计只加亏损，不用其他股票盈利抵扣。两次跌停按现价逐日九折取分，假设解封后按该价退出，仍封死则没有变现款。以上均非最大可能损失。')}</details>
      ${!mode && d.dailyRisk ? `<details class="panel pad"><summary>另看概览的空仓假设 · 独立于个人试算</summary>${d.dailyRisk(code)}</details>` : ''}`;
    refresh();
  }

  function comparison(b, a) {
    const p = b.focus, {before:x, after:y, q, sell, px} = a;
    const qty = sell ? '可再卖' : '上限', newCash = b.available == null ? null : b.available + a.cashChange;
    const original = exposure({...p, pending:0, reserve:0});
    const avg = (raw, n) => n ? money(raw / n) : '—';
    const raw = sell ? sum(y.lots, l => l.qty * l.price) : p.raw + q * px;
    const line = (title, first, last) => [title, money(first), money(last), diff(first, last)];
    const loss = v => v == null ? null : v - a.realized;
    const rows = [
      ['持股（不含待买）', p.qty, p.qty + (sell ? -q : q), (sell ? '−' : '+') + q],
      ['裸均价（不含待买）', avg(p.raw, p.qty), avg(raw, p.qty + (sell ? -q : q)), '—'],
      line('可用现金', b.available, newCash),
      line('含费持仓成本', x.basis, y.basis),
      line(`计划损失 · ${money(p.plan)}`, x.planLoss, y.planLoss),
      line(`压力损失 · ${money(p.stress)}`, x.stressLoss, y.stressLoss),
      line('连续两次跌停后退出', x.limitLoss, y.limitLoss)
    ];
    if (sell) rows.push(line('计入本次卖出后整笔压力损失', x.stressLoss, loss(y.stressLoss)));
    const sold = p.realized + a.realized;
    const whole = v => v == null ? null : sold - v;
    const drop = v => v == null || !p.px ? null : (p.px - v) * (p.qty - (sell ? q : 0)) + (sell ? 0 : (px - v) * q);
    let summary = '';
    if (s.initial && !q) {
      summary = `<h3>组合压力 <small>假设全部成交 · 元</small></h3>` + metrics([
        ['含费占用',money(a.total.cost)],['占本金',pct(a.total.cost,s.initial * 100)],['计划损失',money(a.total.plan)],['压力损失',money(a.total.stress)]
      ]);
    } else {
      if ((q || p.qty || p.pending) && y.stressLoss != null) {
        summary = `<p class="sz-lead">压力损失（元）<b>${money(x.stressLoss)} → ${money(y.stressLoss)}</b><span>变化 ${diff(x.stressLoss,y.stressLoss)} 元</span></p>`;
        if (p.qty && q && !sell) summary += note(`不含费均价 ${avg(p.raw,p.qty)} → ${avg(raw,p.qty+q)}\u00a0元，${money(p.stress)}\u00a0元合并卖出。`);
      }
      summary += metrics([[qty, a.max+' 股'],[sell ? '试减' : '试买', q+' 股'],['计划损失（元）', money(y.planLoss)],['压力损失（元）', money(y.stressLoss)]]);
      if (a.why.length) summary += `<p class="sz-alert">${esc(a.why.join('；'))}</p>`;
      else if (a.next.length && q) summary += note(`超过上限一手：${a.next.join('；')}。`);
    }
    let html = '';
    if (q || p.qty || p.pending) {
      html += note(`已持 ${p.qty} 股 · 当日锁定 ${p.locked} · 待卖 ${p.frozen} · 可再卖 ${p.free} · 待买 ${p.pending}。${p.blocked ? '无法交易，持仓不能折作现金。' : ''}`);
      html += table(['本股 · 元','试算前','成交后','差额'], rows);
      html += note(`本次费用 ${money(a.charge)} 元。${!sell && q ? `新增 ${q} 股当日不可卖。` : ''}从现价至计划 / 压力价的市值减少 ${money(drop(p.plan))} / ${money(drop(p.stress))} 元（不含待买及费用）。`);
      if (p.pending) html += note(`损失含待买全部成交；不含待买时，原仓计划 / 压力损失 ${money(original.planLoss)} / ${money(original.stressLoss)} 元。`);
      if (sell || p.sold) html += note(`已售批次净损益 ${money(p.realized)} 元，本次试卖净损益 ${money(a.realized)} 元；计入剩余仓位后，计划 / 压力整笔净损益 ${money(whole(y.planLoss))} / ${money(whole(y.stressLoss))} 元。`);
    }
    if (!sell && p.plan && p.stress) {
      const ladder = [100,200,300,400].map(n => {
        const v = exposure({...p, qty:0, cost:0, pending:0, reserve:0}, n, px);
        return [n, money(v.basis), money(v.planLoss), money(v.stressLoss)];
      });
      html += `<details${mode === '20 元建仓' ? ' open' : ''}><summary>新增独立计算 · 每手 100 股</summary>${table(['新增股数','含费占用','计划损失','压力损失'], ladder)}</details>`;
    }
    return {summary, detail:html};
  }

  function portfolioStress(rows, equity, ledger = false) {
    const value = sum(rows, r => r.value);
    const scenarios = [];
    function shock(title, loss) {
      const drop = Math.round(loss);
      scenarios.push([title, money(drop), pct(drop,equity), money(equity==null?null:equity-drop)]);
    }
    shock('全仓跳空 −5%', value*.05);
    shock('全仓下跌 10%', value*.10);
    for (const [key,label] of [['sector','行业'],['theme','驱动']]) {
      const largest = groups(rows,key).find(g => g.label);
      if (largest) shock(`${label} · ${largest.label} 累计跌 15%`, largest.value*.15);
    }
    shock('最大持仓两日各跌 10%', Math.max(...rows.map(r => r.value))*.19);
    const locked = sum(rows, r => r.blocked ? r.value : r.value-r.px*(r.qty-r.locked-r.frozen));
    const dates = d.dates || [], obs = [];
    const length = Math.min(60, Math.max(0,dates.length-1));
    for (let i=dates.length-length; equity>0 && i<dates.length; i++) {
      let change=0;
      for (const r of rows) {
        const p = stock(r.code).series || [];
        if (!(p[i]>0 && p[i-1]>0)) { change=null; break; }
        change += r.value*(p[i]/p[i-1]-1);
      }
      if (change != null) obs.push({date:dates[i],r:change/equity});
    }
    const worst = obs.reduce((w,x) => !w || x.r<w.r ? x : w,null);
    const n = obs.length, mean = n ? sum(obs,x=>x.r)/n : null;
    const sd = n>=10 ? Math.sqrt(sum(obs,x=>(x.r-mean)**2)/(n-1)) : null;
    return `<details><summary>组合波动与压力情景 · ${n}/${length} 个可比日</summary>` +
      metrics([['组合日波动',pct(sd,1)],['最差单日',worst ? pct(worst.r,1) : '—'],
        ['下跌日',n ? `${obs.filter(x=>x.r<0).length} / ${n}` : '—'],['市值占净值',pct(value,equity)]]) +
      note(`按${ledger ? '账本收盘' : '试算后'}各股市值占当前净值的比例，回看最近 ${length} 个市场日，现金收益按零。任一股缺相邻复权收盘即跳过，日波动为至少 10 日的样本标准差。${worst ? '最差日 '+worst.date+'。' : ''}不代表实际持仓收益。`) +
      table(['价格情景','市值减少 · 元','占净值','余下净值 · 元'],scenarios) +
      note(`${ledger ? '只计账本余股，待卖仍承担风险' : '假设试算及待买已成交'}，其他股票不动，未计额外卖费。各行独立，未知行业或驱动不参与分组。${ledger ? '' : '不可交易、'}当日锁定及待卖冻结合计约 ${money(Math.round(locked))} 元，流动性受限时可能无法按情景价退出。`) + '</details>';
  }

  function linkage(rows, equity) {
    const linked = [];
    for (let i=0; i<rows.length; i++) for (const other of rows.slice(i+1)) {
      const r = rows[i], z = pair(r.code,other.code), w = z.worst;
      linked.push({corr:z.corr, cells:[`${name(r.code)} / ${name(other.code)}`, z.n, z.corr?.toFixed(2) ?? '—',
        z.n ? z.days : '—', pct(equity == null ? null : r.value + other.value, equity),
        w ? `${w[2]} · ${pct(w[0],1)} / ${pct(w[1],1)}` : '—']});
    }
    if (!linked.length) return {summary:'单股无配对', html:''};
    linked.sort((a,b) => (b.corr ?? -2) - (a.corr ?? -2));
    const high = linked.filter(x => x.corr >= 0.7).length, gaps = linked.filter(x => x.corr == null).length;
    return {summary:gaps === linked.length ? `联动待核 · ${gaps} 对` : `${high} 对高联动${gaps ? `，${gaps} 对待核` : ''}`,
      html:`<details><summary>持仓联动 · ${linked.length} 对</summary>` +
        table(['持仓对','同日样本','相关系数','同跌天数','合占净值','平均跌幅最深的同跌日'],linked.map(x => x.cells)) +
        note('最近 20 个市场日按相邻复权收盘涨跌幅同日配对。缺日不跨越，少于 10 对或无波动不算相关系数。高联动指未取整相关系数 ≥ 0.70，仅作共振提示，不代表未来。各对可能重叠。') + '</details>'};
  }

  // 账本的股数和估值已经逐批核对，直接使用其手填优先的收盘价，不读取试算草稿。
  d.ledgerRisk = (rows, equity) => {
    const linked = linkage(rows, equity), grouped = [];
    let leader = '';
    for (const [key,title] of [['sector','行业'],['theme','驱动']]) {
      for (const g of groups(rows,key)) {
        if (key === 'sector' && g.label && !leader && equity > 0) leader = `${g.label} ${pct(g.value,equity)}`;
        const members = rows.filter(r => r[key] === g.label).map(r => name(r.code));
        grouped.push([`${title} · ${g.label || '未核'}`,members.join('、'),equity == null ? '—' : money(g.value),pct(g.value,equity)]);
      }
    }
    return {summary:[leader || (equity == null ? '组合估值待核' : '行业待核'),linked.summary].join(' · '),
      html:table(['集中度','持仓','市值 · 元','占净值'],grouped) +
        note('按当前行业和买入所关联研究中的同名变量分别归组。余股各批变量缺失或不一致时驱动未核；同名不代表影响方向相同。未核合列，不表示已分散。') +
        linked.html + (equity == null ? note('缺持仓收盘价，组合权重和压力情景待核。') : portfolioStress(rows,equity,true))};
  };

  function accountView(b, a) {
    const {prior, total, rows} = a, equity = b.equity;
    const current = b.all.filter(r => r.qty || r.pending || r.sold);
    const amount = v => `${money(v)} · ${pct(v,s.initial ? s.initial * 100 : equity)}`;
    const fields = [['当前净值',money(equity)],['账面现金',money(b.balance)],['待买冻结',money(b.reserved)],['当前可用',money(b.available)],
      ['峰值回撤',pct(b.dd,1)],['试算后占用',money(total.cost)],['总计划损失',money(total.plan)],['总压力损失',money(total.stress)]];
    let html = metrics(fields);
    if (s.sourceEquity != null && equity !== Math.round(100 * s.sourceEquity)) {
      html += note(`成交副本原净值 ${money(Math.round(100 * s.sourceEquity))} 元；按当前价格与试填委托重算，差额 ${diff(Math.round(100 * s.sourceEquity), equity)} 元。`);
    }
    if (b.available < 0) html += '<p class="sz-alert">扣除待买与保留款后现金不足，核对余额与委托。</p>';
    if (b.paused) html += '<p class="sz-alert">已暂停新增，请核对峰值、回撤与恢复条件。</p>';
    if (!rows.length && !current.length) return html + note('尚未录入持仓或委托。添加批次后可核对同业、共同驱动和持仓联动。');
    const compare = (title,k) => [title,money(prior[k]),amount(total[k]),diff(prior[k],total[k])];
    html += table(['账户 · 元','试算前',s.initial ? '成交后 · 占示例初始本金 2 万' : '成交后 · 占当前净值','差额'],[
      compare('含费占用','cost'),compare('计划损失','plan'),compare('压力损失','stress'),compare('连续两次跌停','limit')]);
    html += note('净值按已成交持仓市值加现金；占用按含买费成本，含全部待买。待卖未成交不释放。损失缺任一退出价，合计显示 —。');
    if (current.length) html += table(['实际与委托 · 试算前','持股','当日锁定','待卖','可再卖','待买','买单冻结','已售净损益'],current.map(r =>
      [name(r.code),r.qty,r.locked,r.frozen,r.free,r.pending,money(r.reserve),money(r.realized)]));
    if (!rows.length) return html;
    html += portfolioStress(rows,equity);
    html += table(['试算后 · 含待买','股数','市值占比','计划退出','计划损失','压力退出','压力损失','两跌停损失'],rows.map(r =>
      [name(r.code),r.shares,pct(r.value,equity),money(r.plan),money(r.planLoss),money(r.stress),money(r.stressLoss),money(r.limitLoss)]));
    const grouped = [];
    for (const [key,title] of [['sector','行业'],['theme','驱动']]) {
      for (const g of groups(rows,key)) grouped.push([title+' · '+(g.label || '未核'),g.count,pct(g.value,equity),money(g.plan),money(g.stress),
        b.limits[key] == null || !g.label || g.plan == null ? '—' : money(b.limits[key]-g.plan)]);
    }
    html += `<h3>集中度 <small>前三大占净值 ${pct(sum(rows.slice(0,3),r => r.value),equity)}</small></h3>`;
    html += table(['行业 / 共同驱动','只数','市值占比','计划损失','压力损失','计划剩余额度'],grouped);
    html += note('驱动按手填同名归组；未核仅合列，不能当成已分散。每只股票在行业和驱动各计一次，两组不相加。');
    return html + linkage(rows,equity).html;
  }

  function context(b, a) {
    const t = setting(code), p = reference(code), x = b.focus;
    const from = !empty(t.entry) ? '手填价' : !a.sell && p?.entry > 0 ? '计划价' :
      !empty(t.mark) ? '手填现价' : ledger?.marks?.[code] ? '账本收盘' : '页面收盘';
    const list = plans.get(code) || [];
    const source = p ? `${p.method || '研究计划'} · ${p.state || '状态待核'} · ${p.asof || p.day}` :
      list.length > 1 ? '多份计划，未自动选用' : list.length ? `${list[0].reasonForReview}，未自动选用` : '无对应计划';
    const rates = !empty(s.fall) || !empty(s.gap) ? '自定' : batch.fall != null ? '概览' : '示例';
    let html = note(`${source}。${from} ${money(a.px)} 元，计划 / 压力情景 ${money(x.plan)} / ${money(x.stress)} 元。` +
      `缺价按${rates}跌幅 ${effective.fall}% / ${effective.gap}% 试算，手填优先。`);
    if (ledger) {
      const v = b.budget;
      html += metrics([['账本现金',money(Math.round(ledger.cash*100))],['账本净资产',ledger.equity == null ? '待核' : money(Math.round(ledger.equity*100))],
        ['本股已有风险',money(v.single)],['组合已有风险',money(v.used)]]) +
        note(`预算按净资产的保守档试算，单笔 0.5% 最多 ${money(v.trade)} 元，单股累计 1.5% 最多 ${money(v.stock)} 元，组合 2% 最多 ${money(v.portfolio)} 元。原仓按现价至计划价加卖费估算，含待买，待卖不释放。`);
    }
    if (!a.sell && x.plan && x.stress) {
      const one = exposure({...x,qty:0,cost:0,pending:0,reserve:0},100,a.px);
      const verdict = b.available == null ? '现金和持仓待核，个人上限待核' : a.max ? '当前假设可容纳一手' : '当前条件不满足一手';
      html += note(`一手假设需 ${money(one.basis)} 元，单独退出的计划 / 压力损失 ${money(one.planLoss)} / ${money(one.stressLoss)} 元。${verdict}。`);
    }
    return html;
  }
  function refresh() {
    const status = root.querySelector('#sz-status'), result = root.querySelector('#sz-result'), total = root.querySelector('#sz-total');
    const detail = root.querySelector('#sz-detail');
    const issues = ledger ? [...(latest?.issues ?? d.ledgerIssues?.() ?? [])] : [];
    if (ledger && 'nextSession' in d && d.trialClock?.(d).stale) issues.push('行情日期待更新，仅供回看');
    if (ledger && draft.day!==d.day) issues.push('仓位草稿日期与行情不符，请还原草稿核对预留和委托');
    if (ledger && draft.rows.some(r=>r.type!=='lot')) issues.push('独立草稿有委托，先核实剩余占用');
    if (ledger && s.pending?.[code]) issues.push('本股有待卖股份，请核实余单后再试算新增额度');
    const blocked = issues.length ? `<p class="sz-alert">暂停新增额度 · ${esc(issues.join('、'))}</p>` : '';
    status.textContent = notice || (ledger ? '按本机账本试算，未核实其他委托、预留与暂停状态。修改仅在副本有效，结果不代表交易指令。' :
      mode ? `${mode} · 只在本次页面试算，不写入草稿或成交记录。` : d.ledgerError ? '账本未能核算，仅作假设。' :
      saved ? '本机草稿仅作假设，输入自动保存在当前浏览器。未接入交易。' : '未能保存，修改只在本页有效。');
    try {
      if (s.day !== d.day) throw Error(`草稿为 ${s.day}，请先核对当日委托和价格，未确认前不沿用到新日期。`);
      const b = book(effective, code), t = effective.by[code];
      if (ledger) b.budget = ledgerBudget(b, ledger, t, issues);
      const a = trial(b, t);
      const view = comparison(b, a);
      const unknown = !ledger && !previous && !s.rows.length && b.available == null;
      result.innerHTML = (a.sell || !empty(t.qty) && !a.q ? blocked : '') + (previous ? '' : context(b,a)) +
        (unknown && !a.q ? note('未填现金，未核实持仓。仅展示独立情景。') : view.summary);
      detail.innerHTML = view.detail;
      total.innerHTML = unknown ? note('缺账户资料，暂不估算个人净资产和组合风险。') : accountView(b, a);
    } catch (error) {
      result.innerHTML = blocked + `<p class="sz-alert">${esc(error.message)}</p>`;
      detail.innerHTML = '';
      total.innerHTML = note('输入待核对，暂不显示合计。');
    }
  }
  function store() {
    if (s === draft) saved = d.save('sizing', draft);
  }
  root.addEventListener('input', e => {
    const {scope, key} = e.target.dataset;
    if (!scope) return;
    const obj = scope === 'account' ? s : /^\d+$/.test(scope) ? s.rows[+scope] : setting(scope);
    obj[key] = e.target.type === 'checkbox' ? e.target.checked : e.target.value;
    effective = resolve();
    for (const field of root.querySelectorAll?.('input[data-scope][type="number"]') || []) {
      const {scope:c,key:k} = field.dataset;
      if (field === e.target || /^\d+$/.test(c)) continue;
      if (empty((c === 'account' ? s : s.by[c])?.[k])) field.value = (c === 'account' ? effective : effective.by[c])[k] ?? '';
    }
    notice = '';
    store();
    refresh();
  });
  root.addEventListener('click', e => {
    const action = e.target.closest('[data-size-action]')?.dataset.sizeAction;
    if (!action) return;
    notice = '';
    const added = ['lot','buy','sell'].includes(action);
    if (['start','add','dip','top'].includes(action)) sample(action);
    else if (action === 'restore') {
      if (previous) { restore(); resumeRisk(); return; }
      else { manual = true; latest = null; loadAccount(null); }
    }
    else if (action === 'account') {
      manual = false;
      if (d.latestTrial) { resumeRisk(); return; }
      const acc = d.account?.();
      if (!acc) { notice = '尚无可读取的成交账户，请先在成交页录入并核对。'; refresh(); return; }
      loadAccount(acc);
    } else {
      const t = setting(code);
      if (action === 'renew') s.day = d.day;
      if (action.startsWith('plan:')) {
        const v = plans.get(code)?.[+action.split(':')[1]];
        if (!v || v.reasonForReview) return;
        Object.assign(t, {entry:v.entry ?? '', exit:v.exit ?? '', risk:v.risk ?? ''});
        notice = `已带入${v.asof || ''} ${v.method || '本股'}计划，按 ${d.day} 行情试算。请核对压力价和现金。`;
      }
      if (action.startsWith('remove:')) s.rows.splice(+action.split(':')[1], 1);
      if (added) {
        const px = effective.by[code].entry;
        s.rows.push(action === 'lot' ? {type:'lot', code, price:(!mode && d.holdings?.[code]?.cost) || px, date:d.day} :
          {type:action, code, price:px, qty:t.qty || '', done:0});
        if (action !== 'lot') t.qty = '0';
      }
      store();
    }
    form();
    if (added) {
      const list = root.querySelector('#sz-rows');
      list.open = true;
      list.querySelector(`[data-scope="${s.rows.length-1}"][data-key="qty"]`).focus();
    }
  });
  document.addEventListener('desk:ledger', () => {
    latest = null;
    if (previous) restore();
    if (!manual) loadAccount(d.account?.());
    notice = manual ? '账本已变更，当前仍为独立草稿。' : ledger ? '账本已更新。已重取现金、峰值和持仓，原副本的临时委托已清除。' : '未取得账本，当前仅展示草稿假设。';
    form();
  });
  document.addEventListener('desk:stock', () => {
    if (previous) restore();
    code = d.code;
    notice = '';
    form();
  });
  document.addEventListener('desk:view', e => {
    if (e.detail === 'risk') resumeRisk();
    else if (previous) { restore(); notice = ''; }
  });
  function resumeRisk() {
    if (document.hidden) return;
    if (!manual && !previous && d.latestTrial) {
      try {
        const next = d.latestTrial();
        const savedDraft = JSON.parse(localStorage.getItem('ashare.decision.v1.sizing') ?? 'null') ?? blank();
        if (!Array.isArray(savedDraft.rows) || !savedDraft.by) throw Error('仓位草稿格式待核');
        const changedDraft = JSON.stringify(savedDraft)!==JSON.stringify(draft);
        if (changedDraft || JSON.stringify(next.account)!==JSON.stringify(ledger)) {
          if (changedDraft) { draft = savedDraft; ledger = null; }
          loadAccount(next.account);
          notice = ledger ? '已重取账本现金、持仓和待卖，副本内的临时委托已清除。' : '';
        }
        if (!ledger) notice = '未取得账本，当前仅展示草稿假设。';
        latest = next;
      } catch {
        latest = {conflicts:['未能核对最新账本、计划或草稿']};
      }
    }
    form();
  }
  window.addEventListener?.('pageshow', e=>{ if (e.persisted && d.view==='risk') resumeRisk(); });
  document.addEventListener('visibilitychange',()=>{ if (d.view==='risk') resumeRisk(); });
  window.addEventListener?.('storage',e=>{
    if (d.view==='risk' && (!e.key || ['journal','plans','sizing'].some(k=>e.key==='ashare.decision.v1.'+k))) resumeRisk();
  });
  form();
})();
