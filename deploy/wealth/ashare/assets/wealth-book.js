labels.book='资产账本';
const bookKinds={open:'开账',fill:'快速记成交',statement:'核对交割单',order:'登记委托',cancel:'确认撤单',reject:'确认拒单',
  dividend:'分红送股',flow:'出入金',mark:'更新估值',reconcile:'期末对账',fee:'费用修正',dispute:'成交差异',
  pause:'暂停新增',resume:'恢复新增',reserve:'预留资金',release:'释放预留'};
const bookButton=(key,text,primary=false)=>`<button type="button" data-book="${key}" class="${primary?'primary':''}">${text}</button>`;
const bookUnit=code=>data.units?.[code.slice(-6)]||(data.sampleFunds?.includes(code.slice(-6))?'份':'股');
const bookQty=(code,n)=>masked?'••••':`${n||0} ${bookUnit(code)}`;
const bookPositions=p=>Object.entries(p).map(([c,n])=>`${esc(c.slice(2))} ${bookQty(c,n)}`).join('、')||'空仓';
let bookPrefill;
const ledgerUpdates=typeof BroadcastChannel==='function'?new BroadcastChannel('sample-statement'):null;
function resumeBook(){
  if(data?.personalBook){
    if(!document.hidden&&byId('own')&&!sheet.open) renderOwn('',true);
    return;
  }
  if(!document.hidden&&byId('ledger-summary')) renderBook('',null,true);
}
if(ledgerUpdates) ledgerUpdates.onmessage=resumeBook;
window.addEventListener('pageshow',e=>{if(e.persisted) resumeBook()});
document.addEventListener('visibilitychange',resumeBook);

async function requestBook(payload,file=false){
  // 只给读取限时。写入超时无法断定是否已入账。
  const res=await fetch(file?'/statement':'/book',{method:'POST',mode:'same-origin',redirect:'error',
    signal:payload.op==='read'?AbortSignal.timeout(30000):null,
    headers:{'Content-Type':file?'text/csv':'application/json'},body:file?payload:JSON.stringify(payload)});
  if(!res.ok) throw Error('请求失败，请刷新核对账本。');
  const reply=await res.json();
  if(reply.error) throw Error(reply.error);
  return reply;
}

function bookOrders(s){
  return Object.entries(s.orders).filter(([,o])=>o.remaining).map(([id,o])=>
    `<div class="entry" data-order="${esc(id)}">${esc(id)} · ${esc(o.code.slice(2))} ${o.side==='buy'?'买入':'卖出'}
      <p>${o.status} · 余单 ${bookQty(o.code,o.remaining)} · 限价 ${o.price/1000} 元<br>${o.side==='buy'?'占用含剩余预估费用 '+money(o.fee_left):'已冻结 '+bookQty(o.code,o.remaining)+'，未计入现金'}</p>
      <div class="actions">${bookButton('fill','补记成交')}${bookButton('cancel','核对撤单')}</div></div>`).join('');
}

function bookHistory({state:s,events}){
  return events.map((e,i)=>{
    const row=s.history[i];
    return `<div class="entry"><b>${esc(bookKinds[e.kind])} ${esc(e.deal||e.order||'')}</b> · ${e.source==='manual'?'手填':'交割单'}<p>${esc(e.at.replace('T',' '))}${e.code?' · '+esc(e.code):''}</p>
      ${e.trade_at?`<p>实际成交 ${esc(e.trade_at.replace('T',' '))}</p>`:''}
      ${e.kind==='dispute'?`<p>${esc(e.difference||'成交信息与账本不一致')}</p>`:''}
      ${e.qty?`<p>${e.side==='buy'?'买入':'卖出'} ${bookQty(e.code,e.qty)} × ${e.price/1000} 元</p>`:''}
      ${e.fee!=null?`<p>费用 ${e.previous_fee!=null?money(e.previous_fee)+' → ':''}${money(e.fee)}</p>`:''}
      <small>现金 ${money(row.cash)} · ${bookPositions(row.positions)}</small></div>`;
  }).reverse().join('');
}

