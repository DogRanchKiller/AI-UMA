// 个人私站的四个入口。账本、预案和模拟成绩来自同一次 /book 读取，只在本人登录后加载。
Object.assign(labels,{home:'今天',book:'持仓',market:'机会',results:'成绩',more:'管理',drill:'演练消息'});
delete labels.invest;
aliases.invest='book';
from=labels.home;
const BUY=['首选','分批建仓','加仓'],SELL=['止盈','减仓','退出'];
const ownPages={home:ownToday,book:ownBook,market:ownIdeas,results:ownResults,messages:ownMessages};
let own,ownAt='',ownRun=0,ownRead=Date.now();
const when=t=>t?`${t.slice(5,10)} ${t.slice(11,16)}`:'待核';
// 恰在中点时取偶数位，与主站的两位小数一致。
const percent=v=>{
  if(v==null) return '待核';
  const n=100*v,middle=Math.abs(n*8)%2===1;
  return `${(middle?Math.round(n*50)/50:n).toFixed(2)}%`;
};
const gain=v=>v==null?'待核':`<span class="${tone(v)}">${v<0?'':'+'}${percent(v)}</span>`;
// 以服务端读取时刻加已过去的时长判断过期，不依赖本机钟面是否准确。
const past=t=>t.slice(0,19)<=new Date(Date.parse(own.opened_at.slice(0,19)+'Z')+Math.max(0,Date.now()-ownRead)).toISOString().slice(0,19);
const noticeOf=p=>own.reminders.find(r=>r.message_id===p.message_id);
const tone=n=>n>0?'up':n<0?'down':'';
const signed=n=>n==null?'待核':(n>0&&!masked?'+':'')+money(n);
const nameOf=code=>{
  const name=data.summary[code]?.[0]||own.plans.find(p=>p.code===code)?.name;
  return name&&name!==code?name:'';
};
const titleOf=code=>[nameOf(code)||nameOf('sh'+code.slice(2))||nameOf('sz'+code.slice(2)),code.slice(2)].filter(Boolean).map(esc).join(' ');
const intentOf=p=>p.intent||p.action;
const row=(href,title,note,side)=>`<a class="line" href="${href}"><span>${title}<small>${note}</small></span><small>${side} ›</small></a>`;

function ownHoldings({lots,positions,disputes}){
  const frozen=Object.values(disputes).flat(),marks={};
  for(const e of own.events) for(const [code,price] of Object.entries(e.prices||{})) marks[code]={price,at:e.at};
  return Object.entries(positions).map(([code,qty])=>{
    const mine=lots.filter(x=>x.code===code),cost=mine.reduce((n,x)=>n+x.cost,0),mark=marks[code];
    return {code,qty,cost,mark,frozen:frozen.includes(code),free:own.funds.sellable[code],
      profit:mark?Math.round(qty*mark.price/10)-cost:null};
  });
}

function planAction(p){
  const intent=intentOf(p);
  if(p.qty) return `${p.action} ${bookQty(p.code,p.qty)}`;
  if(intent==='持有') return '持有';
  if(BUY.includes(intent)) return p.qty_status==='blocked'?`${intent} · 本次不执行`:`仅研究 · 0 ${bookUnit(p.code)}`;
  return `${intent} · ${p.qty_status==='blocked'?'本次不执行':'数量待核'}`;
}

