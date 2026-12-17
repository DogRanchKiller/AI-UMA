function journalCore(D) {
  const key = 'journal', types = ['入金', '买入', '卖出', '出金', '红利', '红利税', '收盘', '基准', '对账', '未成交', '待卖'];
  const trade = t => t === '买入' || t === '卖出';
  const fund = t => t === '入金' || t === '出金';
  const income = t => t === '红利' || t === '红利税';
  const stock = t => !fund(t) && t !== '基准';
  const dated = D.bookDates || D.dates || [];
  const fail = message => { throw new Error(message); };
  const cents = v => Math.round(v * 100);
  const yuan = v => v == null ? '—' : (v / 100).toFixed(2);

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
    const cycles = [], active = new Map();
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
              const buyFee = Math.round(lot.fee * n / lot.qty), sellFee = Math.round(cost * n / left);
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
          if (!before) {
            const cycle = {code, date, events:[]};
            active.set(code, cycle);
            cycles.push(cycle);
          }
          const after = shares.get(code), cycle = active.get(code);
          cycle.events.push({i, before, after});
          cycle.qty = after;
          if (!after) active.delete(code);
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
      marks:Object.fromEntries(open.filter(l => l.mark != null).map(l => [l.code, l.mark / 100])),
      peak: peak == null ? null : Math.round(peak) / 100, pending:Object.fromEntries([...pending].filter(([,qty]) => qty)),
      positions: open.map(l => ({code: l.code, date: l.date, qty: l.qty, price: l.price / 100, fee: l.fee / 100}))} : null;
    return {account, history, last, balances, pending, checks, open, sales, cycles, contributions, index, benchmark, gap,
      net, fees, dividends, tax, realized, worst: nav == null ? null : worst};
  }

  return {key, types, trade, fund, income, stock, dated, fail, cents, yuan, normalize, replay};
}