function bookSummary({state:s,events}){
  if(!s.version) return block('开立样例账本',`<p>请从第一笔成交之前的现金和持仓开始。仅填写虚构数据。</p>${bookButton('open','填写期初余额',true)}`);
  const last=s.curve.at(-1);
  const orders=bookOrders(s);
  const disputes=events.filter(e=>s.disputes[e.id]).map(e=>`<p>${esc(e.deal||'期末余额')} · ${esc(e.kind==='dispute'?e.difference||'成交信息与账本不一致':`回报 ${money(e.cash)}，${bookPositions(e.positions)}`)}</p>`).join('');
  const history=bookHistory({state:s,events});
  return block(`${s.reconciliation} · 第 ${s.version} 版`,
    `<div class="pair"><div>可用现金<strong>${money(s.available)}</strong></div><div>委托占用<strong>${money(s.reserved)}</strong></div></div>
     <p>现金余额 ${money(s.cash)} · 累计费用 ${money(s.fees)}</p>
     ${disputes?'<b>差异未解除，现金与关联可卖量已冻结</b>'+disputes:''}
     <p>持仓 ${bookPositions(s.positions)}<br>上笔流水时可卖 ${bookPositions(s.sellable)}</p>${orders}
      <div class="actions">${bookButton('fill','快速记成交',true)}${data.privateGate?'':bookButton('file','导入交割单')}${bookButton('reconcile','期末对账')}</div>
     <details><summary>委托、资金和估值</summary><div class="actions">${['order','cancel','reject','flow','dividend','mark'].map(k=>bookButton(k,bookKinds[k])).join('')}</div></details>`)+
    '<div id="book-scenario"></div>'+block(`收益与风险 · ${s.risk}`,`<small>上次估值 ${last.at.replace('T',' ')} · 总资产 ${money(last.equity)}</small>${plot(s.curve.map(p=>p.gain),0,'历次估值收益率')}
      <p>${last.nav==null?'行情不全或有待核差异':`净收益 ${money(last.profit)} · 收益率 ${(last.gain*100).toFixed(3)}% · 回撤 ${(last.drawdown*100).toFixed(3)}%`}</p>`)+
    '<div id="book-review"></div>'+block('已确认流水',`<details><summary>查看 ${s.version} 条记录</summary>${history}</details>`);
}

