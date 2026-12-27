// 仅个人私站使用。选股和对话只存于本页，行情按可见名单批读。
const desk={account:'个人账户',tab:'',code:'',page:0,mode:'分时',avg:true,ref:true,
  stars:new Set(),tape:null,error:'',daily:'',run:0,threads:new Map()};
const deskSim=()=>desk.account==='百万模拟';
const deskButton=(key,value,label,active)=>`<button type="button" data-desk="${key}" value="${esc(value)}"${active==null?'':` aria-pressed="${active}"`}>${label}</button>`;
const deskMoney=n=>n==null?'—':money(n);
const deskPrice=n=>n==null?'—':n.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:3,useGrouping:false});
const deskFlow=n=>n==null?'待核':(n>0?'+':'')+(Math.abs(n)>=1e8?(n/1e8).toFixed(2)+' 亿':(n/1e4).toFixed(1)+' 万');
const deskPcts=n=>n==null?'—':`${n>0?'+':''}${n.toFixed(2)}%`;
const deskSamples=code=>desk.tape?.rows[code]||[];
const deskBars=code=>!data.quoteVersion||window.quoteVersion===data.quoteVersion?window.trialQuotes?.[code]?.bars||[]:[];

function deskAccount(){
  const s=own.state,m=own.simulation,d=m?.close;
  if(deskSim()) return {held:m?.positions||{},available:!!m,equity:d?.equity,cash:d?.cash,value:d?.market_value,
    profit:d?.pnl,rate:d?.total_return,note:d?`${d.day} 日结${m.pending.length||d.pending?.length?' · 暂估':''}`:'没取到已核日结'};
  if(!s.version) return {held:{},note:'个人账本未开账'};
  const {last,stale}=ownValue(s),equity=stale?null:last.equity;
  return {held:Object.fromEntries(ownHoldings(s).map(h=>[h.code,h])),available:true,equity,cash:own.funds.spendable,
    value:equity==null?null:equity-s.cash,profit:stale?null:last.profit,rate:stale?null:last.gain,
    note:stale?'账本有变动，估值待更新':`${when(last.at)} 估值 · ${s.reconciliation}`};
}

function deskBalance(a){
  const sim=deskSim(),weight=a.equity>0&&a.value!=null?a.value/a.equity:null;
  return `<section class="ws-panel ws-balance"><div class="ws-head"><select id="desk-account" aria-label="选择账户">${['个人账户','百万模拟'].map(k=>`<option${desk.account===k?' selected':''}>${k}</option>`).join('')}</select><small>总资产 / 元</small></div>
    <strong class="ws-total">${deskMoney(a.equity)}</strong><div>${sim?'日结':'累计'}盈亏　<b class="${tone(a.profit)}">${a.profit==null?'—':signed(a.profit)}</b></div>
    <div class="ws-metrics">${[[sim?'日结现金':'可安排现金',deskMoney(a.cash)],['持仓市值',deskMoney(a.value)],['累计收益',a.rate==null?'—':gain(a.rate)],['当前持仓',a.available?Object.keys(a.held).length+' 只':'待核']].map(([k,v])=>`<div>${k}<b>${v}</b></div>`).join('')}</div>
    ${weight==null?'':`<div class="ws-head">${sim?'日结':'当前'}仓位 <b>${percent(weight)}</b></div><progress aria-label="仓位" value="${weight}" max="1"></progress>`}
    <a href="#${sim?'results':'book'}">${esc(a.note)} ›</a></section>`;
}

function deskUniverse(a){
  const ideas=own.plans.filter(p=>BUY.includes(intentOf(p))).map(p=>p.code);
  const groups={'持仓':Object.keys(a.held),'AI 推荐':[...new Set(ideas)],'自选':[...desk.stars],'简报':[...new Set(Object.values(data.groups||{}).flat())]};
  if(!desk.tab) desk.tab=Object.keys(groups).find(k=>groups[k].length)||'持仓';
  const list=groups[desk.tab];
  desk.page=Math.min(desk.page,Math.max(0,Math.ceil(list.length/12)-1));
  const codes=list.slice(desk.page*12,desk.page*12+12);
  if(!codes.includes(desk.code)) desk.code=codes[0]||'';
  return {groups,list,codes};
}