function planRow(p){
  const intent=intentOf(p),gaps=p.gap_details||p.gaps.map(label=>({label})),sell=SELL.includes(intent);
  const notice=noticeOf(p),expired=past(p.until);
  const hint=expired?'已过期':['需重评','资料不足'].includes(notice?.decision)?notice.decision:!p.quote_at?'缺报价':gaps.length&&!p.qty?`缺 ${gaps.length} 项`:`报价 ${p.quote_at.slice(11,16)}`;
  const limits=['first_loss','cumulative','portfolio'].map((k,i)=>p.basis?.[k]?`${['单笔','同股','组合'][i]} ${p.basis[k].bp/100}% · ${esc(p.basis[k].reason)}`:'').filter(Boolean).join('<br>');
  return `<details class="entry plan" data-k="plan-${esc(p.code)}-${esc(intent)}"><summary><span><b>${titleOf(p.code)}</b><strong class="${p.qty&&sell?'act':''}">${esc(planAction(p))}</strong></span><small>${hint}</small></summary>
    <p>${esc(gaps.length&&!p.qty&&p.constraint||p.detail)}</p>
    ${intent!==p.action?`<p>原方向　${esc(intent)}</p>`:''}
    ${p.sellable==null||!p.sellable&&BUY.includes(intent)?'':`<p>可卖　${bookQty(p.code,p.sellable)}</p>`}
    ${gaps.length?`<p>${p.qty?'另有资料未核，不影响本次数量':'还缺'}</p><ul>${gaps.map(g=>`<li>${esc(g.label)}${g.source?`<small> · ${esc(g.source)} · ${g.at?when(g.at):'没取到'}</small>`:''}</li>`).join('')}</ul>`:''}
    ${p.trial_cap_qty!=null&&!p.qty?`<p>试算上限 ${bookQty(p.code,p.trial_cap_qty)}，不是建议数量</p>`:''}
    <p>原判断　${esc(p.reason)}<br>反证　${esc(p.against)}<br>失效条件　${esc(p.invalidation)}</p>
    ${limits?`<p>${limits}</p>`:''}
    ${p.risk?.target_hit?'<p>已达到回撤管理目标</p>'+p.risk.adjustments.map(a=>`<p>${esc(a.code)} · 计划损失 ${money(a.planned_loss)} · ${esc(a.action)}</p>`).join(''):''}
    ${notice?`<p>${noticeFacts(notice)}</p>`:''}
    <p>${expired?'原定检查':'下次检查'}　${esc(p.check)}</p>
    <small>报价 ${when(p.quote_at)} · 采集 ${when(p.collected_at)}<br>AI 复核 ${when(p.reviewed_at)} · 有效至 ${when(p.until)}</small>
    ${own.state.version&&(p.qty||sell)?`<div class="actions"><button type="button" data-fill="${esc(p.code.slice(2))}" data-side="${sell?'卖出':'买入'}">已成交，记一笔</button></div>`:''}</details>`;
}

function noticeFacts(r){
  const sent=r.submitted_at||r.finished_at,seen=r.received?`已收到${typeof r.received==='string'?' '+when(r.received):''}`:'未确认';
  const stopped=['发送前受阻','明确拒绝'].includes(r.delivery_state);
  return [`复评　${esc(r.decision)}${r.issues.length?`，${r.issues.map(esc).join('、')}`:''}`,
    `微信　${esc(r.delivery_state)}${sent?' '+when(sent):''}${r.errcode?`，错误码 ${esc(r.errcode)}`:''}`,
    stopped||r.delivery_state==='未发送'?'':`实收　${seen}`,
    `模拟入账　${esc(r.booking_state)}${r.qty?' '+bookQty(r.code,r.qty):''}${r.booking_reason&&r.booking_state!=='已入账'?`，${esc(r.booking_reason)}`:''}`].filter(Boolean).join('<br>');
}

function noticeRow(r){
  const expired=past(r.until),trouble=['发送前受阻','明确拒绝','结果未知'].includes(r.delivery_state);
  const state=r.received?'已收到':r.delivery_state==='未发送'&&expired?'已过期':r.delivery_state;
  const note=[expired&&state!=='已过期'?'已过期':'',['暂估','部分入账','入账待核'].includes(r.booking_state)?r.booking_state:''].filter(Boolean).join(' · ');
  return `<details class="entry plan" data-k="notice-${esc(r.message_id)}"><summary><span><b>${titleOf(r.code)}</b><strong>${esc(r.action)}${r.plan_version>1?` · 第 ${esc(r.plan_version)} 版`:''}</strong></span><span class="gain"><b class="${trouble?'trouble':''}">${esc(state)}</b>${note?`<small>${note}</small>`:''}</span></summary>
    <p>${noticeFacts(r)}</p>
    <p>理由　${esc(r.reason)}<br>${expired?'原定检查':'下次检查'}　${esc(r.check)}</p>
    <small>${r.supersedes?'已替代上一版提醒<br>':''}${r.quote_at?`报价 ${when(r.quote_at)} · `:''}复核 ${when(r.reviewed_at)} · 有效至 ${when(r.until)}</small></details>`;
}