function reviewView(r){
  const pct=x=>x==null?'待核':(100*x).toFixed(2)+'%';
  const yuan=x=>x==null?'待核':`${esc(x)} 元`;
  const f=r.funding,x=r.exposure;
  const trades=r.trades.map(t=>{
    const title=`${esc(t.at.slice(0,10))} · ${esc(t.code.slice(2))} ${esc(t.label)} ${bookQty(t.code,t.qty)}`;
    if(!t.forward) return `<p>${title}${t.cash==null?' · 无成交价':' · 到账 '+money(t.cash)}</p>`;
    const diff=t.label==='加仓'?'不加仓':t.label==='首买'?'留现金':'原仓不动';
    return `<details class="entry"><summary>${title}</summary><p>${esc(t.at.slice(11))} 成交 ${yuan(t.price/1000)} · 费用 ${money(t.fee)}<br>净现金变动 ${money(t.cash)}${t.closed==null?'':'<br>本轮清仓净损益 '+money(t.closed)}</p>
      <b>成交前可见日线</b>${t.bars.length?candles(t.bars,0):'<p>缺前一交易日可见档</p>'}
      <p>事后观察 · 相比${diff}</p><small>个股和沪深 300 全收益从成交日收盘起算。差额按该笔成交价和费用折算到期价值，含分红再投，不计假设退出费。</small>
      ${Object.entries(t.forward).map(([n,p])=>`<p>${n} 日 · ${esc(p.day)}<br>个股 ${pct(p.stock)} · 基准 ${pct(p.benchmark)}<br>该笔差额 ${money(p.difference)}</p>`).join('')}</details>`;
  }).join('');
  const holdings=x?`<p>${esc(x.at.replace('T',' '))}<br>未知敞口 ${pct(x.unknown)}</p>`+
    x.funds.map(g=>`<p>${esc(g.code.slice(2))} · 仓位 ${pct(g.weight)} · 未知 ${pct(g.unknown)}<br><small>${esc(g.source)} · 生效 ${esc(g.day)}<br>可见 ${esc(g.visible?.replace('T',' '))}</small></p>`).join('')+
    '<small>风险贡献按已知成分最近 20 个交易日的协方差计算。缺历史时仅列仓位。</small>'+
    x.names.map(a=>`<p>${esc(a.code)} · 合计 ${pct(a.weight)}<br>直接 ${pct(a.direct)} · 间接 ${pct(a.indirect)}${a.risk==null?'':'<br>已知部分风险贡献 '+pct(a.risk)}</p>`).join(''):'<p>请先核对持仓并更新估值。</p>';
  const funds=r.funds.map(a=>`<div class="entry"><b>${esc(a.name)} · ${esc(a.code.slice(2))}</b>
    ${a.day?`<p>${esc(a.day)} 市价 ${yuan(a.price)}<br>单位净值 ${yuan(a.nav)} · ${esc(a.nav_day)}<br>盘中参考净值 ${yuan(a.iopv)}<br>折溢价 ${pct(a.premium)} · ${esc(a.source)}<br>买卖价差 ${pct(a.spread)} · 一手含费 ${yuan(a.lot)}<br>净值与跟踪指数之差 ${pct(a.tracking)}</p>`:''}
    ${a.net==null?'':`<p>${esc(a.first)} 起 · ${a.qty} 份 · 双边成本 ${yuan(a.cost)}<br>保留现金 ${pct(a.cash)} · 回撤 ${pct(a.cash_dd)}<br>换成基金 ${pct(a.net)} · 回撤 ${pct(a.drawdown)}</p>`}<p>${esc(a.reason)}</p></div>`).join('');
  return `<small>截至 ${esc(r.at.slice(0,19).replace('T',' '))} · 样例第 ${r.version} 版</small>
    <div class="pair"><div>净投入<strong>${money(f.invested)}</strong></div><div>区间净损益<strong>${money(f.profit)}</strong></div></div>
    <details><summary>资金回报与同额基准</summary><p>期末估值 ${esc(f.at.replace('T',' '))}<br>累计费用 ${money(f.fees)} · 已计入损益<br>份额净值涨幅 ${pct(f.gain)}<br>资金年化回报 XIRR ${pct(f.annual)}<br>${esc(f.reason)}</p><p>同日同额投入沪深 300 全收益<br>区间损益 ${money(f.benchmark)}</p><small>按每次外部出入金日期换算指数份额，未计交易成本。缺同日指数时留待核对。</small></details>
    <details><summary>逐笔复盘 · ${r.trades.length} 条</summary>${trades||'<p>暂无成交或委托记录</p>'}</details>
    <details><summary>股票与 ETF 重复持仓</summary>${holdings}</details>
    <details><summary>ETF 成本与配置对照</summary><p>独立试算 2 万元，其中 1.2 万元股票单位固定，最多用 4,000 元现金换一只基金。买卖各滑一厘，佣金万 2.5，最低 5 元。一手预算按卖一价及佣金。</p>${funds}</details>`;
}

function reviewForm({head,state}){
  const host=byId('book-review');
  host.innerHTML=block('交易与资金复盘',`<div id="review-output"></div><form class="assistant"><label>回看时点（北京时间）<input name="at" type="datetime-local" step="1"></label><button>按此时点回看</button></form>`);
  const form=host.querySelector('form'),out=byId('review-output');
  async function load(){
    const at=form.elements.at.value;
    form.querySelector('button').disabled=true;
    out.textContent='正在核对样例流水…';
    try{
      const r=await requestBook({op:'review',head,account:state.account,at:at.length===16?at+':00':at});
      if(out.isConnected&&form.elements.at.value===at) out.innerHTML=reviewView(r);
    }catch(e){out.textContent=e.message}
    finally{form.querySelector('button').disabled=false}
  }
  form.oninput=()=>out.textContent='提交后按所选时点重算，留空查看最新记录。';
  form.onsubmit=e=>{e.preventDefault();load()};
  load();
}