function deskList({groups,list,codes}){
  const tabs=Object.keys(groups).map(t=>deskButton('tab',t,t,desk.tab===t)).join('');
  const rows=codes.map(c=>{
    const points=deskSamples(c),last=points.at(-1),ref=desk.tape?.refs[c];
    const pct=last?(ref?(last[2]/ref-1)*100:null):data.summary[c]?.[2];
    const stamp=last?`${deskPrice(last[2])} · ${last[1]}`:pct!=null?`${data.marketDay.slice(5)} 收盘`:'缺报价';
    return deskButton('stock',c,`<span>${esc(nameOf(c)||c.slice(2))}<small>${nameOf(c)?esc(c.slice(2)):''}</small></span>${points.length>1?deskLine(points,ref,true):'<span></span>'}<span class="${tone(pct)}">${deskPcts(pct)}<small>${stamp}</small></span>`,desk.code===c);
  }).join('');
  const empty={'持仓':'当前账户暂无可查看的持仓','AI 推荐':'今天没有新增预案','自选':'在图表上方点「加自选」，本页保留','简报':'尚未取得简报名单'};
  return `<section class="ws-panel ws-list"><div class="ws-tabs">${tabs}</div><div class="ws-scroll">${rows||`<p>${empty[desk.tab]}</p>`}</div>
    ${list.length>12?`<div class="ws-head">${desk.page?deskButton('page',-1,'上一页'):''}<small>${desk.page+1} / ${Math.ceil(list.length/12)}</small>${(desk.page+1)*12<list.length?deskButton('page',1,'下一页'):''}</div>`:''}
    <small>${desk.tab==='AI 推荐'?'当日研究方向，执行条件见今日机会':desk.tab==='自选'?'本页自选，刷新后清空':desk.tape?`${desk.tape.day} 分时 · 缺报标注收盘日`:'价格以标注时间为准'}</small></section>`;
}

async function loadDeskTape(){
  const run=++desk.run,host=byId('own'),codes=view==='ask'?[desk.code]:deskUniverse(deskAccount()).codes;
  try{
    const res=await fetch('/office',{method:'POST',headers:{'Content-Type':'application/json'},signal:AbortSignal.timeout(30000),body:JSON.stringify({op:'desk-tape',codes})});
    if(!res.ok) throw Error('tape');
    const tape=await res.json();
    if(run!==desk.run||host!==byId('own')) return;
    if(tape.error) throw Error('tape');
    if(!desk.phase){
      for(const [key,thread] of [...desk.threads]){
        desk.threads.set(key+tape.phase,thread);desk.threads.delete(key);
      }
    }
    desk.tape=tape;desk.phase=tape.phase;desk.error='';
  }catch{
    if(run!==desk.run||host!==byId('own')) return;
    desk.tape=null;desk.error='分时读取失败';
  }
  drawOwn();
}

function loadDeskDaily(){
  if(desk.daily==='读取中'||deskBars(desk.code).length) return;
  desk.daily='读取中';
  const script=document.createElement('script');
  script.src='quotes.js';
  script.onload=script.onerror=event=>{
    script.remove();
    desk.daily=event.type==='error'?'日线读取失败':data.quoteVersion&&window.quoteVersion!==data.quoteVersion?'行情批次已变，请刷新页面':'已读取';
    if(desk.daily!=='已读取') window.trialQuotes=null;
    if(view==='home'&&byId('own')) drawOwn();
  };
  document.head.append(script);
}

