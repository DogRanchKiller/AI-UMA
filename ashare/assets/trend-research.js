(() => {
  'use strict';
  const d = JSON.parse(document.getElementById('research').textContent);
  const stocks = d.stocks, all = Object.values(stocks), root = document.getElementById('content');
  const modes = {list:'候选对比', track:'原平台跟踪', hold:'主板回踩', study:'研究与模拟'};
  const esc = x => String(x ?? '—').replace(/[&<>"']/g, s => `&#${s.charCodeAt(0)};`);
  const price = x => Number.isFinite(x) ? x.toFixed(2) : '—';
  const byCode = c => stocks[c];
  const selected = new Set();
  const list = d.candidates.map(byCode);
  const retests = all.filter(q => q.stage === '回踩守住');
  const absent = d.sealed ? '未在本批 D1 候选中' : 'D1 预案尚未封存';
  const text = (x, cls='') => `<p class="${cls}">${esc(x)}</p>`;
  const link = q => `<a href="#stock/${q.code}">${esc(q.name)} <small>${q.code.slice(2)}</small></a>`;
  const compare = q => `<button class="compare" data-code="${q.code}" aria-pressed="${selected.has(q.code)}">${selected.has(q.code)?'移出对比':'加入对比'}</button>`;
  const table = (cols, rows, title) => rows.length ? `<div class="tbl" role="region" tabindex="0" aria-label="${esc(title)}"><table><thead><tr>${cols.map(x=>`<th scope="col">${esc(x)}</th>`).join('')}</tr></thead><tbody>${rows.map(r=>`<tr>${r.map(x=>`<td class="${String(x).length>18?'long':''}">${esc(x)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>` : text('当前没有可核对的记录。','note');
  function chart(q) {
    const p=q.prices, valid=p.filter(Number.isFinite), lo=Math.min(...valid,q.level), hi=Math.max(...valid,q.level);
    const y=v=>64-56*(v-lo)/(hi-lo||1);
    let path='';
    p.forEach((v,i)=>{if(v!=null)path+=`${i&&p[i-1]!=null?'L':'M'}${i*260/(p.length-1)},${y(v)} `;});
    return `<svg viewBox="0 0 260 72" role="img" aria-label="近 ${p.length} 个交易日收盘走势，虚线为比较平台"><line x1="0" x2="260" y1="${y(q.level)}" y2="${y(q.level)}"/><path d="${path}"/></svg>`;
  }
  function lead(q) {
    return `<section class="panel lead"><div><h2>${link(q)} <span>${price(q.close)} 元</span></h2>${text(q.summary)}${q.check?text(q.check,'muted'):''}${q.sim?text(`D1 模拟 · ${q.sim.reason}`,'muted'):''}<div class="actions"><a href="#stock/${q.code}">走势与反证</a>${compare(q)}</div></div>${q.prices?`<figure>${chart(q)}<figcaption>复权收盘 · 虚线为 ${price(q.level)} 元平台</figcaption></figure>`:''}</section>`;
  }
  function group(items, title) {
    return `<h2>${esc(title)} <small>${items.length} 只</small></h2>` + (items.length ? items.map(q=>`<div class="stockrow"><div>${link(q)}<small>${esc(q.sector||'行业待核')} · ${price(q.close)} 元</small></div><div>${esc(q.stage)}<small>${q.short?'5 日'+esc(q.short):esc(q.summary)}</small></div><div>${esc(q.trial||q.sim?.reason||absent)}</div>${compare(q)}</div>`).join('') : text('本期没有符合条件的股票。','note'));
  }
  function compareTable() {
    if(!selected.size)return '';
    const fields = [['收盘',q=>price(q.close)],['日线阶段',q=>q.stage],['短线',q=>q.short],['三线排列',q=>q.alignment],['10 日与 30 日',q=>q.cross],['完整周线',q=>q.week?.[1]],['原平台或前高',q=>price(q.level)],['下次核对',q=>q.check],['模拟依据',q=>q.sim?.reason],['反证与风险',q=>[...q.sim?.against||[],...q.sim?.caution||[],...d.company[q.code]?.risks||[]].join('，')||'待核']];
    fields.splice(1,0,['当日涨跌',q=>Number.isFinite(q.pct)?q.pct.toFixed(2)+'%':'—'],['所属行业',q=>q.sector||'待核']);
    fields.push(['月线',q=>q.month?.[1]],['企业盈利',q=>d.company[q.code]?.summary],['量价与行业',q=>q.trial||q.sim?.why?.slice(0,4).join('，')],['封存时缺口',q=>q.sim?.missing?.join('，')||'—']);
    const qs=[...selected].map(byCode);
    return `<section class="panel comparison"><h2>同日对比 <button id="clear">清空</button></h2>${text(qs.map(q=>q.name).join(' · ')+(qs.length>1?'　横向滑动查看各股':'') ,'muted')}${table(['项目',...qs.map(q=>q.name)],fields.map(([k,get])=>[k,...qs.map(get)]),'对比明细')}<div class="actions">${qs.map(q=>`<button data-code="${q.code}">移除${esc(q.name)}</button>`).join('')}</div></section>`;
  }
  function tracking(items) {
    return items.length ? items.map(a=>`<details><summary>${a.day.slice(5)}　${esc(a.name)}　${price(a.level)} 元　${esc(a.track.summary)}</summary>
      ${text(`${a.replay?'历史重算':'当日记录'} · ${a.created.slice(0,16).replace('T',' ')} · 原突破日 ${a.anchor}`,'muted')}${text(a.summary)}${text(a.check)}
      ${text(`观察日收盘 ${price(a.close)} 元 · 周线 ${a.week[1]} · 月线 ${a.month[1]}`,'muted')}${a.reason?text(`当批 D1 模拟 · ${a.reason}`):''}
      ${a.track.rows.length?table(['日期','平台','竞价','首次跌破','首次收回','收盘','核对结果','覆盖'],a.track.rows,'逐日核对'):text('等待下一交易日的报价。','note')}</details>`).join('') : text('最近五批未见该股的收盘突破或回踩守住记录。','note');
  }
  function studySection(s, i) {
    const ledger = s.title.endsWith('逐笔核对');
    const filter = ledger && s.rows.length ? `<label class="filter">股票代码 <input type="search" inputmode="numeric" maxlength="6" placeholder="筛选记录" autocomplete="off"><output>${s.rows.length} 笔</output></label>` : '';
    return `<details class="${ledger?'ledger':''}" ${i===0?'open':''}><summary>${esc(s.title)}</summary>${text(s.note,'muted')}${filter}${table(s.columns,s.rows,s.title)}</details>`;
  }
  function detail(q) {
    const co=d.company[q.code], sim=q.sim;
    const notes = (name,arr) => arr?.length?`<h3>${name}</h3><ul>${[...new Set(arr)].map(t=>`<li>${esc(t)}</li>`).join('')}</ul>`:'';
    return `<a class="back" href="#list">返回候选</a>${lead(q)}${q.means?table(['5 日线','10 日线','20 日线','30 日线','排列','10 与 30 日线'],[[...q.means,q.alignment,q.cross]],'均线对照')+text(`完整周线 ${q.week[1]}（截至 ${q.week[0]}） · 月线 ${q.month[1]}（截至 ${q.month[0]}）`,'muted'):''}
      <h2>原平台跟踪</h2>${tracking(d.anchors.filter(a=>a.code===q.code).reverse())}
      <h2>支持依据与反证</h2>${q.trial?text(q.trial):''}${sim?text(`${sim.method} · D1 模拟${sim.action} · ${sim.reason}`)+notes('当晚依据',[...sim.why,...sim.context])+notes('相反证据与风险',[...sim.against,...sim.caution])+notes('尚缺资料',sim.missing):text(absent)}
      <h2>公司与事件</h2>${co?text(co.summary)+notes('已知事实与情景',co.evidence)+notes('需要复核',co.risks)+notes('资料缺口',co.missing)+co.events.map(e=>`<p>${esc(e.date)}　${/^https?:\/\//i.test(e.url)?`<a href="${esc(e.url)}" rel="noopener noreferrer" target="_blank">${esc(e.title)}</a>`:esc(e.title)}</p>`).join(''):text('当前批次没有该股的公司研究记录。')}`;
  }
  function render() {
    const [key='list', code] = location.hash.slice(1).split('/');
    const mode=key||'list';
    document.getElementById('modes').innerHTML=Object.entries(modes).map(([k,title])=>`<a href="#${k}" ${k===mode?'aria-current="page"':''}>${title}</a>`).join('')+`<a id="count" href="#compare" ${mode==='compare'?'aria-current="page"':''}>对比 ${selected.size}</a>`;
    if(mode==='stock' && Object.hasOwn(stocks,code)) root.innerHTML=detail(stocks[code]);
    else if(mode==='compare') root.innerHTML=compareTable()||text('从候选名单或搜索结果中选择股票后进行对比。');
    else if(mode==='search') {
      let value='';
      try { value=decodeURIComponent(code||'').trim().toLowerCase(); } catch { value=''; }
      const matches=value?all.filter(q=>q.code.includes(value)||q.name.toLowerCase().includes(value)):[];
      root.innerHTML=group(matches,'搜索结果');
    } else if(mode==='track') {
      const batches=[...d.batches].reverse();
      const day=batches.find(b=>b.day===code)?.day||(d.asof>d.day?d.day:batches[1]?.day)||d.day;
      root.innerHTML=`<h2>原平台跟踪 <small>核对至 ${d.asof}</small></h2><div class="actions">${batches.map(b=>`<a href="#track/${b.day}" ${day===b.day?'aria-current="page"':''}>${b.day.slice(5)}</a>`).join('')}</div>${text('选择观察日，展开查看后续竞价、盘中采样和收盘。跨除权日换算原平台，缺档不补价。','muted')}`+tracking(d.anchors.filter(a=>a.day===day));
    } else if(mode==='hold') {
      const cols=['收盘突破','回踩守住','突破失败','待核'];
      root.innerHTML=table(['观察日',...cols],d.batches.map(b=>[b.day,...cols.map(k=>b.counts[k]||0)]),'主板五日')+text('昨日收盘突破前 20 日高点，今天最低价触及原平台，收盘守住且未再突破新高。', 'muted')+group(retests,'今天回踩守住');
    } else if(mode==='study') {
      root.innerHTML=`<h2>独立研究与模拟</h2>${text(d.trials.summary)}${d.trials.sections.map(studySection).join('')}`;
    } else {
      const focus=list.find(q=>q.sim.action==='建仓')||retests[0]||list[0];
      const weak=all.filter(q=>q.alignment==='多头'&&q.short.startsWith('线下'));
      root.innerHTML=`<div class="stats">${[['主板股票',all.length,'all'],['收盘突破',d.counts['收盘突破']||0,'break'],['回踩守住',retests.length,'hold'],['多头中回落',weak.length,'weak']].map(([t,n,k])=>`<a href="${k==='hold'?'#hold':'#list/'+k}">${t}<b>${n.toLocaleString('zh-CN')}</b></a>`).join('')}</div>`;
      if(code==='all')root.innerHTML+=group(all,'全部主板');
      else if(code==='weak')root.innerHTML+=group(weak,'跌到 5 日线下，三线仍是多头排列');
      else if(code==='break')root.innerHTML+=group(all.filter(q=>q.stage==='收盘突破'),'收盘突破');
      else root.innerHTML+=(d.market?text(`${d.market.label} · ${d.market.note}`,'muted'):'')+(focus?lead(focus):'')+(d.sealed?text(`D1 模拟封存于 ${d.sealed.slice(0,16).replace('T',' ')} · 按预案原顺序展示`,'muted')+group(list,'D1 模拟候选'):text(absent,'note'));
    }
  }
  root.addEventListener('input',e=>{
    const ledger=e.target.closest('.ledger');
    if(!ledger)return;
    const query=e.target.value.trim();
    let count=0;
    for(const row of ledger.querySelectorAll('tbody tr')){
      row.hidden=!row.cells[1].textContent.includes(query);
      if(!row.hidden)count++;
    }
    ledger.querySelector('output').textContent=count?`${count} 笔`:'无匹配';
  });
  root.addEventListener('click',e=>{
    const b=e.target.closest('button');
    if(!b)return;
    if(b.id==='clear')selected.clear();
    else if(b.dataset.code){
      const c=b.dataset.code;
      if(selected.has(c))selected.delete(c);else selected.add(c);
      if(!location.hash.startsWith('#compare')){
        for(const el of root.querySelectorAll(`[data-code="${c}"]`)){
          el.textContent=selected.has(c)?'移出对比':'加入对比';
          el.setAttribute('aria-pressed',String(selected.has(c)));
        }
        document.getElementById('count').textContent='对比 '+selected.size;
        return;
      }
    }
    render();
  });
  document.getElementById('find').addEventListener('submit',e=>{
    e.preventDefault();
    const q=document.getElementById('query').value.trim().toLowerCase();
    const hit=all.find(x=>[x.name.toLowerCase(),x.code,x.code.slice(2)].includes(q));
    location.hash=hit?'stock/'+hit.code:q?'search/'+encodeURIComponent(q):'list';
  });
  window.addEventListener('hashchange',()=>{render();window.scrollTo({top:0,behavior:'instant'});});
  render();
})();
