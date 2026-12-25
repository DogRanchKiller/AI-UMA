// 复盘的首屏数据来自已解密的名单。进入完整报告才打开原有栏目。
const twilight = (() => {
  const root = $('twilight');
  const tabs = [['turn','资金转向'],['first','首板'],['ladder','连板'],['pullback','回调'],['breakout','突破']];
  const paths = {
    总览:'M3 10 12 3l9 7v11h-6v-7H9v7H3Z', 资产:'M4 6V3h14v4M3 7h17v14H3ZM21 12h-6v5h6Z',
    复盘:'M3 3v18h18M7 15l5-6 4 3 5-7', AI助手:'M10 3Q10 11 2 12Q10 13 10 22Q11 13 19 12Q11 11 10 3ZM19 2v6m-3-3h6',
    消息:'M4 17h16l-2-4V9a6 6 0 1 0-12 0v4ZM10 20q2 3 4 0', 返回:'M15 5l-7 7 7 7',
    查看:'M2 12Q12-4 22 12Q12 28 2 12ZM15 12a3 3 0 1 1-6 0a3 3 0 1 1 6 0', 隐藏:'M3 3l18 18M2 12q4-7 9-7M14 5q5 2 8 7l-3 4M2 12q6 10 14 6'
  };
  const icon = k => `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="${paths[k]}"/></svg>`;
  const navigation = v => `<nav class="tw-nav" aria-label="主要栏目">${['总览','资产','复盘','AI助手'].map(k=>`<a href="#v=${k}" ${v===k?'aria-current="page"':''}>${icon(k)}${k==='AI助手'?'AI 助手':k}</a>`).join('')}</nav>`;
  function connect(doc, page) {
    if (doc.querySelector('.tw-nav-home')) return;
    const brand = doc.querySelector('.site .brand');
    const home = doc.createElement('a');
    home.className = 'tw-nav-home';
    home.href = '#v=总览';
    home.setAttribute('aria-label','返回总览');
    home.innerHTML = icon('返回')+' 总览';
    brand.before(home);
    brand.textContent = page === '复盘' ? '完整复盘' : page;
    brand.insertAdjacentHTML('afterend', navigation(page));
    // srcdoc 由 embed.js 把 data-v 跳转交给外层，独立简报直接用锚点。
    if (doc !== document) {
      for (const a of doc.querySelectorAll('.tw-nav a, .tw-nav-home')) a.dataset.v = a.getAttribute('href').slice(3);
    }
  }
  const link = (k, text = k) => `<a href="#v=${k}">${text}</a>`;
  const shade = n => n > 0 ? 'tw-up' : n < 0 ? 'tw-down' : '';
  const signed = (n, pct = false) => {
    if (!Number.isFinite(n)) return '—';
    const a = Math.abs(n), amount = pct ? a.toFixed(2)+'%' : a >= 1e8 ? (a/1e8).toFixed(2)+'亿' :
      a && a < 1e4 ? Math.round(a)+'元' : Math.round(a/1e4)+'万';
    return `<span class="${shade(n)} tw-value">${n > 0 ? '+' : n < 0 ? '-' : ''}${amount}</span>`;
  };
  const read = key => { try { return JSON.parse(localStorage.getItem(key)) || {}; } catch { return {}; } };
  let section, source, filter, offset = 0, selected, concealed = false, directory, query = '', limit = 20;
  let watch = followCodes(read(FOLLOW_KEY)), temporary = false;
  let period = 20, shelf;
  const unique = () => [...new Map(source.lists.map(r => [r.code, r])).values()];
  const turns = () => unique().filter(r => r.net_am * r.net_pm < 0);
  const comparable = () => unique().filter(r=>Number.isFinite(r.net_am) && Number.isFinite(r.net_pm)).length;
  const firstList = () => tabs.slice(1).find(([key])=>source.lists.some(r=>r.list===key))?.[0] || 'first';
  const company = r => `<span><b>${esc(r.name)}</b><small>${esc(r.code.slice(2))}</small></span>`;
  const row = r => `<button class="tw-stock" data-quote="${esc(r.code)}">${company(r)}${signed(r.pct,true)}${signed(r.net_am)}${signed(r.net_pm)}</button>`;
  function metrics() {
    const m = source.days?.find(d => d.day === source.day);
    const count = m?.zt == null ? null : source.lists.filter(r => r.list === 'ladder').length;
    return '<div class="tw-card tw-stats">'+[['涨停',m?.zt,'tw-up'],['连板',count,'tw-up'],['炸板',m?.zb,''],['跌停',m?.dt,'tw-down']].map(
      ([name,n,c]) => `<div>${name}<b class="${c} tw-value">${n ?? '—'}</b></div>`).join('')+'</div>';
  }
  function context(rows) {
    const industry = [...new Set(rows.map(r => r.industry).filter(Boolean))];
    const title = industry.length === 1 && rows.every(r => r.industry) ? esc(industry[0]) : '半日资金';
    const lines = rows.map(r => {
      const dir = n => n > 0 ? '净流入' : n < 0 ? '净流出' : '持平';
      const am = r.net_am, pm = r.net_pm;
      if (!Number.isFinite(am) || !Number.isFinite(pm)) return `${esc(r.name)}缺少可比的半日资金。`;
      const msg = am * pm < 0 ? `午后转为${dir(pm)}` : `上午${dir(am)}，午后${dir(pm)}`;
      return esc(r.name) + msg + (Number.isFinite(r.net_main) ? `，全天${dir(r.net_main)}` : '') + '。';
    });
    return `<div class="tw-context"><b>${title} · ${rows.length} 只</b><p>${lines.join('')}</p></div>`;
  }
  function review() {
    const all = filter === 'turn' ? turns() : source.lists.filter(r => r.list === filter);
    const rows = all.slice(offset,offset+2);
    const max = Math.max(1,...rows.flatMap(r => [Math.abs(r.net_am || 0),Math.abs(r.net_pm || 0)]));
    const chart = rows.map(r => `<div class="tw-pair"><span>${esc(r.name)}</span><span class="tw-bars" aria-hidden="true">`+
      [r.net_am,r.net_pm].map(n => Number.isFinite(n) ? `<i class="${shade(n)}" style="width:${Math.abs(n)*100/max}%"></i>` : '<i>—</i>').join('')+
      `</span>${signed(r.net_main)}</div>`).join('');
    const nav = all.length > 2 ? `<div class="tw-line tw-pages"><button data-step="-2" ${offset ? '' : 'disabled'}>上一组</button><span>${offset+1}–${offset+rows.length} / ${all.length}</span><button data-step="2" ${offset+2 < all.length ? '' : 'disabled'}>下一组</button></div>` : '';
    selected = rows[0];
    $('tw-body').innerHTML = metrics()+`<div class="tw-grid"><section class="tw-card tw-list"><div class="tw-filter" role="group" aria-label="复盘分类">`+
      tabs.map(([k,t])=>`<button data-filter="${k}" aria-pressed="${k===filter}">${t}</button>`).join('')+'</div>'+
      (rows.length ? `<div class="tw-stock tw-label"><span>名称</span><span>涨跌幅</span><span>上午主力</span><span>下午主力</span></div>${rows.map(row).join('')}
        <div class="tw-line tw-key"><b>半日对照</b><span>上条上午 · 下条下午</span><span>全天净额</span></div>${chart}${context(rows)}` : `<p>${filter==='turn' && !comparable()?'缺少可比的上下午资金，暂时无法判断转向。':'本期没有符合条件的记录。'}</p>`)+
      `<div class="tw-line tw-links"><button data-action="tomorrow">明早核对什么？ →</button>${link('完整复盘','完整复盘 ↗')}</div>${nav}</section><aside id="tw-side" class="tw-card"></aside></div>`;
    if (selected) detail(selected, false);
    else $('tw-side').hidden = true;
  }
  function dialog(title, body) {
    const d = $('tw-dialog');
    d.innerHTML = `<div class="tw-line"><h2 id="tw-title">${esc(title)}</h2><button data-action="close" aria-label="关闭">✕</button></div>${body}`;
    if (!d.open) d.showModal();
  }
  function detail(r, clicked) {
    selected = r;
    const watched = watch.includes(r.code);
    const html = `<div class="tw-line"><span>${esc(r.code.slice(2))} · ${esc(r.industry || '行业待核')}</span><button data-action="watch" aria-pressed="${watched}">${watched?'✓ 已自选':'＋ 加自选'}</button></div>
      <div class="tw-price"><b class="tw-value">${Number.isFinite(r.close) ? r.close.toFixed(2) : '—'}</b> ${signed(r.pct,true)}</div>
      ${temporary?'<p>存储不可用，自选仅本次有效。</p>':''}
      ${r.reason?`<p>${esc(r.reason)}</p>`:''}${r.list ? context([r]) : ''}
      <button class="tw-primary" data-action="analysis">查看个股分析与日 K →</button>`;
    if ($('tw-side')) $('tw-side').innerHTML = `<h2>${esc(r.name)}</h2>`+html;
    if (clicked && (!$('tw-side') || !$('tw-side').offsetWidth)) dialog(r.name,html);
  }
  function results() {
    const all = (directory || unique()).filter(r => [r.name,r.code,r.industry].some(x => x?.toLowerCase().includes(query.toLowerCase())));
    $('tw-results').innerHTML = `<small>${directory ? '主板行情' : '当日名单'} · ${all.length} 只</small>`+all.slice(0,limit).map(r=>
      `<button class="tw-line tw-result" data-quote="${esc(r.code)}">${company(r)}<span>${esc(r.industry || '')}</span>${signed(r.pct,true)}</button>`).join('')+
      (all.length>limit?'<button data-action="more">再显示 20 只</button>':'');
  }
  async function loadDirectory() {
    const host = $('tw-directory'), data = source;
    host.textContent = '正在读取主板目录…';
    try {
      const pages = await getPages('directory');
      const list = JSON.parse(pages.directory);
      if (!host.isConnected || source !== data) return;
      if (list.day !== data.day) throw Error('old');
      directory = Object.entries(list.rows).map(([code,[name,industry,pct,close]]) => ({code,name,industry,pct,close}));
      host.textContent = '';
      if ($('tw-search')) results();
      else portfolio();
    } catch { if (host.isConnected) host.innerHTML = '<button data-action="directory">目录未取到，点此重试</button>'; }
  }
  function sunset() {
    let ridges = '';
    ['#aa7790','#846283','#544973','#343256','#1c2032'].forEach((fill,i) => {
      const points = [];
      for (let x=-2; x<=402; x+=2) {
        const y=83+i*12+Math.sin(x/54+i*1.8)*15+Math.cos(x/28+i*2.1)*6+Math.sin(x/8+i)*1.5+Math.cos(x*1.48)*.64;
        points.push(`${x},${y.toFixed(2)}`);
      }
      ridges += `<path d="M${points.join(' ')}L402 155H-2Z" fill="${fill}" stroke="#ffd9b6" stroke-opacity=".45" stroke-width=".65"/>`;
    });
    const stars = Array.from({length:55},(_,i)=>`<circle cx="${i*83.97%400}" cy="${i*i*7.85%69}" r="${i%4===0?.85:.43}" fill="#fff" opacity=".62"/>`).join('');
    return `<div class="tw-art"><svg aria-hidden="true" viewBox="0 0 400 150" preserveAspectRatio="none"><defs>
      <linearGradient id="tw-sky" x2=".16" y2="1"><stop stop-color="#232641"/><stop offset=".45" stop-color="#665582"/><stop offset=".75" stop-color="#e89a80"/></linearGradient>
      <radialGradient id="tw-sun"><stop stop-color="#ffdb99"/><stop offset=".28" stop-color="#ffa477" stop-opacity=".75"/><stop offset="1" stop-color="#fa737d" stop-opacity="0"/></radialGradient>
      <linearGradient id="tw-mist" x2="0" y2="1"><stop stop-color="var(--tw-sky)" stop-opacity="0"/><stop offset="1" stop-color="var(--tw-sky)"/></linearGradient></defs>
      <path fill="url(#tw-sky)" d="M0 0H400V150H0Z"/>${stars}<ellipse cx="284" cy="69" rx="138" ry="111" fill="url(#tw-sun)"/><circle cx="284" cy="63" r="24" fill="#ffe1af"/>${ridges}<path fill="url(#tw-mist)" d="M0 115H400V150H0Z"/></svg></div>`;
  }
  function trend() {
    const data = (source.turnover || []).slice(-period), last = data.length-1;
    const host = $('tw-trend');
    for (const b of root.querySelectorAll('[data-period]')) b.setAttribute('aria-pressed',+b.dataset.period===period);
    if (last < 0) { host.textContent = '暂无成交额记录'; return; }
    const values = data.map(r=>r[1]), valid = values.filter(Number.isFinite);
    const lo = Math.min(...valid), hi = Math.max(...valid), dx = 300/Math.max(1,last);
    const x = i => 308-(last-i)*dx, y = n => hi===lo ? 48 : 15+(hi-n)/(hi-lo)*65;
    const date = i => data[i][0].slice(5).replace('-','/');
    // 缺数处断开。使用样本的单调插值，折返点不超出实际成交额。
    let line = '', area = '', dots = '';
    for (let i=0;i<=last;i++) {
      if (!Number.isFinite(values[i])) continue;
      const start = i, ys = [y(values[i])];
      while (Number.isFinite(values[i+1])) ys.push(y(values[++i]));
      if (i===start) { dots+=`<circle cx="${x(i)}" cy="${ys[0]}" r="2" fill="var(--tw-wave)"/>`; continue; }
      const slope = ys.slice(1).map((v,j)=>v-ys[j]);
      const tangent = ys.map((v,j)=>{
        const a=slope[j-1], b=slope[j];
        return j===0 ? b : j===slope.length ? a : a*b<=0 ? 0 : 2*a*b/(a+b);
      });
      let path = `M${x(start)} ${ys[0]}`;
      for (let j=1;j<ys.length;j++) {
        const right=x(start+j);
        path+=`C${right-2*dx/3} ${ys[j-1]+tangent[j-1]/3} ${right-dx/3} ${ys[j]-tangent[j]/3} ${right} ${ys[j]}`;
      }
      line+=path; area+=path+`V100H${x(start)}Z`;
    }
    const ticks = Array.from({length:Math.min(5,data.length)},(_,i)=>Math.round(i*last/Math.max(1,Math.min(last,4))));
    host.innerHTML = `<div id="tw-amount"></div><div id="tw-change" class="tw-line"></div>
      <svg class="tw-chart" viewBox="0 0 320 100" preserveAspectRatio="none" tabindex="0" role="slider" aria-label="主板成交额，按左右键查看" aria-valuemin="0" aria-valuemax="${last}"><defs>
      <linearGradient id="tw-spectrum" gradientUnits="userSpaceOnUse" x1="8" x2="308"><stop stop-color="var(--tw-lilac)"/><stop offset=".52" stop-color="var(--tw-wave)"/><stop offset="1" stop-color="var(--tw-ice)"/></linearGradient>
      <linearGradient id="tw-fade" x2="0" y2="1"><stop stop-color="white"/><stop offset=".6" stop-color="white" stop-opacity=".36"/><stop offset="1" stop-color="white" stop-opacity="0"/></linearGradient>
      <mask id="tw-gradient"><rect width="320" height="100" fill="url(#tw-fade)"/></mask>
      <filter id="tw-bloom" x="-10%" y="-40%" width="120%" height="180%"><feGaussianBlur stdDeviation="4"/></filter></defs>
      <path stroke="var(--tw-line)" stroke-width="1" stroke-dasharray="2 5" d="M7 15H308M7 50H308M7 85H308"/>
      <path d="${area}" fill="url(#tw-spectrum)" mask="url(#tw-gradient)" opacity="var(--tw-mist)"/>
      <path d="${line}" stroke="url(#tw-spectrum)" stroke-width="5" opacity=".24" filter="url(#tw-bloom)"/>
      <path d="${line}" stroke="url(#tw-spectrum)" stroke-width="2.4" vector-effect="non-scaling-stroke"/>${dots}
      <g id="tw-cursor"><path stroke="var(--tw-sub)" stroke-width="1" stroke-dasharray="3 4"/><circle r="10" fill="var(--tw-ice)" opacity=".23"/><circle r="4.5" fill="var(--tw-mark)" stroke="var(--tw-ice)"/></g></svg>
      <div class="tw-line tw-axis">${ticks.map(i=>`<span>${date(i)}</span>`).join('')}</div>`;
    const svg=host.querySelector('svg'), cursor=$('tw-cursor');
    let active;
    function point(i) {
      if (i===active) return;
      active=i;
      const n=values[i], known=Number.isFinite(n), amount=known?n.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}):'—';
      $('tw-amount').innerHTML=amount.replace(/\.\d+$/, '<span>$&</span>');
      const change=base=>known && base>0 ? signed((n/base-1)*100,true) : '—';
      $('tw-change').innerHTML=`<span>${date(i)}　较上期　${change(i ? values[i-1] : source.turnover.at(-data.length-1)?.[1])}</span><span>较期初　${change(values[0])}</span>`;
      svg.setAttribute('aria-valuenow',i);
      svg.setAttribute('aria-valuetext',`${date(i)}，${known?amount+' 亿元':'无数据'}`);
      cursor.style.display=known?'':'none';
      if (known) {
        cursor.setAttribute('transform',`translate(${x(i)} ${y(n)})`);
        cursor.firstElementChild.setAttribute('d',i===last?'':`M0 ${3-y(n)}V${98-y(n)}`);
      }
    }
    point(last);
    svg.onpointerdown=svg.onpointermove=e=>{
      const rect=svg.getBoundingClientRect();
      point(Math.max(0,Math.min(last,Math.round(((e.clientX-rect.left)*320/rect.width-8)/dx))));
    };
    svg.onpointerleave=svg.onpointercancel=svg.onblur=()=>point(last);
    svg.onkeydown=e=>{
      const keys={ArrowLeft:active-1,ArrowRight:active+1,Home:0,End:last,Escape:last};
      if (e.key in keys) { e.preventDefault(); point(Math.max(0,Math.min(last,keys[e.key]))); }
    };
  }
  function portfolio() {
    const holdings = read(ADV_KEY), rows = unique();
    const held = Object.keys(holdings).filter(c=>followCode(c) && holdings[c] && typeof holdings[c]==='object');
    const groups = {持仓:held,自选:watch,名单:rows.map(r=>r.code)};
    shelf ||= watch.length?'自选':held.length?'持仓':'名单';
    const codes=groups[shelf].slice(0,3), lookup=c=>rows.find(r=>r.code===c)||directory?.find(r=>r.code===c);
    const items=codes.map(c=>{
      const r=lookup(c), cost=holdings[c]?.cost;
      const end=shelf==='持仓' ? (Number.isFinite(cost)?cost.toFixed(2):'—') : signed(r?.net_main);
      return `<button class="tw-stock" data-quote="${c}">${company(r||{code:c,name:c.slice(2)})}<span class="tw-value">${Number.isFinite(r?.close)?r.close.toFixed(2):'—'}</span>${signed(r?.pct,true)}<span class="tw-value">${end}</span></button>`;
    }).join('');
    $('tw-portfolio').innerHTML=`<div class="tw-line"><div class="tw-shelves">${Object.entries(groups).map(([k,a])=>`<button data-shelf="${k}" aria-pressed="${k===shelf}">${k}<small class="tw-value">${a.length}</small></button>`).join('')}</div>${shelf==='名单'?link('发现','查个股 ›'):link('资产','全部资产 ›')}</div>`+
      (items?`<div class="tw-stock tw-label"><span>名称</span><span>收盘价</span><span>涨跌幅</span><span>${shelf==='持仓'?'成本价':'主力净额'}</span></div>${items}`:
      `<p>暂无${shelf}记录　${shelf==='持仓'?link('完整复盘','管理持仓 ›'):link('发现','查找股票 ›')}</p>`)+`<div id="tw-directory" role="status"></div>`;
    if (!directory && codes.some(c=>!lookup(c))) loadDirectory();
  }
  let expiry, expanded = false;
  function ranking() {
    clearTimeout(expiry);
    const host=$('tw-ranking'), data=source.ranking;
    if (!host) return;
    const scan=data?.scan, now=Date.now();
    const market=scan && window.desk.scoutMarket(scan,now);
    const official=!!market?.pool.length;
    const rows=official ? market.pool : data?.rows || [];
    const status=official ? '市场推荐' : '四榜观察';
    const why=market?.marketReasons[0] || market?.rows[0]?.market[0] || (scan?'逐股复核待完成':'缺事前封存');
    const line=rows.length ? official ? `有效至 ${esc(scan.eligibility.refresh.slice(11,19))} 前，按计划逐股到期` : `正式推荐暂空 · ${esc(why)}` : '同日排名待核，暂无可展示的股票';
    const row=(r,i)=>`<button class="tw-pick" data-rank="${i}" aria-haspopup="dialog"><span>${String(i+1).padStart(2,'0')}</span><span><b>${esc(r.name)}</b> <small>${esc(r.code.slice(2))} · ${esc(official?r.strategy:r.list_label)}</small><span class="tw-summary">${concealed?'查看入选理由':esc(official?r.why:r.reason)}</span></span><span class="tw-value">${official?'查看':`${r.pass_n}/10`}</span>${icon('返回')}</button>`;
    host.innerHTML=`<div class="tw-line"><h2>${status}排名</h2>${source.recoveredDay?link('AI研究','AI 研究 ›'):''}</div><div class="tw-status">${line}</div>`+
      rows.slice(0,expanded?rows.length:3).map(row).join('')+
      (rows.length>3?`<button data-action="ranks" aria-expanded="${expanded}">${expanded?'收起排名':`查看全部 ${rows.length} 只`}</button>`:'');
    host.onclick=e=>{
      const btn=e.target.closest('[data-rank]');
      if (!btn) return;
      const i=Number(btn.dataset.rank), r=rows[i];
      if (official && Date.now()>=due) { ranking(); return; }
      let body;
      if (concealed) body='<p>数值已隐藏。点顶部眼睛显示后，可查看入选数据。</p>';
      else if (official) {
        body=`<h3>${esc(r.strategy)}</h3><p>${esc(r.why)}</p>`+scan.candidates.filter(c=>c.code===r.code).map(c=>`<b>${esc(c.group)}</b><p>${esc(c.reason)}</p><b>风险</b><p>${esc(c.risk)}</p>`).join('')+`<p>计划截止 ${esc(r.until.slice(11,19))} · 仅限当前核验时段</p>`;
      } else {
        const risks=r.risks.filter(x=>x.hit).map(x=>x.k+' · '+x.note);
        const unmet=r.checks.filter(x=>x.ok!==true).map(x=>x.k+(x.ok===null?'待核':'未满足'));
        body=`<h3>为什么入选</h3><p>${esc(r.list_label)} · ${esc(r.reason)}</p>
          <b>为什么排第 ${i+1}</b><p>${esc(window.desk.rankDifference(rows,i))}。</p>
          <b>风险与缺项</b><p>${esc([...risks,...unmet].join('。') || '本次核对未触发风险标记')}</p>
          <details><summary>满足 ${r.pass_n} / 10 项 · 查看逐项依据</summary>${r.checks.map(c=>`<p>${esc(c.k)}　${esc(c.v)} · ${c.ok===null?'待核':c.ok?'满足':'未满足'}<small>${esc(c.why)}</small></p>`).join('')}</details>
          <p class="tw-status">从 ${data.count} 只中比较 · ${esc(data.source)}</p>`;
      }
      selected=r;
      dialog(`${status} ${i+1} · ${r.name}`,`<div class="tw-reasons">${body}</div><button class="tw-primary" data-action="analysis">查看个股分析与日 K →</button>`);
      $('tw-dialog').scrollTop=0;
    };
    const due=official && Math.min(Date.parse(scan.eligibility.refresh),...rows.map(r=>r.end));
    if (official) expiry=setTimeout(()=>{
      if ($('tw-dialog')?.querySelector('.tw-reasons')) $('tw-dialog').close();
      ranking();
    },due-now);
  }
  function home() {
    const count=turns().length, b=source.brief;
    const breadth=`上涨 ${b?.up??'—'} 家 · 下跌 ${b?.down??'—'} 家`;
    const headline=count ? `午后资金转向 ${count} 只` : breadth;
    const detail=count ? breadth : comparable()?'可比名单中未见资金转向':'半日资金暂缺';
    $('tw-body').innerHTML=`<div class="tw-board">
      <section class="tw-card" id="tw-ranking"></section>
      <a class="tw-card tw-brief" href="#v=复盘" data-list="${count?'turn':firstList()}">${sunset()}<div class="tw-note"><strong>主板收盘</strong><h2>${concealed?'主板收盘回顾':headline}</h2>
      <p>${concealed?'':detail}</p><span>${count?'查看半日资金':'查看复盘名单'}　→</span></div></a>
      ${metrics()}<section id="tw-portfolio" class="tw-card"></section>
      <section class="tw-card tw-overview">
      <div class="tw-line"><span>主板成交额 · 亿元</span><div class="tw-period">${[5,10,20].map(n=>`<button data-period="${n}">${n} 日</button>`).join('')}</div></div><div id="tw-trend" class="tw-value"></div></section>
      </div>`;
    ranking(); trend(); portfolio();
  }
  function other() {
    const note = source.notes;
    const report = Array.isArray(note?.items) ? note.items : [];
    if (section === '资产') {
      const holdings = read(ADV_KEY);
      const codes = Object.keys(holdings).filter(c => followCode(c) && holdings[c] && typeof holdings[c] === 'object');
      const group = (title,items) => `<section class="tw-card"><h2>${title} · ${items.length}</h2>`+items.map(c=>{
        const r = unique().find(v=>v.code===c);
        const cost = holdings[c]?.cost;
        return `<button class="tw-line tw-result" data-quote="${c}">${company(r||{code:c,name:c.slice(2)})}<span class="tw-value">${title==='持仓' && Number.isFinite(cost) ? '成本 '+cost.toFixed(2) : ''}</span>${signed(r?.pct,true)}</button>`;
      }).join('')+(!items.length?`<p>本设备暂无${title}记录。</p>`:'')+'</section>';
      return group('持仓',codes)+group('自选',watch)+link('完整复盘','打开完整复盘，管理持仓 →');
    }
    if (section === '消息' || section === 'AI助手') return `<section class="tw-card"><h2>盘面点评</h2>`+
      (report.length ? `<p>点评日期 ${esc(note.day)} · 名单日期 ${esc(source.day)}</p>` +
        report.map(n=>`<article><b>${esc(n.slot)} · ${esc(n.at)}</b><p>${esc(n.text)}</p></article>`).join('') : '<p>暂无点评。</p>')+
      '<button data-action="tomorrow">明早核对什么？ →</button></section>';
    return `<section class="tw-card"><div class="tw-line"><h2>主板行情</h2>${link('完整'+section,section==='发现'?'完整筛选与历史 →':'完整个股分析 →')}</div>
      <input type="search" id="tw-search" placeholder="名称、代码或行业" aria-label="搜索主板行情"><div id="tw-directory" role="status"></div><div id="tw-results"></div></section>`;
  }
  function sync() {
    const el = $('tw-sync');
    if (!el || root.hidden) return;
    el.hidden = $('sync').hidden;
    el.textContent = $('sync-state').textContent;
    if (!$('sync-retry').hidden) el.insertAdjacentHTML('beforeend','<button data-action="retry">重试</button>');
  }
  function show(v) {
    clearTimeout(expiry);
    if (source !== S.data) { directory = null; offset = 0; filter = null; expanded = false; }
    source = S.data; section = v;
    filter ||= turns().length ? 'turn' : firstList();
    if (!temporary) watch = followCodes(read(FOLLOW_KEY));
    const title = v === '总览' ? '财富总览' : v === '复盘' ? '主板复盘' : v === 'AI助手' ? 'AI 助手' : v;
    const date = new Date(source.day+'T12:00:00+08:00');
    const label = `${Number(source.day.slice(5,7))} 月 ${Number(source.day.slice(8))} 日　周${'日一二三四五六'[date.getUTCDay()]}`;
    root.classList.toggle('tw-mask',concealed);
    root.innerHTML = `<div class="tw-wrap"><header class="tw-line tw-heading">${v==='总览'?'':`<a href="#v=总览" aria-label="返回总览">${icon('返回')}</a>`}<h1>${title}</h1><time datetime="${source.day}">${label}</time>
      <button class="tw-circle" data-action="mask" aria-label="隐藏数值" aria-pressed="${concealed}">${icon(concealed?'隐藏':'查看')}</button>
      <button data-action="tools" aria-haspopup="dialog">更多</button></header>
      <div role="status" id="tw-sync" hidden></div><div id="tw-body"></div></div>
      ${navigation(v)}<dialog id="tw-dialog" aria-labelledby="tw-title"></dialog>`;
    if (v === '总览') home();
    else if (v === '复盘') review();
    else {
      $('tw-body').innerHTML = other();
      if ($('tw-search')) {
        query = ''; limit = 20; results();
        $('tw-search').oninput = e => { query = e.target.value.trim(); limit = 20; results(); };
        if (!directory) loadDirectory();
      }
    }
    sync();
    window.scrollTo(0,0);
  }
  root.addEventListener('click', e => {
    const entry = e.target.closest('.tw-brief');
    if (entry) { filter=entry.dataset.list; offset=0; }
    const btn = e.target.closest('button');
    if (!btn) return;
    const d = btn.dataset;
    if (d.period) { period=+d.period; trend(); }
    if (d.action === 'ranks') {
      expanded=!expanded; ranking();
      root.querySelector(expanded?'[data-rank="3"]':'[data-action="ranks"]').focus({preventScroll:true});
    }
    if (d.shelf) { shelf=d.shelf; portfolio(); root.querySelector(`[data-shelf="${shelf}"]`).focus({preventScroll:true}); }
    if (d.action === 'tools') {
      const research = S.data.recoveredDay ? link('决策','投资决策')+link('AI研究','逐股研究')+link('事后复盘') : '';
      dialog('更多栏目',`<div class="tw-menu"><h3>行情与跟踪</h3>${link('每日精选')}${link('盘中','竞价与盘中')}${link('发现','查找股票')}${link('个股分析')}${link('消息','盘面点评')}
        <h3>复盘与研究</h3>${link('完整复盘')}${link('历史','历史记录')}${research}${link('因子','因子研究')}
        <h3>模拟与验证</h3>${link('模拟','模拟账户')}${link('体检','名单体检')}${link('规则','规则实验')}</div>`);
      $('tw-dialog').querySelector('.tw-menu').onclick = event => { if (event.target.closest('a')) $('tw-dialog').close(); };
    }
    if (d.filter || d.step) {
      if (d.filter) { filter=d.filter; offset=0; } else offset+=Number(d.step);
      review();
      $('tw-body').querySelector(`[data-filter="${filter}"]`).focus({preventScroll:true});
    }
    if (d.quote) detail(unique().find(r=>r.code===d.quote) || directory?.find(r=>r.code===d.quote) || {code:d.quote,name:d.quote.slice(2)},true);
    if (d.action === 'watch') {
      const change = toggleFollow(watch,selected.code);
      watch = change.codes; temporary = !change.saved;
      detail(selected,true);
      if (section==='资产') $('tw-body').innerHTML = other();
      if (section==='总览') portfolio();
    }
    if (d.action === 'analysis') {
      $('tw-dialog').close();
      $('view-f').dataset.stock = selected.code;
      location.hash = '#v=完整个股分析';
    }
    if (d.action === 'close') $('tw-dialog').close();
    if (d.action === 'more') { limit+=20; results(); }
    if (d.action === 'directory') loadDirectory();
    if (d.action === 'retry') reloadData();
    if (d.action === 'mask') {
      concealed = root.classList.toggle('tw-mask');
      btn.setAttribute('aria-pressed',String(concealed)); btn.innerHTML = icon(concealed?'隐藏':'查看');
      if (section==='总览') home();
    }
    if (d.action === 'tomorrow') dialog('竞价核对',`<p>${esc(source.brief?.target || '下一交易日')} 开盘前，先核对竞价日期和覆盖情况，再看名单股的竞价涨幅、竞价成交占昨日成交比例，以及同行业上涨家数。</p>${link('盘中','查看竞价与盘中简报 →')}`);
  });
  return {show,sync,connect};
})();