// 归档成交额为元，腾讯累计量为手。午休、无效档和非相邻报价均断开。
const deskAverage=r=>r[5]/(100*r[4]);
function deskLine(points,ref,mini=false){
  const five=!mini&&desk.mode==='5 分钟',avg=!mini&&desk.avg,base=desk.ref&&ref;
  const prices=points.map(r=>r[2]);
  if(avg) prices.push(...points.map(deskAverage));
  if(base) prices.push(ref);
  const lo=Math.min(...prices),hi=Math.max(...prices),pad=Math.max(.01,(hi-lo)*.08);
  const x=i=>+(i*720/241).toFixed(2),y=v=>+(198-192*(v-lo+pad)/(hi-lo+2*pad)).toFixed(2);
  const limit=Math.max(1,...points.map(r=>r[3]||0)),last=points.at(-1),color=ref?tone(last[2]-ref)||'text2':'accent';
  let line='',mean='',volumes='',dots='',prev,split=true;
  for(const r of points){
    const [i,hm,price,vol]=r;
    if(!prev||i!==prev[0]+1||i===121) split=true;
    const show=!five||i%121%5===0||r===last;
    if(show){
      const move=split?'M':'L';
      line+=`${move}${x(i)} ${y(price)}`;
      if(avg) mean+=`${move}${x(i)} ${y(deskAverage(r))}`;
      if(!mini) dots+=`<circle cx="${x(i)}" cy="${y(price)}" r="${split||r===last?3:1.2}"><title>${hm} · ${deskPrice(price)} 元</title></circle>`;
      split=false;
    }
    if(!mini&&vol!=null) volumes+=`<path stroke="var(--${tone(price-prev[2])||'text2'})" d="M${x(i)} 275v-${(vol/limit*57).toFixed(1)}"/>`;
    prev=r;
  }
  const stroke=`<path d="${line}" fill="none" stroke="var(--${color})" stroke-width="${mini?1.4:2}" vector-effect="non-scaling-stroke"/>`;
  if(mini) return `<svg viewBox="0 0 720 204" preserveAspectRatio="none" aria-hidden="true">${stroke}</svg>`;
  return `<div class="ws-plot"><svg role="img" aria-label="${desk.mode}走势，共 ${points.length} 个有效采样" viewBox="0 0 720 280" preserveAspectRatio="none">
    <path stroke="var(--line)" fill="none" stroke-dasharray="4 5" d="M0 6H720M0 54H720M0 102H720M0 150H720M0 198H720M0 211H720M180 0V280M360 0V280M540 0V280"/>
    ${base?`<path stroke="var(--text2)" stroke-dasharray="6 5" d="M0 ${y(ref)}H720"/>`:''}
    ${mean?`<path stroke="var(--mid)" d="${mean}" fill="none" stroke-width="1.7"/>`:''}${stroke}<g fill="var(--${color})">${dots}</g><g stroke-width="2">${volumes}</g></svg>
    <div class="ws-axis">${[hi+pad,(hi+lo)/2,lo-pad].map(v=>`<span>${deskPrice(v)}</span>`).join('')}</div>
    <div class="ws-times"><span>09:30</span><span>10:30</span><span>11:30 / 13:00</span><span>14:00</span><span>15:00</span></div></div>`;
}

