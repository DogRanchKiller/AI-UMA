let replayIndex, replayPaused=false, replaySync=Promise.resolve(true);
async function replayRequest(payload) {
  const response=await fetch('/exception',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
  if(!response.ok) throw Error('演练版本待核');
  return response.json();
}
window.wealthPlanIndex = async fallback => {
  try {
    const saved=await replayRequest({action:'resume'});
    replayIndex=saved.index;
    replayPaused=saved.suspended;
    return saved.suspended?fallback:replayIndex;
  } catch {return fallback;}
};
window.wealthPlanChanged = (index,suspended) => {
  if(index===replayIndex && suspended===replayPaused) return;
  replayIndex=index;
  replayPaused=suspended;
  replaySync=replaySync.then(()=>replayRequest({action:'select',index,suspended})).catch(()=>false);
};

window.wealthException = function(root, post) {
  const money = n => (n/100).toLocaleString('zh-CN',{style:'currency',currency:'CNY'});
  const pct = bp => `${bp/100}%`;
  const names = {request:'申请这笔特例',approve:'仅批准这一笔',use:'模拟使用一次',cancel:'撤销本次申请',
    first:'确认首档',upgrade:'确认升档',accept:'模拟同意本次放宽',stale:'计划变更，原申请已失效',expired:'原申请已到期'};
  const status = {ready:'待核对',requested:'已申请，等待本人批准',approved:'已批准，尚未使用',
    used:'已使用一次，本笔已结束',first:'首档已确认',recovered:'第二档已确认',accepted:'已记录本次模拟同意',
    stale:'计划已变，原申请已失效',expired:'原申请已到期'};
  const budgets = {first_loss:'单笔',cumulative:'单股累计',portfolio:'组合',sector:'相关行业仓位'};
  const esc = value => String(value).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
  root.innerHTML = `<details class="entry"><summary>动态预算与逐笔特例演练</summary>
    <small>各情景独立虚构，只记演练结果，不下单。</small>
    <div role="status"></div><div data-ex-view></div></details>`;
  const panel = root.querySelector('details'), body = root.querySelector('[data-ex-view]');
  const notice = root.querySelector('[role=status]');
  let current, timer, pending = false;

  function protection(c) {
    const p=c.proposal;
    return `<p>${c.day} 收盘 · 扣除出入金后净收益 ${money(c.profit)}</p>
      ${p?`<div class="pair"><div>目标 ${pct(c.active_drawdown_bp)} 留存<strong>${money(c.profit-c.current_room)}</strong></div>
        <div>样例 ${pct(c.proposed_drawdown_bp)} 留存<strong>${money(p.profit_at_floor)}</strong></div></div>
        <p>风险与策略资料齐备。按样例放宽，最多可再回吐 ${money(p.extra_room)}。实际损失可能更大。</p>`:''}
      <p>${esc(c.reason)}。暂停线仍为 7%，管理目标仍为 10%。</p>`;
  }

  function risk(v) {
    const c=v.case, s=v.state;
    const factors=Object.assign({},...Object.values(v.basis).map(b=>b.factors));
    const labels=Object.entries(factors).map(([k,x])=>esc(k)+' '+esc(x??'待核')).join('，');
    const amounts={first_loss:'本次计划损失',cumulative:'单股累计风险',portfolio:'组合风险'};
    const limits=Object.entries(budgets).map(([k,label])=>{
      const b=v.basis[k], amount=amounts[k]?money(s.budgets[amounts[k]]):'仓位上限';
      return `<div class="entry"><div class="pair"><span>${label} · ${pct(b.bp)}</span><b>${amount}</b></div>
        <small>${Object.keys(b.factors).map(esc).join('、')} · ${esc(b.reason)}</small></div>`;
    }).join('');
    let result = `<p>样例甲 · 净资产 ${money(v.equity)} · 回撤 ${+(100*v.drawdown).toFixed(2)}%</p>
      <b>${s.paused?'常规新增仍暂停':`常规试算 ${v.qty} 股`}</b>`;
    if (c) {
      const scope=c.scope.pause?'仅本笔豁免暂停，预算不变':Object.entries(c.scope).map(([k,bp])=>
        `${budgets[k]}上限仅本次从 ${pct(v.basis[k].bp)} 调到 ${pct(bp)}`).join('，');
      result+=`<p>${scope}。每股 ${v.plan?v.plan.price/1000:10} 元。</p>
        <div class="pair"><div>特例总量<strong>${c.qty} 股</strong></div><div>含费金额<strong>${money(c.net)}</strong></div></div>
        <p>单笔计划损失 ${money(c.loss)}，组合压力损失含费 <b>${money(v.stress)}</b>，距 10% 目标还有 ${money(v.room)}。</p>`;
    } else if (v.scene==='recovery') {
      result+=`<p>曾触及 7% 暂停线，现已收窄。当前总仓位上限 ${pct(s.exposure_cap)}。</p>
        <p>${labels}。${v.next_cap?`复核后提议恢复到 ${pct(v.next_cap)}，须本人单独确认。`:'本次演练已完成。'}</p>`;
    } else {
      result+=`<p>${s.target_hit?'已触及 10% 管理目标，停止新增':esc(v.gaps.join('、'))+'待核，按下沿试算'}，不能申请特例。</p>`;
    }
    return result+`<details><summary>查看动态预算依据</summary><p>${labels}。${s.breach_at?'曾触及暂停线，回撤因素仍取低档。':''}</p>${limits}
      <small>按各层相关因素中最谨慎的一档试算。分档、行业上限和费用均为样例。</small></details>`;
  }

  function render(v) {
    const choices=Object.entries(v.scenes).map(([key,label])=>`<option value="${esc(key)}" ${key===v.scene?'selected':''}>${esc(label)}</option>`).join('');
    const confirm=v.actions.some(a=>!['request','cancel'].includes(a));
    const check=v.case?'我已核对范围、金额和压力损失':v.close?'我已核对两种留存金额':'我已核对本档上限和复核依据';
    const p=v.plan;
    const title=p?`<b>模拟第 ${p.version} 版 · ${esc(p.at.slice(11,16))}</b>`:'';
    const limit=p&&v.actions.length?`<p>回放至 ${esc(p.until.slice(11,16))}，本机 ${esc(p.deadline.slice(11,19))} 到期。换版或延期后失效。</p>`:'';
    const message=v.stale?'资料已变，请撤销后重新申请。':v.actions.length||v.history.length?status[v.status]:p&&v.case?'本版已到期':'';
    body.innerHTML=`<p><select aria-label="虚构演练情景" data-ex-scene>${choices}</select></p>
      ${title}${p&&!v.case?`<p>${esc(v.reason)}，不能申请特例。</p>`:v.close?protection(v.close):risk(v)}
      ${limit}<p tabindex="-1" data-ex-status>${message}</p>
      ${confirm?`<label class="actions"><input type="checkbox" data-ex-check>${check}</label>`:''}
      <div class="actions">${v.actions.map(a=>`<button type="button" data-ex-action="${a}" ${a==='cancel'?'':`class="primary" ${confirm?'disabled':''}`}>${names[a]}</button>`).join('')}</div>
      ${v.history.length?`<details><summary>本情景记录 · ${v.history.length} 条</summary>${v.history.map(r=>`<p>第 ${r.id} 条 · ${names[r.action]}</p>`).join('')}</details>`:''}`;
    if(p&&v.actions.length) timer=setTimeout(()=>{
      if(root.isConnected&&panel.open) send({action:'read',scene:'current'});
    },v.remaining+25);
  }

  async function send(payload) {
    if (pending) return;
    clearTimeout(timer);
    pending=true;
    notice.textContent='正在核对演练记录…';
    body.querySelectorAll('button,select,input').forEach(el=>el.disabled=true);
    try {
      if(!await replaySync) {
        replaySync=replayRequest({action:'select',index:replayIndex,suspended:replayPaused}).catch(()=>false);
        if(!await replaySync) throw Error();
      }
      current=await post(payload);
      if(current.plan&&current.plan.index!==replayIndex) {
        notice.textContent='另一窗口已切换演练计划，请刷新页面。';
        body.replaceChildren();
        return;
      }
      render(current);
      notice.textContent='';
      if (panel.open && payload.scene) {
        body.querySelector(payload.action==='read'?'select':'[data-ex-status]').focus();
        if(payload.action!=='read') body.querySelector('button.primary')?.scrollIntoView({block:'nearest'});
      }
    } catch {
      notice.textContent='未能核对最新记录，请重新读取后再决定。';
      body.innerHTML='<button type="button" data-ex-action="read">重新读取</button>';
    } finally {pending=false;}
  }
  panel.ontoggle=()=>{
    if(panel.open) send(replayIndex===2?{action:'read',scene:'current'}:{action:'read'});
    else clearTimeout(timer);
  };
  body.onchange=e=>{
    if(e.target.matches('[data-ex-scene]')) send({action:'read',scene:e.target.value});
    if(e.target.matches('[data-ex-check]')) body.querySelector('button.primary').disabled=!e.target.checked;
  };
  body.onclick=e=>{
    const action=e.target.closest('button')?.dataset.exAction;
    if (!action) return;
    if (action==='read') return send(current?{action,scene:current.scene}:{action});
    send({action,scene:current.scene,ticket:current.ticket,confirmed:true});
  };
};
