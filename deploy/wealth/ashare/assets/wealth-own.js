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
  const name=data.summary[code]?.[0]||own?.plans.find(p=>p.code===code)?.name;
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

function trialFacts(p){
  if(masked) return '';
  if(!p.qty) return `<br>${esc(p.constraint||p.detail)}`;
  const e=p.estimate;
  if(!e) return '';
  const parts=[`${SELL.includes(intentOf(p))?'预计净收':'预计占用'} ${money(e.net)}`,`含费用 ${money(e.fee)}`];
  if(e.weight!=null) parts.push(`试算后仓位 ${percent(e.weight)}`);
  if(e.loss!=null) parts.push(`计划损失 ${money(e.loss)}`);
  return '<br>'+parts.join(' · ');
}

function executionFacts(r){
  if(masked) return '';
  const lines=[],x=r.execution;
  if(r.planned_qty!=null) lines.push(`推送前定量 ${bookQty(r.code,r.planned_qty)}${r.budget==null?'':' · 预算 '+money(r.budget)}`);
  if(r.qty&&r.price_fen!=null) lines.push(`受理价 ${money(r.price_fen)} · 费用 ${money(r.fee)}`);
  if(x){
    const checks=[x.status,...(x.issues||[]),...(x.unknown||[]).map(v=>v+'待核')];
    if(x.depth!=null) checks.push('对手盘 '+bookQty(r.code,x.depth));
    if(x.slippage_fen_per_share!=null) checks.push(`每股滑点 ${x.slippage_fen_per_share} 分`);
    lines.push('成交核验 · '+checks.map(esc).join(' · '));
  }else if(r.qty) lines.push('可成交性待核');
  return lines.length?'<br>'+lines.join('<br>'):'';
}

function planRow(p){
  const intent=intentOf(p),gaps=p.gap_details||p.gaps.map(label=>({label})),sell=SELL.includes(intent);
  const notice=noticeOf(p),expired=past(p.until);
  const hint=expired?'已过期':['需重评','资料不足'].includes(notice?.decision)?notice.decision:!p.quote_at?'缺报价':gaps.length&&!p.qty?`缺 ${gaps.length} 项`:`报价 ${p.quote_at.slice(11,16)}`;
  const limits=['first_loss','cumulative','portfolio'].map((k,i)=>p.basis?.[k]?`${['单笔','同股','组合'][i]} ${p.basis[k].bp/100}% · ${esc(p.basis[k].reason)}`:'').filter(Boolean).join('<br>');
  return `<details class="entry plan" data-k="plan-${esc(p.code)}-${esc(intent)}"><summary><span><b>${titleOf(p.code)}</b><strong class="${p.qty&&sell?'act':''}">${esc(planAction(p))}</strong></span><small>${hint}</small></summary>
    <p>${esc(gaps.length&&!p.qty&&p.constraint||p.detail)}${p.qty&&!expired?trialFacts(p):''}</p>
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
    <div class="actions">${deskButton('held',p.code,'查看个人试算')}${deskButton('sim',p.code,'查看百万模拟')}${own.state.version&&!masked&&(p.qty||sell)?`<button type="button" data-fill="${esc(p.code.slice(2))}" data-side="${sell?'卖出':'买入'}">已成交，记一笔</button>`:''}</div></details>`;
}

function messageVersion(version){
  if(!version) return '决策版本待核';
  const current=own.pulse?.id;
  return `决策 ${esc(version.slice(0,10))} · ${!current?'当前版本待核':current===version?'与工作台同版':`当时记录，当前 ${esc(current.slice(0,10))}`}`;
}

function noticeFacts(r){
  const sent=r.submitted_at||r.finished_at,seen=r.received?`已收到${typeof r.received==='string'?' '+when(r.received):''}`:'未确认';
  const stopped=['发送前受阻','明确拒绝'].includes(r.delivery_state);
  return [`复评　${esc(r.decision)}${r.issues.length?`，${r.issues.map(esc).join('、')}`:''}`,
    `微信　${esc(r.delivery_state)}${sent?' '+when(sent):''}${r.errcode?`，错误码 ${esc(r.errcode)}`:''}`,
    stopped||r.delivery_state==='未发送'?'':`实收　${esc(seen)} · ${r.read?'已读':'阅读待确认'}`,
    messageVersion(r.version),
    `模拟入账　${esc(r.booking_state)}${r.qty?' '+bookQty(r.code,r.qty):''}${r.booking_reason&&r.booking_state!=='已入账'?`，${esc(r.booking_reason)}`:''}${executionFacts(r)}`].filter(Boolean).join('<br>');
}