function deskChart(c){
  const points=deskSamples(c),last=points.at(-1),ref=desk.tape?.refs[c],daily=desk.mode==='日 K',bars=deskBars(c),bar=bars.at(-1);
  const price=daily?bar?.[4]:last?.[2],pct=daily?(bar?.[0]===data.marketDay?data.summary[c]?.[2]:null):last&&ref?(price/ref-1)*100:null;
  const controls=['分时','5 分钟','日 K'].map(k=>deskButton('mode',k,k,k===desk.mode)).join('')+
    (daily?'':deskButton('avg','','均价',desk.avg)+deskButton('ref','','昨收',desk.ref));
  let chart;
  if(daily) chart=bar?candles(bars,0):`<p>${desk.daily==='已读取'?'本批没有这只股票的日线':desk.daily}</p>`;
  else if(last) chart=deskLine(points,ref)+`<div class="ws-head"><small>${desk.avg?`<b class="ws-gold">均价 ${deskPrice(deskAverage(last))}</b>　`:''}累计 ${last[4].toLocaleString('zh-CN')} 手</small><small>${desk.tape.day} ${last[1]}</small></div><small>${desk.mode==='5 分钟'?'每 5 分钟取点，含末次报价 · ':''}下图为逐分钟增量 · 漏采断线 · ${points.length} 个采样点</small>`;
  else chart=`<p>${desk.error||(!desk.tape?'正在读取分时…':`${desk.tape.day} 没取到有效分时，可切换日 K 查看归档。`)}${desk.error?deskButton('retry','','重试'):''}</p>`;
  return `<section class="ws-panel ws-chart"><div class="ws-head"><h2>${titleOf(c)} <small>${esc(data.summary[c]?.[1]||'')}</small></h2>${deskButton('star',c,desk.stars.has(c)?'已自选':'＋ 自选',desk.stars.has(c))}</div>
    <div class="ws-head"><div class="ws-price ${tone(pct)}">${deskPrice(price)} <b>${deskPcts(pct)}</b></div><div class="ws-controls">${controls}</div></div>
    ${price==null?'':`<small>${daily?`开 ${deskPrice(bar[1])}　高 ${deskPrice(bar[2])}　低 ${deskPrice(bar[3])}`:`采样高 ${deskPrice(Math.max(...points.map(r=>r[2])))}　低 ${deskPrice(Math.min(...points.map(r=>r[2])))}　昨收 ${deskPrice(ref)}`}</small>`}${chart}</section>`;
}

function deskMarket(){
  const rows=Object.values(data.summary),sectors=new Map();
  let up=0,down=0,flat=0;
  for(const [,sector,pct,flow] of rows){
    if(Number.isFinite(pct)) pct>0?up++:pct<0?down++:flat++;
    if(sector&&Number.isFinite(flow)) sectors.set(sector,(sectors.get(sector)||0)+flow);
  }
  const total=up+down+flat,leaders=[...sectors].sort((a,b)=>Math.abs(b[1])-Math.abs(a[1])).slice(0,6);
  const funds=leaders.map(([name,value])=>`<div class="ws-flow ${tone(value)}"><span>${esc(name)}</span><meter min="0" max="${Math.abs(leaders[0][1])||1}" value="${Math.abs(value)}" aria-label="净额绝对值"></meter><b>${deskFlow(value)}</b></div>`).join('');
  const mood=total?`<strong class="ws-total">${(100*up/total).toFixed(1)}% <small>上涨占比</small></strong>
    <div class="ws-head"><b class="up">涨 ${up}</b><small>平 ${flat}</small><b class="down">跌 ${down}</b></div><div class="ws-bar"><i style="flex:${up}"></i><i style="flex:${flat}"></i><i style="flex:${down}"></i></div>`:'缺少涨跌数据';
  return {breadth:total?`${total} 只中 ${up} 只上涨，${down} 只下跌。`:'收盘涨跌待核。',html:`<section class="ws-panel"><h2>市场情绪 <small>简报名单</small></h2>${mood}<small>${esc(data.marketDay)} · ${total} 只有涨跌数据</small></section>
    <section class="ws-panel"><h2>行业资金 <small>名单净额</small></h2>${funds||'<p>没有可核对的资金数据</p>'}<small>${esc(data.marketDay)} · 仅汇总有数据的入选股${data.industryFallback?'，含回退行业分类':''}</small></section>`};
}

function deskSchedule(){
  const {phase,routine}=desk.tape||{},hm=own.opened_at.slice(11,16);
  const items=Object.entries(routine||{}),next=items.find(([time])=>time>hm)?.[0];
  const body=items.map(([time,title])=>{
    const digest=own.digests?.find(d=>d.at.slice(11,16)===time);
    return `<li${time===next?' class="ws-next"':''}><b>${time}　${title}${time===next?' · 下一项':''}</b><small>${digest?esc(digest.text):time<=hm?'暂无对应摘要':'计划复核'}</small></li>`;
  }).join('');
  return `<section class="ws-panel ws-schedule"><div class="ws-head"><h2>重要日程</h2><small>${own.opened_at.slice(5,10)}</small></div>${body?`<ol>${body}</ol>`:`<p>${phase==='休市'?'今天休市，可回看最近的收盘简报。':phase||desk.error||'正在核对交易时段…'}</p>`}<a href="#messages">查看消息与摘要 ›</a></section>`;
}

