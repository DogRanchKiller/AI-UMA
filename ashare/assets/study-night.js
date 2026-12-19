// 未加仓对照只去掉原股的新增仓。新股已买和老仓冻结在两组中都保留。
function studyNight({a,b,old,today,pending,bought,drop,protect,exit,actual}) {
  const scaled = text => {
    const m = typeof text === 'string' && /^(\d+)(?:\.(\d{1,2}))?$/.exec(text);
    return m ? Number(m[1] + (m[2] || '').padEnd(2,'0')) : NaN;
  };
  const rate = scaled(drop), price = scaled(protect);
  const sold = typeof exit === 'string' && /^\d+$/.test(exit) ? Number(exit) : NaN;
  if (![a,b].every(n => Number.isSafeInteger(n) && n > 0))
    return {error:'两股参考价须为正整数，单位为分。'};
  if (![old,today,pending,bought].every(n => Number.isSafeInteger(n) && n >= 0) || pending > old)
    return {error:'股数须为非负整数，待卖冻结不能超过剩余老仓。'};
  const available = old - pending;
  if (!Number.isSafeInteger(sold) || sold > available)
    return {error:`假设成交量请填 0 到 ${available} 之间的整数，不能动用冻结或当日买入的股份。`};
  if (!(rate <= 10000)) return {error:'次日低开幅度请填 0～100，最多两位小数。'};
  if (!Number.isSafeInteger(price) || price <= 0) return {error:'保护价请填正数，单位为元，最多两位小数。'};

  const total = old + today, remaining = total - sold;
  // 换股相对未换的净差额已包含逐笔买卖价差与费用，不能再按一单收买费。
  const switchLoss = actual == null ? tradeFee(b*bought) : -actual;
  const addFee = tradeFee(a*today), sellFee = tradeFee(price*sold,true);
  if (![a*10000,b*10000,Math.max(a,price)*total + b*bought + addFee + Math.abs(switchLoss) + sellFee].every(Number.isSafeInteger))
    return {error:'试算金额超出精确核算范围，请核对价格与股数。'};
  const yuan = n => `${n < 0 ? '-' : ''}${Math.floor(Math.abs(n)/100)}.${String(Math.abs(n)%100).padStart(2,'0')} 元`;
  const lines = [
    `原股老仓 ${old} 股，今天可卖 ${available} 股，另有 ${pending} 股待卖冻结。T+1 限制原股加仓 ${today} 股、新股已买 ${bought} 股，今天都不能卖。`,
    `假设今天按保护价 ${yuan(price)} 成交 ${sold} 股，卖费 ${yuan(sellFee)}，净回款 ${yuan(price*sold-sellFee)}。原股仍有 ${remaining} 股隔夜。` +
      (price > a && sold ? '保护价高于参考价，能否回到该价待核。' : ''),
    `未确认成交前，原股仍按 ${total} 股计风险，假设回款不增加实有余额。未加仓对照只去掉原股新增仓，两组均保留新股。`
  ];
  for (const [label,fall] of [[`假设次日两股低开 ${rate/100}%`,rate],['假设次日两股跌停（各跌 10%）且卖不出',1000]]) {
    const openA = Math.round(a*(10000-fall)/10000), openB = Math.round(b*(10000-fall)/10000);
    const loss = a - openA, added = loss*today + addFee, other = (b-openB)*bought;
    const base = loss*old + other + switchLoss;
    const after = base - (price-openA)*sold + sellFee;
    lines.push(`${label}，原股 ${yuan(openA)}，新股 ${yuan(openB)}。冻结部分账面损失 ${yuan(loss*pending)}，原股加仓增加损失 ${yuan(added)}（含买费）。`,
      `今天保护单未成交，两股合计损失为未加仓 ${yuan(base)}，已加仓 ${yuan(base+added)}。`);
    if (sold) {
      const saved = base - after;
      lines.push(`若今天成交 ${sold} 股，两股合计损失为未加仓 ${yuan(after)}，已加仓 ${yuan(after+added)}。扣费后比未成交${saved >= 0 ? '少损失' : '多损失'} ${yuan(Math.abs(saved))}。`);
    }
    lines.push(`若已加仓且今天成交 ${sold} 股，隔夜持股市值减少 ${yuan(loss*remaining+other)}（原股 ${yuan(loss*remaining)}，新股 ${yuan(other)}）。剩余原股低于保护价的缺口为 ${yuan(Math.max(0,price-openA)*remaining)}，单列供比较。`);
  }
  lines.push((actual == null ? `新股按一单估费 ${yuan(switchLoss)}。` : `以换股前原股收盘市值为基准，已计入换股价差和双边费用，合计影响损失 ${yuan(switchLoss)}。`) +
    `负值表示收益。原股另加按收盘价一单估费 ${yuan(addFee)}。次日仅按假设价格估值，不计次日卖费，卖不出仍承担后续风险。缺少老仓成本，无法确认实际保住的利润。`);
  return {lines};
}