function ownMessages(){
  const today=own.opened_at.slice(0,10),rows=own.reminders.filter(r=>r.day===today),days=[...new Set(own.reminders.map(r=>r.day))].filter(d=>d!==today);
  const none=own.research_status&&own.research_status!=='已有预案'?`${esc(own.research_status)}，当日没有提醒`:esc(own.research);
  const digests=own.digests.map(d=>`<div class="line digest"><span>${esc(d.title)}<small>${esc(d.text)}</small></span><small>${esc(d.at.slice(11,16))}</small></div>`).join('');
  return `<div class="columns"><div>${block('今日提醒 <small>模拟账户</small>',rows.map(noticeRow).join('')||`<p>${none}</p>`)}</div>
    <div>${block('今日摘要 <small>研究、复评和日结进度</small>',digests||'<p>今天还没有到点的摘要</p>')}
    ${days.length?block('较早提醒',days.map(d=>`<details data-k="day-${esc(d)}"><summary>${esc(d.slice(5))} · ${own.reminders.filter(r=>r.day===d).length} 条</summary>${own.reminders.filter(r=>r.day===d).map(noticeRow).join('')}</details>`).join('')):''}</div></div>`;
}

function ownPlans(){
  const held=own.state.positions||{},urgency=p=>SELL.indexOf(intentOf(p));
  const mine=own.plans.filter(p=>own.state.version&&(held[p.code]||SELL.includes(intentOf(p)))).sort((a,b)=>urgency(b)-urgency(a));
  return {mine,ideas:own.plans.filter(p=>!mine.includes(p)||BUY.includes(intentOf(p)))};
}

function ownStart(){
  if(data.marketOnly) return block('个人账本','<p>暂未接入个人账本。可从简报选股，查看分时、日 K 和资金。</p>');
  return block('个人账本',`<p>按实际现金和持仓开账，确认后记录。模拟交易单独统计。</p>${bookButton('open','填写期初余额',true)}`);
}

function ownDisputes(s){
  const line=e=>`${when(e.trade_at||e.at)}　${e.side?e.side==='buy'?'买入':'卖出':''} ${bookQty(e.code,e.qty)} × ${masked?'••••':`${e.price/1000} 元`}<br><small>费用 ${money(e.fee)} · 成交编号 ${esc(e.deal)}</small>`;
  const rows=own.events.map((e,i)=>{
    if(!s.disputes[e.id]) return '';
    if(e.kind==='reconcile') return `<div class="entry"><b>期末余额不符</b><p>账本　现金 ${money(s.history[i].cash)} · ${bookPositions(s.history[i].positions)}</p>
      <p>回报　现金 ${money(e.cash)} · ${bookPositions(e.positions)}</p></div>`;
    // 旧流水没有 reported，成交字段直接记在事件上。
    const r=e.reported?.code?e.reported:e,old=own.events.find(x=>x.id===e.original);
    const feeOnly=old&&['code','side','qty','price'].every(k=>old[k]===r[k])&&(old.trade_at||old.at)===r.at&&old.fee!==r.fee;
    const fixed=feeOnly&&own.events.slice(i+1).some(x=>x.kind==='fee'&&x.original===e.original);
    return `<div class="entry"><b>${titleOf(r.code)}</b>${old?`<p>原记录　${line(old)}</p>`:''}<p>本次回报　${line(r)}</p>
      <p>${masked?'显示金额后查看差异说明':fixed?'费用已更正，请按券商余额核对后解除冻结':esc(e.difference||'成交信息与账本不一致，请核实原始回报')}</p>
      ${feeOnly&&!fixed?`<div class="actions"><button type="button" data-fee="${esc(e.id)}">更正费用</button></div>`:''}</div>`;
  }).join('');
  return rows&&`<div class="block alert"><h2>有差异待核对</h2><p>核对完成前，相关股票可卖数量为 0，现金暂不安排。</p>${rows}<div class="actions">${bookButton('reconcile','按券商余额核对',true)}</div></div>`;
}

function ownValue(s){
  const last=s.curve.filter(p=>p.equity!=null).at(-1);
  return {last,stale:s.risk==='待重估'||last!==s.curve.at(-1)};
}