function workspaceHome(priority,ideas){
  const a=deskAccount(),list=deskUniverse(a),market=deskMarket(),c=desk.code;
  const phase=desk.tape?.phase||'今日',sim=deskSim(),count=Object.keys(a.held).length;
  const focus={'盘前':'盘前预案','盘中':'重点跟踪','午间':'午间复核','收盘':'收盘复盘','休市':'研究进度'}[phase]||'今日判断';
  const digest=own.digests?.at(-1);
  const update=phase==='休市'?'休市期间可回看已归档的交易记录。':phase==='盘前'?`已收录 ${own.plans.length} 项预案，开盘后核价。`:
    digest&&['午间','收盘'].includes(phase)?`${digest.title} · ${digest.text}`:'';
  const brief=`<section class="ws-panel ws-brief"><div class="ws-head"><h2>AI ${phase}简报</h2><small>${own.opened_at.slice(0,10)} · 北京时间</small><a href="#market">查看机会 ›</a></div>
    <div class="ws-tiles"><div><b>市场与资金</b><p>${esc(data.marketDay)} 简报，${market.breadth}</p></div>
    <div><b>${desk.account}</b><p>${a.available?`持仓 ${count} 只。`:''}${esc(a.note)}</p></div><div><b>${focus}</b>${ownResearch()}${update?`<small>${esc(update)}</small>`:''}</div></div></section>`;
  const tasks=sim?block('模拟提醒',own.reminders.filter(r=>r.day===own.opened_at.slice(0,10)).map(noticeRow).join('')||'<p>当日没有提醒</p>'):
    (priority?(own.state.version?block('优先处理',priority):priority):'')+block('今日机会',ideas||'<p>暂无新增预案</p>');
  return `<div class="ws-grid"><div class="ws-left">${deskBalance(a)}${deskList(list)}</div>
    <div class="ws-main">${brief}${c?deskChart(c)+deskConversation(c,a):'<section class="ws-panel"><h2>个股行情</h2><p>从简报名单选择股票，查看行情和解读。</p>'+deskButton('tab','简报','查看简报')+'</section>'}${tasks}</div>
    <div class="ws-right">${deskSchedule()}${market.html}</div></div>`;
}

function deskReading(c){
  const last=deskSamples(c).at(-1),ref=desk.tape?.refs[c],row=data.summary[c];
  const minute=last?`${desk.tape.day} ${last[1]} 采样价 ${deskPrice(last[2])} 元${ref?'，较昨收 '+deskPcts((last[2]/ref-1)*100):'，昨收待核'}，成交均价 ${deskPrice(deskAverage(last))} 元。`:'';
  const close=row?`${data.marketDay} 收盘涨跌 ${deskPcts(row[2])}，资金净额 ${deskFlow(row[3])}。`:'';
  return (minute||(desk.error?desk.error+'。':'暂无可核对的分时。'))+(close||'收盘行情待核。');
}

