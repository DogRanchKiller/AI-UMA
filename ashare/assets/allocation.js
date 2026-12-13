// 长期配置：所有价格、分红和入金留在本页。金额按分记账，价格和每份分红用元。
(() => {
  'use strict';
  const days = (a, b) => (Date.parse(b) - Date.parse(a)) / 86400000;
  const cents = n => Math.round(n * 100);
  const month = d => Number(d.slice(0, 4)) * 12 + Number(d.slice(5, 7));
  const validDate = d => typeof d === 'string' && /^\d{4}-\d\d-\d\d$/.test(d) &&
    Number.isFinite(Date.parse(d)) && new Date(d).toISOString().slice(0, 10) === d;
  const positive = n => Number.isFinite(n) && n > 0;
  function check(ok, message) { if (!ok) throw new Error(message); }

  function validate(f, day) {
    check(f && typeof f.code === 'string' && /^(sh|sz)?\d{6}$/i.test(f.code) &&
      typeof f.name === 'string' && f.name.trim(), '请填写沪深 ETF 代码和名称');
    check(f.priceType === 'raw', '只接受未复权场内收盘价，priceType 须为 raw');
    check(Array.isArray(f.rows) && f.rows.length >= 2, 'rows 至少需要两个交易日');
    const dates = new Set();
    let prev = '';
    for (const [i, r] of f.rows.entries()) {
      const msg = `行情第 ${i + 1} 行`;
      check(Array.isArray(r) && r.length >= 2 && r.length <= 5, msg + '：请按模板排列字段');
      const [d, price, nav, tri, trade] = r;
      check(validDate(d) && d > prev && d <= day, msg + '：日期无效、重复、乱序或晚于页面日期');
      check(positive(price) && price >= .001 && price <= 1000000 && [nav, tri].every(x => x == null || positive(x)),
        msg + '：收盘价、单位净值和全收益点位需为正数，后两项可填 null');
      check(trade == null || typeof trade === 'boolean', msg + '：场内可交易填 true / false / null');
      if (tri != null) check(typeof f.benchmark === 'string' && f.benchmark.includes('全收益'), '请明确全收益基准名称，不能用价格指数');
      dates.add(d);
      prev = d;
    }
    check(f.dividends === null || Array.isArray(f.dividends), 'dividends 未核填 null，已核无分红填 []');
    const exDates = new Set();
    for (const r of f.dividends || []) {
      check(Array.isArray(r) && r.length === 4, '分红需要登记日、除息日、到账日和每份金额');
      const [record, ex, pay, amount] = r;
      check(validDate(record) && record < ex && dates.has(ex) && (dates.has(record) || record < f.rows[0][0]) &&
        (pay === null || (validDate(pay) && pay >= ex)) && positive(amount) && !exDates.has(ex),
      '分红日期、每份金额或重复除息有误；区间内登记、除息日均需有行情');
      exDates.add(ex);
    }
    check(Array.isArray(f.weights) && Array.isArray(f.pcf), 'weights 和 pcf 没有记录时填 []');
    prev = '';
    for (const w of f.weights) {
      check(w && validDate(w.asOf) && w.asOf > prev && validDate(w.known) && w.known <= day && w.asOf <= w.known &&
        (w.effective === null || (validDate(w.effective) && w.effective <= day)) && Array.isArray(w.members) && w.members.length,
      '成分截面按日期升序；需注明可见日、调样生效日（未知填 null）和成分');
      prev = w.asOf;
      const codes = new Set();
      let sum = 0;
      for (const m of w.members) {
        check(Array.isArray(m) && m.length === 3 && typeof m[0] === 'string' && m[0].trim() && !codes.has(m[0]) &&
          typeof m[1] === 'string' && m[1].trim() && positive(m[2]) && m[2] <= 100, '成分代码重复或名称、权重有误');
        codes.add(m[0]);
        sum += m[2];
      }
      check(Math.abs(sum - 100) <= .1, `${w.asOf} 成分权重合计应为 100%，请提供完整截面`);
    }
    prev = '';
    for (const p of f.pcf) {
      check(Array.isArray(p) && p.length === 4 && validDate(p[0]) && p[0] > prev && p[0] <= day &&
        p.slice(1, 3).every(v => v === null || typeof v === 'boolean') &&
        (p[3] === null || (Number.isSafeInteger(p[3]) && p[3] > 0)), '申赎清单日期、允许状态或最小份额有误');
      prev = p[0];
    }
    check(Array.isArray(f.sources) && f.sources.length && f.sources.every(s => typeof s === 'string' && s.trim()), '请注明数据来源');
    return f;
  }

  function tracking(f, rows) {
    const first = rows[0], last = rows.at(-1);
    const navCount = rows.filter(r => r[2] != null).length, triCount = rows.filter(r => r[3] != null).length;
    const result = {navCount, triCount, premium: last[2] ? last[1] / last[2] - 1 : null};
    if (triCount === rows.length) result.index = last[3] / first[3] - 1;
    if (navCount < rows.length || !f.dividends) return result;
    const dist = new Map(f.dividends.map(d => [d[1], d[3]]));
    let total = 1, mean = 0, sum = 0;
    for (let i = 1; i < rows.length; i++) {
      const a = rows[i - 1], b = rows[i];
      const ratio = (b[2] + (dist.get(b[0]) || 0)) / a[2];
      total *= ratio;
      if (result.index != null) {
        const diff = ratio - b[3] / a[3];
        const delta = diff - mean;
        mean += delta / i;
        sum += delta * (diff - mean);
      }
    }
    result.total = total - 1;
    if (result.index != null) {
      result.gap = result.total - result.index;
      if (rows.length > 2) result.error = Math.sqrt(sum / (rows.length - 2));
    }
    return result;
  }

  // 只有入金和一次期末估值，解各笔入金复利到期末的年收益率。短区间不外推。
  function xirr(flows, end, value) {
    if (days(flows[0][0], end) < 365 || value <= flows.at(-1)[1] && flows.at(-1)[0] === end) return null;
    const terms = flows.map(([d, money]) => [days(d, end) / 365, money]);
    const fv = r => terms.reduce((v, [years, money]) => v + money * (1 + r) ** years, 0);
    let lo = -1, hi = 1;
    while (fv(hi) < value && hi < 1e6) hi *= 2;
    if (fv(hi) < value) return null;
    for (let i = 0; i < 60; i++) {
      const mid = (lo + hi) / 2;
      if (fv(mid) > value) hi = mid; else lo = mid;
    }
    return (lo + hi) / 2;
  }

  function compare(f, rows, cfg) {
    const {initial, monthly, weight, band, period, parts, fee, minimum, spread, interest, lot} = cfg;
    const start = rows[0][0], end = rows.at(-1)[0], ratio = weight / 100;
    const flows = [], events = new Map((f.dividends || []).map(d => [d[1], d]));
    const deposits = rows.map(([d], i) => {
      const amount = cents(!i ? initial : month(d) !== month(rows[i - 1][0]) ? monthly : 0);
      if (amount) flows.push([d, amount]);
      return amount;
    });
    const stats = tracking(f, rows);
    let units = 0;
    if (stats.index != null) {
      rows.forEach((row, i) => { units += deposits[i] / row[3]; });
      stats.value = Math.round(units * rows.at(-1)[3]);
    }
    function simulate(mode) {
      let shares = 0, cash = 0, due = 0, value = 0, capital = 0, paid = 0, earned = 0, costs = 0, traded = 0;
      let unit = 1, high = 1, peak = start, drawdown = 0, top = start, bottom = start, recovered = null;
      let underwater = 0, worst = 0, trades = 0, installment = 0, budget = 0, blocked = 0;
      const positions = new Map(), pending = [], ledger = [];
      for (const [i, [d, price, , , trade]] of rows.entries()) {
        const prev = rows[i - 1] || rows[0], deposit = deposits[i], previous = value;
        const newMonth = !i || month(prev[0]) !== month(d);
        const income = Math.round(cash * ((1 + interest / 100) ** (days(prev[0], d) / 365) - 1));
        earned += income;
        cash += deposit + income;
        capital += deposit;
        const dividend = events.get(d);
        let accrual = 0, posted = 0;
        if (dividend) {
          const [record, , pay, amount] = dividend;
          accrual = cents((positions.get(record) || 0) * amount);
          due += accrual;
          if (pay && accrual) pending.push([pay, accrual]);
        }
        for (let j = pending.length - 1; j >= 0; j--) {
          if (pending[j][0] <= d) posted += pending.splice(j, 1)[0][1];
        }
        paid += posted;
        due -= posted;
        cash += posted;

        // 事先按上次收盘与本次入金定手数；除息扣掉已转成应收的每份金额。
        const reference = Math.max(.001, prev[1] - (dividend && i ? dividend[3] : 0));
        const exposure = cents(shares * reference), base = exposure + cash + due;
        const gap = Math.round(base * ratio) - exposure;
        const scheduled = Math.floor((month(d) - month(start)) / period) !== Math.floor((month(prev[0]) - month(start)) / period);
        let order = 0;
        if (mode === 0) order = i ? 0 : gap;
        if (mode === 1 && newMonth) {
          // 分摊首笔本金，未满一手的预算滚入下期；之后的外部入金不提前使用。
          const count = Math.min(installment + 1, parts);
          budget += Math.round(cents(initial) * ratio * count / parts) - Math.round(cents(initial) * ratio * installment / parts);
          installment = count;
          if (i) budget += Math.round(deposit * ratio);
          order = budget;
        }
        if (mode >= 2) {
          const trigger = mode === 2 ? scheduled : Math.abs(gap) >= base * band / 100;
          order = !i || trigger ? gap : Math.min(deposit, Math.max(0, gap));
        }
        const size = Math.trunc(order / Math.max(1, cents(lot * reference))) * lot;
        let qty = Math.max(-shares, size), gross = 0, cost = 0;
        if (qty && trade === false) { blocked++; qty = 0; }
        if (qty) {
          const charge = amount => Math.max(cents(minimum), Math.round(amount * fee / 10000)) + Math.round(amount * spread / 10000);
          if (qty > 0) {
            const cap = Math.min(cash, mode === 1 ? budget : cash);
            let l = 0, h = qty / lot;
            while (l < h) {
              const n = Math.ceil((l + h) / 2), amount = cents(n * lot * price);
              if (amount + charge(amount) <= cap) l = n; else h = n - 1;
            }
            qty = l * lot;
          }
          gross = cents(price * qty);
          cost = qty ? charge(Math.abs(gross)) : 0;
          if (qty < 0 && cost >= -gross) { qty = gross = cost = 0; blocked++; }
          if (qty) {
            cash -= gross + cost;
            if (mode === 1) budget -= gross + cost;
            shares += qty;
            trades++;
            traded += gross;
            costs += cost;
          }
        }
        positions.set(d, shares);
        value = cash + due + cents(shares * price);
        check(Number.isSafeInteger(value) && cash === capital + paid + earned - traded - costs && cash >= 0 && shares >= 0,
          '账目不平或金额超出计算范围，请检查输入');
        // 先按原有份额收盘估值，入金后再扣交易成本；外部入金不会修复回撤。
        const beforeCost = value + cost;
        unit *= (i ? (beforeCost - deposit) / previous : 1) * value / beforeCost;
        if (unit >= high - 1e-12) {
          if (drawdown && !recovered) recovered = d;
          high = unit;
          peak = d;
        }
        if (unit / high - 1 < drawdown - 1e-12) {
          drawdown = unit / high - 1;
          top = peak; bottom = d; recovered = null;
        }
        if (value < capital) underwater++;
        worst = Math.min(worst, value - capital);
        ledger.push({d, deposit, income, accrual, posted, gross, cost, qty, shares, cash, due, value, capital});
      }
      return {value, capital, shares, cash, due, trades, costs, paid, earned, drawdown, top, bottom, recovered,
        underwater, worst, blocked, ledger, rate: xirr(flows, end, value), total: unit - 1};
    }
    return {stats, flows, results: [0, 1, 2, 3].map(simulate)};
  }

  if (typeof document === 'undefined') { module.exports = {validate, compare}; return; }
  const root = document.getElementById('allocation');
  if (!root) return;
  const $ = id => root.querySelector('#alloc-' + id);
  const names = ['一次持有', '每月定投', '日历再平衡', '偏离再平衡'];
  const fmt = new Intl.NumberFormat('zh-CN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
  const yuan = c => c == null ? '—' : fmt.format(c / 100);
  const pct = (n, digits = 2) => n == null ? '—' : (100 * n).toFixed(digits) + '%';
  const signed = n => `<span class="${n > 0 ? 'up' : n < 0 ? 'down' : ''}">${n > 0 ? '+' : ''}${yuan(n)}</span>`;
  const metrics = items => `<div class="metrics">${items.map(([k, v]) => `<div><span>${k}</span><b>${v}</b></div>`).join('')}</div>`;
  function table(headers, rows) {
    return `<div class="tbl" tabindex="0" role="region" aria-label="${headers[0]}明细，可横向滚动"><table><thead><tr>${headers.map((v, i) =>
      `<th scope="col"${i ? '' : ' class="name"'}>${v}</th>`).join('')}</tr></thead><tbody>${rows.map(row =>
      `<tr><th scope="row" class="name">${row[0]}</th>${row.slice(1).map(v => `<td>${v}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  }
  function download(data, name) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type: 'application/json'}));
    a.download = name + '.json';
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  const fields = [
    ['initial', '首笔本金（元）', 20000, .01, 1e8, .01], ['monthly', '次月起每月入金（元）', 1000, 0, 1e7, .01],
    ['weight', 'ETF 目标（%）', 60, 0, 100, .1], ['band', '偏离带宽（百分点）', 5, .1, 100, .1],
    ['period', '每隔几个月调仓', 3, 1, 120, 1], ['parts', '首笔定投分几个月', 12, 1, 120, 1],
    ['fee', '单边佣金（万分之）', 2, 0, 100, .01], ['minimum', '每笔最低佣金（元）', 5, 0, 1000, .01],
    ['spread', '单边滑点（万分之）', 1, 0, 100, .01], ['interest', '现金年收益（%）', 1, 0, 20, .01],
    ['lot', '每手份数', 100, 1, 1000000, 1]
  ];
  const input = ([key, label, value, min, max, step]) => `<label>${label}<input name="${key}" type="number" required value="${value}" min="${min}" max="${max}" step="${step}"></label>`;

  function evidence(f, rows, stats, esc, sample) {
    const first = rows[0][0], last = rows.at(-1), end = last[0];
    const divs = f.dividends?.filter(r => r[1] >= first && r[1] <= end);
    const pcf = f.pcf.filter(p => p[0] >= first && p[0] <= end);
    const weights = f.weights.filter(w => w.known <= end && (!w.effective || w.effective <= end));
    const status = v => v == null ? '未核' : v ? '允许' : '暂停';
    const sourceLabels = ['腾讯收盘 2024–25', '新浪净值 2024–25', '中证全收益 2024–25', '公开分红表',
      '腾讯收盘 2026', '新浪净值 2026', '中证全收益 2026', '中证指数权重表', '上交所申赎清单'];
    return `<h3>基金跟踪 · ${esc(f.name)}</h3>
      <p class="note">${end} 收盘 ${last[1]} 元，单位净值 ${last[2] ?? '—'}，折溢价 ${pct(stats.premium, 3)}。净值覆盖 ${stats.navCount}/${rows.length}，${esc(f.benchmark || '全收益基准未核')} 覆盖 ${stats.triCount}/${rows.length}。</p>
      ${metrics([['净值含息回报', pct(stats.total)], ['全收益基准', pct(stats.index)], ['累计跟踪差', stats.gap == null ? '—' : (stats.gap * 100).toFixed(2) + ' 个点'], ['单期跟踪误差', pct(stats.error, 3)]])}
      <p class="note">折溢价按同日收盘价 ÷ 单位净值 − 1。跟踪按除息日净值再投，与全收益指数逐期比较，误差为收益差的样本标准差，未年化。基金内费用已反映在净值中。</p>
      <details><summary>分红与申赎 · ${divs ? divs.length + ' 次除息' : '分红未核'}，${pcf.length ? pcf.length + ' 期清单' : '申赎未核'}</summary>
      ${divs?.length ? table(['权益登记', '除息', '发放 / 到账', '每份（元）'], divs.map(([r, d, p, a]) => [r, d, p ? p + (p > end ? ' · 待发' : '') : '未核', a])) : ''}
      <p>登记日收盘份额决定权益。除息记应收，按发放日或其后首个样本日转现金，未核到账的保留应收。${sample ? '示例按公开发放日模拟，个人账户到账时间未核。' : ''}高派息不等于高总回报，仍要核查成分公司的现金覆盖与持续性。</p>
      ${pcf.length ? table(['清单日', '申购', '赎回', '最小申赎份额'], pcf.map(p => [p[0], status(p[1]), status(p[2]), p[3] ?? '未核'])) : ''}
      <p>一级市场申赎仅按清单日展示，其他日期未核。情景只模拟场内交易，申赎开放不代表场内一定能成交。</p></details>
      <details><summary>历史成分与权重 · ${weights.length ? weights.length + ' 期可见' : '未核'}</summary>
      <p>权重是指数截面，不代表基金实际持仓。只展示截至区间末已可见的快照，不把后来成分套回历史。${sample ? '权重文件于 2026-12-01 晚更新，以次日为可见日，调样实际生效日未核。' : ''}</p>
      ${weights.slice().reverse().map(w => {
        const members = w.members.slice().sort((a, b) => b[2] - a[2]);
        const top = members.slice(0, 10).reduce((s, m) => s + m[2], 0);
        return `<details><summary>${w.asOf} · ${members.length} 只 · 前 ${Math.min(members.length, 10)} 占 ${top.toFixed(2)}%</summary><p>可见 ${w.known} · 调样生效 ${w.effective || '未核'}</p>${table(['代码', '成分', '权重（%）'], members.map(m => [esc(m[0]), esc(m[1]), m[2]]))}</details>`;
      }).join('')}</details>
      <details><summary>数据来源与缺口</summary><p>${sample ? '2026-12-13 采集。分红据公开表摘录，除息变动与单位净值、指数交叉检查；未逐份核公告。权重及申赎链接为滚动更新地址。' : '导入资料由用户提供，仅检查格式、数值和日期关系。'}</p>
      <p>基金规模、实际价差、实时流动性、折算和投资者税负未核。未核完整交易日历或各字段历史发布时间，仅供日终回看。</p>
      ${sample ? `<div class="actions">${f.sources.map((s, i) => `<a target="_blank" rel="noopener noreferrer" href="${esc(s)}">${sourceLabels[i]}</a>`).join('')}</div>` : f.sources.map(s => `<p>${esc(s)}</p>`).join('')}
      <button class="more" id="alloc-export" type="button">导出行情与依据</button></details>`;
  }

  function render(f, rows, cfg, sample, esc) {
    // 补来的行情没有同步分红证明时，不能把未核当作期间未分红。
    if (sample && f.dividendEnd && rows.at(-1)[0] > f.dividendEnd) f = {...f, dividends:null};
    const {stats, flows, results} = compare(f, rows, cfg);
    const capital = results[0].capital, end = rows.at(-1)[0];
    const recovery = r => !r.drawdown ? '无回撤' : r.recovered ? `${days(r.top, r.recovered)} 天` : `未恢复 · 已 ${days(r.top, end)} 天`;
    const note = !f.dividends ? `分红未核，以下仅为价格情景，不能据此评价含息回报。${sample && f.dividendEnd ? '含息资料截至 '+esc(f.dividendEnd)+'。' : ''}` : '';
    $('results').innerHTML = `<h3>${esc(f.name)} · ETF ${cfg.weight}% / 现金 ${+(100 - cfg.weight).toFixed(1)}%</h3>
      <p class="note">${sample ? '公开行情示例' : '本地导入 · 来源未复核'}　${rows[0][0]} 至 ${end}，${rows.length} 期。四组同日入金 ${flows.length} 次，合计 <b>${yuan(capital)} 元</b>。${note}</p>
      ${table(['配置方式', '净损益（元）', '最大回撤', '恢复前高', '期末资产（元）', '资金年化', '总费用（元）'], results.map((r, i) =>
        [names[i], signed(r.value - capital), pct(r.drawdown), recovery(r), yuan(r.value), pct(r.rate), yuan(r.costs)]))}
      <p class="note">${stats.value == null ? '全收益点位不完整，无法计算同额入金基准。' : `同日同额全部投入全收益指数，期末 ${yuan(stats.value)} 元（理论对照，允许碎份，不扣交易费）。`} 资金年化按实际入金日计算 XIRR，不满一年不外推。</p>
      <details><summary>持有体验与费用 · 本金亏损、回撤起止、现金余量</summary>
      ${table(['方式', '低于本金期数', '最差浮亏（元）', '剔除入金回报', '前高', '低谷', '恢复日'], results.map((r, i) =>
        [names[i], `${r.underwater}/${rows.length}`, yuan(r.worst), pct(r.total), r.drawdown ? r.top : '—', r.drawdown ? r.bottom : '—', r.recovered || '—']))}
      <p>按单位化资产计算最大回撤；恢复期为该次前高到重新达到前高的自然日。低于本金按各期末资产和当时累计本金比较。</p>
      ${table(['方式', '持有份额', '可用现金', '分红已收', '分红应收', '现金收益', '成交笔数', '受限未成交', '费用与滑点'], results.map((r, i) =>
        [names[i], r.shares, yuan(r.cash), yuan(r.paid), yuan(r.due), yuan(r.earned), r.trades, r.blocked, yuan(r.costs)]))}
      <p>受限仅计明确不可交易或费用不低于卖出金额。期末按持有市值加现金及应收，不假设全部卖出。</p></details>
      <details id="alloc-book"><summary>逐笔查账 · 入金、成交与分红</summary>
      <div class="fields"><label>查看方式<select id="alloc-mode">${names.map((s, i) => `<option value="${i}">${s}</option>`).join('')}</select></label>
      <label>年份<select id="alloc-year">${[...new Set(rows.map(r => r[0].slice(0, 4)))].map(s => `<option>${s}</option>`).join('')}</select></label></div>
      <p>金额为元，买入为正、卖出为负。现金变化 = 入金 + 利息 + 到账 − 成交额 − 费用。</p><div id="alloc-ledger"></div></details>
      <details><summary>这四种情景怎么算？</summary>
      <p>一次持有只在起点按目标配置，后续入金留现金。定投把首笔的 ETF 预算分 ${cfg.parts} 个月，后续入金按目标比例追加，余额滚存。两组分红留现金。</p>
      <p>再平衡组优先用新增现金补缺口；日历组从起始月算每 ${cfg.period} 个月重置，偏离组在入金后与目标相差至少 ${cfg.band} 个百分点时重置。每月取首个样本日，整月缺档不补入金。</p>
      <p>按上次收盘（除息扣每份派现）估算整手数量，首期按当期价。假设本期收盘可成交，买入限实际可用现金。单边佣金万 ${cfg.fee}，最低 ${cfg.minimum} 元，另加滑点万 ${cfg.spread}；每手 ${cfg.lot} 份。闲置现金按年 ${cfg.interest}% 计息，逐期四舍五入到分。</p>
      <p>缺少成交状态按可成交假设；明确停牌不成交，错过的计划不追单。回看未模拟盘口、队列及成交容量，不能当作实盘结果。</p></details>
      ${evidence(f, rows, stats, esc, sample)}`;
    function ledger() {
      const entries = results[Number($('mode').value)].ledger.filter(x => x.d.startsWith($('year').value));
      $('ledger').innerHTML = table(['日期', '入金', '成交份额', '成交额', '费用', '利息', '新增应收', '到账', '份额', '现金', '应收余额', '资产'],
        entries.map(x => [x.d, yuan(x.deposit), x.qty, yuan(x.gross), yuan(x.cost), yuan(x.income), yuan(x.accrual), yuan(x.posted), x.shares, yuan(x.cash), yuan(x.due), yuan(x.value)]));
    }
    $('book').ontoggle = () => { if ($('book').open) ledger(); };
    $('mode').onchange = $('year').onchange = ledger;
    $('export').onclick = () => download(f, f.code);
  }

  function mount() {
    if (root.childElementCount || !window.desk) return;
    const {day, allocation, esc} = window.desk;
    const funds = [...(allocation?.funds || [])], builtIn = funds.length;
    root.innerHTML = `<h2>长期配置</h2>
      <form id="alloc-form" class="panel pad">
      <div class="fields"><label>研究标的<select id="alloc-fund"></select></label>${fields.slice(0, 3).map(input).join('')}</div>
      <details><summary>区间、定投节奏与再平衡条件</summary><div class="fields">
      <label>开始日期<input id="alloc-from" type="date" required></label><label>结束日期<input id="alloc-to" type="date" required></label>
      ${fields.slice(3).map(input).join('')}</div></details>
      <div class="actions"><button class="more pri" type="submit">比较四种方式</button><button class="more" id="alloc-reset" type="button">恢复示例参数</button>
      <button class="link" id="alloc-open" type="button">导入其他 ETF</button></div>
      <p class="note" id="alloc-message" role="status"></p></form>
      <details id="alloc-import"><summary>本机导入与模板</summary>
      <p>每份 JSON 对应一只沪深 ETF。只在当前页面计算，刷新后请重新导入。示例文件为虚构数据；可导出真实示例对照格式。</p>
      <div class="actions"><button class="more" id="alloc-template" type="button">下载 JSON 模板</button><label>选择 JSON 文件<input id="alloc-file" type="file" accept=".json,application/json"></label></div>
      <p id="alloc-status" role="status"></p>
      <p>rows 按日期升序：[日期，未复权收盘，单位净值，全收益点位，场内可交易]，后三项可填 null。benchmark 名称注明“全收益”。停牌保留估值并填 false，含拆并份额的区间请分开处理。</p>
      <p>dividends：[登记日，除息日，到账日或 null，每份现金元]，无派息填 []，未核填 null。pcf：[日期，可申购，可赎回，最小份额]。状态用 true、false 或 null。</p>
      <p>weights 每期含 asOf 截面日、known 可见日、effective 调样生效日（未知填 null）、members 完整的 [代码，名称，权重百分数] 列表。日期 YYYY-MM-DD，截至 ${esc(day)}。sources 填出处。</p></details>
      <div id="alloc-results"></div>`;
    const select = $('fund'), form = $('form');
    function refresh() {
      const index = select.selectedIndex, f = funds[index];
      $('results').replaceChildren();
      try {
        check(f, '此日期没有可用的内置区间，请导入历史行情。');
        const rows = f.rows.filter(r => r[0] >= $('from').value && r[0] <= $('to').value);
        check(rows.length > 1, '所选区间至少需要两期行情。');
        const cfg = Object.fromEntries(fields.map(([k]) => [k, form.elements.namedItem(k).valueAsNumber]));
        render(f, rows, cfg, index < builtIn, esc);
        $('message').textContent = '已按当前参数计算。金额为人民币，行情回看与情景假设分开列示。';
      } catch (e) { $('message').textContent = e.message; }
    }
    function choose() {
      const f = funds[select.selectedIndex];
      if (f) {
        for (const k of ['from', 'to']) {
          const el = $(k);
          el.min = f.rows[0][0]; el.max = f.rows.at(-1)[0];
          el.value = k === 'from' ? el.min : el.max;
        }
      }
      if (!f || form.checkValidity()) refresh();
    }
    function option(f, i) { select.add(new Option(`${i < builtIn ? '' : '导入 · '}${f.name} ${f.code}`, String(i))); }
    funds.forEach(option);
    form.oninput = () => {
      $('results').replaceChildren();
      $('message').textContent = '参数已改，点「比较四种方式」更新结果。';
    };
    form.onsubmit = e => { e.preventDefault(); refresh(); };
    select.onchange = choose;
    $('reset').onclick = () => { form.reset(); choose(); };
    $('open').onclick = () => { $('import').open = true; $('template').focus(); };
    $('template').onclick = () => download({code: 'sh500000', name: '虚构模板 ETF', priceType: 'raw', benchmark: '示例全收益指数',
      sources: ['模板演示，请替换全部数据及出处'], rows: [['2024-01-02', 2, 2, 1000, true], ['2024-01-03', 1.9, 1.9, 1000, true], ['2024-01-04', 1.95, 1.95, 1026.32, true]],
      dividends: [['2024-01-02', '2024-01-03', '2024-01-04', .1]], pcf: [['2024-01-02', true, false, 100000]],
      weights: [{asOf: '2024-01-02', known: '2024-01-03', effective: '2024-01-02', members: [['000001', '示例甲', 60], ['000002', '示例乙', 40]]}]}, 'ETF-导入模板');
    $('file').onchange = async e => {
      const file = e.target.files[0];
      if (!file) return;
      try {
        const f = validate(JSON.parse((await file.text()).replace(/^\uFEFF/, '')), day);
        option(f, funds.length);
        funds.push(f);
        select.selectedIndex = funds.length - 1;
        choose();
        $('status').textContent = `已载入 ${f.name}，共 ${f.rows.length} 期。`;
      } catch (err) { $('status').textContent = '导入失败：' + err.message; }
      e.target.value = '';
    };
    choose();
  }
  document.addEventListener('desk:view', e => { if (e.detail === 'allocation') mount(); });
  if (!root.hidden) mount();
})();