function ownAssets(s){
  const {last,stale}=ownValue(s),funds=own.funds;
  return block('',`<div class="pair"><div>总资产<strong>${stale?'待更新':money(last.equity)}</strong></div><div>可安排现金<strong>${money(funds.spendable)}</strong></div></div>
    <p>${stale?`${when(last.at)} 估值 ${money(last.equity)}，之后账本有变动`:`${when(last.at)} 估值`}<br>回撤 ${percent(last.drawdown)} · 目标 10% 以内${last.drawdown>=0.1?'，已超过':''}</p>
    <p>现金 ${money(s.cash)} · 委托占用 ${money(s.reserved)} · 计划预留 ${money(s.earmarked)}${s.paused?'<br>已暂停新增':''}</p>
    <div class="actions">${bookButton('fill','记一笔成交',true)}${bookButton('reconcile','期末对账')}${stale?bookButton('mark','更新估值'):''}</div>
    <details data-k="book-more"><summary>更多账务</summary><div class="actions">${bookButton('reserve','预留资金')}${s.paused?bookButton('resume','恢复新增'):bookButton('pause','暂停新增')}${['order','cancel','reject','flow','dividend',...(stale?[]:['mark'])].map(k=>bookButton(k,bookKinds[k])).join('')}</div></details>`);
}

function ownReserves(s){
  const rows=Object.entries(s.reserves).map(([id,r])=>`<div class="entry"><b>${esc(r.purpose)} · ${money(r.amount)}</b><p>${own.funds.due.includes(id)?'已到复核时间':'复核'} ${when(r.review_at)}</p><button type="button" data-release="${esc(id)}">释放预留</button></div>`).join('');
  return rows&&block('计划预留',rows);
}

function ownPositions(s){
  const rows=ownHoldings(s).map(h=>`<details class="entry plan" data-k="held-${esc(h.code)}"><summary><span><b>${titleOf(h.code)}</b><small>${bookQty(h.code,h.qty)} · ${h.frozen?'已冻结':h.free==null?'可卖待核':'可卖 '+bookQty(h.code,h.free)}</small></span>
      <span class="gain"><b class="${tone(h.profit)}">${signed(h.profit)}</b><small>${h.profit==null?'缺估值':h.cost>0?percent(h.profit/h.cost):''}</small></span></summary>
    <p>成本 ${money(h.cost)} · 每${bookUnit(h.code)} ${masked?'••••':(h.cost/h.qty/100).toFixed(3)+' 元'}<br>${h.mark?`估值单价 ${masked?'••••':h.mark.price/1000+' 元'} · ${when(h.mark.at)}`:'估值单价没取到'}</p>
    <div class="actions"><button type="button" data-fill="${esc(h.code.slice(2))}" data-side="卖出">记卖出</button><button type="button" data-fill="${esc(h.code.slice(2))}" data-side="买入">记买入</button></div></details>`).join('');
  return block('我的持仓',rows?`<small>盈亏按最近一次估值计算，含已记费用</small>${rows}`:'<p>空仓</p>');
}

function ownBook(){
  const s=own.state;
  if(!s.version) return ownStart();
  const {mine}=ownPlans(),orders=bookOrders(s);
  return `${ownDisputes(s)}<div class="desk"><div class="desk-a">${ownAssets(s)}</div>
    <div class="desk-n">${block('需要处理',mine.map(planRow).join('')||`<p>${own.plans.length?'当日预案没有涉及现有持仓':esc(own.research)}</p>`)}</div>
    <div class="desk-h">${orders?block('在途委托',orders):''}${ownPositions(s)}${ownReserves(s)}${block('成交与账务记录',masked?'<p>显示金额后可查看</p>':`<details data-k="history"><summary>查看 ${s.version} 条记录</summary>${bookHistory(own)}</details>`)}</div></div>`;
}

function ownResearch(){
  const status=own.research_status;
  if(!status||status==='已有预案') return `<p>${esc(own.research)}</p>`;
  return `<b class="${status==='主动空仓'?'':'trouble'}">${esc(status)}</b><p>${own.research===status?'今天没有可用预案':esc(own.research)}</p>`;
}

function ownToday(){
  const s=own.state,{mine,ideas}=ownPlans(),todo=[];
  if(s.version){
    const n=Object.keys(s.disputes).length,open=Object.values(s.orders).filter(o=>o.remaining).length;
    if(n) todo.push(row('#book',`${n} 笔差异待核对`,'相关数量已冻结，现金暂不安排','去核对'));
    for(const id of own.funds.due) todo.push(row('#book',esc(s.reserves[id].purpose),'资金预留已到复核时间','去处理'));
    todo.push(...mine.filter(p=>SELL.includes(intentOf(p))).map(planRow));
    if(open) todo.push(row('#book',`${open} 笔委托未结束`,'成交或撤单后请记录','去核对'));
    if(ownValue(s).stale) todo.push(row('#book','估值待更新','账本变动后尚未重新估值','去更新'));
  }
  const picks=ideas.filter(p=>BUY.includes(intentOf(p)));
  const ideasHTML=picks.slice(0,3).map(planRow).join('')+(picks.length>3?row('#market',`全部 ${picks.length} 项`,'','查看'):'');
  return workspaceHome(s.version?todo.join(''):ownStart(),ideasHTML);
}