function deskPlan(c){
  const p=own.plans.find(p=>p.code===c);
  const history=own.reminders.filter(r=>r.code===c);
  if(!p){
    const r=history[0];
    return '今天没有可用的个股预案。'+(r?`归档判断（${when(r.reviewed_at)}）${r.action}，${r.reason}。仅供回看。`:'');
  }
  const notice=noticeOf(p),last=deskSamples(c).at(-1);
  const prior=history.find(r=>r.message_id===notice?.supersedes);
  const original=prior?`原判断（${when(prior.reviewed_at)}）${prior.action}，${prior.reason}。修订后`:'原判断';
  const recorded=notice?.quote_at?`复评记录（报价 ${when(notice.quote_at)}）为“${notice.decision}”。`:'尚无带报价的复评记录。';
  const newer=last&&notice?.quote_at&&desk.tape.day+'T'+last[1]>notice.quote_at.slice(0,16);
  const status=past(p.until)?`预案已过期（${when(p.until)}），需重评。`:
    !last||desk.tape.day!==own.opened_at.slice(0,10)?'当日分时未核实，当前状态待核。':
    newer?`${last[1]} 最新采样晚于该次复评，当前状态待核。`:`预案截至 ${when(p.until)}。`;
  const gap=!masked&&!deskSim()&&!data.marketOnly&&!p.qty&&p.constraint?`个人试算需核对：${p.constraint}。`:'';
  return `${original}（${when(p.reviewed_at)}）${notice?.action||intentOf(p)}，${p.reason}。${recorded}${status}${gap}反证为${p.against}，失效条件为${p.invalidation}。`;
}

function deskAnswer(q,thread,turn){
  const c=desk.code,a=deskAccount(),h=a.held[c],sim=deskSim();
  const named=Object.keys(data.summary).concat(own.plans.map(p=>p.code)).some(k=>k!==c&&nameOf(k)&&q.includes(nameOf(k)));
  if(named||q.match(/\d{6}/g)?.some(k=>k!==c.slice(2))) return '请先在今天的列表中切换股票，再查询它的资料。';
  if(/纠错|更正|说错|不对|有误/.test(q)) return '可点「更正提问」重新核对。持仓差异请在持仓页核对原始成交，聊天不会修改账本或封存判断。';
  const holding=/持仓|占比|多少股|成本|盈利|盈亏|亏了|市值|仓位|可卖|赚了/.test(q);
  const follow=/^(那|再|继续|具体|详细|为什么|怎么算|然后|还有)/.test(q);
  const market=/涨|跌|价格|行情|走势|分时|资金|净额|量|均价|收盘|分析|解读|成交额/.test(q);
  const plan=/判断|复评|失效|过期|反证|风险|关注|预案|买|卖|止|减仓|加仓|条件|建议|逻辑|依据|推荐/.test(q)||!market&&/变化|改变/.test(q);
  if(holding||follow&&thread.topic==='holding'&&!plan&&!market){
    thread.topic='holding';
    if(!a.available) return `${desk.account}缺少已确认账本，无法核对持仓。`;
    if(!h) return `${desk.account}的当前持仓中没有这只股票。`;
    const qty=`${desk.account}持有 ${bookQty(c,h.qty)}。`;
    if(sim){
      const last=deskSamples(c).at(-1);
      return qty+(last?`按 ${desk.tape.day} ${last[1]} 的 ${deskPrice(last[2])} 元试算，市值约 ${money(Math.round(h.qty*last[2]*100))}。`:'缺少有效报价。')+'账户总资产按日结统计，当前仓位占比待核。';
    }
    const cost=`总成本 ${money(h.cost)}，${h.frozen?'数量已冻结':h.free==null?'可卖数量待核':'可卖 '+bookQty(c,h.free)}。`;
    if(!h.mark||!a.equity) return qty+cost+'需要更新账本估值才能计算仓位。';
    const value=Math.round(h.qty*h.mark.price/10);
    return qty+cost+`按 ${when(h.mark.at)} 账本估值，市值 ${money(value)}，浮动盈亏 ${signed(h.profit)}。市值除以总资产 ${money(a.equity)}，占比 ${percent(value/a.equity)}。`;
  }
  if(/现金|余额|总资产/.test(q)) return `${desk.account}总资产 ${deskMoney(a.equity)}，${sim?'日结现金':'可安排现金'} ${deskMoney(a.cash)}。${a.note}。`;
  if(plan||follow&&thread.topic==='plan'&&!market){
    thread.topic='plan';return deskPlan(c);
  }
  if(market||follow){
    if(data.deskAI){
      const prev=thread.turns.at(-1);
      turn.focus=/资金|净额/.test(q)?'flow':/量|均价|成交额/.test(q)?'volume':
        !market&&prev?.focus?prev.focus:'trend';
      turn.request=turn.focus+(follow&&!market&&prev?.focus?'/limits':'');
    }
    thread.topic='market';
    const points=deskSamples(c),extra=points.length>1?`已核 ${points.length} 个采样点，从 ${points[0][1]} 到 ${points.at(-1)[1]}，价格区间 ${deskPrice(Math.min(...points.map(r=>r[2])))} 至 ${deskPrice(Math.max(...points.map(r=>r[2])))} 元。`:'';
    return deskReading(c)+extra+(/原因|为什么|明天|预测/.test(q)?'这些报价无法确认涨跌原因或预测后续走势。':'');
  }
  return '这条问题超出了本地资料范围。可以问这只股票的走势、资金、持仓成本或预案失效条件。';
}

