const turns=[];
let historyRows=[];
let previous=[], pair=[], section='对话', office, generation=0;
sheet.addEventListener('close',()=>{
  if (!sheet.open) {
    if (byId('sheet').querySelector('#candidate')) cancelMedia();
    byId('sheet').replaceChildren();
  }
});
function assistantRoute(){
  cancelMedia();
  generation++;
  section=data.personalBook&&view==='ask'?'个股':'对话';
  if (selected && view==='market') previous=[selected];
}
async function requestOffice(body){
  const res=await fetch('/office',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...body,page:from})});
  if (!res.ok) throw Error('请求失败');
  return res.json();
}
async function taskMessages(target){
  target.textContent='正在读取…';
  try{
    const state=await requestOffice({op:'state'});
    target.innerHTML=state.notices.map(n=>`<p>${esc(n)}</p>`).join('')||'暂无新进展';
    if(state.busy) target.innerHTML+='<small>忙碌中，普通提醒已暂停</small>';
  }catch{target.innerHTML='暂时无法读取进度，仍可查看下方记录。'+btn('updates','重试')}
}
function control(op,label=op,key=''){
  return `<button type="button" data-op="${esc(op)}" data-key="${esc(key)}">${esc(label)}</button>`;
}
async function readHistory(id){
  const n=++generation;
  try{
    const response=await fetch('/memory',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(id?{op:'delete',id}:{op:'list'})});
    if(!response.ok) throw Error();
    const result=await response.json();
    if(n!==generation) return;
    historyRows=result.turns;
    if(id){
      turns.splice(0,turns.length,...turns.filter(t=>t.id!==id));
      previous=[];pair=[];
    }
    section='历史';repaintAssistant();
  }catch{offline()}
}
function historyBody(){
  return `<div class="line"><h3>最近 30 天</h3>${control('section','返回对话','对话')}</div><small>仅存本机 · 按北京时间记录</small>`+
    (historyRows.map(t=>`<details><summary>${esc(t.at.slice(5,16).replace('T',' '))}　${esc(t.question)}</summary><p>${esc(t.text)}</p><small>${esc(t.source)}</small><div>${control('resume-turn','接着问',t.id)}${control('delete-turn','删除这条',t.id)}</div></details>`).join('')||'<p>还没有保存的对话。</p>');
}
function chatBody(c){
  const subject=selected?[selected]:previous;
  const title=subject.length?subject.map(k=>data.summary[k][0]+' '+k.slice(2)).join('、'):`${c.code} · ${clock(c)} 第 ${c.version} 版`;
  const line=(t)=>`<div class="turn"><b>${esc(t.question)}</b><p>${esc(t.text)}</p><small>${esc(t.source)}</small></div>`;
  return `<p>${esc(from)} · ${esc(title)}</p>
    ${turns.length>1?`<details><summary>之前的对话 · ${turns.length-1} 条</summary>${turns.slice(0,-1).map(line).join('')}</details>`:''}
    <div id="answer" role="status">${turns.length?line(turns.at(-1)):'可问计划、持仓、收盘依据，或委托跟踪行业。'}</div>
    <form class="compose" id="question-form"><input aria-label="问问 AI" required maxlength="160" autocomplete="off" placeholder="输入问题或任务"><button class="primary">发送</button></form>
    ${btn('why','依据是什么？')}${btn('risk','还缺什么？')}${control('reset','回到样例甲')}
    ${data.publicAI&&subject.length&&subject.length<=2?`<div>${control('interpret','AI 解读公开行情')}</div><small>仅发送匿名涨跌幅和净额。问题原文与账户留在本机。</small>`:''}
    ${data.localHistory?`<div class="entry">${control('history','查看最近 30 天')}<p>文字对话仅存本机，到期自动删除。可逐条删除或接着问。</p></div>`:'<p>本次对话在锁定或刷新后清空。</p>'}`;
}
function memoryBody(){
  const active=office.tasks.filter(t=>t.source==='用户'&&!['已取消','已完成'].includes(t.state));
  return `<h3>偏好与规则</h3><small>仅填虚构样例。草稿保留 30 天，确认后长期保存。更正后需重新确认。</small>
    <form class="compose" id="preference"><select aria-label="记忆类型"><option>偏好</option><option>规则</option></select><input aria-label="样例偏好或规则" required maxlength="120" autocomplete="off" placeholder="如：先说风险"><button class="primary">保存</button></form>`+
    Object.entries(office.memories).map(([key,m])=>`<div class="entry"><b>${esc(m.value)}</b><p>${esc(m.kind||'偏好')} · ${esc(m.source)} · ${m.at.slice(0,10)} · ${m.status}</p>
      ${control('edit','更正',key)}${m.status==='已确认'?control('暂停记忆','暂停',key):control('确认','确认启用',key)}${control('删除','删除',key)}</div>`).join('')+
    `<div class="line entry"><h3>未结委托 · ${active.length}</h3>${control('section','查看进度','任务中心')}</div>`+
    active.map(t=>`<div class="entry"><b>${esc(t.title)}</b> · ${esc(t.state)}<p>${esc(t.note)}</p>${control('删除任务','停止并删除',t.key)}</div>`).join('')+
    `<div class="entry">${control('busy',office.busy?'恢复普通提醒':'忙碌 15 分钟')}<p>${office.busy?`普通任务提示暂停至 ${office.busy.slice(11,19)}`:'普通任务提示已开启'}，持仓复核照常。</p></div>`;
}
function taskBody(){
  return `<div class="line"><h3>任务进度</h3>${control('state','刷新')}${control('risk','持仓复核')}</div><p role="status" id="risk-result"></p>
    <small>本机样例 · 优先级数字越小越先执行</small><p>${['下午复评','长期跟踪汽车零部件','研究止盈'].map(s=>control('create',s,s)).join('')}</p>`+
    office.tasks.sort((a,b)=>a.priority-b.priority).map(t=>`<div class="entry" data-task="${esc(t.key)}"><b>${esc(t.title)} · ${t.state}</b><p>${esc(t.note)}</p>
    <details><summary>优先级 ${t.priority} · ${esc(t.source)} · 步骤 ${t.cursor}</summary><p>${esc(t.owner)}，预算 ${t.budget}，${t.stop}<br>截止 ${t.deadline} · 下次 ${t.next}<br>最近成功 ${t.success||'暂无'}<br>来源批次 ${esc(t.event)}</p>
    ${t.readonly||['已取消','已完成'].includes(t.state)?'':['提优先级','降优先级',['已暂停','执行失败'].includes(t.state)?'恢复':'暂停','取消'].map(s=>control(s,s,t.key)).join('')}${t.source==='用户'?control('删除任务','删除委托',t.key):''}</details></div>`).join('')+
    `<details><summary>最近的变更</summary>${office.log.slice().reverse().map(r=>`<p>${r.at.slice(11,19)} · ${esc(r.key)} · ${esc(r.action)}</p>`).join('')}</details>`;
}
function assistantPanel(c){
  if(masked) return block('内容已隐藏','显示金额后可继续问答和预览。');
  const personal=data.personalBook&&view==='ask';
  const stock='<div id="own" class="ws-chat-page"></div>';
  if(personal&&data.marketOnly) return desk.code?stock:block('个股问答','<a href="#home">到今天选择股票 ›</a>');
  const tabs=['对话','任务中心','记忆','图音'];
  if(personal) tabs.unshift('个股');
  const actions=`<div class="actions">${tabs.map(s=>`<button data-op="section" data-key="${s}" aria-pressed="${s===section}">${personal&&s==='对话'?'演练对话':s}</button>`).join('')}</div>`;
  if(section==='个股') return `<div class="assistant">${actions}</div>`+(desk.code?stock:block('个股问答','<a href="#home">到今天选择股票 ›</a>'));
  const body=section==='对话'?chatBody(c):section==='历史'?historyBody():section==='图音'?preview():!office?'读取中…':section==='记忆'?memoryBody():taskBody();
  return `<div class="block assistant">${actions}${body}<p role="status" id="problem"></p></div>`;
}
function repaintAssistant(){
  if (sheet.open) byId('sheet').innerHTML=assistantPanel(nowCard());
  else if(view==='ask'&&data.personalBook) renderOwn();
  else if(view==='ask') byId('content').innerHTML=assistantPanel(nowCard());
}
function offline(){
  if(byId('problem')) byId('problem').textContent='未能连接本机样例，请重开服务再试。';
}
async function sendQuestion(question,analysis=false){
  const n=++generation;
  try{
    const topic=/缺|风险|局限/.test(question)?'数据局限':/净额|资金/.test(question)?'净额差异':'涨跌与资金';
    const reply=await requestOffice(analysis?{op:'interpret',objects:selected?[selected]:previous,topic}:
      {op:'ask',question,index,selected,previous,pair,delay:data.cards!==originalCards?Object.keys(data.delayed).find(k=>data.delayed[k]===nowCard()):''});
    if(n!==generation) return;
    previous=reply.objects;
    if(previous.length===2) pair=previous;
    selected='';
    turns.push({...reply,question:analysis?`解读${topic}`:question});
    repaintAssistant();
    byId('question-form')?.querySelector('input').focus({preventScroll:true});
  }catch{if(n===generation) offline()}
}
async function updateOffice(body){
  const n=++generation;
  try{
    const result=await requestOffice(body);
    if(n!==generation) return;
    office=result;
    if(['删除','暂停记忆','remember'].includes(body.op)) turns.splice(0,turns.length,...turns.filter(t=>t.source!=='已确认记忆'));
    repaintAssistant();
  }catch{offline()}
}
document.addEventListener('click',async event=>{
  const el=event.target.closest('[data-op]');
  if(!el) return;
  const {op,key}=el.dataset;
  if(op==='history') await readHistory();
  else if(op==='delete-turn'){
    if(confirm('删除这条提问和答复？已确认的记忆和任务会保留。')) await readHistory(key);
  }else if(op==='resume-turn'){
    const item=historyRows.find(t=>t.id===key);
    turns.splice(0,turns.length,item);
    selected='';previous=item.objects.filter(k=>Object.hasOwn(data.summary,k));pair=previous.length===2?previous:[];
    section='对话';repaintAssistant();byId('question-form').querySelector('input').focus();
  }else if(op==='删除任务'){
    if(confirm('停止并删除这项委托和进度记录？')) await updateOffice({op,key});
  }else if(op==='section'){
    cancelMedia();
    section=key;office=null;generation++;repaintAssistant();
    if(['记忆','任务中心'].includes(section)) await updateOffice({op:'state'});
  }else if(op==='interpret'){
    el.disabled=true;
    byId('problem').textContent='正在解读收盘数据…';
    await sendQuestion(turns.at(-1)?.question||'',true);
    el.disabled=false;
  }else if(op==='risk'){
    try{
      const delay=data.cards===originalCards?'':Object.keys(data.delayed).find(k=>data.delayed[k]===nowCard());
      const result=await requestOffice({op,index,delay});
      byId('risk-result').textContent=`第 ${result.version} 版 · ${result.risk} · 余单 ${result.remaining} 股`;
    }catch{offline()}
  }else if(op==='edit'){
    const form=byId('preference');form.dataset.key=key;form.elements[0].value=office.memories[key].kind||'偏好';form.elements[1].value=office.memories[key].value;form.elements[1].focus();
  }else if(op==='create'){
    try{await requestOffice({op:'ask',question:key});await updateOffice({op:'state'})}catch{offline()}
  }else if(op==='reset'){
    generation++;selected='';previous=[];pair=[];turns.length=0;repaintAssistant();
  }else await updateOffice({op,key});
});
document.addEventListener('submit',event=>{
  const form=event.target;
  if(!form.closest('.assistant')) return;
  event.preventDefault();
  if(form.id==='question-form') sendQuestion(form.elements[0].value.trim());
  if(form.id==='preference') updateOffice({op:'remember',key:form.dataset.key||'',kind:form.elements[0].value,value:form.elements[1].value});
  if(form.id==='candidate') reviewMedia(form);
});
