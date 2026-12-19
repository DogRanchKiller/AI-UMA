// cash 已反映全部成交和冻结。下方路径只比较本次换股的价值变化，不反推账户余额。
function studySwitch({cash, orders, events, qty, a, b}) {
  const cents = text => {
    const m = /^(\d+)(?:\.(\d{1,2}))?$/.exec(text);
    return m ? Number(m[1] + (m[2] || '').padEnd(2, '0')) : NaN;
  };
  const yuan = n => `${n < 0 ? '-' : ''}${Math.floor(Math.abs(n) / 100)}.${String(Math.abs(n) % 100).padStart(2, '0')} 元`;
  const balance = typeof cash === 'string' ? cents(cash.trim()) : NaN;
  if (!Number.isSafeInteger(balance)) return {error:'请填最新已确认可用现金，按元填写，最多两位小数。'};
  if (![qty, a, b, qty*a, b*100].every(Number.isSafeInteger) || qty < 0 || a <= 0 || b <= 0)
    return {error:'请核对换股前可卖的原股股数和两股参考价。'};
  if (typeof orders !== 'string' || typeof events !== 'string') return {error:'请核对委托和成交明细。'};

  const book = new Map(), lines = [];
  for (const [i, line] of orders.split(/\r\n?|\n/).entries()) {
    if (!line.trim()) continue;
    const fields = line.trim().split(/\s+/);
    const [id, side, shares, price, stage] = fields;
    const count = Number(shares), limit = cents(price);
    if (fields.length !== 5 || !['买','卖'].includes(side) || !/^\d+$/.test(shares) || count <= 0 ||
        limit <= 0 || !Number.isSafeInteger(count*limit))
      return {error:`委托第 ${i+1} 行请填代号、买或卖、正整数股数、正限价（元，最多两位小数）和状态。`};
    const prior = book.get(id);
    if (prior) {
      if (prior.side !== side || prior.count !== count || prior.limit !== limit || prior.stage !== stage)
        return {error:`委托 ${id} 的记录有冲突，请核对最新状态与原委托。`};
      lines.push(`委托 ${id} 重复，已去重。`);
    } else book.set(id, {side, count, limit, stage, rows:[]});
  }
  for (const [i, line] of events.split(/\r\n?|\n/).entries()) {
    if (!line.trim()) continue;
    const [id, ...row] = line.trim().split(/\s+/);
    if (!book.has(id) || row.length !== 4)
      return {error:`成交第 ${i+1} 行请核对委托代号、成交代号、股数、单价和费用。`};
    book.get(id).rows.push(row);
  }

  let sold = 0, bought = 0, pending = 0, sellNet = 0, buyCost = 0;
  let sellFees = 0, buyFees = 0, reserved = 0;
  const overflow = {error:'换股合计超出精确核算范围，请核对股数、价格和费用。'};
  for (const [id, {side, count, limit, stage, rows}] of book) {
    const sell = side === '卖';
    const order = window.studyOrder({qty:count, stage, events:rows.map(row => row.join(' ')).join('\n')});
    if (!order.ok) return {error:`委托 ${id}（${side}）。` + (stage === '未知'
      ? `状态未知，按原委托 ${count} 股保留占用上限，核实后再比较。` : order.detail)};

    // studyOrder 已核对同单重号的数值一致性。逐笔列示时只取首次回报。
    const seen = new Set();
    let fees = 0;
    for (const [trade, shares, price, cost] of rows) {
      if (seen.has(trade)) continue;
      seen.add(trade);
      const unit = cents(price), fee = cents(cost);
      if (sell ? unit < limit : unit > limit) return {error:`委托 ${id} 成交 ${trade} 的单价与${side}单限价不符。`};
      fees += fee;
      lines.push(`${side === '卖' ? '卖原股' : '买新股'} ${id}，成交 ${trade}，${shares} 股，每股 ${yuan(unit)}，实付费用 ${yuan(fee)}。`);
    }
    const gross = order.paid - fees, rest = order.locked*limit;
    // 同一委托只估一次最低佣金，余单按限价全部成交时补足差额。
    if (!Number.isSafeInteger(gross + rest)) return overflow;
    const extra = order.locked ? Math.max(0, tradeFee(gross + rest, sell) - fees) : 0;
    let detail = `${side}单 ${id} ${stage}，委托 ${count} 股，限价 ${yuan(limit)}，已成交 ${order.filled} 股，费用 ${yuan(fees)}。`;
    if (seen.size < rows.length) detail += `已去重 ${rows.length-seen.size} 条重复回报。`;
    if (stage === '已撤') detail += `未成交 ${count-order.filled} 股已撤，剩余占用为零。`;
    if (stage === '撤单中') detail += '撤单尚未确认。';
    if (sell) {
      sold += order.filled;
      pending += order.locked;
      if (sold + pending > qty) return {error:`卖单 ${id} 计入后，已卖与仍冻结股数合计超过换股前可卖的 ${qty} 股。`};
      sellFees += fees;
      sellNet += gross - fees;
      detail += `净回款 ${yuan(gross-fees)}。`;
      if (order.locked) detail += `仍冻结 ${order.locked} 股，余单预计补费 ${yuan(extra)}，未成交无回款。`;
    } else {
      bought += order.filled;
      buyFees += fees;
      buyCost += order.paid;
      reserved += rest + extra;
      detail += `含费买入 ${yuan(order.paid)}。`;
      if (order.locked) detail += `未成交 ${order.locked} 股预计占用 ${yuan(rest+extra)}，含预计补费 ${yuan(extra)}。`;
    }
    lines.push(detail);
  }

  const fees = sellFees + buyFees, left = qty - sold;
  const partial = sellNet - sold*a, actual = partial + (bought*b - buyCost);
  const fee = tradeFee(b*100), need = b*100 + fee, gap = need - balance;
  if (![fees,sellNet,buyCost,reserved,bought*b,partial,actual,need].every(Number.isSafeInteger)) return overflow;
  lines.push(
    `已卖原股 ${sold} 股，净回款 ${yuan(sellNet)}，已买新股 ${bought} 股，含费支出 ${yuan(buyCost)}。实际双边费用 ${yuan(fees)}（卖 ${yuan(sellFees)}，买 ${yuan(buyFees)}）。`,
    `原股剩余 ${left} 股，卖单仍冻结 ${pending} 股，尚可卖 ${left-pending} 股。买单未成交预计含费占用 ${yuan(reserved)}。`,
    `未换，保留原股 ${qty} 股，按每股 ${yuan(a)} 计 ${yuan(qty*a)}。以下按两股参考价比较与未换的差额，只计实际成交。`,
    `部分换（只执行已成交的卖出，暂不买入），剩原股 ${left} 股，扣卖出费用后较未换 ${yuan(partial)}。`,
    `当前实际路径，原股 ${left} 股、新股 ${bought} 股，扣双边费用后较未换 ${yuan(actual)}。`,
    `已确认可用 ${yuan(balance)}，已含成交及冻结影响，不再加减。按新股参考价 ${yuan(b)} 另买一手（100 股）需 ${yuan(need)}，含估费 ${yuan(fee)}，` +
      (gap > 0 ? `还差 ${yuan(gap)}。可分别复核剩余原股和新机会，比较保留、候补或等待。` : `余额足够，试算余 ${yuan(-gap)}。`)
  );
  return {sold, bought, pending, buyCost, sellNet, fees, actual, lines};
}
