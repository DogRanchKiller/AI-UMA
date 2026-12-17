// 每个指标独立剔除缺值。组内只有本股时，不用本股的值代替同行。
function stockMedian(samples) {
  const values = samples.filter(Number.isFinite).sort((a,b) => a-b);
  const n = values.length, i = Math.floor(n/2);
  return {n, mid:n ? (values[i] + values[n-1-i]) / 2 : null};
}

function stockResearch(stocks, code, due) {
  const q = stocks[code], report = q.quality;
  const peers = Object.keys(stocks).filter(c => c !== code && q.industry && stocks[c].industry === q.industry).map(c => stocks[c]);
  const same = peers.filter(s => report && s.quality?.period === report.period);
  const fields = due.map(({days,start}) => [`${days} 日涨跌`, s => start ? s['r'+days] : null, peers]);
  const source = q.valuation.peSource;
  fields.push(['简报 PE', s => source && s.valuation.peSource === source && s.valuation.pe > 0 ? s.valuation.pe : null, peers, 'multiple'],
    ['存档 PE', s => s.quality?.pe, same, 'multiple']);
  for (const [title,key] of [['累计 ROE','roe'],['毛利率','gross_margin'],['净利率','net_margin'],['资产负债率','debt_ratio'],['经营现金 / 净利','cfo_to_profit']]) {
    fields.push([title, s => Number.isFinite(s.quality?.[key]) ? s.quality[key]*100 : null, same]);
  }
  return fields.map(([title,read,sample,unit]) => ({title,unit,value:read(q),...stockMedian(sample.map(read))}));
}

function stockComparison(stocks, code, picks) {
  const q = stocks[code], others = Object.keys(stocks).filter(c => c !== code);
  const groups = [
    ['同行', others.filter(c => q.industry && stocks[c].industry === q.industry)],
    ['同题材', others.filter(c => q.theme?.group && stocks[c].theme?.group === q.theme.group)],
    ['我的选股', others.filter(c => picks.has(c))]
  ];
  const fields = [
    ['当日', s => s.pct], ['已收周线', s => s.week], ['已收月线', s => s.month],
    ['短 · 5 日', s => s.r5], ['中 · 20 日', s => s.r20], ['长 · 60 日', s => s.r60],
    ['量 / 前 5 日', s => s.vx, 'ratio'], ['主力净额', s => s.nets.at(-1), 'money'],
    ['距前高', s => s.high20 == null ? null : 100 * (s.high20 / s.close - 1)],
    ['利润同比', s => q.earnings && !q.earnings.stale && !s.earnings?.stale && s.earnings?.period === q.earnings.period &&
      s.earnings.label === q.earnings.label && s.earnings.source === q.earnings.source ? s.earnings.yoy : null]
  ];
  const rows = fields.map(([title, read, unit]) => {
    const peers = groups.map(([,members]) => stockMedian(members.map(c => read(stocks[c]))));
    return {title, unit, value:read(q), peers};
  });
  return {groups, rows};
}
