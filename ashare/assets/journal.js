(() => {
  'use strict';
  const D = window.desk, root = document.getElementById('journal'), esc = D.esc;
  const key = 'journal', types = ['入金', '买入', '卖出', '出金', '红利', '红利税', '收盘', '基准', '对账', '未成交', '待卖'];
  const trade = t => t === '买入' || t === '卖出';
  const fund = t => t === '入金' || t === '出金';
  const income = t => t === '红利' || t === '红利税';
  const stock = t => !fund(t) && t !== '基准';
  const dated = D.bookDates || D.dates || [];
  const fail = message => { throw new Error(message); };
  const cents = v => Math.round(v * 100);
  const yuan = v => v == null ? '—' : (v / 100).toFixed(2);
  const ratio = v => v == null ? '—' : (v * 100).toFixed(2) + '%';
  const delta = v => v == null ? '—' : `<span class="${v > 0 ? 'up' : v < 0 ? 'down' : ''}">${v > 0 ? '+' : ''}${yuan(v)}</span>`;
  const name = code => esc([D.stocks[code]?.name, code].filter(Boolean).join(' '));

  // 备份、手填和本地存储共用一种格式：元、股。内部金额只按分加减。
  function normalize(rows) {
    if (!Array.isArray(rows)) fail('需要 JSON 数组，每行一条记录。');
    const plans = D.read('plans', []);
    const byId = new Map(Array.isArray(plans) ? plans.filter(p => p?.id).map(p => [p.id,p]) : []);
    return rows.map((r, i) => {
      const bad = msg => fail(`第 ${i + 1} 条：${msg}`);
      if (!r || !types.includes(r.type)) bad('记录类型不认识。');
      const {type, date} = r;
      if (typeof date !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(date) || !Number.isFinite(Date.parse(date)) ||
          new Date(date).toISOString().slice(0, 10) !== date || date > D.day) bad(`日期请填 YYYY-MM-DD，不能晚于 ${D.day}。`);
      if (trade(type) && ([0, 6].includes(new Date(date).getUTCDay()) ||
          (date >= dated[0] && date <= dated.at(-1) && !dated.includes(date)))) bad('成交日期不在已知交易日内。');
      const out = {date, type};
      function number(field, label, min, decimals = 2) {
        const v = String(r[field] ?? '').trim();
        if (!/^\d+(\.\d+)?$/.test(v) || (v.split('.')[1] || '').length > decimals || +v < min || +v > 1e10)
          bad(`${label}需填${min ? '正数' : '非负数'}，${decimals ? `最多 ${decimals} 位小数` : '只填整数'}。`);
        out[field] = +v;
      }
      if (stock(type)) {
        let c = String(r.code ?? '').trim().toLowerCase();
        if (/^\d{6}$/.test(c)) c = (c[0] === '6' ? 'sh' : 'sz') + c;
        if (!/^(sh60[0135]|sz00[0-3])\d{3}$/.test(c)) bad('请填沪深主板股票代码，保留前导零。');
        out.code = c;
      }
      if (trade(type) || type === '待卖' || type === '对账') number('qty', '股数', trade(type) ? 1 : 0, 0);
      if (trade(type) || type === '收盘') number('price', '单价', 0.01);
      if (trade(type)) {
        number('fee', '交割单实际税费，确为零时填 0，', 0);
        if (r.ref != null && r.ref !== '') number('ref', '计划价', 0.01);
      }
      if (fund(type) || income(type) || type === '对账') number('amount', '金额', type === '对账' ? 0 : 0.01);
      if (type === '基准') {
        number('level', '基准点位', 0.000001, 6);
        out.index = String(r.index ?? '').trim();
        if (!out.index) bad('请写明同一全收益基准名称。');
      }
      if (type === '买入' || income(type) || type === '未成交') {
        out.method = String(r.method || '').trim();
        out.plan = String(r.plan ?? '').trim();
        const plan = byId.get(out.plan);
        if (plan && (plan.asof > date || plan.code !== out.code)) bad('研究计划保存日晚于流水日期或股票不符，请核对计划编号。');
      }
      out.note = String(r.note ?? '').trim();
      return out;
    });
  }

  function replay(rows, end, dates, quotes) {
    const days = new Map(), levels = new Map(), marks = new Map(), pending = new Map();
    let index = '', cash = 0, net = 0, realized = 0, fees = 0, dividends = 0, tax = 0, started = false;
    const lots = [], sales = [], history = [], contributions = [], checks = [], flows = [], shares = new Map();
    const balances = [], first = rows.reduce((d, r) => d < r.date ? d : r.date, end);
    const dateIndex = new Map(dates.map((d, i) => [d, i]));
    for (const date of [...dates, end]) if (date >= first && date <= end) days.set(date, []);
    rows.forEach((r, i) => {
      if (!days.has(r.date)) days.set(r.date, []);
      days.get(r.date).push({...r, i});
      if (r.type === '基准') {
        if (index && index !== r.index) fail('同一本账请使用同一个全收益基准。');
        if (levels.has(r.date)) fail(`${r.date} 基准重复，请修改原记录。`);
        index = r.index;
        levels.set(r.date, r.level);
      }
    });
    let previous = 0, nav = 1, high = 1, worst = 0, last;
    for (const date of [...days.keys()].sort()) {
      const entries = days.get(date), opening = cash;
      let added = 0, taken = 0, bought = 0, sold = 0, paid = 0, payout = 0;
      marks.clear();
      for (const r of entries) {
        const {code, qty, type, i} = r, amount = cents(r.amount), fee = cents(r.fee), price = cents(r.price);
        const bad = message => fail(`第 ${i + 1} 条 · ${date} ${type}：${message}`);
        const before = shares.get(code) || 0;
        if (fund(type)) {
          const flow = type === '入金' ? amount : -amount;
          if (flow > 0) added += amount; else taken += amount;
          started = true;
          net += flow;
          cash += flow;
        } else if (trade(type)) {
          const gross = price * qty;
          if (!Number.isSafeInteger(gross)) bad('成交金额过大。');
          paid += fee;
          fees += fee;
          cash -= fee;
          if (type === '买入') {
            cash -= gross;
            bought += gross;
            shares.set(code, before + qty);
            lots.push({...r, price, fee});
          } else {
            let left = qty, cost = fee;
            for (const lot of lots) {
              if (!left) break;
              if (lot.code !== code || !lot.qty || lot.date >= date) continue;
              // 逐次分摊，最后一份接收余分，拆卖前后两端费用都守恒。
              const n = Math.min(left, lot.qty);
              const buyFee = Math.round(lot.fee * (n / lot.qty)), sellFee = Math.round(cost * (n / left));
              const profit = (price - lot.price) * n - buyFee - sellFee;
              realized += profit;
              sales.push({buy: lot.i, sell: i, qty: n, buyFee, sellFee, profit});
              contributions.push({source: lot, profit, fees: buyFee + sellFee, qty: 0});
              lot.qty -= n;
              lot.fee -= buyFee;
              left -= n;
              cost -= sellFee;
            }
            if (left) bad(`T+1 可卖不足，仅有 ${qty - left} 股；请核对买入日期和缺失批次。`);
            cash += gross;
            sold += gross;
            shares.set(code, before - qty);
            if (pending.has(code)) pending.set(code, Math.max(0, pending.get(code) - qty));
          }
        } else if (income(type)) {
          if (!shares.has(code)) bad('缺这只股票的买入记录。');
          const value = type === '红利' ? amount : -amount;
          if (value > 0) dividends += amount; else tax += amount;
          cash += value;
          payout += value;
          contributions.push({source: r, dividend: value});
        } else if (type === '收盘') {
          if (marks.has(code)) bad('同股同日已有收盘价，请修改原记录。');
          marks.set(code, price);
        } else if (type === '待卖') {
          const locked = lots.reduce((n,l) => n + (l.code === code && l.date === date ? l.qty : 0), 0);
          if (qty > before - locked) bad('待卖股数超过 T+1 可卖持仓。');
          pending.set(code, qty);
        }
        if (!Number.isSafeInteger(cash)) bad('金额超过精确记账范围。');
        if (cash < 0) bad('现金不足，请核对入金、费用及同日先后顺序。');
        balances[i] = cash;
      }
      if (cash !== opening + added - taken - bought + sold - paid + payout) fail(`${date} 现金不守恒。`);
      for (const r of entries.filter(r => r.type === '对账')) {
        checks.push({i: r.i, money: cash - cents(r.amount), qty: (shares.get(r.code) || 0) - r.qty});
      }
      if (!started) continue;
      if (added || taken) flows.push({date, amount: added - taken});
      const held = [], missing = [], batch = new Map();
      let market = 0, basis = 0;
      for (const l of lots) {
        batch.set(l.code, (batch.get(l.code) || 0) + l.qty);
        basis += l.price * l.qty + l.fee;
      }
      for (const [code, qty] of shares) {
        if (batch.get(code) !== qty) fail(`${date} ${code} 股数不守恒。`);
        if (!qty) continue;
        const close = date === end ? cents(quotes[code]?.close) : quotes[code]?.rawCents?.[dateIndex.get(date)];
        if (!marks.has(code) && Number.isFinite(close) && close > 0) marks.set(code, close);
        const mark = marks.get(code);
        if (mark == null) missing.push(code); else market += mark * qty;
        held.push(`${code} × ${qty} @ ${yuan(mark)}`);
      }
      const equity = missing.length ? null : cash + market;
      if (equity != null && equity - net !== realized + dividends - tax + market - basis) fail(`${date} 资产与损益不符。`);
      // 日初入金、日末出金。缺日结不穿越缺口拼出回撤。
      if (equity == null || nav == null || (!previous && !added && equity + taken)) nav = null;
      else if (previous + added) nav *= (equity + taken) / (previous + added);
      if (nav != null) high = Math.max(high, nav);
      const drawdown = nav == null ? null : nav / high - 1;
      if (drawdown != null) worst = Math.min(worst, drawdown);
      previous = equity;
      last = {date, opening, added, taken, bought, sold, paid, payout, cash, held, missing, equity, nav, drawdown};
      history.push(last);
    }
    const open = lots.filter(l => l.qty);
    for (const l of open) {
      const mark = marks.get(l.code);
      l.mark = mark;
      l.floating = mark == null ? null : (mark - l.price) * l.qty - l.fee;
      contributions.push({source: l, floating: l.floating, qty: l.qty, fees: l.fee});
    }
    let units = 0, gap = '';
    for (const f of flows) {
      if (!levels.has(f.date)) { gap = `缺 ${f.date} 出入金日点位`; break; }
      units += f.amount / levels.get(f.date);
      if (units < -1e-8) { gap = `${f.date} 基准余额不足以同步出金`; break; }
    }
    if (!gap && !levels.has(end)) gap = `缺 ${end} 期末点位`;
    const benchmark = gap || !started ? null : Math.round(units * levels.get(end));
    const equity = last?.equity ?? null, peak = nav && equity ? equity * high / nav : null;
    const account = started ? {cash: cash / 100, equity: equity == null ? null : equity / 100,
      peak: peak == null ? null : Math.round(peak) / 100, pending:Object.fromEntries([...pending].filter(([,qty]) => qty)),
      positions: open.map(l => ({code: l.code, date: l.date, qty: l.qty, price: l.price / 100, fee: l.fee / 100}))} : null;
    return {account, history, last, balances, pending, checks, open, sales, contributions, index, benchmark, gap,
      net, fees, dividends, tax, realized, worst: nav == null ? null : worst};
  }

  const table = (titles, data) => `<div class="tbl"><table><thead><tr>${titles.map(h => `<th scope="col">${h}</th>`).join('')}</tr></thead>
    <tbody>${data.map(items => `<tr>${items.map(v => `<td>${v}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  const metrics = pairs => `<div class="metrics">${pairs.map(([k, v]) => `<div><span>${k}</span><b>${v}</b></div>`).join('')}</div>`;
  const details = (title, content, open = false) => `<details${open ? ' open' : ''}><summary>${title}</summary>${content}</details>`;
  const note = text => `<p class="note">${text}</p>`;
  const button = (label, action, value = '', primary = false) => `<button type="button" class="more${primary ? ' pri' : ''}" data-journal="${action}" value="${value}">${label}</button>`;
  const select = (label, field, values, chosen) => `<label>${label}<select name="${field}">${values.map(([v, text]) =>
    `<option value="${esc(v)}"${v === chosen ? ' selected' : ''}>${esc(text)}</option>`).join('')}</select></label>`;
  const input = (label, field, value = '', attrs = '') => `<label>${label}<input name="${field}" value="${esc(value)}" ${attrs}></label>`;
  const sample = [
    {date:'2026-12-09', type:'入金', amount:20000},
    {date:'2026-12-09', type:'买入', code:'sh600009', price:20.30, qty:200, fee:5.04, ref:20, method:'波段趋势', plan:'假设 A'},
    {date:'2026-12-09', type:'收盘', code:'sh600009', price:20.5},
    {date:'2026-12-10', type:'卖出', code:'sh600009', price:22, qty:100, fee:6.12, ref:22},
    {date:'2026-12-10', type:'收盘', code:'sh600009', price:21},
    {date:'2026-12-11', type:'卖出', code:'sh600009', price:19, qty:100, fee:5.97, ref:19.2},
    {date:'2026-12-09', type:'基准', index:'假设全收益', level:100},
    {date:'2026-12-11', type:'基准', index:'假设全收益', level:101}
  ];

  function attribution(book, rows) {
    const parts = book.contributions;
    function group(title, identify) {
      const groups = new Map();
      for (const p of parts) {
        const id = identify(p.source);
        if (!groups.has(id)) groups.set(id, {qty:0, profit:0, floating:0, fees:0, dividend:0});
        const g = groups.get(id);
        g.qty += p.qty || 0;
        g.profit += p.profit || 0;
        g.fees += p.fees || 0;
        g.dividend += p.dividend || 0;
        if (p.floating === null) g.floating = null;
        else if (g.floating != null) g.floating += p.floating || 0;
      }
      return table([title, '含费损益', '已平仓', '浮动', '净红利', '已计交易费', '余股'], [...groups].map(([id, g]) =>
        [esc(id), delta(g.floating == null ? null : g.profit + g.floating + g.dividend), delta(g.profit), delta(g.floating), delta(g.dividend), yuan(g.fees), g.qty]));
    }
    let slip = 0, count = 0;
    const fills = [];
    rows.forEach((r, i) => {
      if (!trade(r.type)) return;
      const amount = r.ref == null ? null : (cents(r.price) - cents(r.ref)) * r.qty * (r.type === '买入' ? 1 : -1);
      if (amount != null) { slip += amount; count++; }
      fills.push([i + 1, r.date, r.code, r.type, r.qty, yuan(cents(r.price)), r.ref == null ? '未填' : yuan(cents(r.ref)), yuan(amount), esc(r.note)]);
    });
    const matched = book.sales.map(s => {
      const b = rows[s.buy], r = rows[s.sell];
      const planned = b.ref && r.ref ? (cents(r.ref) - cents(b.ref)) * s.qty - s.buyFee - s.sellFee : null;
      return [b.code, `#${s.buy+1} → #${s.sell+1}`, esc(b.plan || '未关联'), s.qty, yuan(s.buyFee), yuan(s.sellFee), delta(s.profit), delta(planned),
        delta(planned == null ? null : s.profit - planned)];
    });
    return `<h3>收益从哪里来</h3>${group('按方法', r => r.method || '未分类')}
      ${details('按股票和计划核对', group('按股票', r => r.code) + group('股票 · 计划', r => `${r.code} · ${r.plan || '未关联'}`) +
        note('三种分组分别合计，不能相加。平仓沿用买入批次；红利和补税按所填方法、计划归类。'))}
      ${details(`成交滑点 · 可比 ${count}/${fills.length} 笔`,
        note(`可比部分多付或少收 ${count ? yuan(slip) + ' 元' : '—'}（正数吃亏，负数改善）。按实际股数，费用不变；已反映在成交价中，不再扣一次。`) +
        table(['编号','日期','代码','方向','股数','实际价','计划价','滑点成本','原因'], fills) +
        (matched.length ? '<h3>逐批平仓</h3>' + table(['代码','买 → 卖','计划','股数','买费','卖费','实际净赚','同股数按计划价','实际减计划'], matched) : note('尚无平仓批次。')))}
      ${details('与同额出入金的基准比较', note(`${esc(book.index || '未填全收益基准')} · ${book.gap || '点位齐全'}。按出入金当日点位折算份额，期末按同一基准估值，不计基准交易费。`) +
        metrics([['基准期末',yuan(book.benchmark)], ['基准损益',delta(book.benchmark == null ? null : book.benchmark - book.net)],
          ['账户减基准',delta(book.benchmark == null || book.last?.equity == null ? null : book.last.equity - book.benchmark)]]) +
        note('请在“基准”逐日填同一全收益指数的出入金日和期末点位。差额包含仓位和时点差异，不能单独解释为选股能力。'))}`;
  }

  function overview(book, rows) {
    if (!book.account) return '<p>还没有资金记录。先填第一笔入金，再照交割单依次记成交。</p>' + note('没有实际成交时，不能判断你的交易收益。');
    const x = book.last, gaps = book.history.filter(h => h.missing.length);
    const failed = book.checks.filter(c => c.money || c.qty);
    const total = x.equity == null ? null : x.equity - book.net;
    const float = total == null ? null : total - book.realized - book.dividends + book.tax;
    const today = book.open.map(l => [name(l.code), `#${l.i + 1} · ${l.date}`, l.qty, l.date < x.date ? l.qty : 0,
      yuan(l.price), yuan(l.fee), yuan(l.mark), delta(l.floating), esc(l.method || '未分类'), esc(l.plan || '未关联')]);
    const pending = [...book.pending].filter(([, n]) => n).map(([code, n]) => `${code} ${n} 股`).join('、');
    return metrics([['总资产 · 元', yuan(x.equity)], ['现金', yuan(x.cash)], ['累计损益', delta(total)], ['当前回撤',ratio(x.drawdown)]]) +
      (gaps.length ? note(`缺收盘价 ${gaps.length} 天：${gaps[0].date} ${gaps[0].missing.join('、')} 等。请补原始收盘价；缺价日不估值，后续净值、回撤待核。`) : '') +
      (failed.length ? note(`有 ${failed.length} 条券商对账不符，请展开日结核查缺失或错记的流水。`) :
        note(book.checks.length ? `已填的 ${book.checks.length} 条现金和个股余额相符。` : '尚未与券商核对。用“对账”填日末现金和个股股数，可查差额。')) +
      (today.length ? `<h3>持仓批次</h3>${table(['股票','买入日','余股','T+1 可卖','买价','余买费','收盘','浮动损益','方法','计划'],today)}
        ${note('按先买先卖，今日新增不可卖。实际成交可分笔、有零股；可卖未扣冻结或停牌。' + (pending ? `待卖：${pending}，未成交不释放仓位。` : ''))}` : '') +
      details('日结与现金核对', metrics([['净入金', yuan(book.net)], ['已平仓净赚', delta(book.realized)], ['持仓浮动', delta(float)],
        ['交易税费已计', yuan(book.fees)], ['红利', yuan(book.dividends)], ['红利税', yuan(book.tax)], ['时间加权收益',ratio(x.nav == null ? null : x.nav - 1)], ['最大回撤',ratio(book.worst)]]) +
        (book.checks.length ? table(['日期','股票','现金差','股数差'],book.checks.map(c => [rows[c.i].date, rows[c.i].code, delta(c.money), c.qty])) + note('差额 = 账本 − 券商日末余额。') : '') +
        table(['日期','现金','持仓 × 股数 @ 原价','总资产','净值','回撤','期初现金','入金','出金','买额','卖额','交易税费','净红利'],
          book.history.slice().reverse().map(h => [h.date, yuan(h.cash), h.held.join('<br>') || '空仓', yuan(h.equity), h.nav?.toFixed(5) ?? '—', ratio(h.drawdown),
            ...[h.opening,h.added,h.taken,h.bought,h.sold,h.paid,h.payout].map(yuan)])) +
        note(`逐日核对期初现金＋入金−出金−买额＋卖额−交易税费＋净红利，以及逐股余额。按日初入金、日末出金连乘净值，从净值高点算回撤。本机未复权日线自 ${dated[0]} 起，手填收盘优先。仅覆盖本页交易日和有记录的日期，漏日可能低估回撤。`), failed.length > 0) +
      (book.contributions.length ? attribution(book, rows) : note('还没有实际成交，无法评价方法。'));
  }

  let rows, book, undo, editing = -1, demo = false, loadError = '';
  const $ = id => root.querySelector('#journal-' + id);
  const calculate = list => replay(list, D.day, dated, D.stocks);
  const original = D.read(key, []);
  try {
    rows = normalize(original);
    book = calculate(rows);
  } catch (error) { loadError = error.message; }
  D.account = () => book?.account ? {...book.account, pending:{...book.account.pending}, positions:book.account.positions.map(p => ({...p}))} : null;
  function message(text) {
    $('message').textContent = text;
    $('message').scrollIntoView({block:'nearest'});
  }
  function commit(list, text, reverting = false, importing = false) {
    const next = normalize(list), result = calculate(next);
    if (importing && !window.confirm(`用 ${next.length} 条流水替换本机 ${rows.length} 条记录？`)) return;
    if (!D.save(key, next)) fail('未保存，原账本仍保留。请检查浏览器存储。');
    undo = reverting ? null : rows;
    rows = next;
    book = result;
    editing = -1;
    render();
    message(text);
  }
  function editor(r) {
    const t = r.type, fields = [];
    const num = (label, field, attrs = 'required') => input(label, field, r[field], `inputmode="${field === 'qty' ? 'numeric' : 'decimal'}" ${attrs}`);
    if (stock(t)) fields.push(input('主板代码', 'code', r.code ?? D.code, 'required placeholder="600009"'));
    if (trade(t) || t === '对账' || t === '待卖') fields.push(num(t === '对账' ? '券商日末持股' : t === '待卖' ? '待卖余股 · 0 取消' : '成交股数', 'qty'));
    if (trade(t) || t === '收盘') fields.push(num(t === '收盘' ? '未复权收盘价' : '成交单价', 'price'));
    if (trade(t)) fields.push(num('实际交易税费合计 · 元', 'fee'), num('计划单价 · 可选', 'ref', ''));
    if (fund(t) || income(t) || t === '对账') fields.push(num(t === '对账' ? '券商日末现金 · 元' : '发生金额 · 元', 'amount'));
    if (t === '基准') fields.push(input('全收益基准名称','index',r.index ?? book.index,'required'), num('当日点位','level'));
    if (t === '买入' || income(t) || t === '未成交') {
      const options = new Set([...D.methods, r.method].filter(Boolean));
      fields.push(select('投资方法','method',[['','未分类'], ...[...options].map(v => [v,v])],r.method),
        input('计划编号 · 可选','plan',r.plan));
      const plans = D.read('plans', []);
      const links = Array.isArray(plans) ? plans.flatMap((p, i) => p?.code && p.id && p.asof <= D.day
        ? [[String(i), `${p.code} · ${p.method} · ${p.asof} ${p.reason || p.id}`]] : []) : [];
      if (links.length) fields.push(select('从已有计划填入','linked', [['','手填'], ...links],''));
    }
    const tips = trade(t) ? '分笔照填实际成交，交易税费含佣金、过户费和印花税；确实免收填 0。计划价请用成交前的预案。' :
      income(t) ? '税前红利和补扣红利税分开记，金额均填正数。只记税后到账时不要重复扣税。' :
      t === '待卖' ? '填这只股票当前合计待卖股数，后续成交自动冲减。' :
      t === '未成交' ? '只留原因，不改现金和持仓。' : t === '收盘' ? '手填价优先于相同交易日的未复权收盘，其他日期不沿用。' :
      t === '对账' ? '同日全部流水处理后再比，不修改账本。' : '';
    $('editor').innerHTML = `<div class="fields">${select('类型','type',types.map(v => [v,v]),t)}
      ${input('实际日期','date',r.date,`type="date" max="${D.day}" required`)}${fields.join('')}
      ${input('原因或凭据 · 可选','note',r.note)}</div>${tips ? note(tips) : ''}
      <div class="actions"><button class="more pri" type="submit">${editing < 0 ? '记入本机账本' : `保存第 ${editing + 1} 条`}</button>
      ${editing < 0 ? '' : button('取消修改','cancel')}${undo ? button('撤销上次更改','undo') : ''}</div>`;
  }
  function download() {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([JSON.stringify(loadError ? original : rows, null, 2)], {type:'application/json'}));
    a.download = `本机账本-${D.day}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  function render() {
    if (demo) {
      root.innerHTML = `<h2>假设示例 · 仅演算</h2><div class="actions">${button('返回本机账本','demo','',true)}</div>
        ${note('假设 2 万本金，按 20.30 元买 200 股，分两次卖完。数据仅在示例中显示。')}
        ${overview(replay(sample, '2026-12-11', [], {}), sample)}`;
      return;
    }
    root.innerHTML = `${D.simAttribution?.() || ''}<h2>我的账本 <small>截至 ${D.day}</small></h2>${note('仅存当前浏览器，不上传、不下单。换设备或清理前请导出备份。')}
      <div id="journal-message" role="status" class="note">${esc(loadError)}</div>`;
    if (loadError) {
      root.insertAdjacentHTML('beforeend', note('本地记录未能重放。请先导出原始数据，核对页面日期和记录。') + button('导出原始数据','export'));
      root.querySelector('[data-journal="export"]').onclick = download;
      return;
    }
    const ledger = rows.map((r, i) => [i + 1,r.date,r.type,r.code || '—',r.qty ?? '—',r.price ?? r.level ?? '—',
      r.amount ?? '—',r.fee ?? '—',yuan(book.balances[i]),esc(r.index || r.method || ''),esc(r.plan),esc(r.note),
      button('修改','edit',i) + ' ' + button('撤回','remove',i)]).reverse();
    const freeze = [...new Map(book.open.filter(l => l.mark && !rows.some(r => r.type === '收盘' && r.date === D.day && r.code === l.code))
      .map(l => [l.code, {type:'收盘', code:l.code, date:D.day, price:l.mark / 100, note:'当日页面收盘'}])).values()];
    root.insertAdjacentHTML('beforeend', `<div id="journal-summary">${overview(book, rows)}</div>
      <h3>记录流水</h3><form id="journal-editor" class="panel pad" method="dialog" autocomplete="off"></form>
      <div class="actions">${freeze.length ? button(`保存 ${freeze.length} 只今日收盘价`,'freeze') : ''}${button('查看假设示例','demo')}
        ${rows.length ? button('导出 JSON','export') : ''}</div>
      ${rows.length ? details(`全部记录 · ${rows.length} 条`, note('同日按编号从小到大重放。修改或撤回后，所有后续记录重新核算。') +
        table(['编号','日期','类型','股票','股数','单价 / 点位','金额','税费','当笔后现金','方法 / 基准','计划','备注','操作'],ledger),true) : ''}
      ${details('导入交割数据或恢复备份',note('选择 UTF-8 JSON 文件或粘贴数组，按日期、同日按数组顺序重放。整本替换，先导出旧账；金额填元。') +
        '<div class="fields"><label>本机 JSON 文件<input type="file" id="journal-file" accept=".json,application/json"></label>' +
        '<label>流水数组<textarea id="journal-json" rows="4" placeholder="粘贴 JSON"></textarea></label></div>' +
        `<div class="actions">${button('校验并导入','import')}</div>` + note('必填 date（YYYY-MM-DD）、type。入金/出金填 amount；买入/卖出填 code、qty、price、fee，计划价 ref 可选；红利/红利税填 code、amount；收盘填 code、price；基准填 index、level。可用 method、plan、note 补方法、计划编号和备注。'))}
      ${note('只记普通主板实际流水，历史交易日历以本页覆盖为限。送转、配股等股数变动未自动处理，余额不符时请先核实。')}`);
    editor({type:book.account ? '买入' : '入金',date:D.day});
    const form = $('editor');
    form.onchange = e => {
      if (e.target.name === 'type') {
        const {date, type, code, note} = Object.fromEntries(new FormData(form));
        editor({date,type,code,note});
        form.elements.type.focus();
      } else if (e.target.name === 'linked' && e.target.value) {
        const p = D.read('plans', [])[+e.target.value];
        if (!p) return;
        const f = form.elements;
        f.code.value = p.code;
        f.method.value = p.method;
        f.plan.value = p.id;
        if (f.ref) f.ref.value = Number.isFinite(p.entry) && p.entry > 0 ? p.entry : '';
      }
    };
    form.onsubmit = e => {
      e.preventDefault();
      const next = rows.slice(), row = Object.fromEntries(new FormData(form));
      next[editing < 0 ? rows.length : editing] = row;
      try { commit(next, '已记入本机账本。'); } catch (error) { message(error.message); }
    };
    $('file').onchange = async e => {
      const file = e.target.files[0];
      if (!file) return;
      try { $('json').value = await file.text(); } catch { message('文件读取失败，请检查文件或粘贴 JSON。'); }
    };
    root.onclick = e => {
      const target = e.target.closest('[data-journal]');
      if (!target) return;
      const i = +target.value, action = target.dataset.journal;
      try {
        if (action === 'freeze') commit(rows.concat(freeze), '已保存今日收盘价。');
        if (action === 'demo') { demo = !demo; editing = -1; render(); root.scrollIntoView({block:'start'}); }
        if (action === 'undo') commit(undo, '已撤销上次更改。', true);
        if (action === 'edit' || action === 'cancel') {
          editing = action === 'edit' ? i : -1;
          editor(rows[editing] || {date:D.day, type:book.account ? '买入' : '入金'});
          form.elements.type.focus();
        }
        if (action === 'remove' && window.confirm(`撤回第 ${i + 1} 条 ${rows[i].date} ${rows[i].type}？`))
          commit(rows.filter((_, j) => i !== j), '已撤回，后续记录已重算。');
        if (action === 'import') {
          const data = JSON.parse($('json').value.trim());
          if (!Array.isArray(data) || !data.length) fail('需要包含流水的 JSON 数组。');
          commit(data,'已导入并重算。',false,true);
        }
        if (action === 'export') download();
      } catch (error) { message(error instanceof SyntaxError ? 'JSON 格式有误，原记录保留。' : error.message); }
    };
  }
  document.addEventListener('desk:stock', () => {
    if (!demo && editing < 0 && $('editor')?.elements.code) editor({type:$('editor').elements.type.value, date:D.day, code:D.code});
  });
  document.addEventListener('desk:view', e => {
    if (e.detail === 'journal' && !demo && !loadError && editing < 0 && $('editor')) {
      editor(Object.fromEntries(new FormData($('editor'))));
    }
  });
  render();
})();
