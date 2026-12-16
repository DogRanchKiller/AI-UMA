// 每个指标独立剔除缺值。组内只有本股时，不用本股的值代替同行。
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
    const peers = groups.map(([,members]) => {
      const values = members.map(c => read(stocks[c])).filter(Number.isFinite).sort((a,b) => a-b);
      const n = values.length, i = Math.floor(n/2);
      return {n, mid:n ? (values[i] + values[n-1-i]) / 2 : null};
    });
    return {title, unit, value:read(q), peers};
  });
  return {groups, rows};
}
