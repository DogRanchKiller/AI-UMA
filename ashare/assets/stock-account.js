// 个股页只读决策账本。投入上限与最大损失分开，草稿中的委托不视为真实成交。
function stockAccount(data, code, read, copy, now = new Date()) {
  const {day, bookDates, stocks, prices} = data, D = window.desk;
  const {today,stale} = D.trialClock(data,now), q = stocks[code];
  const result = {stale, entry:q.close, drop:10, batch:1, notes:[], holding:'', blocked:''};
  const plans = copy ? [] : read('plans', []);
  if (!Array.isArray(plans)) throw Error('研究计划格式待核');
  const latest = new Map();
  for (const p of plans) if (p?.code === code) latest.set(p.method,p);
  const active = [...latest.values()].filter(p=>!['已失效','已结束'].includes(p.state));
  const one = active.length===1 ? active[0] : null;
  const plan = !stale && one?.day===day && !one.imported && one.asof>=day && one.asof<=today && one.due>today ? one : null;
  if (Number.isFinite(plan?.entry) && plan.entry>0) {
    result.entry = plan.entry;
    result.notes.push(`采用 ${plan.asof} 保存的${plan.method}计划价，触发条件另核`);
  } else result.notes.push(active.length>1 ? '本股有多种计划，按收盘价对照' : '按收盘价对照');
  if (plan?.exit>0 && plan.exit<result.entry) result.drop = Math.max(10,Math.ceil((result.entry-plan.exit)*10000/result.entry)/100);
  let book = D.trialBook?.();
  if (D.ledgerError) throw Error('流水无法核算');
  if (!book) {
    const rows = copy ?? read('journal', []);
    if (!Array.isArray(rows)) throw Error('账本格式待核');
    if (!rows.length) {
      result.blocked = '未读到账本';
      return result;
    }
    if (rows.some(r=>['买入','卖出'].includes(r?.type) && !bookDates.includes(r.date))) throw Error('成交日超出可核交易日');
    D.day = day;
    D.read = () => plans;
    const quotes = Object.create(null);
    for (const row of rows) if (row?.code) {
      const c = String(row.code).trim().toLowerCase().replace(/^([06]\d{5})$/,s=>(s[0]==='6'?'sh':'sz')+s);
      if (stocks[c]) quotes[c] = {close:stocks[c].close,rawCents:prices?.[c]};
    }
    book = D.reviewBook(rows, day, bookDates, quotes);
  }
  const issues = D.bookIssues(book,stocks,bookDates[0]);
  if (!book.account || book.checks.some(c=>c.money || c.qty) || D.markConflict(book,stocks)) throw Error(issues.join('，'));
  const {last, open} = book;
  if (!(last.equity>0)) throw Error('净值待核');
  let value=0, qty=0, cost=0, locked=0, risk=0, used=0, extraRisk=0;
  const held = new Map();
  for (const l of open) {
    held.set(l.code,(held.get(l.code)||0)+l.qty);
    if (l.code!==code) continue;
    qty += l.qty;
    cost += l.price*l.qty+l.fee;
    value += l.mark*l.qty;
    if (l.date===day) locked += l.qty;
  }
  for (const [c,n] of held) {
    const price = Math.round(stocks[c].close*100);
    const stress = Math.max(1,Math.min(Math.round(price*.9),c===code && plan?.exit>0 ? Math.round(plan.exit*100) : price));
    const loss = (price-stress)*n+tradeFee(stress*n,true);
    used += loss;
    if (c===code) {
      risk=loss;
      const base = Math.max(1,Math.round(price*.9));
      extraRisk = loss - ((price-base)*n+tradeFee(base*n,true));
    }
  }
  const pending = book.pending.get(code)||0;
  result.holding = qty ? `${qty} 股 · 当日买入 ${locked} 股 · 待卖 ${pending} 股 · 剩余可卖 ${qty-locked-pending} 股` : '账本中未持有本股';
  if (qty) Object.assign(result,{cost:cost/qty/100,weight:100*value/last.equity});
  result.notes.push(`${copy?'临时副本':'本机账本'}净值 ${(last.equity/100).toFixed(2)} 元，原仓按跌 10% 或本股更低失效价计入风险 ${(used/100).toFixed(2)} 元`);
  result.qty=qty;
  const draft = copy ? null : read('sizing',null);
  if (stale) result.blocked='行情日期待更新，暂停个人额度试算';
  else if (issues.length) result.blocked=issues.join('，');
  else if (plan?.exit>=result.entry || (qty && plan?.exit>=q.close)) result.blocked='计划失效价已达到或超过参考价，待核';
  else if (pending) result.blocked='本股有待卖股份';
  else if (draft && draft.day!==day) result.blocked='仓位草稿日期与行情不符，去决策页核对预留和委托';
  else if (draft && (draft.paused || draft.by?.[code]?.blocked || !Array.isArray(draft.rows) || draft.rows.some(r=>r.type!=='lot'))) result.blocked='仓位草稿有暂停标记或委托，去决策页核对';
  if (result.blocked) return result;
  const keep = Number(draft?.keep || 0);
  if (!(keep>=0 && Number.isFinite(keep))) throw Error('保留现金待核');
  const cash = Math.max(0,last.cash-Math.round(keep*100));
  const limits = [50,150,200].map(bp=>Math.floor(last.equity*bp/10000));
  const budget = Math.min(limits[0],limits[1]-risk,limits[2]-used,Number.isFinite(plan?.risk)?Math.round(plan.risk*100)-risk:Infinity);
  const weight = draft?.weight;
  if (weight!=null && !(weight>=0 && weight<=100)) throw Error('单股权重待核');
  const cap = weight==null || weight==='' ? cash : Math.min(cash,Math.floor(last.equity*weight/100)-value);
  Object.assign(result,{cash:cash/100,cap:Math.max(0,cap)/100,budget:Math.max(0,budget)/100});
  // 合并多股时原仓只占用一次，每只更低的计划失效价另补差额。金额为分。
  result.portfolio = {cash, keep:Math.round(keep*100), limit:limits[2], used:used-extraRisk, extraRisk};
  result.notes.push(`按单笔 0.5%、单股 1.5%、组合 2% 取剩余额度的最小值${keep?`，另留现金 ${keep} 元`:''}。未核委托另计`);
  return result;
}

function supplementalMark(report, code, qty) {
  const px = report?.prices[code];
  if (!px) return '';
  const amount = Math.round(px*100);
  const estimate = qty ? `原 ${qty} 股若未变，市值 ${(qty*amount/100).toFixed(2)} 元` : `一手含买费 ${(amount+tradeFee(amount*100)/100).toFixed(2)} 元`;
  const caveat = report.changed.includes(code) ? '昨收参考价有变，权益事项待核' : '未计后续交易';
  return `${report.day} 事后补取收盘 ${px.toFixed(2)} 元。${estimate}。${caveat}。`;
}