function deskThread(){
  const key=[desk.account,desk.code,own.opened_at.slice(0,10),desk.phase||''].join('/');
  if(!desk.threads.has(key)) desk.threads.set(key,{draft:'',turns:[],topic:''});
  return desk.threads.get(key);
}

function deskConversation(c,a){
  const intro=`<section class="ws-panel"><div class="ws-head"><h2>AI 个股解读 <small>${titleOf(c)}</small></h2>${masked?'':deskButton('focus','','问问 AI ↓')}</div><p>${esc(deskReading(c))}</p><p>${esc(deskPlan(c))}</p></section>`;
  if(masked) return intro+'<section class="ws-panel"><h2>AI 对话</h2><p>金额已隐藏，显示金额后可继续查看和提问。</p></section>';
  const thread=deskThread(),name=nameOf(c)||c.slice(2);
  const pending=thread.turns.at(-1)?.pending;
  const turns=thread.turns.map(t=>`<div class="ws-q">${esc(t.q)}</div><div class="ws-a">${esc(t.reply)}<small>${esc(t.stamp)}</small></div>`).join('');
  return intro+`<section class="ws-panel ws-talk"><div class="ws-head"><h2>AI 对话 <small>${esc(name)} · ${desk.account}</small></h2><small>${data.deskAI?'AI 解读公开行情 · 账务仅本页核对':'本地资料问答'}</small></div>
    <div id="desk-history" role="log" aria-label="个股对话">${turns||`<p>当前查看${esc(name)}。${a.held[c]?'可以核对这笔持仓。':'可以查看走势和预案依据。'}</p>`}</div>
    <div class="ws-controls">${['走势怎么样？','持仓占比','原判断有变化吗？'].map(q=>deskButton('quick',q,q)).join('')}${turns?deskButton('edit','','更正提问')+deskButton('clear','','清空'):''}</div>
    <form id="desk-form"><textarea id="desk-question" rows="2" aria-label="个股问题" maxlength="500" autocomplete="off" placeholder="问${esc(name)}的走势或持仓…"></textarea><button type="submit" class="primary" ${pending?'disabled':''}>发送</button></form></section>`;
}

function deskReceipt(r){
  if(!r) return '';
  return [`返回 ${r.returned||'待核'}`,`后端 ${r.actual_model||'待核'}`,`版本 ${r.version||'待核'}`,
    `${(r.ms/1000).toFixed(2)} 秒`,r.total_tokens==null?'用量待核':`${r.total_tokens} tokens`,
    r.cost_fen==null?'费用未返回':`费用 ${(r.cost_fen/100).toFixed(2)} 元`,r.digest&&`回执 ${r.digest.slice(0,12)}`].filter(Boolean).join(' · ');
}