function ownIdeas(){
  const {ideas}=ownPlans();
  return block('AI 当日预案',ideas.map(planRow).join('')||`<p>${own.plans.length?'当日预案均与现有持仓有关，请到持仓查看':esc(own.research)}</p>`);
}

function ownComparisons(){
  const rows=own.comparisons.map(a=>`<tr><th scope="row">${esc(a.account)}<small>${a.day?`截至 ${esc(a.day.slice(5))}`:'无日期'}</small></th>${a.status==='已结算'?
    `<td>${money(a.equity)}</td><td>${gain(a.total_return)}</td>`:`<td colspan="2">${esc(a.status)}<small>${esc(a.reason)}</small></td>`}</tr>`).join('');
  return block('A1、A2、D1 对照 <small>模拟</small>',`<table class="versus"><thead><tr><th>账户</th><th>期末权益</th><th>累计收益</th></tr></thead><tbody>${rows}</tbody></table><small>各账户单独记账，截止日可能不同</small>`);
}

function ownResults(){
  const {simulation:m,state:s}=own,d=m?.close;
  const trades=m?.trades.map(t=>`<p>${when(t.finish)} · ${titleOf(t.code)} ${esc(t.action)} ${t.provisional?'暂估':t.qty?bookQty(t.code,t.qty):'未成交'}<br>${[t.reason||t.note].filter(Boolean).map(x=>esc(x)+' · ').join('')}费用 ${money(t.fee)} · ${esc(t.execution?.status||'可成交性待核')}</p>`).join('');
  const million=block('AI 百万账户 <small>模拟</small>',d?`<small>${esc(d.day)} 日结${m.pending.length||d.pending.length?' · 暂估':''}</small>
    <div class="pair"><div>总资产<strong>${money(d.equity)}</strong></div><div>当日盈亏<strong class="${tone(d.pnl)}">${signed(d.pnl)}</strong></div></div>
    <p>当日收益率 ${gain(d.daily_return)} · 累计 ${gain(d.total_return)}</p>
    <p>最大回撤 ${percent(m.max_drawdown)}${m.recovery_days==null?'':` · 恢复用 ${m.recovery_days} 个自然日`} · 累计费用 ${money(m.fees)}${m.incomplete?'<br>有交易日待核，回撤只按已核日结计算':''}</p>
    <details data-k="million"><summary>模拟持仓与最近成交</summary><p>${bookPositions(Object.fromEntries(Object.entries(m.positions).map(([c,p])=>[c,p.qty])))}</p>${trades||'<p>暂无成交</p>'}</details>`:'<p>没取到已核日结</p>');
  let mine=ownStart();
  if(s.version){
    const {last,stale}=ownValue(s);
    mine=block('个人收益 <small>我的账本</small>',`<small>截至 ${when(last.at)} 估值${stale?'，之后账本有变动':''}</small>
      <div class="pair"><div>净收益<strong class="${tone(last.profit)}">${signed(last.profit)}</strong></div><div>收益率<strong class="${tone(last.gain)}">${percent(last.gain)}</strong></div></div>
      ${plot(s.curve.map(p=>p.gain),0,'历次估值收益率')}<p>回撤 ${percent(last.drawdown)} · 最大回撤 ${percent(last.maximum)} · 累计费用 ${money(s.fees)}</p>`);
  }
  return `<div class="columns"><div>${million}${ownComparisons()}</div>
    <div>${mine}</div></div>`;
}

function ownMore(){
  return block('常用',`<a class="line" href="#messages">消息中心</a><a class="line" href="#drill">演练消息</a><a class="line" href="/devices">登录设备与退出</a>`)+
    block('演练资料',`<p>以下来自虚构账户，与个人账本无关。</p><div class="actions">${btn('history','复评演练记录')}${btn('export','导出演练记录')}</div>`)+research();
}