function scenarioView(r){
  const pct=n=>(n*100).toFixed(3)+'%';
  const basis=`<small>${esc(r.at.replace('T',' '))} · 账本第 ${r.ledger} 版<br>腾讯 ${esc(r.stage)} ${esc(r.batch.slice(0,12))} · 仅历史试算</small>`;
  if(!r.valuation) return basis+`<p>${esc(r.reason)}</p>`+Object.entries(r.issues||{}).map(([s,v])=>`${esc(s.slice(2))} · ${esc(v.join('、'))}`).join('<br>');
  const v=r.valuation,b=r.baskets;
  const stress=s=>`指数 ${money(s.index)} · 同跌 ${money(s.industry)}<br>跳空 ${money(s.gap)} · 无法卖出 ${money(s.locked)}`;
  return basis+`<p>总资产 ${money(v.equity)} · 回撤 ${pct(v.drawdown)}<br>最大回撤 ${pct(v.maximum)} · ${esc(r.reason)}</p>
    <small>账本估值和本日 ${r.observations} 档，缺 ${r.missing.length} 档。${esc(r.check)} 重新核价。</small>`+
    r.actions.map(a=>`<div class="entry"><b>${esc(a.code.slice(2))} · ${quote(a.price)} 元 · 可卖 ${shares(a.free)}</b>`+
      a.options.map(o=>`<p>${o.action==='持有'?'持有 '+shares(a.held):esc(o.action)+' '+shares(o.qty)+' · 剩 '+shares(o.left)}<br><small>${o.qty?`预计费用 ${money(o.fee)} · 净收 ${money(o.net)}`:o.action==='持有'?'保持现状':esc(o.reason)}</small></p>`).join('')+
      `<details><summary>各情景压力损失</summary>${a.options.map(o=>`<p>${esc(o.action)}后<br>${stress(o.risk)}</p>`).join('')}</details></div>`).join('')+
    `<small>每次只变动一只，减仓按一半取整手。费用按样例计算。指数跌 6%、全部同跌 10%、跳空 12%、无法卖出跌 19%。</small>`+
    (b?`<details><summary>ETF 重叠 · 事后对照</summary><p>${esc(b.day)} 申赎清单共同 ${b.count} 只，较小权重之和 ${pct(b.overlap)}。实际持仓未知，未参与试算。</p>`+
      b.funds.map(f=>`<p>${f.code==='510300'?'沪深 300':'上证红利'} ${esc(f.code)} · ${esc(f.observed.slice(11,16))} 取得<br>管理费 ${f.management/100}% · 托管费 ${f.custody/100}%<br>${Object.entries(f.matched).map(([s,w])=>`${esc(s.slice(2))} 占 ${pct(w)}`).join('、')||'与账本持仓无共同代码'}</p>`).join('')+'</details>':'');
}

function scenarioForm({state:s,head,events,scenarios}){
  const host=byId('book-scenario');
  if(!scenarios||!Object.keys(s.positions).length) return;
  host.innerHTML=block('持仓风险试算',`<form class="assistant"><label>封存时点（北京时间）<input type="datetime-local" required name="at" value="${esc(events.at(-1).at.slice(0,16))}"></label>
    <button>比较持有、减仓和退出</button><div role="status"></div></form>`);
  const form=host.querySelector('form'),out=form.querySelector('[role=status]'),button=form.querySelector('button');
  form.oninput=()=>out.textContent='';
  form.onsubmit=async e=>{
    e.preventDefault();button.disabled=true;
    const at=form.elements.at.value;
    out.textContent='正在核对封存和账本…';
    try{
      const r=await requestBook({op:'compare',head,account:s.account,at});
      if(host.isConnected&&form.elements.at.value===at) out.innerHTML=scenarioView(r);
    }catch(err){out.textContent=err.message}finally{button.disabled=false}
  };
}

async function renderBook(message='',file,resume=false){
  if(data.personalBook) return renderOwn(message,resume);
  if(!resume){
    byId('caption').textContent='本机独立样例 · '+(masked?'金额已隐藏':'与计划回放分开记账');
    byId('status').textContent=message;
    byId('content').innerHTML='<a href="#invest">返回投资</a>'+(masked?'':`<div id="book-main">正在读取…</div>`);
  }
  const host=byId('book-main');
  if(!host){bookPrefill=null;return}
  try{
    const result=await requestBook({op:'read'});
    if(!host.isConnected) return;
    if(resume){
      if(host.dataset.head===result.head) return;
      byId('status').textContent='已重新核对账本和报价。';
    }
    host.dataset.head=result.head;
    host.innerHTML=`<div id="ledger-summary">${bookSummary(result)}</div>`;
    host.onclick=e=>{
      const id=e.target.closest('[data-order]')?.dataset.order;
      if(!id||!e.target.dataset.book) return;
      const o=result.state.orders[id];
      bookForm(e.target.dataset.book,{order:id,code:o.code.slice(2),side:o.side==='buy'?'买入':'卖出'});
    };
    if(bookPrefill&&result.state.version){
      bookForm('fill',bookPrefill);
      bookPrefill=null;
    }else if(bookPrefill){
      byId('status').textContent='请先填写期初余额，开账后再补核本次成交。';
    }
    if(result.state.version){
      scenarioForm(result);reviewForm(result);
      if(data.privateGate) return;
      host.insertAdjacentHTML('afterbegin','<input hidden type="file" id="statement-file" aria-label="选择虚构交割单" accept=".csv,.tsv,.txt"><div id="bill"></div>');
      host.insertAdjacentHTML('beforeend',block('交割单格式',`<p>仅用虚构 CSV 或制表符文本，UTF-8 或 GB18030，最多 500 笔、512 KB。原件只在本机解析。</p>${bookButton('template','下载虚构样例')}`));
      if(file) await readStatement(file);
    }
  }catch{host.innerHTML='暂时无法读取账本，请重试核对最新流水。'+btn('read-book','重试')}
}

