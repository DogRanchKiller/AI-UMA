// 只核对本次输入。待核时 locked 表示整笔委托的占用上限，不另加成交股数。
window.studyOrder = function ({qty, stage, events}) {
  const validQty = Number.isSafeInteger(qty) && qty > 0;
  const pending = reason => ({
    ok:false, filled:null, paid:null, locked:validQty ? qty : null,
    detail:`待核。${reason}` + (validQty ? `核实前按原委托 ${qty} 股保留占用上限，暂不释放。` : '')
  });
  if (!validQty) return pending('原委托股数须为正整数。');
  if (!['未知','已挂单','部分成交','撤单中','已撤','全部成交'].includes(stage))
    return pending('请核对最新委托状态。');
  if (typeof events !== 'string') return pending('缺少成交记录，请核实是否有成交。');

  const cents = text => {
    const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec(text);
    return match ? Number(match[1] + (match[2] || '').padEnd(2, '0')) : NaN;
  };
  const trades = new Map();
  let filled = 0, paid = 0, fees = 0, repeats = 0;
  for (const [index, line] of events.split(/\r\n?|\n/).entries()) {
    if (!line.trim()) continue;
    const fields = line.trim().split(/\s+/);
    const row = `第 ${index + 1} 行`;
    if (fields.length !== 4) return pending(`${row}请按顺序填写成交代号、股数、单价和费用。`);
    const [id, shares, unit, cost] = fields;
    const count = Number(shares), price = cents(unit), fee = cents(cost);
    if (!/^\d+$/.test(shares) || !Number.isSafeInteger(count) || count <= 0)
      return pending(`${row}成交股数须为正整数。`);
    if (!Number.isSafeInteger(price) || price <= 0 || !Number.isSafeInteger(fee))
      return pending(`${row}单价须大于零，费用可为零，均按元填写，最多两位小数。`);
    const prior = trades.get(id);
    if (prior) {
      if (prior.count !== count || prior.price !== price || prior.fee !== fee)
        return pending(`${prior.row}与${row}的成交代号相同，股数、单价或费用有冲突，请核对原始回报。`);
      repeats++;
      continue;
    }
    trades.set(id, {row, count, price, fee});
    filled += count;
    if (filled > qty) return pending(`${row}计入后成交股数超过原委托，请核对代号和股数。`);
    fees += fee;
    paid += count * price + fee;
    if (!Number.isSafeInteger(paid)) return pending(`${row}计入后金额超出精确核算范围。`);
  }

  const yuan = n => `${Math.floor(n / 100)}.${String(n % 100).padStart(2, '0')} 元`;
  const summary = `${trades.size} 笔成交共 ${filled} 股，含费买入 ${yuan(paid)}，其中费用 ${yuan(fees)}。` +
    (repeats ? `已去重 ${repeats} 条重复回报。` : '');
  if (stage === '未知')
    return pending('委托状态未知。' + (filled ? `仅按录入回报试算，${summary}` : '尚无回报，无法确认是否成交。'));
  const left = qty - filled;
  if ((stage === '已挂单' && filled) || (stage === '部分成交' && !filled) ||
      (stage === '全部成交') !== (left === 0))
    return pending(`回报合计 ${filled} 股，原委托 ${qty} 股，与“${stage}”不符，请核对最新状态和成交明细。`);

  const locked = stage === '已撤' ? 0 : left;
  let detail = `${stage}，原委托 ${qty} 股。${summary}`;
  if (stage === '已撤') detail += `仅释放未成交的 ${left} 股，剩余占用 0 股。`;
  else if (stage === '撤单中') detail += `撤单尚未确认，剩余 ${left} 股仍占用，请核对撤单期间新增成交。`;
  else detail += `剩余占用 ${locked} 股。`;
  return {ok:true, detail, filled, locked, paid};
};
