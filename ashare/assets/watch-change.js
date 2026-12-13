// 本机盘中页和独立回看服务共用。调用方只传入同一连续交易时段内相邻的有效报价。
function compareWatch(events, code, row, x, base, at, minute) {
  function sealed(q) {
    if (!(q.up > 0) || q.price > q.up) return null;
    if (q.price < q.up) return false;
    if (q.askVol === 0 && q.ask === 0) return true;
    return q.askVol > 0 && q.ask === q.up ? false : null;
  }

  const recent = row.recent, prev = recent[recent.length - 1];
  row.triggered = false;
  const add = (kind, basis, color) => {
    row.triggered = true;
    const key = code + kind;
    if (!events.has(key)) events.set(key, {code, name: x.name, at, kind, basis, color, price: x.price});
  };
  const was = sealed(prev), now = sealed(x);
  row.comparable = was !== null && now !== null && prev.up === x.up;
  if (!row.comparable) row.broken = false;
  else if (was !== now) {
    const basis = `上档 ${prev.price.toFixed(2)}，涨停价 ${x.up.toFixed(2)}`;
    if (now) add(row.broken ? '回封' : '封住涨停', basis + '，卖一为零', 'up');
    else add('炸板', basis + (x.price === x.up ? '，涨停价有卖单' : ''), 'down');
    row.broken = !now;
  }
  row.lowComparable = !!base && x.pre > 0 && x.pre === prev.pre;
  if (row.lowComparable) {
    row.comparable = true;
    const level = +(base[0] * x.pre / base[1]).toFixed(8);
    if (prev.price >= level && x.price < level) add('跌破昨低', `上档 ${prev.price.toFixed(2)}，折算昨低 ${level.toFixed(4)}`, 'down');
  }
  if (recent.length === 6 && prev.vol > recent[0].vol) {
    row.comparable = true;
    const ratio = (x.vol - prev.vol) * (prev.ts - recent[0].ts) / ((prev.vol - recent[0].vol) * (x.ts - prev.ts));
    const amount = Math.round((x.amount - prev.amount) * 100) / 100;
    if (ratio >= 3 && amount >= 5e6) {
      const text = amount >= 1e8 ? (amount / 1e8).toFixed(2) + '亿' : Math.round(amount / 1e4) + '万';
      add('短时放量', `成交速度为前 5 档的 ${ratio.toFixed(2)} 倍，本档成交 ${text}`, '');
    }
  }
  if (minute >= 875 && recent.length >= 5) {
    row.comparable = true;
    const start = recent[recent.length - 5].price, pct = +((x.price / start - 1) * 100).toFixed(8);
    if (Math.abs(pct) >= 2) add(pct > 0 ? '尾盘急涨' : '尾盘急跌',
      `5 档前 ${start.toFixed(2)}，变化 ${pct > 0 ? '+' : ''}${pct.toFixed(2)}%`, pct > 0 ? 'up' : 'down');
  }
}

if (typeof module !== 'undefined') module.exports = compareWatch;
