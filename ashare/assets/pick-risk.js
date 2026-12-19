(() => {
  const d = window.desk, {esc, stocks, supplement} = d;
  const host = document.getElementById('pick-risk');
  const money = cents => (cents/100).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
  const sources = [{day:d.day,replay:false}];
  if (supplement?.recap) sources.push({day:supplement.day,replay:true});
  const label = s=>`${s.day.slice(5).replace('-','/')} ${s.replay?'事后清单':'复盘草稿'}`;
  let staleBook = false;

  function render() {
    host.hidden = document.getElementById('desk-brief').hidden;
    if (host.hidden) return;
    const route = pickList.route();
    if (!route) {
      host.innerHTML = sources.map(source=>{
        const {codes,hash} = pickList.read(source);
        return codes.length ? `<a href="${hash}">${label(source)} · 核对 ${codes.length} 只 ›</a>` : '';
      }).join('');
      host.hidden = !host.innerHTML;
      return;
    }
    if (!sources.some(s=>s.day===route.day && s.replay===route.replay)) {
      host.innerHTML = `<p>清单日期与本页行情不匹配。正式收盘档为 ${d.day}。</p><a href="#overview">返回概览</a>`;
      return;
    }
    const {day,replay} = route, {codes,hash,note} = pickList.read(route);
    host.innerHTML = `<h2>${label(route)} · 组合核对</h2><div class="actions">
      ${codes.length?`<a href="AI研究.html${hash}">批量研究</a>`:''}<a href="${pickList.back(day,replay)}">返回四榜</a><a href="#journal">核对账本</a></div>
      ${note?`<p>${note}</p>`:''}`;
    if (!codes.length) {
      if (!note) host.insertAdjacentHTML('beforeend','<p>没有读到勾选，请在同一浏览器返回四榜选择。</p>');
      return;
    }
    const rows = new Map();
    const issues = d.ledgerIssues();
    if (staleBook) issues.push('另一页更新了账本或计划，请刷新核对');
    const items = codes.map(c=>{
      const q = stocks[c];
      let body = '';
      if (!q?.close || (replay?!supplement.prices[c]:!q.lists)) {
        body = '清单与当日行情或名单无法匹配，待核。';
      } else {
        let x;
        try { x = stockAccount(d,c,d.read); }
        catch (error) { x = {entry:q.close,drop:10,batch:1,blocked:error.message}; }
        try {
          const trial = entryBudget({cash:0,cap:0,budget:0,...x,shares:100}).chosen;
          const block = x.blocked;
          rows.set(c,{trial,block,portfolio:x.portfolio});
          const mark = replay ? `<p>${esc(supplementalMark(supplement,c,x.qty))}</p>` : '';
          body = `${x.holding?`<p>${esc(x.holding)}</p>`:''}${mark}<p>按 ${x.entry.toFixed(2)} 元${x.entry===q.close?'收盘价':'计划价'}，一手含费 ${money(trial.cost)} 元，压力损失 ${money(trial.pressure)} 元。</p>
            <p class="note">${esc(block || trial.reasons.join('、') || '单独一手未超额度')}</p>
            <a href="#risk/${c}">仓位明细</a>　<a href="个股分析.html#${c}">个股试算</a>`;
        } catch (error) { body = esc(error.message); }
      }
      return `<article><label><input type="checkbox" value="${c}" checked>${esc(q?.name||'资料待核')} ${c.slice(2)}</label>${body}</article>`;
    });
    host.insertAdjacentHTML('beforeend',`<p class="note">仅供回看。每只新增一手，按 ${d.day} 正式收盘或有效计划价，压力按跌 10% 或更低失效价，含双边费用。${replay?'补取价只作对照。':''}</p>
      <div id="pick-totals" role="status"></div><div class="actions"><button class="more" data-all>全部计入</button><button class="more" data-none>全部移出</button></div>
      <p class="note">勾选只调整本次试算。未核委托与操作时间另计。</p>${items.join('')}`);
    const boxes = [...host.querySelectorAll('input')];
    function update() {
      const active = boxes.filter(b=>b.checked), selected = active.map(b=>rows.get(b.value)).filter(Boolean);
      const out = document.getElementById('pick-totals');
      if (!active.length) { out.textContent='勾选下方股票即可重算。'; return; }
      const total = key => selected.reduce((v,r)=>v+r.trial[key],0);
      const cost = total('cost'), loss = total('pressure');
      const flags = new Set(issues);
      if (active.length!==selected.length) flags.add('有行情缺口');
      for (const r of selected) if (r.block) flags.add(r.block);
      const heading = `<b>已计价 ${selected.length} / ${active.length} 只</b>`;
      const amounts = selected.length?`<p>含费占用 ${money(cost)} 元<br>新增压力 ${money(loss)} 元</p>`:'';
      if (flags.size) {
        out.innerHTML = heading + amounts + `<p>暂停账户试算。${esc([...flags].join('，'))}。</p>`;
        return;
      }
      const {cash,keep,limit,used} = selected[0].portfolio;
      const prior = used + selected.reduce((n,r)=>n+r.portfolio.extraRisk,0);
      const over = selected.filter(r=>r.trial.reasons.length).length;
      const checks = [cost>cash && `现金缺口 ${money(cost-cash)} 元`,prior+loss>limit && `组合压力超额 ${money(prior+loss-limit)} 元`,over && `${over} 只单独超限`].filter(Boolean);
      out.innerHTML = heading + amounts + `<p>预留 ${money(keep)} 元后可用 ${money(cash)} 元。<br>原仓压力 ${money(prior)} 元，合计 ${money(prior+loss)} 元，组合上限 ${money(limit)} 元。</p>
        <b>${checks.join(' · ') || `本组未超试算额度，剩余现金 ${money(cash-cost)} 元，压力余量 ${money(limit-prior-loss)} 元`}</b>`;
    }
    host.onchange = update;
    host.onclick = e=>{
      if (!e.target.matches('[data-all],[data-none]')) return;
      for (const b of boxes) b.checked = e.target.hasAttribute('data-all');
      update();
    };
    update();
  }
  document.addEventListener('desk:view',render);
  window.addEventListener('storage',e=>{
    if (!e.key || ['ashare.decision.v1.journal','ashare.decision.v1.plans'].includes(e.key)) staleBook = true;
    if (staleBook || e.key==='ashare.decision.v1.sizing' || sources.some(s=>e.key===pickList.key(s.day,s.replay))) render();
  });
})();