async function readStatement(file){
  const host=byId('bill');
  host.textContent='正在核对交割单…';
  host.scrollIntoView({block:'start'});
  if(!file.size||file.size>524288){host.textContent='文件为空或超过 512 KB。';return}
  try{
    const {rows}=await requestBook(file,true);
    if(!host.isConnected) return;
    host.innerHTML=block(`交割单 · ${rows.length} 笔`, `<p>逐笔确认后才入账。已记过的成交会跳过。</p>${bookButton('clear','清空预览')}`+rows.map(({form:f,status,note,unit},i)=>
      `<div class="entry"><b>${esc(f.code)}　${esc(f.side)} ${f.qty} ${esc(unit)} × ${f.price} 元</b><p>${esc(f.at.replace('T',' '))} · ${esc(f.deal||'缺成交号')}<br>费用 ${f.fee} 元${f.order?' · 委托 '+esc(f.order):''}</p>
       <small>${esc(status)}　${esc(note)}</small>${status==='重复'||status==='文件内重复'?'':`<button data-bill="${i}">核对这笔</button>`}</div>`).join(''));
    host.onclick=e=>{
      const i=e.target.dataset.bill;
      if(i!=null) bookForm('statement',rows[i].form,file);
    };
  }catch(e){host.textContent=e.message}
}