function noticeRow(r){
  const expired=past(r.until),trouble=['发送前受阻','明确拒绝','结果未知'].includes(r.delivery_state);
  const state=r.received?'已收到':r.delivery_state==='未发送'&&expired?'已过期':r.delivery_state;
  const note=[expired&&state!=='已过期'?'已过期':'',['暂估','部分入账','入账待核'].includes(r.booking_state)?r.booking_state:''].filter(Boolean).join(' · ');
  return `<details class="entry plan" data-k="notice-${esc(r.message_id)}"><summary><span><b>${titleOf(r.code)}</b><strong>${esc(r.action)}${r.plan_version>1?` · 第 ${esc(r.plan_version)} 版`:''}</strong></span><span class="gain"><b class="${trouble?'trouble':''}">${esc(state)}</b>${note?`<small>${note}</small>`:''}</span></summary>
    <p>${noticeFacts(r)}</p>
    <p>理由　${esc(r.reason)}<br>${expired?'原定检查':'下次检查'}　${esc(r.check)}</p>
    <small>${r.supersedes?'已替代上一版提醒<br>':''}${r.quote_at?`报价 ${when(r.quote_at)} · `:''}复核 ${when(r.reviewed_at)} · 有效至 ${when(r.until)}</small>
    ${masked?'':deskButton('compare',r.code,'对照当前个股判断 ›')}</details>`;
}