function drawOwn(){
  const host=byId('own');
  const html=view==='ask'?deskConversation(desk.code,deskAccount()):ownPages[view]();
  if(host.drawn===html) return;
  const open=[...host.querySelectorAll('details[open][data-k]')].map(d=>d.dataset.k);
  const held=host.contains(document.activeElement)&&document.activeElement,key=held&&held.closest('details[data-k]')?.dataset.k;
  const editor=host.querySelector('#desk-question'),cursor=held&&held===editor?[editor.selectionStart,editor.selectionEnd]:null;
  host.innerHTML=host.drawn=html;
  if(view==='home'||view==='ask') restoreWorkspace(host,cursor);
  for(const d of host.querySelectorAll('details[data-k]')) d.open=open.includes(d.dataset.k);
  if(held) ([...host.querySelectorAll('summary,a,button')].find(e=>e.outerHTML===held.outerHTML)||
    [...host.querySelectorAll('details[data-k]')].find(d=>d.dataset.k===key)?.querySelector('summary'))?.focus({preventScroll:true});
}

function ownCaption(){
  const s=own.state;
  if(data.marketOnly){
    byId('caption').textContent=`香港行情 · 只读 · 收盘资料 ${data.marketDay} · ${own.opened_at.slice(11,16)} 读取`;
    return;
  }
  if((view==='home'||view==='ask')&&deskSim()){
    byId('caption').textContent=`百万模拟 · 与个人账本分开核算 · ${own.opened_at.slice(11,16)} 读取`;
    return;
  }
  byId('caption').textContent=['个人账本',s.version?s.reconciliation:'未开账',s.version?`最近记录 ${when(own.events.at(-1).at)}`:'',`${own.opened_at.slice(11,16)} 读取`].filter(Boolean).join(' · ');
}

// quiet 用于停留期间的定时重读，成功时不播报。
async function renderOwn(message='',resume=false,quiet=false){
  const run=++ownRun,status=byId('status'),asked=Date.now();
  const stockChat=view==='ask'&&(data.media?section==='个股':desk.code)&&!masked;
  if(view==='ask') document.querySelector('footer span').textContent=stockChat?'个股问答仅保留在本页':data.marketOnly?'行情只读':'演练与研究资料';
  if(!ownPages[view]&&!stockChat){
    byId('caption').textContent={drill:'以下全部为虚构演练，与个人提醒无关',ask:masked?'':data.marketOnly?'行情只读，请从今天选择股票':'以下为演练，使用公开资料和虚构样例'}[view]||'';
    byId('content').innerHTML=({more:ownMore,drill:messages,ask})[view](nowCard());
    return;
  }
  if(!resume){
    if(message) status.textContent=message;
    byId('content').innerHTML=stockChat?ask(nowCard()):'<div id="own"><p role="status">正在读取账本…</p></div>'+(view==='market'?market():view==='messages'&&data.media&&!masked?block('助手进展','<div id="updates" role="status">正在读取…</div>'):'');
    if(own&&!message){drawOwn();ownCaption()}
    else byId('caption').textContent='个人账本';
  }else if(own) drawOwn();
  try{
    const result=await requestBook({op:'read'});
    // 退出时页面内容已移除，晚到的账本不再使用。
    if(run!==ownRun||!byId('own')) return;
    own=result;ownAt=result.opened_at;ownRead=asked;
    if(resume&&!quiet) status.textContent='已重新核对账本和报价。';
    else if(status.querySelector('[data-do=read-book]')) status.textContent='';
    drawOwn();ownCaption();
    if((view==='home'||stockChat)&&data.marketDay) loadDeskTape();
    if(bookPrefill){
      if(own.state.version) bookForm('fill',bookPrefill);
      else status.textContent='请先填写期初余额，开账后再补核本次成交。';
      bookPrefill=null;
    }
  }catch{
    if(run!==ownRun||!byId('own')) return;
    if(!quiet||!status.querySelector('[data-do=read-book]')) status.innerHTML=`没取到最新账本。${ownAt?`上次成功读取 ${when(ownAt)}，请勿按旧数据操作。`:''} ${btn('read-book','重试')}`;
    if(!own) byId('own').replaceChildren();
  }
}