function bookForm(kind,initial={},file){
  if(data.personalBook&&masked){modal('金额已隐藏','<p>请先显示金额，再核对和记账。</p>');return}
  const field=(name,title,placeholder='',optional=false,mode='text')=>`<label>${title}<input name="${name}" value="${esc(initial[name]||'')}" placeholder="${placeholder}" inputmode="${mode}" ${optional?'':'required'}></label>`;
  const code=field('code','证券代码','6 位代码',false,'numeric');
  const cash=field('cash','现金余额（元）','',false,'decimal');
  const order=field('order','委托编号');
  const isOrder=kind==='order';
  let fields='';
  if(['fill','statement','order'].includes(kind)){
    fields=`<div class="fields">${code}<label>方向<select name="side" required><option value="">请选择</option>${['买入','卖出'].map(v=>`<option ${initial.side===v?'selected':''}>${v}</option>`).join('')}</select></label>
      ${field('qty',isOrder?'委托量（股或份）':'成交量（股或份）','',false,'numeric')}${field('price',isOrder?'限价（元）':'成交价（元）','',false,'decimal')}
      ${field('fee',isOrder?'预计费用（元）':'费用合计（元）','',false,'decimal')}${isOrder?order:field('deal','成交编号')}</div>`+
      (isOrder?'':field('order','委托编号（有余单时必填）','无在途委托可留空',true));
  }else if(kind==='open') fields=cash+field('lots','期初持仓（空仓留空）','603926 100 100 1000 10',true)+'<small>代码 数量 可卖数量 总成本（元） 估值单价（元），股票按股、ETF 按份，多笔用英文分号分隔。</small>';
  else if(kind==='cancel'||kind==='reject') fields=order;
  else if(kind==='reserve') fields=field('amount','预留金额（元）','',false,'decimal')+field('purpose','用途')+field('review_at','复核时间（北京时间）','年-月-日 时:分:秒');
  else if(kind==='release') fields=field('reserve','预留编号');
  else if(kind==='pause'||kind==='resume') fields='<small>只影响个人新增风险试算。</small>';
  else if(kind==='dividend') fields=code+field('amount','到账分红（元）')+field('bonus','送股数量（隔日可卖）');
  else if(kind==='reconcile') fields=cash+field('values','全部持仓（空仓留空）','603926 100;002472 200',true)+'<small>代码 数量，股票按股、ETF 按份，多只用英文分号分隔。请先核实全部差异再解除冻结。</small>';
  else fields=(kind==='flow'?field('amount','入金为正，取款为负（元）'):'')+field('values','各持仓估值单价（元）','603926 10;002472 12.03',true)+'<small>代码 单价，多只用英文分号分隔。</small>';
  if(data.personalBook) fields=ownFields(kind,initial)??fields;
  modal(bookKinds[kind],`<form id="book-form" class="assistant" autocomplete="off"><p>${data.personalBook?'个人账本':'只填写虚构样例'}，按北京时间顺序记录。</p>
    ${data.personalBook?timeField('at',['fill','statement'].includes(kind)?'实际成交时间':'业务时间',initial.at||beijingNow()):field('at','业务时间（精确到秒）','2026-12-16 10:03:00')}${fields}
    <p role="status" id="book-hint"></p><button class="primary">预览变化</button></form>`);
  const form=byId('book-form'),hint=byId('book-hint');
  if(data.personalBook) ownFormReady(form);
  form.onsubmit=async e=>{
    e.preventDefault();
    const values=data.personalBook?ownValues(form,kind):{kind,...Object.fromEntries(new FormData(form))};
    const button=form.querySelector('.primary');
    button.disabled=true;
    try{
      const p=await requestBook({op:'preview',form:values});
      if(!form.isConnected||!sheet.open) return;
      const lines=Array.from(form.querySelectorAll('label'),label=>`${label.firstChild.textContent}　${esc(label.lastElementChild.value.replace('T',' ')||'—')}`);
      modal(bookKinds[kind],`<div class="assistant"><p>${lines.join('<br>')}</p><b>${esc(p.note)}</b>
        <p>现金变动 ${money(p.change)} · 余额 ${money(p.cash)}<br>可用 ${money(p.available)} · 占用 ${money(p.reserved)}<br>持仓 ${bookPositions(p.positions)}</p>
        <p role="status" id="book-result"></p><div class="actions"><button class="primary" id="book-confirm">${p.action}</button><button id="book-edit">返回更正</button></div></div>`);
      const confirm=byId('book-confirm'),edit=byId('book-edit'),result=byId('book-result');
      edit.onclick=()=>bookForm(kind,values,file);
      edit.focus();
      confirm.onclick=async()=>{
        confirm.disabled=edit.disabled=true;
        try{
          const saved=await requestBook({op:'confirm',form:values,signature:p.signature,confirmed:true});
          ledgerUpdates?.postMessage('changed');
          if(!confirm.isConnected||view!=='book'&&!data.personalBook) return;
          sheet.close();
          await renderBook(`${saved.result} · 第 ${saved.version} 版`,file);
        }catch(e){result.textContent=e.message;edit.disabled=false}
      };
    }catch(e){hint.textContent=e.message;button.disabled=false;hint.scrollIntoView({block:'center'})}
  };
}

window.addEventListener('hashchange',()=>{if(view!=='book') bookPrefill=null});
document.addEventListener('change',({target})=>{
  if(target.id==='statement-file'&&target.files.length){
    const file=target.files[0];target.value='';readStatement(file);
  }
});
document.addEventListener('click',({target})=>{
  if(target.id==='book-prefill'){
    bookPrefill=Object.fromEntries([...byId('candidate').querySelectorAll('input,select')].map(el=>[el.name,el.value]));
    if(sheet.open) sheet.close();
    location.hash='book';return;
  }
  if(target.dataset.release) return bookForm('release',{reserve:target.dataset.release});
  const key=target.dataset.book;
  if(key==='refresh') return renderBook();
  if(!key||target.closest('[data-order]')) return;
  if(key==='file') byId('statement-file').click();
  else if(key==='clear') renderBook();
  else if(key==='template'){
    const a=document.createElement('a');a.download='虚构交割单.csv';
    a.href=URL.createObjectURL(new Blob(['\ufeff成交时间,证券代码,买卖方向,成交数量,成交价格,费用,成交编号,委托编号\r\n2026-12-16 10:03:00,603926,买入,100,12.30,2.50,A01,\r\n'],{type:'text/csv'}));
    a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
  }else bookForm(key);
});
