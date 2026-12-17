const planRules = (() => {
  const methods = ['短线接力', '波段趋势', '均值回归', '事件驱动', '成长投资', '价值投资', '红利投资', '指数配置'];
  const fields = {
    state:'当前判断', due:'下次复核', benchmark:'比较对象', reason:'原始理由', counter:'反证与失效条件',
    trigger:'首次投入条件', add:'加仓需要的新证据', trim:'减仓条件', leave:'清仓与未成交处理',
    entry:'计划价格（元）', exit:'失效价格（元）', risk:'最大损失（元）', low:'估值下界（元）', high:'估值上界（元）',
    variable:'宏观或行业变量', transmission:'传导方向和滞后', release:'数据公开日', observed:'本次读数与单位',
    source:'资料来源与版本', change:'本次改变了什么', result:'执行、偏差与结果'
  };
  const numbers = ['entry','exit','risk','low','high'];
  const states = ['观察中','未触发','待核资料','条件成立','持有中','待减仓','已失效','已结束'];
  const today = () => new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai'}).format(new Date());
  function validDate(value) {
    return /^\d{4}-\d\d-\d\d$/.test(value) && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0,10) === value;
  }
  function valid(p) {
    return p && typeof p.id === 'string' && p.id && followCode(p.code) && methods.includes(p.method) && states.includes(p.state)
      && validDate(p.day) && validDate(p.asof) && validDate(p.due) && (!p.release || validDate(p.release))
      && p.asof <= today() && p.day <= p.asof && (!p.release || p.release <= p.asof)
      && typeof p.reason === 'string' && p.reason.trim() && typeof p.counter === 'string' && p.counter.trim()
      && Object.keys(fields).every(k => numbers.includes(k) ? p[k] == null || Number.isFinite(p[k]) && p[k] >= 0 : p[k] == null || typeof p[k] === 'string')
      && (p.low == null || p.high == null || p.low <= p.high) && (p.close == null || Number.isFinite(p.close) && p.close > 0);
  }
  const open = p => !['已失效','已结束'].includes(p.state);
  const current = plans => [...new Map(plans.map(p => [p.code+p.method,p])).values()];
  return {methods, fields, numbers, states, today, validDate, valid, current, open};
})();

// 只用于设备内显示。行情请求和后台交接仍由用户明确标记的名单决定。
function personalStocks(day, bookDates) {
  const warnings = [], tags = new Map(), marked = new Set(), held = new Set(), closed = new Set();
  const read = (key, fallback) => JSON.parse(localStorage.getItem(key) ?? JSON.stringify(fallback));
  const object = x => x && typeof x === 'object' && !Array.isArray(x);
  let selected = [], followed = [], plans = [], history = [], selectionError = false;
  const ledger = (key, fallback) => read('ashare.decision.v1.' + key, fallback);
  try {
    const saved = ledger('plans', []);
    if (Array.isArray(saved)) history = saved;
    if (!Array.isArray(saved) || !saved.every(planRules.valid)) throw Error();
    plans = planRules.current(saved).filter(planRules.open).sort((a,b) => a.due.localeCompare(b.due));
    for (const p of plans) tags.set(p.code, '研究计划');
  } catch { warnings.push('研究计划读取不完整'); }
  try {
    const picks = read('ashare-picks:' + day, {}).picks ?? [];
    selected = [...new Set(picks.filter(followCode))];
    for (const c of selected) tags.set(c, '已选');
  } catch { warnings.push('当日勾选读取不完整'); }
  try {
    const saved = read(FOLLOW_KEY, {});
    if (!object(saved) || ('watch' in saved && !Array.isArray(saved.watch))) throw Error();
    followed = followCodes(saved);
    for (const c of followed) tags.set(c, '关注');
    if (saved.watch?.some(c => !followCode(c))) throw Error();
  } catch { selectionError = true; warnings.push('关注读取不完整'); }
  try {
    const marks = read(ADV_KEY, {});
    if (!object(marks)) throw Error();
    for (const [c, v] of Object.entries(marks)) if (followCode(c) && object(v)) marked.add(c);
    if (marked.size !== Object.keys(marks).length) throw Error();
  } catch { selectionError = true; warnings.push('持仓标记读取不完整'); }
  for (const c of marked) tags.set(c, '持仓');
  try {
    const rows = ledger('journal', []);
    if (!Array.isArray(rows) || rows.length) {
      const core = journalCore({day, bookDates, read: key => key === 'plans' ? history : ledger(key, [])});
      const trades = core.normalize(rows), book = core.replay(trades, day, core.dated, {});
      for (const lot of book.open) { held.add(lot.code); tags.set(lot.code, '持仓'); }
      for (const r of trades) if (r.type === '卖出' && !held.has(r.code)) closed.add(r.code);
      for (const c of closed) if (marked.has(c)) {
        tags.set(c, '标记待核');
        warnings.push(`${c.slice(2)} 账本已清仓，持仓标记待核`);
      }
      if (book.checks.some(x => x.qty || x.money)) warnings.push('账本对账不符，持仓待核');
    }
  } catch { warnings.push('账本无法核验，持仓可能不完整'); }
  const positions = [...tags.keys()].filter(c => tags.get(c) === '持仓');
  const labels = c => [held.has(c) && '账本持仓', marked.has(c) && (closed.has(c) ? '已清仓，标记待核' : '手动标持仓'),
    followed.includes(c) && '关注', selected.includes(c) && '已选', ...plans.filter(p => p.code === c).map(p =>
      `${p.method} · ${p.due} ${p.due <= planRules.today() ? '待复核' : '复核'}`)].filter(Boolean).join(' · ');
  return {tags, warnings, selected, followed, marked, held, closed, positions, plans, labels, selectionError};
}

function personalKey(key, day) {
  return !key || [ADV_KEY, FOLLOW_KEY, 'ashare-picks:' + day, 'ashare.decision.v1.journal', 'ashare.decision.v1.plans'].includes(key);
}
