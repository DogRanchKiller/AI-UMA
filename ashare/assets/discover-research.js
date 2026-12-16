// 起点特征与事后结果分开算。日期下标对应市场交易日，不能按某只股票的下一条报价顺延。
function research(data) {
  const {dates, market, price, volume, changes} = data;
  const keys = data.horizons || [];
  const periods = [20, 60, 120, 250];
  const setups = {
    leader: ['行业连板龙头', '当日涨停池中至少 2 板，同一行业简称内板数最高，含并列。', '连板开板后可能快速回落，封板时不一定成交。'],
    steady: ['稳步上涨', '近 5 日至少 4 日上涨，5 日、20 日涨幅均为正，收在上行的 20 日线上方。', '跌回 20 日线后，上行条件失效。'],
    flatIn: ['横盘净流入', '近 5 日涨跌不超过 ±1%，区间收盘高低差不超过 3%，当日主力净流入。', '单日净入不能确认持续流入，横盘也可能向下突破。'],
    returnIn: ['强势回调后回流', '20 日涨幅为正且收在上行的 20 日线上方；昨收较之前 4 日最高收盘回落至少 4%，今日上涨，东财净额由负转正。', '一次回流未必能扭转回调，需留意再次转出。'],
    platform: ['放量突破平台', '收盘越过此前 20 日盘中最高价，成交量至少为此前 5 日均量的 1.5 倍。', '收盘跌回原平台上沿以下，突破失效。']
  };
  const opportunity = key => key === 'setups' || Object.hasOwn(setups, key);
  function priorNet(day, code) {
    const m = market[day], prev = market[m.previous];
    if (m.flow !== '东财' || prev?.flow !== '东财' || m.previous !== dates[dates.indexOf(day) - 1]) return null;
    return prev.rows?.[code]?.[5] ?? null;
  }
  function classify(day, row, sealed) {
    const m = market[day], {code, close, net, pct, r5, r20, ma20, slope20, up5, range5, dip, cross, vx} = row;
    const ladder = m.ladder?.[code], yesterday = priorNet(day, code);
    const valid = (n, ...values) => m.sessions >= n && values.every(Number.isFinite);
    const mid = valid(24, r20, ma20, slope20) ? r20 > 0 && close > ma20 && slope20 > 0 : null;
    // 两段涨幅都要超过横盘带上沿；趋势只影响顺序，不替代各类判断。
    const rising = mid == null || !Number.isFinite(r5) ? null : mid && r5 > 1 && r20 > 1;
    const checks = {
      leader: sealed === false ? false : !ladder ? null : ladder[1] >= 2 && ladder[1] === ladder[2],
      steady: mid == null || !valid(5, up5, r5) ? null : mid && r5 > 0 && up5 >= 4,
      flatIn: valid(5, r5, range5, net) && m.flow ? Math.abs(r5) <= 1 && range5 <= 3 && net > 0 : null,
      returnIn: mid == null || !valid(5, dip, yesterday, net, pct) ? null : mid && dip <= -4 && pct > 0 && yesterday < 0 && net > 0,
      platform: valid(20, cross, vx) ? Boolean(cross) && vx >= 1.5 : null
    };
    const keys = Object.keys(checks);
    if (!row.seasoned) for (const key of keys) checks[key] = null;
    const hits = keys.filter(k => checks[k]);
    const any = hits.length ? true : keys.some(k => checks[k] == null) ? null : false;
    return {checks, hits, any, rising, ladder, yesterday};
  }
  const conditions = {
    aligned: '当日和最近已完成的周、月涨幅均为正。',
    diverged: '当日和最近已完成的周、月中，同时有上涨和下跌。',
    new20: '收盘严格高于此前 20 个交易日的最高收盘。',
    new60: '收盘严格高于此前 60 个交易日的最高收盘。',
    new120: '收盘严格高于此前 120 个交易日的最高收盘。',
    new250: '收盘严格高于此前 250 个交易日的最高收盘。',
    cross: '收盘严格高于此前 20 个交易日的盘中最高价。',
    gentle: '60 日收盘新高，当日成交量不足此前 5 日均量的两倍。',
    retest: '昨日收盘突破此前 20 日最高收盘，今日最低触及或跌穿该位，收盘仍守住。',
    repair: '昨日收盘跌破此前 20 日最低收盘，今日收回该位。',
    stronger: '近 20 日涨幅相对同行中位数由不领先转为领先，要求前一交易日可比，同行不含自己。',
    split: '连续 61 日有效，收盘高于 MA20、低于 MA60。',
    fall: '连续 61 日有效，收盘高于 MA20，但低于 20 个交易日前。',
    above: '连续 21 日有效，收盘高于 MA20。'
  };
  const days = dates.filter(d => market[d]?.rows);
  const median = values => {
    const a = values.filter(Number.isFinite).sort((a, b) => a - b), n = a.length;
    return n ? (a[Math.floor((n - 1) / 2)] + a[Math.floor(n / 2)]) / 2 : null;
  };
  function change(code, start, end) {
    const a = price[code]?.[start], b = price[code]?.[end];
    return a > 0 && b > 0 ? (b / a - 1) * 100 : null;
  }
  function listed(code, d) {
    const m = market[d];
    return m?.lists[code] || (m?.complete ? '' : null);
  }
  function quote(day, code) {
    const values = market[day]?.rows?.[code];
    if (!values) return null;
    const [name, ind, pct, close, ratio, net] = values;
    const row = {code, name, ind, pct, close, ratio, net};
    keys.forEach((k, j) => { row[k] = values[7 + j]; });
    return row;
  }
  function snapshot(day) {
    const m = market[day], i = dates.indexOf(day), window = dates.slice(Math.max(0, i - 4), i + 1);
    const sealed = m.zt && new Set(m.zt);
    return Object.keys(m.rows).map(code => {
      const rises = window.map(d => market[d]?.rows?.[code]?.[6]);
      const labels = window.map(d => listed(code, d));
      const streak = rises.length === 5 && rises.every(v => v != null) ? rises.every(Boolean) : null;
      const seen = labels.some(Boolean) ? true : labels.length === 5 && !labels.includes(null) ? false : null;
      const row = quote(day, code);
      const moves = [row.pct, row.week, row.month], valid = moves.every(Number.isFinite);
      const inPool = sealed && sealed.has(code);
      return Object.assign(row, classify(day, row, inPool), {aligned: valid ? moves.every(v => v > 0) : null,
        diverged: valid ? Math.min(...moves) < 0 && Math.max(...moves) > 0 : null,
        streak, seen, list: labels.at(-1), vol: volume[code]?.[i],
        sealed: inPool, five: change(code, i - 5, i)});
    });
  }
  function trend(day, code) {
    const row = quote(day, code), values = changes[day]?.[code];
    if (!row || !values) return null;
    const i = dates.indexOf(day), {close, ma20, ma60, r20, r60, low20, high20, net} = row;
    // 连续两个互不重叠的五日区间共用中间一天的收盘。快照与日线冲突也算缺口。
    function five(end) {
      if (end < 5) return null;
      for (let j = end - 5; j <= end; j++) {
        const d = dates[j];
        if (!price[code]?.[j] || (market[d]?.rows?.[code] && !changes[d]?.[code])) return null;
      }
      return change(code, end - 5, end);
    }
    const recent = five(i), prior = five(i - 5);
    const direction = (ret, side) => ret == null || side == null ? '待核' :
      ret > 0 && side > 0 ? '上行' : ret < 0 && side < 0 ? '下行' : '震荡';
    const short = direction(recent, values[11]);
    const mid = direction(r20, ma20 == null ? null : close - ma20);
    const long = direction(r60, ma60 == null ? null : close - ma60);
    let stage;
    if (mid === '待核') stage = '中期日线不足';
    else if (row.cross) stage = '收盘突破前 20 日高点';
    else if (low20 != null && close < low20) stage = '收盘跌破前 20 日低点';
    else if (row.retest) stage = '突破后回踩守住前高';
    else if (row.repair) stage = '跌破后收复前低';
    else if (mid === '上行' && short === '下行') stage = '中期上行，短线回调';
    else if (mid === '下行' && short === '上行') stage = '中期下行，短线反弹';
    else if (mid === '震荡' && short === '上行') stage = '中期震荡，短线走强';
    else if (mid === '震荡' && short === '下行') stage = '中期震荡，短线走弱';
    else stage = `中期${mid}，短线${short}`;

    let pace = '连续日线不足';
    if (recent != null && prior != null) {
      if (recent === 0) pace = '近 5 日持平';
      else if (recent > 0 && prior <= 0) pace = prior < 0 ? '由跌转涨' : '由平转涨';
      else if (recent < 0 && prior >= 0) pace = prior > 0 ? '由涨转跌' : '由平转跌';
      else pace = (recent > 0 ? '涨幅' : '跌幅') + (Math.abs(recent - prior) < 0.005 ? '相近' :
        Math.abs(recent) > Math.abs(prior) ? '扩大' : '收窄');
    }
    const yesterday = priorNet(day, code);
    const divergence = net != null && row.pct * net < 0;
    const continuous = yesterday != null && net != null && yesterday * net > 0;
    const levels = [low20, high20].filter(Number.isFinite);
    const support = levels.filter(v => v <= close).at(-1) ?? null;
    const resistance = levels.find(v => v >= close) ?? null;
    return {short, mid, long, stage, recent, prior, pace, divergence, continuous, support, resistance};
  }
  function breadth(day, exclude = false, period = 1) {
    const m = market[day];
    if (!m?.rows || (exclude && !m.zt)) return new Map();
    const sealed = m.zt && new Set(m.zt), groups = new Map(), all = [];
    const col = period === 1 ? 2 : 7 + keys.indexOf('r' + period);
    for (const [code, a] of Object.entries(m.rows)) {
      const ind = a[1], pct = a[col];
      const z = sealed?.has(code);
      if ((!exclude || !z) && pct != null) all.push(pct);
      if (!ind) continue;
      if (!groups.has(ind)) groups.set(ind, {ind, values: [], zt: sealed ? 0 : null,
        eligible:0, covered:0, inflow:0, pairs:0, amIn:0, pmIn:0});
      const g = groups.get(ind);
      if (z) g.zt++;
      if (exclude && z) continue;
      if (pct != null) g.values.push(pct);
      // 资金始终是当日截面，长周期涨幅资料缺失不能改变分母。
      g.eligible++;
      if (!m.flow || !Number.isFinite(a[5])) continue;
      g.covered++;
      if (a[5] > 0) g.inflow++;
      const am = m.morning?.[code];
      if (Number.isFinite(am)) {
        g.pairs++;
        if (am > 0) g.amIn++;
        if (a[5] > am) g.pmIn++;
      }
    }
    const base = median(all);
    for (const g of groups.values()) {
      g.n = g.values.length;
      g.up = g.values.filter(v => v > 0).length;
      g.rate = g.n ? 100 * g.up / g.n : null;
      g.inRate = g.covered ? 100 * g.inflow / g.covered : null;
      g.mid = median(g.values);
      g.diff = g.n ? g.mid - base : null;
    }
    return groups;
  }
  function screen(rows, f, groups) {
    const yes = [], no = [], missing = [];
    for (const r of rows) {
      const tests = [];
      if (opportunity(f.preset)) tests.push(f.preset === 'setups' ? r.any : r.checks[f.preset]);
      if (Object.hasOwn(conditions, f.preset)) tests.push(r[f.preset] ?? null);
      if (f.ind) tests.push(r.ind ? r.ind === f.ind : null);
      if (f.preset === 'streak') tests.push(r.streak);
      if (f.preset === 'volume') tests.push(r.pct > 0, r.ratio == null ? null : r.ratio >= 1.5);
      if (f.preset === 'counter') {
        const mid = groups.get(r.ind)?.mid;
        tests.push(r.pct > 0, mid == null ? null : mid < 0);
      }
      if (f.preset === 'unsealed') tests.push(r.sealed == null ? null : !r.sealed);
      if (f.list === 'absent') tests.push(r.seen == null ? null : !r.seen);
      if (f.list === 'out' || f.list === 'in') tests.push(r.list == null ? null : Boolean(r.list) === (f.list === 'in'));
      if (f.min !== '') tests.push(r.pct >= Number(f.min));
      if (f.ratio !== '') tests.push(r.ratio == null ? null : r.ratio >= Number(f.ratio));
      if (f.flow) tests.push(r.net == null ? null : f.flow === 'in' ? r.net > 0 : r.net < 0);
      (tests.includes(null) ? missing : tests.every(Boolean) ? yes : no).push(r);
    }
    return {yes, no, missing};
  }
  function follow(day, codes) {
    const i = dates.indexOf(day);
    return [1, 2, 3].map(h => {
      if (i < 0 || i + h >= dates.length) return null;
      const valid = codes.map(c => change(c, i, i + h)).filter(Number.isFinite);
      return {n: valid.length, mid: median(valid)};
    });
  }
  function reverse(day, horizon, threshold) {
    const i = dates.indexOf(day), end = dates[i + horizon];
    if (!end) return null;
    const hits = [], rest = [], gap = [], interval = dates.slice(i, i + horizon + 1);
    for (const row of snapshot(day)) {
      const result = change(row.code, i, i + horizon);
      if (result == null) { gap.push(row); continue; }
      const labels = interval.map(d => listed(row.code, d)), first = labels.findIndex(Boolean);
      const uncertain = labels.slice(0, first < 0 ? labels.length : first).includes(null);
      const stage = uncertain ? '名单不全' : first === 0 ? '起点在榜' : first > 0 ? '后来上榜' : '全程未上榜';
      const debut = uncertain || first < 0 ? '' : interval[first].slice(5) + ' ' + labels[first];
      (result + 1e-9 >= threshold ? hits : rest).push({...row, result, stage, debut});
    }
    const count = (label, test) => {
      const n = hits.filter(test).length;
      return {label, hits: n, total: n + rest.filter(test).length};
    };
    const baseline = [{label: '全部', hits: hits.length, total: hits.length + rest.length},
      count('起点在榜', r => !!r.list), count('起点未上榜', r => r.list === ''), count('起点未知', r => r.list == null)];
    const later = ['后来上榜', '全程未上榜', '名单不全'].map(s => count(s, r => r.list === '' && r.stage === s));
    return {end, hits, rest, gap, baseline, later};
  }
  function peers(row, rest) {
    if (!row.ind) return [];
    return rest.filter(r => r.ind === row.ind && Math.sign(r.pct) === Math.sign(row.pct))
      .sort((a, b) => Math.abs(a.pct - row.pct) - Math.abs(b.pct - row.pct));
  }
  function chart(code, day) {
    const end = dates.indexOf(day), start = Math.max(0, end - data.chart + 1);
    return dates.slice(start, end + 1).map((date, k) => ({date, price: price[code]?.[start + k],
      volume: volume[code]?.[start + k]}));
  }
  return {days, dates, market, changes, median, listed, snapshot, trend, breadth, screen, follow, reverse, peers, chart,
    setups, opportunity, conditions, periods, candles:data.candles, candleDays:data.candleDays, seam:data.seam};
}
