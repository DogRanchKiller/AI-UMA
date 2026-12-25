(() => {
  'use strict';
  const d = window.desk, {simulation:s, esc, stocks} = d;
  const p = s.plan, {market, risk, rows} = p;
  const money = n => n == null ? '待核' : (n/100).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
  const pct = n => n == null ? '—' : n.toFixed(2)+'%';
  const opening = Date.parse(p.target+'T09:25:00+08:00');
  const expired = () => !s.issue && (!!s.status || Date.now() >= opening);
  const state = () => s.issue || (expired() ? (p.sealed ? '开盘已过 · 等待结算' : '预览已过期 · 未封存') : p.sealed ? '已封存' : '预览 · 未封存');
  const planByCode = new Map(rows.map(r=>[r.code,r]));
  const trialByCode = new Map((s.trial?.rows || []).map(r=>[r.code,r]));
  const fullByCode = new Map((s.rescreen?.rows || []).map(r=>[r.code,r]));
  const order = r => esc(r.action)+(r.qty?` ${r.qty} 股`:'');
  const date = p.target || '日期待核';
  function factors(e) {
    if (!e) return '';
    return `<p><b>${esc(e.stage)}</b> · 较 20 日线 ${pct(100*e.gap)}。${esc(e.industry)}。</p>
      <p>主力净流入占成交额 ${pct(e.share*100)}，占${e.estimated?'估算':''}流通市值 ${pct(e.size*100)}。${esc(e.pace)}。</p>
      <p>此前 ${e.days} 日，收盘高于现价的交易日占成交量 ${pct(e.above)}。${e.wall==null?'没有达到门槛的上方密集区。':`最近上方成交密集区约 ${e.wall.toFixed(2)} 元。`}</p>
      <p>按区间上沿 ${money(e.high)} 元买一手，情景价 ${money(e.target)} 元，含费净损益 ${money(e.gain)} 元，止损情景损失 ${money(e.loss)} 元。<b>盈亏比 ${e.ratio.toFixed(2)}∶1</b> · 综合分 ${e.score.toFixed(2)}。</p>`;
  }
  function criteria() {
    return `<details id="sim-criteria"><summary>多因素规则与仓位分配</summary>
      <p>综合分比较资金占比、上下午变化、行业、走势阶段、上方成交量、财务等风险和含费盈亏比。流通市值优先用涨停池数据，否则按成交量与换手率估算。20 日涨幅达 40% 或高出 20 日线至少 20%，同时行业偏弱或资金减弱时不新增。</p>
      <p>按前 60–120 日复权收盘价归集成交量，每 2% 一档，占总量至少 10% 算密集区，不能代表真实持仓成本。情景价按收盘加 14 日平均波幅的 2.5 倍（短线）、4.5 倍（波段）或 6 倍（成长、价值），回归用 20 日线，均受最近上方密集区限制。</p>
      <p>只比较情景，不预测收益。按一手扣双边费用，盈亏比不足 1∶1 或综合分不为正不新增。按综合分先给未持有的策略各试一手，再分配其他候选，最后才补第二手。仓位按市值算，预占另含买费。单选为第一笔可分配的一手。</p></details>`;
  }
  function detail(r, individual=false, trial=false) {
    const c = r.code, buy = r.qty && r.budget, warn = [...r.against,...(r.caution || [])];
    const gap = d.study.methods?.[d.methods.indexOf(r.method)]?.total?.gap;
    return `<details class="sim-row"><summary><span><b>${individual?(trial || 'D1 模拟'):esc(r.name)}</b><small>${esc(r.method)}</small><strong>${r.qty && !trial?`<span data-sim-past>${expired()?'原预案 · ':''}</span>`:''}${order(r)}</strong></span></summary>
      ${individual?`<p>${date} 开盘 · ${trial?'仅对照，不执行':`<span data-sim-state>${esc(state())}</span>`}</p>`:''}
      <p>${c.slice(2)} · ${esc(r.sector || '行业待核')}　${esc(r.reason)}${r.held?` · 现有 ${r.held} 股`:''}</p>
      ${factors(r.entry)}
      ${buy?`<p><b>${date} 开盘 ${money(r.low)}–${money(r.high)} 元</b>，超区间或开盘涨停放弃，不追单。含费最多占用 ${money(r.budget)} 元，压力损失 ${money(r.risk)} 元。</p>`:
        r.qty?`<p>${date} 开盘模拟卖出，开盘跌停或无有效报价不成交，保留待卖记录。</p>`:''}
      ${r.why.length?`<p>依据：${esc(r.why.join('；'))}。</p>`:''}
      ${warn.length?`<p>反证与风险：${esc(warn.join('；'))}。</p>`:''}
      ${r.missing.length && r.held?`<p>待核：${esc(r.missing.join('、'))}。</p>`:''}
      ${r.daysMax && (buy || r.held)?`<p>收盘复核：${r.stop?`当前止损位 ${money(r.stop)} 元。`:''}${buy?`按成交价下方 7% 设止损，按区间上沿成交对应 ${money(r.stopMax)} 元，加仓不下调。`:''}触及止损、${esc(r.exit)}或满 ${r.daysMax} 个交易日，下一交易日开盘尝试退出。</p>`:''}
      ${gap!=null?`<p>相关历史方法比主板 ${gap>=0?'+':''}${gap.toFixed(2)} 个百分点。条件与 D1 不同，<a href="#study">查看方法验证</a>。</p>`:''}
      ${stocks[c]?`<p>${individual?'':`<a href="#overview/${c}">走势与同行</a>　`}<a href="#company/${c}">财报与公告原文</a>　<a href="#risk/${c}">仓位试算</a></p>`:''}</details>`;
  }
  d.simStock = c => {
    const r = planByCode.get(c), method = p.scan[c];
    const t = trialByCode.get(c), f = fullByCode.get(c);
    const full = f?detail(f,true,'完整重筛'):s.rescreen && t?'<p class="note">完整重筛 · 未进入新版榜外短名单</p>':'';
    const original = r?detail(r,true):f?'<p class="note">原版未入围，本次另行补查。</p>':`<p class="note">D1 模拟 · ${method?esc(method)+'符合量价条件，未进入补数范围，暂不判断':method==null?'量价或同行样本不足，暂不判断':'未触发短线、波段或回归条件，未做完整财报复核'}</p>`;
    return `<div class="sim-stock">${full}${t && (!f || f.qty!==t.qty || f.reason!==t.reason)?detail(t,true,'固定原名单'):''}${original}</div>`;
  };
  function review(h) {
    const trades = h.trades.map(t=>{
      const r = h.original[t.code], q = h.review[t.code];
      const condition = !r ? '原预案缺档或与结算不符，仅看账本' : r.low && r.high ?
        `V${r.version} 区间 ${money(r.low)}–${money(r.high)} 元，涨停不买` : `V${r.version} 卖出，跌停不成交`;
      const result = t.price ? `费用 ${money(t.fee)} 元${t.realized==null?'':'，已实现 '+money(t.realized)+' 元'}` : '盘中触价不补成交';
      return `<details class="sim-execution"><summary><span>${esc(t.name)} · ${order(t)}</span>　<span>${t.price?`模拟成交 ${money(t.price)} 元`:`未成交：${esc(t.reason)}`}</span></summary>
        <p><b>D1 开盘</b>　${condition}。${t.opening==null?'开盘价待核':`开盘 ${money(t.opening)} 元`}，${result}。</p>
        <p><b>四榜对照</b>　${esc(q.board)}。</p>
        <p><b>当日存档</b>　${esc(q.snapshots)}${esc(q.close)}。<br>${esc(q.minutes)}。</p>
        <p>四榜条件不参与 D1 成交判定。采样间走势未知，缺档不补成交。</p>
        ${r?`<details><summary>${esc(t.method)} · 封存依据与退出条件</summary>
          <p>${esc(r.sealed.slice(0,16).replace('T',' '))} 封存 · ${esc(t.trigger)}</p>
          <p>${esc(r.why.join('；'))}${r.exit?'。退出条件：'+esc(r.exit):''}</p></details>`:`<p>${esc(t.method)} · ${esc(t.trigger)}</p>`}</details>`;
    });
    const checks = Object.entries(h.checks).filter(([c])=>!h.review?.[c]).map(([c,q])=>`<p>${esc(stocks[c]?.name || c)} · 竞价 ${pct(q.auction)}，午间 ${pct(q.midday)}，${q.samples?`${q.samples} 档有效报价 ${q.low}–${q.high} 元`:'分钟报价待核'}</p>`);
    const missed = h.trades.filter(t=>!t.price).length;
    return `<details><summary>${h.day}　${money(h.equity)} · ${h.paused?'停采，没有交易':h.planned?trades.length+' 笔指令':'未封存'}${missed?' · 未成交 '+missed+' 笔':''}</summary>${trades.join('')||'<p>无模拟指令。</p>'}${checks.join('')}</details>`;
  }
  d.simAttribution = () => `<div class="panel pad"><h2>D1 模拟成交复核 <small>独立于个人账本</small></h2>
    <p>${s.sessions?`已结算 ${s.sessions} 日，成交 ${s.fills} 笔，累计费用 ${money(s.fees)} 元。${esc(s.pnl)}。`:
      `等待首日结算。${esc(date)} ${esc(state())}，${rows.filter(r=>r.qty).length} 笔模拟预案。`}</p>
    ${s.history.map(review).join('')}</div>`;
  function ledger() {
    const positions = Object.values(s.account.positions);
    return `<details id="sim-book"><summary>模拟账户与跟踪　${money(s.equity)}${s.equity==null?'':' 元'} · ${s.fills} 笔成交</summary>
      <p>本金 ${money(s.capital)} 元 · 现金 ${money(s.account.cash)} 元 · ${positions.length?positions.length+' 只持仓':'空仓'}</p>
      ${positions.map(v=>`<p>${esc(v.name)} ${v.qty} 股 · 第 ${v.days} 日 · 含费成本 ${money(v.cost/v.qty)} · 止损 ${money(v.stop)} · ${v.stale?esc(v.stale):'浮盈亏 '+money(v.mark*v.qty-v.cost)+' 元'}</p>`).join('')}
      <p>${s.sessions?`已结算 ${s.sessions} 日 · 相对空仓 ${s.equity==null?'待核':pct(100*(s.equity/s.capital-1))} · 最大回撤 ${pct(s.worst)} · ${esc(s.pnl)} · 累计费用 ${money(s.fees)} 元`:'等待首个交易日结算，暂无收益和回撤数据。'}</p>
      ${s.history.length?`<h3>最近结算 <small>竞价、分钟与午间只作事后核对</small></h3>${s.history.map(review).join('')}`:''}
      <h3>同条件对照</h3>
      ${s.comparison.map(r=>`<p>${r.days} 日 · ${esc(r.group)}　${pct(r.net)}　${r.n}/${r.total} 只次可比 · ${r.sessions} 个入场日</p>`).join('') || '<p>尚无到期样本。</p>'}
      <p>成交、等待、买入未成交和开盘前已收存的人工锁定，统一按开盘一手、隔 1 / 3 / 5 / 20 个交易日开盘退出，扣双边费用后按入场日等权。开盘涨停买不到、跌停卖不出、权益变化或缺价的样本不算收益。对照不等于账户实绩。</p></details>`;
  }
  function selection(t) {
    const selected = t.rows.filter(r=>r.qty && r.budget);
    return `<p>复核 ${t.rows.length} 只 · ${selected.length} 只入选${t.single?' · 只选一只：<b>'+esc(stocks[t.single].name)+'</b>':''}</p>
      ${selected.map(r=>detail(r,false,true)).join('')}
      <dl class="trial-risk"><div><dt>仓位</dt><dd>${pct(t.risk.weight)}</dd></div>
        <div><dt>含费预占（元）</dt><dd>${money(t.risk.reserved)}</dd></div>
        <div><dt>压力损失（元）</dt><dd>${money(t.risk.risk)}</dd></div></dl>`;
  }
  function comparison(t) {
    const full = s.rescreen;
    const prior = rows.filter(r=>r.qty && r.budget).map(r=>trialByCode.get(r.code));
    const other = (full || t).rows.filter(r=>r.entry && !r.qty && !prior.some(old=>old.code===r.code));
    return `<div class="sim-summary" id="sim-trial"><h2>${full?'完整重筛':'固定原名单试算'} <small>仅对照，不执行</small></h2>
      ${selection(full || t)}
      ${prior.map(r=>`<p><a href="#overview/${r.code}">${esc(r.name)}</a>　${full && !fullByCode.has(r.code)?'未入围，按原名单复核':order(r)} · ${esc(r.reason)}</p>`).join('')}
      ${full?`<details id="sim-fixed"><summary>固定原名单对照 · ${t.rows.length} 只</summary>
        <p>上方按资金占成交额和流通市值的比例重筛榜外股票，另补查 ${full.added} 只（${esc(full.updated.slice(0,16).replace('T',' '))}，资料截至 ${d.day}）。下方固定原候选，只换选股和仓位规则。</p>${selection(t)}</details>`:''}
      ${other.length?`<details><summary>其他通过初筛的股票 · ${other.length} 只</summary>${other.map(r=>detail(r,false,true)).join('')}</details>`:''}
      ${criteria()}</div>`;
  }
  function portfolio() {
    const a = s.portfolio;
    if (s.issue) return '';
    const reasons = a.reasons.map(([reason,n])=>`${esc(reason)}（${n} 只）`).join('、');
    return `<p>${esc(a.label)}</p>
      ${a.remaining==null?'':`<dl class="trial-risk"><div><dt>含费预占（元）</dt><dd>${money(risk.reserved)}</dd></div>
        <div><dt>剩余现金（元）</dt><dd>${money(a.remaining)}</dd></div><div><dt>预案仓位</dt><dd>${pct(risk.weight)}</dd></div></dl>
        <p>跌 10% 时，压力损失 ${money(risk.risk)}&nbsp;元，限额 ${money(a.limit)}&nbsp;元。</p>`}
      <details id="sim-risk"><summary>现金与风险 · 未新增的原因</summary>
        ${a.remaining==null?'<p>持仓估值待核，暂不计算组合风险。</p>':`<p>模拟现金 ${money(s.account.cash)} 元。买入按上沿含费预占，卖出成交前保留原仓风险，不计卖款。</p>
          <p>原持仓压力损失 ${money(a.current)}&nbsp;元。计入预案后，${a.headroom<0?'超出限额':'剩余额度'} ${money(Math.abs(a.headroom))}&nbsp;元。压力损失按含费成本估算，实际损失可能更高。</p>`}
        ${reasons?`<p>${reasons}。</p>`:''}</details>`;
  }
  d.simSummary = () => {
    const main = rows.filter(r=>r.qty || r.held), rest = rows.filter(r=>!r.qty && !r.held);
    const orders = main.filter(r=>r.qty).length;
    return `<div class="sim-summary"><h2>D1 模拟预案 <small>独立模拟 · <span data-sim-state>${esc(state())}</span></small></h2>
      <p>${esc(market.label)}${market.limit?` · 仓位上限 ${market.limit}%`:''}</p>
      ${p.single?`<p>只选一只：<b>${esc(planByCode.get(p.single).name)}</b></p>`:''}
      <h3>${date} 开盘 <small>${orders?orders+' 笔预案 · 仅限这次开盘':s.issue?'暂停执行':'没有新指令'}</small></h3>
      ${main.map(r=>detail(r)).join('')}
      ${portfolio()}
      <p>${window.top === window ? '<a href="盘中.html#watch">盘中核验</a>　<a href="历史.html#mine">回看两版计划</a>' : '盘中核验与两版计划回看仅限本机'}　<a href="#journal">D1 成交与未成交</a></p>
      <details id="sim-screen"><summary>筛选依据 · 等待 ${p.counts['等待']||0} 只 · 待核 ${p.counts['待核']||0} 只</summary>
        <p>${esc(market.note)}。${market.sector?'当日行业涨幅中位数前三：'+esc(market.sector)+'。':''}</p>
        <p>扫描 ${Object.keys(p.scan).length+rows.filter(r=>r.close).length} 只，逐项复核 ${rows.length} 只。另有 ${p.outside} 只触发量价条件，未入围补数。${esc(p.funds.join('；'))}。指数仅观察。</p>
        <p>短线看封板和量能，波段看突破或回踩，回归看重返波动带；成长与价值看中长期走势、利润、经营现金流与估值。公告按标题筛查，未读全文。数据缺口不作利好。</p>
        ${p.version===2?criteria():''}
        <p>${p.version===1?'原版先核持仓，再按主力净额从高到低分配。':''}不预支卖款。单股不超过净值 20%，同行业不重复建仓。跌 10% 情景下单股损失限 400 元，组合限净值 4%，不是最大可能损失。${risk.weight!=null?`按买入上限、不扣拟卖仓位计 ${pct(risk.weight)}。`:''}</p>
        <p>盘后按开盘价模拟，T+1。佣金万 2.5、最低 5 元，过户费十万分之一、卖出印花税万 5。未计滑点和排队。${p.sealed?`封存于 ${esc(p.sealed.slice(0,16).replace('T',' '))}，补数 ${esc(p.dataTime?.replace('T',' ')||'待核')}。`:'晚间任务封存后才参与结算。'}</p>
        ${rest.map(r=>detail(r)).join('')}</details>${ledger()}</div>${s.trial?comparison(s.trial):''}`;
  };
  function refreshTime() {
    for (const el of document.querySelectorAll('[data-sim-state]')) el.textContent = state();
    for (const el of document.querySelectorAll('[data-sim-past]')) el.textContent = expired() ? '原预案 · ' : '';
  }
  if (opening > Date.now()) setTimeout(refreshTime, opening - Date.now() + 1);
  window.addEventListener('pageshow', refreshTime);
  document.addEventListener('visibilitychange', refreshTime);
})();
