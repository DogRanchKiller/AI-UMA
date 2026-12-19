// 只按已核可用余额试算，待卖数量不产生现金。价格先换算为分。
function studyStress(first, second, input) {
  const quantity = s => /^\d+$/.test(s) ? Number(s) : NaN;
  const basis = s => {
    const m = /^(\d+)(?:\.(\d{1,2}))?$/.exec(s);
    return m ? Number(m[1]+(m[2]||'').padEnd(2,'0')) : NaN;
  };
  const a = Math.round(first.close * 100), b = Math.round(second.close * 100);
  const cash = basis(input.cash), qty = quantity(input.qty), pending = quantity(input.pending), today = quantity(input.today);
  const dropA = basis(input.dropA), dropB = basis(input.dropB);
  const sellable = qty - today - pending;
  if (!Number.isSafeInteger(a) || !Number.isSafeInteger(b) || a<=0 || b<=0 || first.code===second.code)
    return {error:'请核对两只不同股票的有效收盘价。'};
  if (![qty,today,pending,qty*a].every(Number.isSafeInteger) || sellable<0)
    return {error:'请核对原股剩余股数、当日买入与待卖冻结数量。未占用时请填 0。'};
  if (input.cash && !Number.isSafeInteger(cash)) return {error:'现金请填非负金额，最多两位小数。'};
  if ((input.dropA && !(dropA<=10000)) || (input.dropB && !(dropB<=10000)))
    return {error:'假设跌幅请填 0～100，最多两位小数。'};
  const lot = b*100, out = {sellable,today,pending,need:lot+tradeFee(lot)};
  if (Number.isSafeInteger(cash)) out.balance = cash-out.need;
  if (input.sale) {
    const sale = quantity(input.sale);
    if (!Number.isSafeInteger(sale) || sale>sellable) return {error:'假设卖出股数须为整数，且不能超过可卖上限。'};
    out.sale = sale;
    out.saleFee = tradeFee(sale*a,true);
    out.proceeds = sale*a-out.saleFee;
    if (out.balance!=null) out.afterSale = out.balance+out.proceeds;
  }
  if (dropA<=10000) {
    const lossA = a - Math.round(a*(10000-dropA)/10000);
    out.hold = lossA*qty;
    out.locked = lossA*today;
    out.frozen = lossA*pending;
    if (out.sale!=null) out.reduced = lossA*(qty-out.sale)+out.saleFee;
    if (dropB<=10000) {
      const added = (b - Math.round(b*(10000-dropB)/10000))*100 + tradeFee(lot);
      if (out.balance>=0) out.combined = out.hold + added;
      if (out.afterSale>=0) out.switched = out.reduced + added;
    }
  }
  return out;
}
