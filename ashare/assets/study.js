(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const esc = text => String(text).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
  const dates = [...document.querySelectorAll('script[data-date]')].map(node => node.dataset);
  const market = ['stock','flow','candle','trend','news','value'], audit = ['trace','window','lab','models','data'];
  let day, report, subject, lastPair, pane = 'market', preference = 'chat';
  const storageKey = 'ashare.study.preferredTopic.v1';
  const topics = {chat:'行情与资金',stock:'个股档案',flow:'行业资金',trend:'趋势',candle:'K 线',news:'公告',value:'估值'};
  $('preference').innerHTML = Object.entries(topics).map(([k,v])=>`<option value="${k}">${v}</option>`).join('');
  $('shortcuts').innerHTML = Object.entries(topics).map(([k,v])=>`<button data-topic="${k}">${v}</button>`).join('');
  function showPreference() {
    $('preference').value = preference;
    $('preference-state').textContent = `当前默认查${topics[preference]}。仅保存确认的选项，问题和股票不保存。`;
  }
  try {
    const key = localStorage.getItem(storageKey);
    if (Object.hasOwn(topics,key)) preference = key;
    showPreference();
  } catch { $('preference-state').textContent = '本机存储不可用。'; }
  $('save-pref').onclick = $('forget-pref').onclick = e => {
    const forget = e.target.id === 'forget-pref';
    try {
      if (forget) localStorage.removeItem(storageKey);
      else localStorage.setItem(storageKey,$('preference').value);
      preference = forget ? 'chat' : $('preference').value;
      showPreference();
      $('preference-state').prepend(forget ? '已忘记。' : '已保存。');
    } catch { $('preference-state').textContent = '存储不可用，操作未完成。'; }
  };

  function evidence(item) {
    return `<details><summary>来源与缺口</summary>${[...item.gaps,...item.sources].map(s=>`<p>${esc(s)}</p>`).join('')}</details>`;
  }
  function result(row) {
    const link = row.url ? `<a href="${esc(row.url)}" target="_blank" rel="noopener noreferrer">查看原文 ↗</a>` : '';
    return `<div class="result"><b>${esc(row.title)}</b><p>${esc(row.detail)}</p>${link}</div>`;
  }
  const belongs = (row,code) => row.members ? row.members.includes(code) : row.code === code;
  const yuan = cents => (cents/100).toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2})+' 元';
  function pairTable(pair) {
    const industry = r=>report.flow.rows.find(f=>belongs(f,r.code))?.title.split(' · ')[0];
    const labels = [['证券',r=>r.name],['代码',r=>r.code.slice(2)],['行业',industry],
      ['收盘',r=>r.close?.toFixed(2)],['涨跌',r=>r.pct==null?null:r.pct.toFixed(2)+'%'],
      ['净额',r=>r.net==null?null:(r.net/1e4).toFixed(2)+' 万'],
      ['近七日公告',r=>report.news.rows.filter(n=>n.current && n.code===r.code).length || '未见记录']];
    const table = labels.map(([label,value])=>`<tr><th scope="row">${label}</th>${pair.map(r=>`<td>${esc(value(r)??'待核')}</td>`).join('')}</tr>`).join('');
    const common = industry(pair[0]) && industry(pair[0])===industry(pair[1]);
    return `<table class="pair-data"><caption>${day} · 同日收盘对照</caption><tbody>${table}</tbody></table>
      <p>${common?'两股同属一个行业，需核对共跌风险。':'行业分类不能排除共同风险。'}共同客户、订单和回款敞口待核。资金净额未按规模调整。</p>`;
  }
  let pair, feedbackTimer;
  const feedbackForm = $('feedback-form');
  feedbackForm.onreset = () => {
    clearTimeout(feedbackTimer);
    $('feedback-state').textContent = '未反馈，原因未知。按原顺序复核。';
  };
  feedbackForm.onsubmit = event => {
    event.preventDefault();
    clearTimeout(feedbackTimer);
    const {availability,minutes,decision} = Object.fromEntries(new FormData(feedbackForm));
    if (availability==='未反馈' && decision==='未反馈') return feedbackForm.reset();
    const delay = Number(minutes)*60000;
    const end = new Date(Date.now()+delay).toLocaleTimeString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false});
    const [first,second] = pair.map(r=>r.name);
    const next = decision==='主动放弃' ? `已放弃本次换入${second}，保留${first}风险复核。` :
      availability==='忙碌' ? `先核对${first}的持仓风险，${second}留待有空时复核。` :
      `先核对${first}的风险，再看${second}的机会和待核资料。`;
    $('feedback-state').textContent = `时间安排${availability}，至北京时间 ${end}。${next}`;
    feedbackTimer = setTimeout(()=>{
      feedbackForm.reset();
      $('feedback-state').textContent = '临时反馈已到期，恢复原顺序。';
    },delay);
  };
  const pairForm = $('pair-form');
  const switchForm = $('switch-form'), switchResult = $('switch-result');
  function clearPair() {
    pair = null;
    switchForm.reset();
    $('switch').open = false;
    $('switch').hidden = true;
    $('switch-pair').textContent = '';
    feedbackForm.reset();
    $('feedback').hidden = true;
    $('feedback').open = false;
    $('stress').reset();
    $('stress').hidden = true;
    $('stress-result').replaceChildren();
    $('pair-answer').replaceChildren();
  }
  pairForm.oninput = clearPair;
  pairForm.onsubmit = event => {
    event.preventDefault();
    clearPair();
    const matches = [...new FormData(pairForm).values()].map(v=>report.chat.rows.filter(r=>
      [r.name.toLowerCase(),r.code,r.code.slice(2)].includes(v.trim().toLowerCase())));
    if (matches.some(m=>m.length!==1) || matches[0][0].code===matches[1][0].code) {
      $('pair-answer').textContent = '请填写两只不同的当日股票全名或六位代码，重名请用代码。';
      return;
    }
    pair = matches.flat();
    const rows = pair.map(stock=>{
      const facts = market.map(k=>{
        const rows = report[k].rows.filter(r=>belongs(r,stock.code));
        return `<h3>${report[k].label}</h3>` + (rows.map(result).join('') || '<p>该项缺个股记录。</p>') + evidence(report[k]);
      }).join('');
      return `<details><summary>${esc(stock.name)} · 走势、反证与估值</summary>${facts}</details>`;
    });
    $('pair-answer').innerHTML = pairTable(pair) + rows.join('') + evidence(report.chat);
    $('switch-pair').textContent = `${day} · 卖出${pair[0].name}，买入${pair[1].name}。按当日收盘价估算持仓风险。`;
    $('switch').hidden = !pair.every(r=>r.close>0);
    $('feedback').hidden = $('stress').hidden = false;
  };
  const example = $('switch-example');
  switchForm.onreset = () => {
    switchResult.replaceChildren();
    example.hidden = false;
    delete switchForm.dataset.example;
  };
  switchForm.oninput = () => {
    switchResult.replaceChildren();
    example.hidden = [...new FormData(switchForm).values()].some(Boolean);
    if (!example.hidden) delete switchForm.dataset.example;
  };
  example.onclick = () => {
    const [a,b] = pair.map(r=>r.close.toFixed(2));
    const fee = (price,sell)=> (tradeFee(Math.round(price*100)*100,sell)/100).toFixed(2);
    const values = {cash:'300',qty:'500',today:'100',drop:'7',protect:a,exit:'100',
      orders:`S 卖 300 ${a} 部分成交\nB 买 200 ${b} 撤单中`,
      events:`S A 100 ${a} ${fee(a,true)}\nB C 100 ${b} ${fee(b,false)}`};
    for (const [key,value] of Object.entries(values)) switchForm.elements[key].value = value;
    switchForm.dataset.example = '1';
    example.hidden = true;
    switchForm.requestSubmit();
  };
  switchForm.onsubmit = event => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(switchForm));
    const [a,b] = pair.map(r=>Math.round(r.close*100));
    const shares = text=>/^\d+$/.test(text) ? Number(text) : NaN;
    const qty = shares(data.qty);
    const r = studySwitch({...data,a,b,qty});
    if (r.error) { switchResult.textContent = r.error; return; }
    const old = qty-r.sold;
    const night = studyNight({...data,a,b,old,today:shares(data.today),pending:r.pending,bought:r.bought,actual:r.actual});
    const basis = switchForm.dataset.example ? '假设示例' : '按本次录入';
    const summary = `${basis} · 原股老仓剩 ${old} 股，其中冻结 ${r.pending} 股。对照股已买 ${r.bought} 股。双边成交费用 ${yuan(r.fees)}。`;
    const lines = list=>list.map(text=>`<p>${esc(text)}</p>`).join('');
    switchResult.innerHTML = `<p><b>${esc(summary)}</b></p>${lines(r.lines.slice(-1))}
      <details><summary>成交、占用与换股前后对照</summary>${lines(r.lines.slice(0,-1))}</details>
      <b>隔夜风险</b>${lines(night.error ? [night.error] : night.lines)}
      <details><summary>试算依据与缺口</summary><p>${day} · ${esc(pair[0].name)} ${yuan(a)}，${esc(pair[1].name)} ${yuan(b)}。</p>
      <p>成交和费用取自表内回报，未接入券商。假设交易按每单佣金万分之 2.5（最低 5 元）、过户费十万分之一、卖出印花税万分之五估计。保护价不保证成交。</p>${evidence(report.chat)}</details>`;
  };
  $('stress').oninput = () => $('stress-result').replaceChildren();
  $('stress').onsubmit = event => {
    event.preventDefault();
    const r = studyStress(...pair,Object.fromEntries(new FormData(event.target)));
    const out = $('stress-result');
    if (r.error) { out.textContent = r.error; return; }
    const lines = [`原股可卖上限 ${r.sellable} 股，当日买入受限 ${r.today} 股，待卖冻结 ${r.pending} 股。`,
      `对照股一手含买费约 ${yuan(r.need)}。` + (r.balance==null ? '现金待核，无法判断是否足够。' :
      r.balance<0 ? `已核现金还差 ${yuan(-r.balance)}，不计未成交卖款。` : `试算后余 ${yuan(r.balance)}。`)];
    if (r.hold!=null) {
      lines.push(`原股全部保留时，情景损失 ${yuan(r.hold)}，其中当日新增仓 ${yuan(r.locked)}，待卖冻结部分 ${yuan(r.frozen)}。`);
      if (r.combined!=null) lines.push(`若另买一手对照股，两股共同下跌时损失 ${yuan(r.combined)}，含该笔买费。`);
    } else lines.push('输入两股假设跌幅（0～100，最多两位小数）可核对共同下跌损失。');
    if (r.sale!=null) {
      lines.push(`仅作对照，若按收盘价再卖出 ${r.sale} 股，卖费 ${yuan(r.saleFee)}，净回款 ${yuan(r.proceeds)}。未成交时仍按原仓计算。`);
      if (r.reduced!=null) lines.push(`卖出后暂不换股，剩余仓位的情景损失含卖费 ${yuan(r.reduced)}。`);
      if (r.afterSale!=null) lines.push(r.afterSale<0 ? `假设回款后买一手仍差 ${yuan(-r.afterSale)}。` :
        `假设回款后再买一手，余 ${yuan(r.afterSale)}。`+(r.switched!=null ? `共同下跌情景损失含两边费用 ${yuan(r.switched)}。` : ''));
    }
    lines.push('按收盘价估算，未核实成交、后续卖费及完整组合风险。');
    out.innerHTML = lines.map(line=>`<p>${esc(line)}</p>`).join('');
  };
  $('reconcile').oninput = ()=>$('order-result').replaceChildren();
  $('reconcile').onsubmit = event => {
    event.preventDefault();
    const data = Object.fromEntries(new FormData(event.target));
    const r = window.studyOrder({...data,qty:/^\d+$/.test(data.qty)?Number(data.qty):NaN});
    $('order-result').textContent = r.detail;
  };
  function search() {
    const query = $('query').value.trim().toLowerCase();
    const matches = query ? report.chat.rows.filter(r=>r.code.includes(query) || r.name.toLowerCase().includes(query)) : [];
    const codes = new Set(matches.map(r=>r.code));
    const exact = matches.find(r=>[r.name.toLowerCase(), r.code, r.code.slice(2)].includes(query));
    const industry = report.flow.rows.find(r=>r.title.split(' · ')[0] === query);
    if (industry) for (const code of industry.members) codes.add(code);
    let total = 0;
    const filtered = new Map(), keys = pane === 'audit' ? audit : industry ? ['flow',...market.filter(k=>k!=='flow')] : market;
    $('studies').innerHTML = keys.map(key=>{
      const item = report[key];
      const list = !query ? item.rows : item.rows.filter(r=>exact ? belongs(r,exact.code) :
        codes.has(r.code) || r.members?.some(c=>codes.has(c)) || [r.title,r.code,r.detail].some(v=>v?.toLowerCase().includes(query)));
      total += list.length;
      filtered.set(key,list);
      if (query && !list.length && (!exact || pane === 'audit')) return '';
      const summary = `<p>${esc(item.summary)}</p>`;
      const contents = `<div class="results"></div>`;
      const body = !list.length ? (query ? '<p>该股缺少本项对应记录。</p>' : '') : query && list.length <= 3 && (!industry || key==='flow') ? contents :
        `<details><summary>查看${query ? '匹配' : ''}明细 · ${list.length} 条</summary>${contents}</details>`;
      const intro = query ? `<details><summary>全项概览</summary>${summary}</details>` : summary;
      return `<section class="panel" data-key="${key}"><h2>${item.label}</h2>${query ? body+intro : intro+body}${evidence(item)}</section>`;
    }).join('');
    for (const box of $('studies').querySelectorAll('.results')) {
      const section = box.closest('section'), key = section.dataset.key;
      const rows = filtered.get(key);
      let index = 0;
      const more = document.createElement('button');
      more.textContent = '显示更多';
      more.onclick = () => {
        box.insertAdjacentHTML('beforeend',rows.slice(index,index+20).map(result).join(''));
        index += 20;
        if (index >= rows.length) more.remove();
      };
      box.after(more);
      more.click();
    }
    const note = !report.chat.rows.length ? '收盘资料待补' : '本机档案 · 程序回看';
    $('scope').textContent = `${day} · ${note}` + (query ? total ? ` · 匹配 ${total} 条` : ' · 无匹配记录，请核对日期或关键词。' : '');
    if (exact && pane === 'market') {
      const ask = document.createElement('button');
      ask.textContent = `追问${exact.name}`;
      ask.onclick = () => { selectPane('ask'); answer(exact,preference); };
      $('scope').append('　',ask);
    }
  }

  function answer(stocks,key) {
    subject = Array.isArray(stocks) ? stocks : [stocks];
    if (subject.length===2) lastPair = subject;
    $('subject').textContent = `${day} · ${subject.map(r=>r.name+' '+r.code.slice(2)).join(' 与 ')} · 可继续追问`;
    const item = report[key];
    const content = subject.map(stock=>{
      const rows = item.rows.filter(r=>belongs(r,stock.code));
      return (subject.length===2 ? `<h3>${esc(stock.name)}</h3>` : '') + (rows.map(result).join('') || '<p>当日缺该股对应记录，无法判断。</p>');
    });
    $('answer').innerHTML = `<h2>${topics[key]}</h2>` + (subject.length===2 && key==='chat' ? pairTable(subject) : content.join(''));
    $('chat-source').innerHTML = evidence(item);
  }
  function resetSubject(note) {
    subject = null;
    lastPair = null;
    $('question').value = '';
    $('subject').textContent = `${day} · 请输入证券全名或六位代码`;
    $('answer').textContent = note;
    $('chat-source').innerHTML = evidence(report.chat);
  }
  $('shortcuts').onclick = e => {
    if (!e.target.dataset.topic) return;
    if (subject) answer(subject,e.target.dataset.topic);
    else { $('answer').textContent = '请先查询一只股票。'; $('question').focus(); }
  };
  $('study-ask').onsubmit = e => {
    e.preventDefault();
    const q = $('question').value.trim().toLowerCase();
    if (!report.chat.rows.length) return resetSubject(report.chat.summary);
    if (/\d+\s*[-/.年月日号]|今[天日]|昨天|昨日|明天|上周|前天|前一日|上[一个]+交易日/.test(q)) return resetSubject('请用上方日期切换后再查询，避免引用错日行情。');
    const found = report.chat.rows.filter(r=>q.includes(r.code.slice(2)) || q.includes(r.name.toLowerCase()));
    if (found.length > 2) return resetSubject('请一次对比两只股票。');
    const pos = r => Math.min(...[r.name.toLowerCase(),r.code.slice(2)].map(t=>q.indexOf(t)).filter(n=>n>=0));
    found.sort((a,b)=>pos(a)-pos(b));
    let rest = q;
    for (const r of found) rest=rest.replace(r.name.toLowerCase(),'').replace(r.code,'').replace(r.code.slice(2),'');
    let targets = found.length ? found : subject;
    if (found.length===1) lastPair = null;
    if (!found.length && lastPair && /前者|后者|第[一二12]只/.test(rest)) {
      targets = [lastPair[/前者|第[一1]只/.test(rest) ? 0 : 1]];
      rest = rest.replace(/前者|后者|第[一二12]只/,'');
    }
    if (!found.length && lastPair && /两只|它们/.test(rest)) targets = lastPair;
    if (targets?.length===2) rest=rest.replace(/比较|对比|两只|它们|和|与|跟|、|哪只|谁|更[强高多]/g,'');
    const intents = {flow:/行业|板块/g,trend:/趋势|波段|回踩|周线|月线/g,candle:/k\s*线|支撑|压力|突破/g,
      news:/公告|消息|修订/g,value:/估值|财报|利润|盈利|市盈率?|现金流/g,stock:/档案|分歧|反证|午后/g,chat:/资金|收盘价?|行情|涨跌幅?|主力|净额|净流入|价格|股价/g};
    let key;
    for (const [topic,words] of Object.entries(intents)) {
      const text = rest.replace(words,'');
      if (text !== rest && !key) key = topic;
      rest = text;
    }
    if ((!found.length && (!subject || !key)) || rest.replace(/更正为|换成|改看|请问|那|它|这只股|再看|再查|查|看|的|还有|如何|怎样|怎么样|多少|呢|吗|[？?，,。\s]/g,'')) {
      return resetSubject('未能确认对象或问题，请输入股票全名或代码，再选择查询内容。');
    }
    answer(targets,key || (targets.length===2?'chat':preference));
    $('question').value = '';
  };

  function selectPane(next) {
    pane = next;
    for (const b of $('panes').children) b.setAttribute('aria-pressed',String(b.dataset.pane===pane));
    $('lookup').hidden = pane === 'ask';
    $('tools').hidden = pane !== 'market';
    $('compare').hidden = !report.chat.rows.length;
    $('query').placeholder = pane === 'audit' ? '查课题、模型或核验明细' : '查股票、行业或公告';
    $('query').setAttribute('aria-label',$('query').placeholder);
    $('ask-panel').hidden = pane !== 'ask';
    if (pane === 'ask') {
      $('studies').replaceChildren();
      $('scope').textContent = '只查本页档案，未调用在线模型。';
    } else search();
  }
  function render() {
    $('query').value = '';
    clearPair();
    pairForm.reset();
    $('reconcile').reset();
    $('order-result').replaceChildren();
    for (const id of ['compare','check-orders','customer']) $(id).open = false;
    $('customer-report').replaceChildren();
    const fragment = location.hash.slice(1);
    const stock = /^(\d{4}-\d{2}-\d{2})\/(sh60\d{4}|sz00\d{4})$/.exec(fragment);
    day = stock?.[1] || fragment || (dates.findLast(d=>Number(d.count)) || dates.at(-1)).date;
    const record = dates.find(d=>d.date===day);
    for (const b of $('dates').children) b.setAttribute('aria-pressed',String(b.dataset.day===day));
    $('back-research').hash = record ? day : '';
    $('panes').hidden = !record;
    if (!record) {
      $('tools').hidden = $('lookup').hidden = $('ask-panel').hidden = true;
      $('studies').replaceChildren();
      $('scope').textContent = '该日期尚未生成专项档案，请选择其他日期。';
      return;
    }
    report = JSON.parse(document.querySelector(`script[data-date="${day}"]`).textContent);
    const customer = report.customer;
    $('customer-report').innerHTML = `<p><b>${esc(customer.summary)}</b></p>` +
      evidence(customer) + customer.rows.map(result).join('');
    resetSubject(report.chat.summary);
    if (stock) $('query').value = stock[2];
    selectPane(stock ? 'market' : pane);
  }
  $('dates').innerHTML = dates.map(d=>`<button data-day="${d.date}">${d.date.slice(5).replace('-','/')}<small>${+d.count ? d.count+' 只' : '待补'}</small></button>`).join('');
  $('dates').onclick = e => { const b = e.target.closest('button'); if (b) location.hash = b.dataset.day; };
  $('panes').onclick = e => { if (e.target.dataset.pane) { $('query').value=''; selectPane(e.target.dataset.pane); } };
  $('query').oninput = search;
  window.addEventListener('hashchange',render);
  render();
  $('dates').querySelector('[aria-pressed=true]')?.scrollIntoView({block:'nearest',inline:'center'});
})();