function ownMessages(){
  const today=own.opened_at.slice(0,10),rows=own.reminders.filter(r=>r.day===today),days=[...new Set(own.reminders.map(r=>r.day))].filter(d=>d!==today);
  const none=own.research_status&&own.research_status!=='已有预案'?`${esc(own.research_status)}，当日没有提醒`:esc(own.research);
  const digests=own.digests.map(d=>{
    if(!d.delivery_state) return `<div class="line digest"><span>${esc(d.title)}<small>${esc(d.text)}</small></span><small>${esc(d.at.slice(11,16))}</small></div>`;
    const seen=['明确拒绝','发送前受阻'].includes(d.delivery_state)?'':` · ${d.received?'已实收':'实收待确认'} · ${d.read?'已读':'阅读待确认'}`;
    return `<details class="entry" data-k="digest-${esc(d.at)}-${esc(d.title)}"><summary><span><b>${esc(d.title)}　${esc(d.at.slice(11,16))}</b><br><small>${esc(d.delivery_state)}${seen}</small></span></summary>
      ${d.submitted_at?`<p>提交 ${when(d.submitted_at)}${d.finished_at?' · 渠道返回 '+when(d.finished_at):' · 渠道结果待核'}</p>`:''}
      <p>${d.at.slice(11,16)==='22:00'?`次日计划版本 ${esc(d.version?.slice(0,10)||'待核')}`:messageVersion(d.version)}</p>${d.details.length?d.details.map(([label,value])=>`<p><b>${esc(label)}</b><br>${esc(value)}</p>`).join(''):`<p>${esc(d.text)}</p>`}<a href="#home">查看当前简报 ›</a></details>`;
  }).join('');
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
    <div class="actions">${deskButton('held',h.code,'查看个人试算')}<button type="button" data-fill="${esc(h.code.slice(2))}" data-side="卖出">记卖出</button><button type="button" data-fill="${esc(h.code.slice(2))}" data-side="买入">记买入</button></div></details>`).join('');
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

function pulseCard(){
  const p=own.pulse,ranked=p?.ranked||own.ranked||[],change=p?.change;
  const plan=own.research_status||'缺事前预案';
  const research=own.study_status||({'研究失败':'调用失败','主动空仓':'无合适机会'}[plan]);
  const status=[research&&research!==plan?'上轮研究 · '+esc(research):'',esc(plan),p?'盘前'+esc(p.research):''].filter(Boolean).join('　');
  const head=p?`<small>${when(p.at)} ${esc(p.phase)} · 版本 ${esc(p.id.slice(0,10))}</small>`:'';
  const swap=change?`<p>${esc(change.at)} ${change.previous?titleOf(change.previous)+' → ':''}${change.current?titleOf(change.current):'暂无首选'} · ${esc(change.reason)}</p>`:'';
  const rows=ranked.slice(0,5).map((r,i)=>`<button class="line" data-desk="find" value="${esc(r.code)}"><span><b>${i+1}　${titleOf(r.code)}</b><small>${esc(r.origin||'AI 研究')} · ${esc(r.industry||data.summary[r.code]?.[1]||'行业待核')}</small></span><span class="${tone(r.net)}">${r.net==null?'资金待核':deskFlow(r.net)} ›</span></button>`+
    `<details data-k="pick-${esc(r.code)}"><summary>为什么关注</summary><p>${esc(deskReason(r))}</p><p>放弃条件 · ${esc(r.invalidation)}</p></details>`).join('');
  let detail='';
  if(p){
    const sectors=p.sectors.map(s=>`${esc(s.industry)} ${deskFlow(s.net)}（${s.count} 只）`).join('、');
    const watch=Object.entries(p.watch).map(([c,w])=>`<p>${titleOf(c)} · ${esc(w.issues.join('、')||'继续观察')}${w.auction.length?' · 竞价 '+w.auction.length+' 档':''}${p.holdings[c]?' · 模拟持仓'+esc(p.holdings[c].action):''}</p>`).join('');
    detail=`<p>当档行情 ${p.covered} / ${p.universe} 只 · 资金 ${p.flow_count} 只${p.flow_at?' · '+esc(p.source)+' '+when(p.flow_at):''}</p><p>行业净额 · ${sectors||'缺可比资金'}</p><details data-k="pulse"><summary>复核依据和缺口</summary><p>${esc(p.reason||p.research)}</p>${watch}<p>${esc(p.gaps.join('、'))}</p></details>`;
  }
  return block('AI 主动研究',`${head}<p>${status}</p>${swap}${rows}${detail}`);
}

function ownIdeas(){
  const {ideas}=ownPlans();
  return pulseCard()+block('AI 当日预案',ideas.map(planRow).join('')||`<p>${own.plans.length?'当日预案均与现有持仓有关，请到持仓查看':esc(own.research)}</p>`);
}

function ownComparisons(){
  const rows=own.comparisons.map(a=>`<tr><th scope="row">${esc(a.account)}<small>${a.day?`截至 ${esc(a.day.slice(5))}`:'无日期'}</small></th>${a.status==='已结算'?
    `<td>${money(a.equity)}</td><td>${gain(a.total_return)}</td>`:`<td colspan="2">${esc(a.status)}<small>${esc(a.reason)}</small></td>`}</tr>`).join('');
  return block('A1、A2、D1 对照 <small>模拟</small>',`<table class="versus"><thead><tr><th>账户</th><th>期末权益</th><th>累计收益</th></tr></thead><tbody>${rows}</tbody></table><small>各账户单独记账，截止日可能不同</small>`);
}

function studyDaily(d){
  if(!d?.outcomes) return `<p>${esc(d?.status||'研究原件或版本待核')}</p>`;
  const reasons=rows=>rows.map(r=>`<p><b>${esc(r.name)} ${esc(r.code.slice(2))}</b> · ${esc(r.reason)}</p>`).join('');
  const review=d.outcomes.map(r=>r.issue?`<p>${r.n} 日 · ${esc(r.issue)}</p>`:
    `<p><b>${r.n} 日</b> · 入选后下跌 ${r.ranked?r.lost+'/'+r.ranked:'—'} · 未选后上涨 ${r.rejected?r.missed+'/'+r.rejected:'—'}<br><small>${esc(r.day)} · ${r.unknown} 只待核</small></p>`+
    r.cases.map(c=>`<p>${esc(c.kind)} · ${esc(c.name)} ${gain(c.change)}<br>${esc(c.reason)}</p>`).join('')).join('');
  return `<p>扫描 ${d.scanned} 只 · 可比 ${d.comparable} 只 · 入选 ${d.ranked.length} 只</p>
    <p>${esc(d.reason)}</p><small>${esc(d.status)} · ${esc((d.decision||d.version).slice(0,10))}</small>
    <details data-k="selection"><summary>入选与排除理由</summary>${reasons(d.ranked)||'<p>本轮无入选</p>'}<b>深研后排除 ${d.removed.length} 只</b>${reasons(d.removed)}</details>
    <details data-k="omissions"><summary>错误与遗漏归因</summary><small>按研究日收盘至各期收盘比较，列两组中波动最大的个例。缺连续报价或权息待核时剔除。涨跌不代表能成交。</small>${review}</details>`;
}

function studyValidation({archive,gates:g,versions}){
  const a=archive.latest,counts=v=>`历史 ${v.history}/${g.history_n} · 独立 ${v.independent}/${g.holdout_n} · 真实前向 ${v.forward}/${g.forward_n}`;
  const history=a.segments.map(s=>`<p>${esc(s.name)} ${s.n} 批 · 净收益 ${gain(s.net)}<br>压力净收益 ${gain(s.stress)} · 最大回撤 ${percent(s.dd)}</p>`).join('');
  const prior=archive.previous.map(v=>`<p><b>${esc(v.name)} · ${esc(v.status)}</b><br>${esc(v.reason)}</p>`).join('');
  const current=versions?.map(v=>`<p><b>${esc(v.name)}</b> · L${v.level} · ${esc(v.reason)}<br><small>${esc(v.version.slice(0,10))} · ${counts(v)}</small></p>`).join('');
  return block('策略验证与淘汰',`<b>第四轮 · ${esc(a.name)} · ${esc(a.status)}</b><p>${esc(a.reason)}</p>
    <small>${counts(a)} 批</small><details data-k="round"><summary>回测结果与晋级条件</summary>${history}
    <p>两段均为已知历史。常规成本 ${a.terms.fee_pct}%，压力成本 ${a.terms.stress_pct}%，回撤上限 ${g.max_drawdown}%。两档净收益须为正，胜过基准和市场，去掉最好的 ${g.trim_pct}% 后仍须为正。</p>
    <small>第 ${archive.attempt} 次登记 · ${esc(a.version)}<br>登记 ${esc(a.registration.slice(0,12))} · 结果 ${esc(a.result.slice(0,12))}</small></details>
    <details data-k="old"><summary>第三轮淘汰与待核</summary>${prior}</details>
    <details data-k="versions"><summary>持续验证记录</summary>${current||(versions?'暂无新增登记':'进化记录待核')}</details>
    <small>各阶段独立计批，达到数量仍需核对收益、回撤和独立审查。研究通过不会自动启用。</small>`);
}

function studyExits({exits:x,horizons}){
  const rows=x?.groups?.map((e,i)=>{
    const title=`${esc(e.day)} · ${esc(e.code.slice(2))}`;
    if(e.issue) return `<p>${title} · ${esc(e.issue)}</p>`;
    const names={A:'持有',B:'分批减仓',C:'清仓',D:e.route};
    const paths=Object.entries(e.paths).map(([k,p])=>{
      const name=esc(names[k]);
      if(p.issue) return `<p>${name} · ${esc(p.issue)}</p>`;
      const values=p.values.map((r,j)=>`<tr><th scope="row">${horizons[j]} 日</th>${r?`<td>${gain(r[0])}</td><td>${gain(r[1])}</td>`:'<td colspan="2">未到期</td>'}</tr>`).join('');
      return `<details data-k="exit-${i}-${k}"><summary>${k} · ${name}${p.partial?' · 未全部成交':''}</summary><table class="versus"><thead><tr><th>期限</th><th>净收益率</th><th>相对持有</th></tr></thead><tbody>${values}</tbody></table></details>`;
    }).join('');
    return `<details data-k="exit-${i}"><summary>${title} · ${esc(e.route)}</summary>${e.reason?`<p>${esc(e.reason)}</p>`:''}${paths}<small>${esc(e.gaps.join('、'))}</small></details>`;
  }).join('');
  return block('模拟退出对照',`<small>${x?.day?'截至 '+esc(x.day)+' · ':''}持有、分批减仓、清仓、换股或留现</small>
    ${x?.issue?`<p>${esc(x.issue)}</p>`:''}${rows||(!x?.issue?`<p>${x?'暂无可展示的模拟持仓样本':'退出原件待核'}</p>`:'')}
    <small>${horizons.join('、')} 个交易日 · 减仓按起点可拆量减半，清仓限可卖量。按模拟成交扣费，相对持有为两者的收益率之差。缺资料本身不构成卖出依据。</small>`);
}

async function loadStudies(day){
  const host=byId('studies');
  if(!host) return;
  host.innerHTML='<p role="status">正在核对研究记录…</p>';
  try{
    const res=await fetch('/office',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({op:'desk-studies',day})});
    if(!res.ok) throw Error();
    const result=await res.json();
    const dates=result.days.map(d=>`<option${d===result.day?' selected':''}>${esc(d)}</option>`).join('');
    host.innerHTML=`<div>${block('每日研究', (dates?`<label>研究日 <select>${dates}</select></label>`:'')+studyDaily(result.daily))}${studyExits(result)}</div><div>${studyValidation(result)}</div>`;
    const picker=host.querySelector('select');
    if(picker){picker.onchange=()=>loadStudies(picker.value);if(day) picker.focus({preventScroll:true})}
  }catch{host.innerHTML='<p role="status">研究档案读取失败，请重新打开成绩页。</p>'}
}

function ownResults(){
  const {simulation:m,state:s}=own,d=m?.close;
  const trades=m?.trades.slice().reverse().map(t=>`<p>${when(t.finish)} · ${titleOf(t.code)} ${esc(t.action)} ${t.provisional?'暂估':t.qty?bookQty(t.code,t.qty):'未成交'}${t.reason||t.note?'<br>'+esc(t.reason||t.note):''}${executionFacts({...t,planned_qty:t.plan?.planned_qty})}</p>`).join('');
  const positions=m&&Object.entries(m.positions).map(([c,h])=>`<p>${deskButton('sim',c,titleOf(c)+' ›')}　${bookQty(c,h.qty)} · 成本 ${money(h.cost)}</p>`).join('');
  const close=d?`<small>${esc(d.day)} 日结${d.equity==null?' · 缺估值':d.pending.length?' · 暂估':''}</small>
    <div class="pair"><div>总资产<strong>${money(d.equity)}</strong></div><div>当日盈亏<strong class="${tone(d.pnl)}">${signed(d.pnl)}</strong></div></div>
    <p>当日收益率 ${gain(d.daily_return)} · 累计 ${gain(d.total_return)}</p>
    <p>日结仓位 ${percent(d.invested_ratio)} · 同期基准 ${gain(d.benchmark_return)}<br>最大回撤 ${percent(m.max_drawdown)}${m.recovery_days==null?'':` · 恢复用 ${m.recovery_days} 个自然日`}${m.incomplete?'<br>有交易日待核，回撤仅供参考':''}</p>`:'<p>没取到已核日结</p>';
  const million=block('AI 百万账户 <small>模拟</small>',close+(m?`
    <p>起始资金 ${money(m.capital)} · 当前账面现金 ${money(m.cash)} · 累计费用 ${money(m.fees)}</p>
    ${m.pending.length||m.uncertain?.length?'<p>有成交或渠道回执待核，当前余额和持仓暂估。</p>':''}
    <details data-k="million"><summary>模拟持仓与最近成交</summary>${positions||'<p>账面无持仓</p>'}<small>按首次受理价核算，盘口和 T+1 单列核验。</small>${trades||'<p>暂无成交</p>'}</details>`:''));
  let mine=ownStart();
  if(s.version){
    const {last,stale}=ownValue(s);
    mine=block('个人收益 <small>我的账本</small>',`<small>截至 ${when(last.at)} 估值${stale?'，之后账本有变动':''}</small>
      <div class="pair"><div>净收益<strong class="${tone(last.profit)}">${signed(last.profit)}</strong></div><div>收益率<strong class="${tone(last.gain)}">${percent(last.gain)}</strong></div></div>
      ${plot(s.curve.map(p=>p.gain),0,'历次估值收益率')}<p>回撤 ${percent(last.drawdown)} · 最大回撤 ${percent(last.maximum)} · 累计费用 ${money(s.fees)}</p>`);
  }
  return `<div class="columns"><div>${million}${ownComparisons()}</div>
    <div>${mine}</div></div><div id="studies" class="columns"></div>`;
}

function ownMore(){
  const archive=data.states&&data.paired&&data.etfs?research():'<p>本批没有演练研究档案。</p>';
  return block('常用',`<a class="line" href="#messages">消息中心</a><a class="line" href="/devices">登录设备与退出</a>`)+
    `<details><summary>演练专区 · 虚构账户</summary><a class="line" href="#drill">演练消息</a><div class="actions">${btn('history','复评演练记录')}${btn('export','导出演练记录')}</div>${archive}</details>`;
}

function drawOwn(){
  const host=byId('own');
  const html=desk.stale&&(view==='home'||view==='ask')?
    `<section class="ws-panel" role="status"><p>${esc(desk.error)}</p>${btn('read-book','重新读取')}</section>`:
    !own&&view==='home'?openingMarket():view==='ask'?deskConversation(desk.code,deskAccount()):ownPages[view]();
  if(host.drawn===html) return;
  const open=[...host.querySelectorAll('details[open][data-k]')].map(d=>d.dataset.k);
  const held=host.contains(document.activeElement)&&document.activeElement,key=held&&held.closest('details[data-k]')?.dataset.k;
  const editor=host.querySelector('#desk-question'),cursor=held&&held===editor?[editor.selectionStart,editor.selectionEnd]:null;
  const studies=host.querySelector('#studies');
  host.innerHTML=host.drawn=html;
  if(view==='results'&&studies) byId('studies').replaceWith(studies);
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
  const stockChat=view==='ask'&&desk.code&&(!data.media||section==='个股')&&!masked;
  if(view==='ask') document.querySelector('footer span').textContent=stockChat?'个股问答仅保留在本页':data.marketOnly?'行情只读':'演练与研究资料';
  if(!ownPages[view]&&!stockChat){
    desk.run++;
    byId('caption').textContent={drill:'以下全部为虚构演练，与个人提醒无关',ask:masked?'':data.marketOnly||!desk.code?'请搜索或从今天选择股票':'以下为演练，使用公开资料和虚构样例'}[view]||'';
    byId('content').innerHTML=({more:ownMore,drill:messages,ask})[view](nowCard());
    return;
  }
  const direct=data.marketIndex&&view==='home';
  if(!resume){
    if(message) status.textContent=message;
    byId('content').innerHTML=direct?'<div id="own"></div>':stockChat?ask(nowCard()):'<div id="own"><p role="status">正在读取账本…</p></div>'+(view==='market'?market():view==='messages'&&data.media&&!masked?block('助手进展','<div id="updates" role="status">正在读取…</div>'):'');
    if(own&&!message){drawOwn();ownCaption()}
    else if(direct){byId('caption').textContent='香港行情 · 只读';drawOwn()}
    else byId('caption').textContent='个人账本';
  }else if(own) drawOwn();
  try{
    const book=requestBook({op:'read'});
    const codes=direct?deskUniverse().codes.join():null;
    if(direct) loadDeskTape(book);
    const result=await book;
    // 退出时页面内容已移除，晚到的账本不再使用。
    if(run!==ownRun||!byId('own')) return;
    own=result;ownAt=result.opened_at;ownRead=asked;
    if(view==='home'||stockChat) alignDeskTape(desk.tape);
    if(resume&&!quiet) status.textContent='已重新核对账本和报价。';
    else if(status.querySelector('[data-do=read-book]')) status.textContent='';
    drawOwn();ownCaption();
    if((view==='home'||stockChat)&&data.marketDay&&(!direct||deskUniverse().codes.join()!==codes)) loadDeskTape();
    if(view==='results'&&!byId('studies')?.hasChildNodes()) loadStudies();
    if(bookPrefill){
      if(own.state.version) bookForm('fill',bookPrefill);
      else status.textContent='请先填写期初余额，开账后再补核本次成交。';
      bookPrefill=null;
    }
  }catch{
    if(run!==ownRun||!byId('own')) return;
    if(!quiet||!status.querySelector('[data-do=read-book]')) status.innerHTML=`没取到最新账本。${ownAt?`上次成功读取 ${when(ownAt)}，请勿按旧数据操作。`:''} ${btn('read-book','重试')}`;
    if(!own&&!direct) byId('own').replaceChildren();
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
