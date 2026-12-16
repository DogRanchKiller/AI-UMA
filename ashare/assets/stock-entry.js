function priorLowRisk(q) {
  if (!q.change?.[14]) return '';
  return q.close >= q.change[5] ? '盘中跌破前低，收盘已收回' : '收盘仍低于前低';
}

// 仅对正在查看的一只股票复核收盘条件，不给名单打分。价位取分后再算一手净损益。
function entryChecks(q, source) {
  const [ma5, ma10, , , low, priorLow] = q.change || [];
  const {close, ma20, high20, vx, r20, r5, atr} = q;
  const net = source ? q.nets.at(-1) : null;
  const conflict = net * q.ft < 0;
  const px = v => v == null ? '—' : v.toFixed(2);
  const trend = r20 == null || ma20 == null ? null : r20 > 0 && close > ma20;
  const cases = [
    ['回调低吸', '回踩 10 日线后收回，20 日涨幅为正且守住 20 日线，缩量、资金净流入。',
      `低点 ${px(low)}，10 日线 ${px(ma10)}，前低 ${px(priorLow)}`, '再破前低或收在 10 日线下，回踩失效', priorLow,
      [['中期走势', trend], ['回踩收回', low == null || !ma10 ? null : low <= ma10 && close >= ma10],
       ['守住前低', !priorLow || !low ? null : low >= priorLow], ['缩量', vx == null ? null : vx < 1]]],
    ['突破跟进', '收盘越过前 20 日最高价，量达前 5 日均量的 1.5 倍，资金净流入。',
      `前高 ${px(high20)}`, '收盘跌回前高下方，突破失效', high20,
      [['越过前高', high20 == null || q.cross == null ? null : !!q.cross], ['放量', vx == null ? null : vx >= 1.5]]],
    ['趋势中继', '5 日、20 日均涨，收盘守住多头排列的 5 日线，量不低于前 5 日均量，资金净流入。',
      `5 日涨跌 ${px(r5)}%，5 日线 ${px(ma5)}，10 日线 ${px(ma10)}`, '收盘跌破 5 日线或均线转弱，中继失效', ma5,
      [['中期走势', trend], ['5 日上涨', r5 == null ? null : r5 > 0],
       ['均线多头', q.change?.[10] ? q.change[10] === '多头' : null], ['守住 5 日线', q.change?.[11] == null ? null : q.change[11] >= 0],
       ['量能', vx == null ? null : vx >= 1]]]
  ];
  const entry = Math.round(close * 100), cost = entry * 100 + tradeFee(entry * 100);
  const pnl = p => p * 100 - tradeFee(p * 100, true) - cost;
  const useHigh = high20 != null && !q.cross;
  const up = useHigh ? high20 : high20 != null && atr > 0 ? close + atr : null;
  const gain = up == null ? null : pnl(Math.round(up * 100));
  return cases.map(([name, rule, evidence, risk, floor, checks]) => {
    checks.push(['净流入', net == null ? null : net > 0]);
    const missing = checks.filter(([,v]) => v == null).map(([k]) => k);
    const failed = checks.filter(([,v]) => v === false).map(([k]) => k);
    const loss = floor > 0 && Math.round(floor * 100) < entry ? -pnl(Math.round(floor * 100)) : null;
    const status = missing.length ? '证据不全' : conflict ? '资金分歧' : failed.length ? `待确认 · ${failed[0]}` :
      loss == null || gain == null ? '空间待核' : gain <= 0 ? '空间不抵费用' : gain < loss ? '收益小于风险' : '收盘条件符合';
    const space = gain == null ? '缺前高或波幅，向上空间待核' :
      `到${useHigh ? '前高' : '收盘加一个平均波幅'} ${px(up)} 元，净损益 ${(gain/100).toFixed(2)} 元`;
    const down = loss == null ? '缺低于收盘的风险参考价，盈亏比待核' :
      `回落至 ${px(floor)} 元，损失 ${(loss/100).toFixed(2)} 元` + (gain > 0 ? `，盈亏比 ${(gain/loss).toFixed(2)}∶1` : '');
    return {name, rule, status, evidence, risk, space, down, missing, failed, conflict};
  });
}

// 一次建仓共用一个亏损预算。按每批上限拆整手，末批取余，全部可卖后合成一单退出。
function entryBudget({cash, cap, budget, entry, drop, batch, shares}) {
  const cents = v => Math.round(v * 100);
  const available = cents(cash), limit = cents(cap), risk = cents(budget), price = cents(entry), bp = cents(drop);
  if (![available,limit,risk,price,bp,batch,shares ?? 0].every(Number.isSafeInteger) ||
      Math.min(available,limit,risk) < 0 || price < 1 || bp < 1 || bp >= 10000 || batch < 1 ||
      (shares != null && (shares <= 0 || shares % 100))) throw Error('请核对金额、跌幅和整手股数。');
  const exit = rate => Math.max(1, Math.round(price * (10000 - rate) / 10000));
  const stress = exit(bp);
  if (stress === price) throw Error('按分取整后股价未跌，请核对压力跌幅。');
  function calculate(lots) {
    const full = Math.floor(lots / batch), rest = lots % batch, qty = lots * 100;
    const fee = (full ? full * tradeFee(batch * 100 * price) : 0) + tradeFee(rest * 100 * price);
    const cost = qty * price + fee;
    if (!Number.isSafeInteger(cost)) throw Error('金额过大，请核对输入。');
    const loss = p => cost - qty * p + tradeFee(qty * p, true);
    const pressure = loss(stress), reasons = [];
    if (cost > available) reasons.push('可用资金不足');
    if (cost > limit) reasons.push('超过单股上限');
    if (pressure > risk) reasons.push('超过单笔亏损预算');
    return {qty, full, rest, fee, cost, stress, pressure, seven:loss(exit(700)), ten:loss(exit(1000)), reasons};
  }
  let lo = 0, hi = Math.floor(Math.min(available,limit) / (100 * price));
  while (lo < hi) {
    const mid = Math.ceil((lo + hi) / 2);
    if (calculate(mid).reasons.length) hi = mid - 1;
    else lo = mid;
  }
  return {max:lo * 100, next:calculate(lo + 1), chosen:calculate(shares == null ? lo : shares / 100)};
}