const beijingNow=()=>new Date(Date.now()+288e5).toISOString().slice(0,19);
const timeField=(name,title,value='')=>`<label>${title}（北京时间）<input name="${name}" type="datetime-local" step="1" value="${esc(value)}" required></label>`;
// 每只证券一行，提交时合成服务端的「代码 数字;代码 数字」。
const ownColumns={open:['数量','可卖数量','总成本（元）','估值单价（元）'],reconcile:['数量'],mark:['估值单价（元）'],flow:['估值单价（元）']};
function ownRow(kind,values=[]){
  return `<fieldset class="fields held-row"><legend>证券</legend>${['证券代码',...ownColumns[kind]].map((title,i)=>`<label>${title}<input ${i?'inputmode="decimal"':'pattern="[0-9]{6}" maxlength="6" inputmode="numeric" placeholder="6 位代码"'} value="${esc(values[i]||'')}" required></label>`).join('')}<button type="button" data-row="drop">移除这只</button></fieldset>`;
}
function ownFields(kind,initial){
  const field=(name,title)=>`<label>${title}<input name="${name}" value="${esc(initial[name]||'')}" inputmode="decimal" required></label>`;
  if(kind==='reserve') return field('amount','预留金额（元）')+`<label>用途<input name="purpose" value="${esc(initial.purpose||'')}" required></label>`+timeField('review_at','复核时间',initial.review_at);
  if(!ownColumns[kind]) return;
  const text=initial[kind==='open'?'lots':'values'];
  const rows=text==null?Object.keys(own.state.positions||{}).map(c=>[c.slice(2)]):text.split(';').filter(x=>x.trim()).map(x=>x.trim().split(' '));
  return (['open','reconcile'].includes(kind)?field('cash','现金余额（元）'):'')+(kind==='flow'?`<label>入金为正，取款为负（元）<input name="amount" value="${esc(initial.amount||'')}" required></label>`:'')+
    `<div id="held-rows">${rows.map(r=>ownRow(kind,r)).join('')}</div><button type="button" data-row="add" data-kind="${kind}">添加一只证券</button><small>没有持仓就不添加。股票按股，ETF 按份，可转债按张。${kind==='reconcile'?'请照券商当前显示逐只填写。':''}</small>`;
}
function ownFormReady(form){
  const {code}=form.elements;
  const units=(input,label)=>{label.firstChild.textContent=label.firstChild.textContent.replace(/（.*）|$/,input.value.length===6?`（${bookUnit(input.value)}）`:'')};
  if(code&&form.elements.qty){
    const update=()=>units(code,form.elements.qty.parentElement);
    code.addEventListener('input',update);update();
  }
  const mark=line=>{
    const [first,...rest]=line.querySelectorAll('label');
    line.querySelector('legend').textContent=titleOf('xx'+first.lastElementChild.value)||'证券';
    for(const label of rest) if(label.textContent.includes('数量')) units(first.lastElementChild,label);
  };
  const rows=form.querySelector('#held-rows');
  if(!rows) return;
  [...rows.children].forEach(mark);
  rows.addEventListener('input',e=>mark(e.target.closest('fieldset')));
  form.addEventListener('click',e=>{
    const {row:op,kind}=e.target.dataset;
    if(op==='drop'){e.target.closest('fieldset').remove();form.querySelector('[data-row=add]').focus()}
    if(op==='add'){rows.insertAdjacentHTML('beforeend',ownRow(kind));rows.lastElementChild.querySelector('input').focus()}
  });
}
function ownValues(form,kind){
  const values={kind,...Object.fromEntries(new FormData(form))};
  // Safari 的时间控件会省略秒。
  for(const k of ['at','review_at']) if(values[k]?.length===16) values[k]+=':00';
  if(ownColumns[kind]) values[kind==='open'?'lots':'values']=[...form.querySelectorAll('.held-row')].map(line=>[...line.querySelectorAll('input')].map(x=>x.value.replace(/\s/g,'')).join(' ')).join(';');
  return values;
}

document.addEventListener('click',({target})=>{
  const {fill,side,fee}=target.dataset;
  if(fill) return bookForm('fill',{code:fill,side});
  if(fee){
    const r=own.events.find(e=>e.id===fee).reported;
    return bookForm('fill',{at:r.at,code:r.code.slice(2),side:r.side==='buy'?'买入':'卖出',qty:r.qty,price:r.price/1000,fee:(r.fee/100).toFixed(2),deal:r.deal,order:r.order});
  }
  const order=target.dataset.book&&target.closest('#own [data-order]')?.dataset.order;
  if(order){
    const o=own.state.orders[order];
    bookForm(target.dataset.book,{order,code:o.code.slice(2),side:o.side==='buy'?'买入':'卖出'});
  }
});