async function deskSend(q,quick=false){
  if(!q||masked) return;
  const thread=deskThread(),turn={q,stamp:when(own.opened_at)+' · 本页资料'};
  if(thread.turns.at(-1)?.pending) return;
  const local=deskAnswer(q,thread,turn);
  turn.pending=!!turn.request;
  turn.reply=turn.pending?'正在核对公开行情…':local;
  turn.topic=thread.topic;
  thread.turns.push(turn);
  if(!quick) thread.draft='';
  drawOwn();byId('desk-question').focus({preventScroll:true});
  byId('desk-form').scrollIntoView({block:'nearest'});
  if(!turn.pending) return;
  try{
    const res=await fetch('/office',{method:'POST',headers:{'Content-Type':'application/json'},signal:AbortSignal.timeout(30000),
      body:JSON.stringify({op:'desk-reading',code:desk.code,topic:turn.request,day:own.opened_at.slice(0,10),phase:desk.phase||'',marketDay:data.marketDay})});
    if(!res.ok) throw Error();
    const result=await res.json();
    turn.reply=result.text||`${result.error}\n本页资料：${local}`;
    turn.stamp=[result.source,deskReceipt(result.receipt),result.at&&`读取于 ${when(result.at)}`].filter(Boolean).join('\n')||turn.stamp;
  }catch{
    turn.reply='未收到行情解读，请核对登录和网络。\n本页资料：'+local;
  }
  turn.pending=false;
  if(byId('desk-question')&&deskThread()===thread&&thread.turns.includes(turn)) drawOwn();
}

function restoreWorkspace(host,cursor){
  const input=host.querySelector('#desk-question');
  if(!input) return;
  const thread=deskThread(),history=byId('desk-history');
  for(const b of host.querySelectorAll('[data-desk="quick"]')) b.disabled=!!thread.turns.at(-1)?.pending;
  history.scrollTop=history.scrollHeight;
  input.value=thread.draft;
  if(cursor){input.focus({preventScroll:true});input.setSelectionRange(...cursor)}
  input.oninput=()=>{thread.draft=input.value};
  input.onkeydown=e=>{
    if(e.key==='Enter'&&!e.shiftKey&&!e.isComposing&&e.keyCode!==229){e.preventDefault();input.form.requestSubmit()}
  };
  input.form.onsubmit=e=>{
    e.preventDefault();
    deskSend(input.value.trim());
  };
}

document.addEventListener('change',({target})=>{
  if(target.id!=='desk-account') return;
  desk.account=target.value;desk.page=0;desk.tab='';desk.code='';
  drawOwn();ownCaption();loadDeskTape();byId('desk-account').focus({preventScroll:true});
});
document.addEventListener('click',event=>{
  const button=event.target.closest('[data-desk]');
  if(!button) return;
  const {value,dataset:{desk:key}}=button;
  let reload=false;
  switch(key){
    case 'focus':byId('desk-question').focus();return;
    case 'quick':deskSend(value,true);return;
    case 'edit':{
      const thread=deskThread(),field=byId('desk-question');
      if(field.value.trim()){field.focus();field.setCustomValidity('请先发送或清空草稿，再更正上一条提问。');field.reportValidity();field.setCustomValidity('');return}
      thread.draft=thread.turns.pop().q;thread.topic=thread.turns.at(-1)?.topic||'';
      drawOwn();byId('desk-question').focus();return;
    }
    case 'clear':Object.assign(deskThread(),{turns:[],topic:'',draft:''});break;
    case 'tab':desk.tab=value;desk.page=0;reload=true;break;
    case 'page':desk.page+=Number(value);reload=true;break;
    case 'stock':desk.code=value;break;
    case 'star':desk.stars.has(value)?desk.stars.delete(value):desk.stars.add(value);reload=desk.tab==='自选';break;
    case 'mode':desk.mode=value;break;
    case 'ref':case 'avg':desk[key]=!desk[key];break;
    case 'retry':reload=true;break;
    default:return;
  }
  if(desk.mode==='日 K') loadDeskDaily();
  drawOwn();
  if(reload) loadDeskTape();
  const selectedButton=[...document.querySelectorAll(`[data-desk="${key}"]`)].find(b=>b.value===value);
  selectedButton?.focus({preventScroll:true});
  if(key==='stock'&&matchMedia('(max-width:799px)').matches) document.querySelector('.ws-chart')?.scrollIntoView({block:'start'});
});
