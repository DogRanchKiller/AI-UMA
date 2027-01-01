const byId = id => document.getElementById(id);
const sheet = document.querySelector('dialog');
const esc = x => String(x ?? '待核').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
const times = ['今日','近 7 日','近 1 月','近 3 月','今年','全部'];
const labels = {home:'首页', market:'市场', ask:'AI 助手', invest:'投资', more:'更多', messages:'消息中心'};
const aliases = {};
const periods = ['日','周','月'];
let data, index, originalCards, masked=false, view='', period=2, metric='gain', group='short', sector='', busy='', selected='', from='首页';
const positions = new Map();
const money = n => masked ? '••••' : n==null ? '待核' : (n/100).toLocaleString('zh-CN',{style:'currency',currency:'CNY'});
const shares = n => masked ? '••••' : `${n||0} 股`;
const quote = n => n==null ? '待核' : (n/1000).toFixed(2);
const clock = c => c.at.slice(11,16);
const cardLabel = c => c.label.replace(/\d+ 股/g,masked?'••••':'$&');
const nowCard = () => data.cards[index];
const block = (title,body) => `<div class="block"><h2>${title}</h2>${body}</div>`;
const btn = (key,label,primary=false) => `<button data-do="${key}" class="${primary?'primary':''}">${label}</button>`;
function select(name,options,key) {
  return `<select aria-label="${name}" data-field="${name}">${Object.entries(options).map(([v,s])=>`<option value="${esc(v)}" ${String(key)===v?'selected':''}>${esc(s)}</option>`).join('')}</select>`;
}
function modal(title,html,chat=false) {
  byId('subject').textContent=title;
  byId('sheet').innerHTML=html;
  sheet.classList.toggle('chat',chat);
  if (!sheet.open) sheet.showModal();
  sheet.scrollTop=0;
}
function plot(points,base,label,mini=false) {
  const values=points.filter(Number.isFinite);
  if (!values.length) return '<small>暂无可核记录</small>';
  const lo=Math.min(base,...values), hi=Math.max(base,...values);
  const y=p=>hi===lo ? 40 : 74-68*(p-lo)/(hi-lo);
  const x=i=>5+290*i/Math.max(1,points.length-1);
  const line=points.map((p,i)=>!Number.isFinite(p)?'':`<circle cx="${x(i)}" cy="${y(p)}" r="3" fill="currentColor"/>`+
    (Number.isFinite(points[i-1])?`<path d="M${x(i-1)} ${y(points[i-1])}L${x(i)} ${y(p)}" stroke="currentColor" stroke-width="2.5"/>`:'')).join('');
  return `<svg class="chart ${mini?'mini':''}" role="img" aria-label="${esc(label)}" viewBox="0 0 300 80" preserveAspectRatio="none"><path stroke="var(--line2)" stroke-dasharray="5 3" d="M0 ${y(base)}H300"/>${line}</svg>`;
}
function intraday(mini) {
  const cards=data.cards.slice(1,index+1), values=[];
  let last;
  for (const c of cards) {
    const t=Date.parse(c.at);
    if (last && t-last>60000) values.push(null);
    values.push(c.price); last=t;
  }
  return plot(values,data.cards[0].price,'样例甲今日分时，缺档断线',mini);
}
function curve(c,full) {
  const start=new Date(c.day+'T00:00:00Z');
  if (period===1) start.setUTCDate(start.getUTCDate()-6);
  if (period===2||period===3) start.setUTCMonth(start.getUTCMonth()-(period===2?1:3));
  if (period===4) start.setUTCMonth(0,1);
  const points=data.cards.slice(0,index+1).filter(v=>period===5||v.at.slice(0,10)>=start.toISOString().slice(0,10));
  const key=full?metric:'gain', numeric=['equity','profit'].includes(key);
  const series=points.map(v=>v.valuation?.[key]);
  const name={gain:'收益率',profit:'净收益',equity:'总资产',drawdown:'回撤'};
  const last=series.at(-1);
  return `<div class="plot">${full?select('收益指标',name,key):'<b>收益曲线</b>'}${select('时间范围',times,period)}
    ${numeric&&masked?'':plot(series,key==='equity'?series[0]:0,name[key])}</div>
    <small>${points.length?`${points[0].at.slice(5,10)} 起 · ${points.length} 次估值 · ${name[key]} ${last==null?'待核':numeric?money(last):(last*100).toFixed(3)+'%'}`:'所选范围暂无估值'}</small>`;
}
function holding(c) {
  const qty=c.positions[c.code];
  return block(qty?'持仓 · 今日分时':'跟踪 · 今日分时',`<button class="line stock" data-do="minute"><span>${esc(c.code)}<small class="dim">　${qty?shares(qty):'未持有'}</small></span>${intraday(true)}<b class="${c.price>=data.cards[0].price?'up':'down'}">${quote(c.price)}</b></button>
    <small>昨收 ${quote(data.cards[0].price)} · ${clock(c)} 样例报价 · 缺档断线</small>`);
}
function plan(c) {
  const alternate=data.cards!==originalCards;
  const nextLabel=alternate?'重新演练':busy&&index===2?`${busy} 复评`:['竞价复核','查看提醒','核对委托','快速确认','10:13 复评','核对撤单','午间复核','尾盘复核','收盘对账','从昨晚演练'][index];
  const action=busy?'等待':c.action;
  const note=busy?`${busy} 重新核价，本版暂停`:`${esc(c.reason)}。${esc(c.check)} 复查`;
  return block(`今日计划 · ${esc(action)}<small>模拟第 ${c.version} 版</small>`,
    `<b>${esc(c.code)}　${c.qty&&!busy?`${shares(c.qty)} · ${c.until.slice(11,16)} 前有效`:'无新增数量'}</b><p>${note}</p>
    <p>报价 ${quote(c.price)} · 区间 ${quote(c.low)}–${quote(c.high)} 元${c.qty&&!busy?`<br>含费 ${money(c.net)} · 完成后仓位 ${(c.weight*100).toFixed(1)}%`:''}</p>
    <div class="actions">${btn('next',nextLabel,true)}${btn('history','版本依据')}${index<9&&!alternate?btn('busy','稍后复查'):''}</div>
    ${data.budgets&&!masked&&!busy&&!alternate?'<button class="line" data-do="budget"><span>风险试算</span><small>比较两档预算 ›</small></button>':''}`);
}
function budgetView(mode) {
  const c=nowCard(), group=data.budgets[mode], row=group.versions[index], state=row.risk_state, request=row.requested_risk;
  const choices=['预算下限','预算上限'].map((label,i)=>`<button data-budget="${i}" aria-pressed="${mode===i}">${label}</button>`).join('');
  const excess=request?Object.entries(request.excess).map(([key,n])=>`${esc(key)}超出 ${money(n)}`).join('，'):'';
  const result=request?`<div class="pair"><div>原计划<strong>${shares(request.qty)}</strong></div><div>试算后<strong>${shares(row.qty)}</strong></div></div>
    <p>原计划损失 ${money(request.losses['本次计划损失'])}，${excess||'符合三层预算'}。</p>
    <b>${row.qty?`试算后计划损失 ${money(row.loss)}`:esc(row.reason)}</b>`:`<b>无新增数量</b><p>${esc(row.reason)}</p>`;
  const limits=state?Object.entries(state.budgets).map(([k,v],i)=>`<div class="line"><span>${esc(k)} · ${group.rates[i]/100}%</span><b>${money(v)}</b></div>`).join(''):'';
  const close=index===originalCards.length-1&&data.closeProtection;
  modal('风险试算',`<p>${esc(c.code)} · ${clock(c)} · 模拟第 ${c.version} 版</p><div class="filters budget-mode">${choices}</div>
    <div aria-live="polite">${result}<div class="entry">${limits}</div><p>${state?.history_gap?'历史账本有变，暂停新增':state?.paused?'回撤触及 7%，暂停常规新增':state?'未触及 7% 回撤暂停线':'估值待核'}</p></div>
    ${close?`<div class="entry"><b>收盘利润保护</b><p>净收益 ${money(close.profit)} · 回撤目标 ${close.active_drawdown_bp/100}%</p><p>${esc(close.reason)}</p></div>`:''}
    <small>虚构账户，按净资产 ${money(c.equity)} 计算。行业上限 ${group.sector/100}% 和费用均为样例。试算不改变已确认的委托与成交。</small><div id="exception-trial"></div>`);
  if(data.ledger&&!data.marketOnly) window.wealthException(byId('exception-trial'),async payload=>{
    const result=await fetch('/exception',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
    if(!result.ok) throw Error('演练状态待核，请重新打开核对。');
    return result.json();
  });
}
function account(c) {
  return block('现金与委托',`<div class="pair"><div>可用现金<strong>${money(c.available)}</strong></div><div>委托占用<strong>${money(c.reserved)}</strong></div></div>
    <p>${esc(c.code)} · 可卖 ${shares(c.sellable[c.code])} · 余单 ${shares(c.remaining)}</p>
    <p>${c.reconciliation} · ${masked?'详情已隐藏':esc(c.note)}</p>`);
}
function home(c) {
  const gain=c.equity-data.cards[0].equity;
  return `<div class="columns"><div>${block('',`<div class="pair"><div>总资产<strong>${money(c.equity)}</strong></div><div>今日盈亏<strong class="${gain>0?'up':gain<0?'down':''}">${gain>0&&!masked?'+':''}${money(gain)}</strong></div></div>${curve(c,false)}`)}${holding(c)}</div>
    <div>${plan(c)}${account(c)}</div></div>`+(data.ledger&&!masked?'<a class="line" href="#book">已确认样例账 · 持仓风险试算</a>':'');
}
function investment(c) {
  const ledger=data.ledger?block('资产账本',masked?'显示金额后可核对成交。':'<a href="#book">快速记账与交割单核对</a><br><small>独立样例账 · 下方为计划回放</small>'):'';
  return ledger+account(c)+plan(c)+holding(c)+block('账户表现',curve(c,true)+`<p>峰值净值 ${c.valuation.peak.toFixed(5)} · 回撤 ${(100*c.drawdown).toFixed(3)}%</p>
    <p>基准同日数据待核。全部记录来自虚构样例。</p>`)+block('交割单核对',index<7?'等待样例交割记录。':`<p>同笔截图与交割单均已去重。成交 ${shares(100)}，费用 ${money(500)}。</p>${btn('history','核对原记录')}`);
}
function market() {
  const rows=data.groups[group], names={short:'短线强势',pull:'回调与突破',trend:'趋势',value:'价值'};
  const sectors={};
  for (const code of rows) {
    const name=data.summary[code][1]||'行业待核';
    sectors[name]=(sectors[name]||0)+1;
  }
  const options={'':'全部行业'};
  for (const [s,n] of Object.entries(sectors).sort((a,b)=>b[1]-a[1])) options[s]=`${s} · ${n}`;
  const matches=rows.filter(k=>!sector||(data.summary[k][1]||'行业待核')===sector);
  const list=matches.map(k=>{
    const [name,industry,pct,flow]=data.summary[k];
    return `<button class="line stock" data-code="${esc(k)}"><span>${esc(name)} <small>${esc(industry)}<br>${k.slice(2)} · 净额 ${flow==null?'待核':(flow/10000).toFixed(0)+' 万'}</small></span><b class="${pct>0?'up':pct<0?'down':''}">${pct.toFixed(2)}%</b></button>`;
  }).join('');
  return block('收盘简报',`<p>${data.marketDay} · 趋势 ${data.groups.trend.length} 只，价值 ${data.groups.value.length} 只。行业按入选数量排列。${data.industryFallback?'行业分类含回退。':''}</p><div class="filters">${select('名单',names,group)}${select('行业',options,sector)}</div><p>${matches.length} 只${sector?`（共 ${rows.length} 只）`:''} · 点击个股加载量价、K 线和公告</p>${list||'暂无匹配'}`)+(data.personalBook?'':research());
}
function research() {
  return block('机会变化 · 12 月 15–16 日',Object.entries(data.states).map(([k,v])=>`<div class="entry"><b>${esc(k)}</b><p>首见 ${v['首见']||0} · 延续 ${v['继续观察']||0} · 失效 ${v['条件未再满足']||0}</p></div>`).join('')+
    `<p>事后研究。模拟退出与沪深 300 全收益对照，${Object.entries(data.paired).map(([n,x])=>`${n} 日 ${x} 对`).join('、')}。基准止于 12 月 11 日。</p>`)+
    block('ETF 比较',data.etfs.map(f=>`<div class="entry"><b>${esc(f.index)} · ${f.code.slice(2)}</b><p>三季度末前十 ${f.top}% · 未穿透 ${f.unknown}%<br>管理费 ${(f.manage/100).toFixed(2)}% · 托管费 ${(f.custody/100).toFixed(2)}%<br>每手 100 份 · 12 月 16 日溢价 ${(f.premium*100).toFixed(4)}%</p></div>`).join('')+'<small>12 月 17 日核到的同花顺资料。管理人费率和完整成分生效日待核。</small>');
}
function more(c) {
  const d=data.d1, sum=o=>Object.values(o).reduce((x,y)=>x+y,0);
  return block('常用',`<a class="line" href="#messages">消息中心</a>${data.privateGate?'<a class="line" href="/devices">登录设备与退出</a>':''}<a class="line" href="#invest">模拟账户与费用</a>${btn('history','复评历史')}${btn('export','导出样例记录')}`)+
    block('数据与运行',`<p>12 月 17 日 09:39 · W02 上午实采。${data.blocked.map(esc).join('，')}。</p><p>D1 开盘原条件通过 ${d.original} 只，增强条件排除 ${sum(d.enhanced)} 只，风险排除 ${sum(d.risk)} 只，新增 ${d.new_orders} 只。</p>
    <p>本机只读试用 · ${data.publicAI?'可手动请求匿名行情解读。未连接券商或微信。':'未连接券商、外部模型或微信。'}旧版复盘与历史留在原站。</p>`)+research();
}
function messages(c) {
  const replay=data.messageReplay?.[data.cards===originalCards?c.version:3];
  const rows=replay?.rows??data.messages.filter(r=>r.version<=c.version);
  return block(`当前 · 第 ${c.version} 版`,`${esc(cardLabel(c))} · ${esc(c.reason)}<br>${btn('history','当前依据')} <a href="#home">回${labels.home}</a>`)+
    (data.media&&!masked&&!data.personalBook?block('助手进展','<div id="updates" role="status">正在读取…</div>'):'')+
    (data.trialDelivery?block('推送演练 · 仅本机',`<div id="trial-summary" role="status">正在读取…</div>
      <div class="actions"><button id="trial-toggle" hidden></button><a href="/devices">管理设备</a><button id="trial-refresh">刷新状态</button></div>
      <div id="trial-rows"></div><small>使用虚构消息和设备，不会发送到手机。</small>`):'')+
    (data.pushKey?block('iPhone 系统通知','<p>锁屏仅显示提醒类型和风险等级。</p><div id="push-controls" class="actions"></div><p id="push-status" role="status">正在检查主屏幕环境…</p>'):'')+
    block('微信预览 · 未发送',`<p>${replay?'样例截至 '+esc(replay.at.replace('T',' '))+'。':''}时间待确认，手机实收待核。</p>`+rows.map(r=>{
      const recovery=r.failed_at?`模拟中断 · ${r.previewed?r.previewed.slice(11,16)+' 恢复后补预览':'已失效，未补发'}`:'';
      const note=[r.change,recovery].filter(Boolean).map(esc).join('。');
      return `<div class="entry"><b>${esc(clock(r))}　${esc(r.title)}</b> · ${esc(r.status)}${note?`<p>${note}</p>`:''}<p>${esc(r.text)}</p><a href="#notice-${r.version}">第 ${r.version} 版 · 查看当前状态</a></div>`;
    }).join(''));
}
function trialControls(toggle) {
  const summary=byId('trial-summary'), rows=byId('trial-rows'), refresh=byId('trial-refresh');
  let timer;
  async function load(mode) {
    clearTimeout(timer);
    if(!toggle.isConnected) return;
    if(document.hidden) return;
    toggle.disabled=refresh.disabled=true;
    try {
      const res=await fetch('/trial-delivery',mode?{method:'POST',body:new URLSearchParams({mode})}:{cache:'no-store'});
      if(!res.ok) throw Error();
      const r=await res.json();
      const text=`设备 ${r.device}（本机）· ${r.enabled?'已开启':'已关闭'} ${r.error}`;
      if(summary.textContent!==text) summary.textContent=text;
      toggle.hidden=false;
      toggle.textContent=r.enabled?'关闭演练':'开启演练';
      toggle.onclick=()=>load(r.enabled?'off':'on');
      rows.innerHTML=r.rows.map(item=>`<div class="entry"><b>${esc(item.title)} · ${esc(item.status)}</b>
        <p>设备 ${esc(item.device)}${item.reason?' · '+esc(item.reason):''}${item.retry?`<br>下次重试 ${esc(item.retry)}`:''}</p></div>`).join('')||'<p>暂无推送记录</p>';
      if(r.error||r.rows.some(item=>item.retry)) timer=setTimeout(()=>load(),3000);
    } catch {
      toggle.hidden=true;
      rows.replaceChildren();
      summary.textContent='未能核对推送记录，请刷新状态。';
    } finally {toggle.disabled=refresh.disabled=false;}
  }
  refresh.onclick=()=>load();
  load();
}
async function pushControls(host) {
  const status=byId('push-status');
  try {
    if (!window.WealthPush) throw Error('通知组件未加载，请重新打开');
    const sub=await window.WealthPush.prepare(data.pushKey);
    if (!host.isConnected) return;
    status.textContent='点击开启后，按系统提示确认。';
    for (const [op,label] of [['enable','开启通知'],['disable','关闭通知']]) {
      const button=document.createElement('button');
      button.textContent=label;
      button.onclick=async()=>{
        for (const b of host.children) b.disabled=true;
        try {
          await sub[op]();
          status.textContent=op==='enable'?'已登记订阅，实际送达待核。':'已关闭本设备的订阅。';
        } catch {status.textContent='未能同步，请核对系统权限和网络后重试。'}
        finally {for (const b of host.children) b.disabled=false;}
      };
      host.append(button);
    }
  } catch (e) {status.textContent=e.message;}
}
function ask(c) {
  if (data.media) return assistantPanel(c);
  if(data.personalBook&&view==='ask'){
    if(masked) return block('内容已隐藏','显示金额后可继续问答。');
    return desk.code?'<div id="own" class="ws-chat-page"></div>':block('个股问答','<a href="#home">到今天选择股票 ›</a>');
  }
  return block('本机问答',`<p>引用${esc(from)} · ${selected?esc(data.summary[selected][0])+' '+data.marketDay:`${esc(c.code)} ${clock(c)} 第 ${c.version} 版`}</p>
    <div class="actions">${btn('why','依据是什么？')}${btn('risk','还缺什么？')}</div><p id="answer" role="status"></p><small>仅查询样例与研究档案。连续对话、记忆和后台任务待接入。</small>`);
}
function render() {
  if(data.marketOnly&&data.personalBook) byId('close-summary').hidden=view!=='home';
  if(!data.marketOnly) window.wealthPlanChanged?.(index, Boolean(busy)||data.cards!==originalCards);
  const c=nowCard();
  byId('caption').textContent=`模拟账户 · ${c.at.slice(0,10)} ${clock(c)} · ${cardLabel(c)}`;
  byId('title').textContent=labels[view];
  if(data.personalBook) document.querySelector('footer span').textContent=view==='market'?'公开行情与研究资料':['home','book','results','messages'].includes(view)?'个人流水与 AI 模拟分别核算':'演练与研究资料';
  byId('mask').textContent=masked?'显示金额':'隐藏金额';
  byId('status').textContent=data.personalBook?(location.hash.startsWith('#notice-')?'旧演练仅供回看，以下为最新演练。':''):[location.hash.startsWith('#notice-')&&index===9?'已打开最新状态，旧提醒仅供回看。':'',busy?`已暂停 · ${busy} 再核价`:'',data.cards!==originalCards?'未委托演练 · 本次没有成交。':index===3?'有待核成交，请先核对回报。':index===5?'价格已越界，请先核对剩余委托。':''].filter(Boolean).join(' ');
  if(data.personalBook) renderOwn();
  else if(view==='book') renderBook();
  else byId('content').innerHTML=({home,invest:investment,market,more,messages,ask})[view](c);
  if (byId('updates')) taskMessages(byId('updates'));
  if (byId('push-controls')) pushControls(byId('push-controls'));
  if (byId('trial-toggle')) trialControls(byId('trial-toggle'));
  byId('chat').hidden=data.personalBook||view==='ask'||view==='book';
  document.querySelectorAll('nav a,main>header a').forEach(a=>a.hash==='#'+(view==='book'&&!data.personalBook?'invest':view)?a.setAttribute('aria-current','page'):a.removeAttribute('aria-current'));
}
function route() {
  if (!data||!byId('app')) return;
  if (sheet.open) sheet.close();
  const hash=aliases[location.hash.slice(1)]||location.hash.slice(1);
  if (view) positions.set(view,scrollY);
  if (view && view!=='ask') from=labels[view];
  if (hash.startsWith('notice-')) {data.cards=originalCards;index=data.cards.length-1; busy='';}
  view=Object.hasOwn(labels,hash)?hash:data.personalBook&&hash.startsWith('notice-')?'drill':'home';
  if (data.media) assistantRoute();
  if (view!=='ask') selected='';
  render();
  byId('title').focus({preventScroll:true});
  scrollTo(0,hash.startsWith('notice-')?0:positions.get(view)||0);
}
function candles(rows,span) {
  const map=new Map();
  for (const [day,o,h,l,c] of rows) {
    const d=new Date(day+'T00:00:00Z');
    d.setUTCDate(d.getUTCDate()-(d.getUTCDay()+6)%7);
    const k=span===0?day:span===1?d.toISOString().slice(0,10):day.slice(0,7);
    const old=map.get(k);
    map.set(k,old?[old[0],Math.max(h,old[1]),Math.min(l,old[2]),c]:[o,h,l,c]);
  }
  const bars=[...map.values()].slice(-48),low=Math.min(...bars.map(b=>b[2])),high=Math.max(...bars.map(b=>b[1]));
  const y=n=>116-110*(n-low)/(high-low||1),step=300/bars.length,width=Math.min(18,step*.65);
  return `<svg class="chart" role="img" aria-label="${periods[span]} K 线" viewBox="0 0 300 120">`+bars.map(([o,h,l,c],i)=>{
    const x=step*(i+.5),color=c>o?'up':c<o?'down':'text2';
    return `<path d="M${x} ${y(h)}V${y(l)}" stroke="var(--${color})"/><rect x="${x-width/2}" width="${width}" y="${y(Math.max(o,c))}" height="${Math.max(1,Math.abs(y(o)-y(c)))}" fill="var(--${color})"/>`;
  }).join('')+`</svg><small>截至 ${rows.at(-1)[0]} · 最近 ${bars.length} 根不复权 K 线，首尾周期可能不完整</small>`;
}
function detail(code,span=0) {
  selected=code;
  if(data.personalBook) deskSelect(code);
  const title=data.summary[code][0]+' · '+code.slice(2);
  const stock=data.marketIndex?desk.extra?.code===code&&desk.extra.stock:(!data.quoteVersion||window.quoteVersion===data.quoteVersion)&&window.trialQuotes?.[code];
  if (!stock) {
    modal(title,'正在读取本地行情…');
    if(data.marketIndex){
      readDeskStock(code).then(()=>{
        if(sheet.open&&selected===code&&byId('subject').textContent===title) detail(code,span);
      }).catch(()=>{
        if(sheet.open&&selected===code) modal(title,'<p>未能读取该股资料，请核对行情批次。</p>'+btn('retry','重试',true));
      });
      return;
    }
    const script=document.createElement('script');
    script.src='quotes.js';
    script.onload=script.onerror=()=>{
      script.remove();
      if (!sheet.open||selected!==code||byId('subject').textContent!==title) return;
      if (data.quoteVersion && window.quoteVersion!==data.quoteVersion) {
        window.trialQuotes=null;
        modal(title,'<p>行情批次已变化，请刷新页面后查看。</p>');
      } else if (window.trialQuotes?.[code]) detail(code);
      else modal(title,'<p>行情文件未能读取。请检查同目录的 quotes.js。</p>'+btn('retry','重试',true));
    };
    document.head.append(script);
    return;
  }
  modal(title,`${select('K 线周期',periods.map(s=>s+' K'),span)} ${btn('askstock','问问 AI')}${data.personalBook?btn('openstock','分时与研究'):''}${candles(stock.bars,span)}<p>收盘 ${stock.bars.at(-1)[4]} · 成交量 ${esc(stock.volume)} 手</p>
    <p>20 日均价 ${stock.ma?.toFixed(2)??'待核'} · 公告抽样</p>${stock.news.map(x=>`<p>${esc(x)}</p>`).join('')||'该股未纳入公告抽查'}`);
}
function historyView(c) {
  const scenarios={planned:'计划损失',index:'指数下跌 6%',industry:'行业下跌 10%',gap:'跳空 12%',locked:'无法卖出下跌 19%'};
  modal('当前计划与历史',`<b>第 ${c.version} 版 · ${esc(c.reason)}</b><p>机械行业回踩样例。跌破 9.50 元或越界即停，量能不足保留现金。风险限额和费用均为假设。</p>
    <details><summary>压力损失 · 行动前与完成后</summary>${c.before?Object.entries(scenarios).map(([k,t])=>`<p>${t}　${money(c.before[k])} → ${money(c.after[k])}</p>`).join(''):'估值待核'}</details>`+
    data.cards.slice(0,index+1).reverse().map(v=>`<div class="entry"><b>${clock(v)} · 第 ${v.version} 版</b>　${c===v?busy?'暂停':'当前':'已替代'}<p>${esc(v.reason)} · 报价 ${quote(v.price)}</p>${masked?'':esc(v.note)}</div>`).join(''));
}
function advance() {
  index=(index+1)%data.cards.length;
  if (!index) data.cards=originalCards;
  busy='';sheet.close();render();scrollTo(0,0);
}
function question() {
  from=labels[view];
  if (data.media) assistantRoute();
  modal('问问 AI',ask(nowCard()),true);
}
function watchSession(){
  let turn=0, timer, deadline;
  const leave=()=>{
    conceal();
    document.body.replaceChildren();
    location.replace(location.hash==='#messages'?'/desk.html?messages':'/desk.html');
  };
  const offline=document.createElement('dialog');
  offline.setAttribute('aria-labelledby','offline-title');
  offline.innerHTML=`<header><h2 id="offline-title">暂时连不上</h2></header><p role="status"></p><div class="actions"><button class="primary">重试</button></div>`;
  document.body.append(offline);
  const hint=offline.querySelector('p'),retry=offline.querySelector('button');
  retry.onclick=()=>{hint.textContent='正在重试…';verify()};
  offline.oncancel=event=>event.preventDefault();
  // 浏览器可强制关闭弹窗，资料仍隐藏时须留住重试入口。
  offline.onclose=()=>{if(byId('app').hidden) offline.showModal()};
  // 切后台、离开或退出后，在途核对作废；回到前台重新核对成功才显示资料。
  const app=byId('app'),conceal=()=>{turn++;clearTimeout(timer);app.hidden=true};
  async function verify(tick=false){
    if(document.hidden) return conceal();
    if(!byId('app')) return;
    clearTimeout(timer);
    const current=++turn;
    try{
      const result=await fetch('/session',{cache:'no-store',signal:AbortSignal.timeout(30000)});
      if(current!==turn) return;
      if(result.status===401) return leave();
      if(!result.ok) throw Error('session');
      const {remaining}=await result.json();
      if(current!==turn) return;
      clearTimeout(deadline);
      deadline=setTimeout(leave,remaining*1000);
      timer=setTimeout(()=>verify(true),60000);
      byId('app').hidden=false;
      const refresh=byId('trial-refresh');
      if(refresh&&!refresh.disabled) refresh.click();
      if(offline.open){offline.close();resumeBook()}
      else if(tick&&data.personalBook&&byId('own')&&!sheet.open) renderOwn('',true,true);
    }catch{
      if(current!==turn) return;
      byId('app').hidden=true;
      hint.textContent='账户内容已隐藏，请检查网络后重试。';
      if(!offline.open) offline.showModal();
      timer=setTimeout(()=>verify(true),60000);
    }
  }
  document.addEventListener('visibilitychange',()=>{
    if(document.hidden) conceal();
    else verify();
  });
  window.addEventListener('pageshow',e=>{if(e.persisted) byId('app')?verify():leave()});
  window.addEventListener('pagehide',conceal);
  byId('lock').textContent='退出';
  byId('lock').onclick=()=>{
    conceal();
    const form=document.createElement('form');
    form.method='post';form.action='/desk.html?logout';
    document.body.replaceChildren(form);form.submit();
  };
  verify();
}
async function openDesk(payload){
  data=payload;originalCards=data.cards;index=data.cards.length-1;
  if(!data.marketOnly&&window.wealthPlanIndex) index=await window.wealthPlanIndex(index);
  document.body.classList.remove('locked');byId('app').hidden=false;
  route();performance.mark('desk-ready');
  if(data.privateGate) watchSession();
  if(data.marketIndex) loadMarketIndex();
}
if(byId('gate')) byId('gate').onsubmit=async event=>{
  event.preventDefault();
  const button=event.target.querySelector('button');
  button.disabled=true;
  byId('hint').textContent=byId('pin').hidden?'正在打开…':'正在解锁样例…';
  try {
    const raw=await derive(byId('pin').value,trialBox.salt,trialBox.iter);
    data=await unseal(trialBox,raw);
    if (!data) {byId('hint').textContent='试用码不符，请重试。';return;}
    byId('pin').value='';byId('hint').textContent='';
    byId('gate').hidden=true;
    await openDesk(data);
  } catch (e) {
    byId('hint').textContent='无法解锁，请用支持本地解密与解压的新版浏览器重试。';
    console.error(e);
  } finally {button.disabled=false;}
};
byId('lock').onclick=()=>location.reload();
byId('mask').onclick=()=>{masked=!masked;render();};
byId('close').onclick=()=>sheet.close();
byId('chat').onclick=()=>{selected='';question();};
window.addEventListener('hashchange',route);
document.addEventListener('change',event=>{
  const {field}=event.target.dataset, value=event.target.value;
  if (!field) return;
  if (field==='K 线周期') {detail(selected,+value);return;}
  if (field==='名单') {group=value;sector='';}
  if (field==='行业') sector=value;
  if (field==='时间范围') period=+value;
  if (field==='收益指标') metric=value;
  render();document.querySelector(`[data-field="${field}"]`).focus({preventScroll:true});
});
document.addEventListener('click',event=>{
  const el=event.target.closest('button');
  if (!el||!data) return;
  if (el.dataset.code) {detail(el.dataset.code);return;}
  if (el.dataset.budget!=null) {
    budgetView(+el.dataset.budget);
    sheet.querySelector('[data-budget][aria-pressed=true]').focus({preventScroll:true});
    return;
  }
  const c=nowCard(), action=el.dataset.do;
  if (data.media && ['why','risk'].includes(action)) return sendQuestion(action==='why'?'依据是什么？':'还缺什么？');
  switch (action) {
    case 'minute': modal('样例甲 · 今日分时',intraday(false)+`<p>昨收 ${quote(data.cards[0].price)} 元。断线表示未采到该分钟。</p>`+data.cards.slice(1,index+1).map(x=>`<p>${clock(x)}　${quote(x.price)} 元</p>`).join(''));break;
    case 'history':historyView(c);break;
    case 'budget':budgetView(0);break;
    case 'busy':modal('稍后复查',index===2?`<p>尚未委托。选择打开时间，用当时的样例报价复评。</p>
      ${select('打开时间',Object.fromEntries(Object.keys(data.delayed).filter(k=>k!=='跳过').map(k=>[k,k])),busy||'10:13')}
      ${btn('defer','暂停至该时点',true)}${btn('skip','今天跳过')}`:
      `<p>先暂停本版，到下一时点复核。成交回报仍需本人确认。</p>${btn('defer',clock(data.cards[index+1])+' 复查',true)}`);break;
    case 'defer':busy=index===2?byId('sheet').querySelector('select').value:clock(data.cards[index+1]);sheet.close();render();break;
    case 'skip':busy='跳过';
      // 跳过与延后均以未委托的原始余额复核。
    case 'next':
      if (index===2 && busy) {data.cards=[...originalCards.slice(0,3),data.delayed[busy]];advance();break;}
      if (data.cards!==originalCards) {advance();break;}
      if ([2,3,5].includes(index)) {
        if (masked) {modal('请先显示金额','核对样例数量与费用后才能确认。');break;}
        const text={2:'已自行委托 300 股，每股 10.00 元，含费占用 3,005 元。',3:'成交编号 sample-1 · 仅成交 100 股，每股 10.00 元，费用 5 元。剩余 200 股继续占用 2,000 元。',5:'已撤剩余 200 股，释放 2,000 元。已成交 100 股保持不变。'};
        modal('核对样例回报',`<p>${text[index]}</p><p>仅切换至已核样例，返回可取消。</p>${btn('confirm','确认样例',true)}`);
      } else advance();
      break;
    case 'confirm':if (sheet.open && [2,3,5].includes(index)) advance();break;
    case 'retry':detail(selected);break;
    case 'updates':taskMessages(byId('updates'));break;
    case 'read-book':renderBook();break;
    case 'openstock':deskOpen(selected,'home');break;
    case 'askstock':if(data.personalBook) deskOpen(selected,'ask');else question();break;
    case 'why':byId('answer').textContent=selected?`收盘归档 ${data.marketDay}，${data.summary[selected][1]}，当日涨跌 ${data.summary[selected][2]}%。`:`${c.reason}。下次核对 ${c.check}。`;break;
    case 'risk':byId('answer').textContent=selected?'行业分类含本机回退，公告只核过部分索引。':data.blocked.join('，');break;
    case 'export':{
      if (masked) {modal('已隐藏金额','请先显示金额再导出样例记录。');break;}
      const a=document.createElement('a');a.download='模拟复评.json';
      a.href=URL.createObjectURL(new Blob([JSON.stringify(data.cards.slice(0,index+1))],{type:'application/json'}));
      a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);break;
    }
  }
});
