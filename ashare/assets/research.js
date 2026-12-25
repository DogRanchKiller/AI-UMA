(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const days = JSON.parse($('records').textContent), dates = Object.keys(days);
  const latest = dates.at(-1), lastRun = dates.findLast(d => days[d].runs.length || days[d].scout.version || days[d].monitor?.batches.length || days[d].recovered || days[d].forward?.groups) || latest;
  const priceDay = dates.findLast(d=>Object.keys(days[d].prices).length);
  const esc = s => String(s).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
  const money = n => n == null ? '待核' : n.toLocaleString('zh-CN', {minimumFractionDigits:2, maximumFractionDigits:2}) + ' 元';
  const short = d => d.slice(5).replace('-', '/');
  const accountKey = 'ashare.decision.v1.journal';
  const plansKey = 'ashare.decision.v1.plans';
  const hiddenKey = 'ashare.scout.hidden.v1';
  const hidden = new Map();
  let storageNote = '', hiddenUnknown = false;
  try {
    for (const [key,label] of JSON.parse(localStorage.getItem(hiddenKey) || '[]')) hidden.set(key,label);
  } catch { storageNote = '无法读取本机屏蔽记录。'; hiddenUnknown = true; }
  let day, temporary, scan, reviewQuery = '';
  window.desk.day = latest;

  function compare(run, previous) {
    if (!previous) return '<p>缺上一交易日的 AI 收盘记录，无法对比。</p>';
    const spread = r => {
      const m = r.facts.match(/上涨\s*(\d+)\s*家，下跌\s*(\d+)\s*家/);
      return m ? Number(m[1]) - Number(m[2]) : null;
    };
    const before = spread(previous), now = spread(run);
    const change = before == null || now == null ? '家数差待核' :
      `上涨减下跌从 ${before} 家变为 ${now} 家，${now === before ? '持平' : (now > before ? '增加' : '减少') + Math.abs(now - before) + ' 家'}`;
    return `<p><b>与上次相比</b>　${change}（程序对比）。</p><p>${previous.at.slice(5,16)} ${previous.prospective ? '判断' : '回顾'} · ${esc(previous.summary)}</p>`;
  }

  function article(run, previous, target) {
    const r = run.review;
    const result = !run.prospective ? '生成时已过当日收盘记录窗口，仅作回顾，不参加事前复核。' : r ?
      `${target} 上涨 ${r.up} 家，下跌 ${r.down} 家，差值 ${r.spread} 家。${r.hit ? '触发失效条件' : '未触发失效条件'}。仅核对这一项。` :
      run.status.includes('不符') ? '复核记录与原件、日期或计算不符，结果待核。' : `缺少${target || '次交易日'}的有效复核记录。`;
    const source = `data/ai-runs/${day}/${esc(run.file)}`;
    return `<article class="panel">
      <div class="byline"><b>AI 收盘${run.prospective ? '判断' : '回顾'}</b><span>${run.at} 北京时间</span></div>
      <p class="conclusion">${esc(run.summary)}</p>
      <p><b>次日重点</b>　${esc(run.verify)}</p>
      <details><summary>为什么这样判断</summary><p><b>当时的依据</b>　${esc(run.facts)}</p>
      <p><b>反面证据与局限</b>　${esc(run.counter)}</p>${compare(run,previous)}</details>
      <details><summary>查了什么</summary><p>AI 只收到主板收盘汇总。以下是当时的完整输入。</p><blockquote>${esc(run.facts)}</blockquote>
      <p>行业、个股、新闻、公告和本人账本均未随这次输入提供。</p><p class="sub">${source} · packet.facts 与 answer</p></details>
      <details${r ? ' open' : ''}><summary>事后复核 <span>${run.status}</span></summary>
      <p>失效条件为次交易日上涨家数 − 下跌家数 ${esc(run.condition)} 家。</p><p>${result}</p>
      ${r ? `<p class="sub">程序复核于 ${r.at} 北京时间<br>${source.replace(/\.json$/, '.review')}</p>` : ''}</details>
    </article>`;
  }

  const paragraphs = lines => lines.map(t => `<p>${esc(t)}</p>`).join('');
  const mode = s => ({seal:'事前封存', replay:'历史重演', preview:'未封存'})[s.mode];
  const stamp = s => esc(s.slice(0,19).replace('T',' '));

  function receipt(r) {
    const a = r.answer, role = r.role === 'study' ? '个股研究' : '反方复核';
    return `<details><summary>${role} · ${esc(r.status)} · ${esc(r.model || '模型待核')}</summary>
      <p class="sub">${stamp(r.started)} 至 ${stamp(r.ended)} 北京时间</p>
      ${r.status === '已返回' ? `<p><b>${esc(a.verdict)}</b>　${esc(a.finding)}</p><p>反证　${esc(a.counter)}</p>
      <p>待核　${esc(a.verify)}</p><p>引用　${esc(a.quote)}</p>` : ''}
      <details><summary>调用指令、输入包与返回</summary><p>${esc(r.instruction)}</p>
      <p>${esc(JSON.stringify(r.packet))}</p><p>${a == null ? '无可核返回' : esc(JSON.stringify(a))}</p></details></details>`;
  }

  function announcements(code, holding = false) {
    const e = scan.evidence?.stocks[code];
    if (!e) return holding ? '<p>该持仓不在本版候选公告范围，需另核风险。</p>' : '';
    const docs = items => items.map(r=>`<p><b>${esc(r.title)}</b><br>${esc(r.detail)}
      ${r.url?`<a href="${r.url}" target="_blank" rel="noopener noreferrer">${esc(r.source)}原文</a>`:''}</p>`).join('');
    const status = e.incomplete?'当日查询不完整':e.covered?'当日有查询记录':'缺当日查询记录';
    const label = `${e.risk?'有待核标题 · ':''}${status} · 后续新增 ${e.later.length} 份`;
    return `${holding ? '' : `<p>${esc(e.peers)}</p>`}
      ${e.need.length ? `<p><b>还需核对</b>　${esc(e.need.join(''))}</p>` : ''}
      ${e.supplement.length ? `<details class="supplement"><summary>本机补查资料 · ${e.supplement.length} 条</summary>${paragraphs(e.supplement)}</details>` : ''}
      <details class="notices"><summary>${holding ? label : `选股时的公告 ${e.events.length} 份 · 后续新增 ${e.later.length} 份`}</summary>
      <p class="sub">${status}。按本机首次留档区分，标题线索须核对原文。</p>
      <b>截至 ${esc(scan.evidence.cutoff)}</b>${docs(e.events)||'<p>近七日未见留档，不能据此排除风险。</p>'}
      <b>后续新增</b>${docs(e.later)||'<p>暂无后续新增记录。</p>'}</details>`;
  }

  function follow(code) {
    const state = scan.states[code], company = scan.companies[code];
    const issues = state?.reasons || scan.issues[code] || [];
    const reviewStatus = state?.independent ? '不同模型已复核' : state?.reviewed ? '有复核回执，独立性待核' : '待独立复核';
    const prior = dates.filter(d=>d<day).flatMap(d=>{
      const past = [days[d].scout,...days[d].older].find(s=>s.mode===scan.mode);
      if (!past || past.changed.length) return [];
      const groups = past.candidates.filter(c=>c.code===code).map(c=>c.group);
      if (!groups.length) return [];
      const evidence = past.evidence?.stocks[code];
      const status = !evidence?.covered || evidence.incomplete ? '公告待补' : '有公告查询记录';
      return [`${d}　${groups.join('、')}。${status}${evidence?.risk?'，有标题待核':''}。`];
    });
    return `<p><b>${mode(scan)}</b> · ${state?.studied ? '有个股研究回执' : '无个股研究回执'} · ${reviewStatus}</p>
      ${state?.ready ? '<p>研究资料已核，参评结果见上方首选资格。</p>' : ''}
      ${issues.length ? `<p>限制　${esc(issues.join('，'))}</p>` : ''}
      ${$('study-link') ? `<a class="stock-study" href="专项研究.html#${day}/${encodeURIComponent(code)}" target="_blank" rel="noopener">查看同日个股档案、资金和估值</a>` : ''}
      <div><a class="stock-study" href="个股分析.html#${encodeURIComponent(code)}">最新个股试算</a>　<a class="stock-study" href="决策.html#risk/${encodeURIComponent(code)}">最新组合风险</a></div>
      ${announcements(code)}
      ${days[day].reviews.filter(r=>r.code===code).map(r=>review(r)).join('')}
      ${company?.why ? `<details><summary>${scan.independent?'同日补数':'D1'}经营与风险资料</summary><p class="sub">${stamp(company.sealed || company.updated)} · ${scan.independent?'同日决策补数':'D1 预案摘录'}，公告原文待核</p>
      <p>${company.why.map(esc).join('，')}</p><p>${[...company.against,...company.caution,...company.missing].map(esc).join('，')}</p></details>` : ''}
      ${state ? state.history.map(receipt).join('') : ''}
      ${prior.length ? `<details class="past"><summary>此前入选 · ${prior.length} 个交易日</summary><p class="sub">同类版本每日取最早一份，跳过原档变动的日期。</p>${paragraphs(prior.reverse())}</details>` : ''}
      ${scan.missed[code] ? `<p>已登记错过 · ${stamp(scan.missed[code])}</p>` : ''}
      <details><summary>次日到第 3 个交易日与同行对照</summary>
      ${paragraphs(scan.tracking?.stocks[code] || ['跨日行情待核'])}${paragraphs(scan.tracking?.notes || [])}</details>`;
  }

  function observations(code) {
    const list = days[day].shortlist, data = list?.observations, row = data?.rows[code] || data?.extra?.[code];
    if (!row) return list?.observationIssue ? `<p>${esc(list.observationIssue)}</p>` : '';
    const wan = v => v==null?'待核':`${v>0?'+':''}${(v/10000).toFixed(2)} 万`;
    const {flows,sample,minute:m,notices,market,after} = row;
    const five = market?.five;
    const turnover = v => (v/10000).toLocaleString('zh-CN',{maximumFractionDigits:2})+' 万元';
    const docs = notices ? `<details class="notice-proof"><summary>巨潮近七日公告 · ${notices.length?notices.length+' 份':'复查无记录'}</summary>
      <p class="sub">事后补查截至 ${short(day)} 的七个自然日。${notices.length?'点标题查看 PDF 原文。':'查询无记录仍需留意其他风险。'}</p>
      ${notices.map(d=>`<p><a href="${esc(d.url)}" target="_blank" rel="noopener noreferrer">${short(d.day)} ${esc(d.title)}</a><br>${esc(d.note)}</p>`).join('')}</details>` : '';
    let direction = '同来源记录不齐';
    if (flows.length===3 && flows.every(Number.isFinite)) {
      const [a,b,c] = flows;
      direction = flows.every(v=>v>0)?'连续三天为正':flows.every(v=>v<0)?'连续三天为负':
        c>0 && b<0 ? (a<0?'前两日为负，当日转正':'当日转正') : c<0 && b>0 ? '当日转负' : '逐日对照';
    }
    return `<details class="stock-proof"><summary>资金与分时 · ${direction}${row.tail==='early'?' · 尾盘缺口':row.priceOnly1459?' · 尾盘待核':''}</summary>
      <p><b>${esc(data.provider || '来源待核')}个股净额</b>　${data.dates.map((d,i)=>`${short(d)} ${wan(flows[i])}`).join('，')}。原午间快照 ${wan(row.noon)}。</p>
      ${row.noonIssue?`<p>${esc(row.noonIssue)}</p>`:''}${paragraphs(row.flowCheck || [])}
      ${list.replay?'<p class="sub">当天净额按价格和成交额匹配，原件未直接给出交易日，尾盘竞价覆盖待核。逐日对照不计入东财三日累计。</p>':''}
      <p><b>当时留档</b>　${row.auction==null?'竞价待核':`竞价 ${money(row.auction)}，与开盘一致`}。${sample?`截至 ${esc(data.through)} ${sample[2]?'轮巡':'采样'} ${sample[0]} 次，计划 ${sample[1]} 次。`:'盘中采样待核。'}</p>
      ${m?`<p><b>腾讯事后补取</b>　${m.points} 个时点。午间 ${money(m.noon)}，收盘 ${money(row.close)}。${esc(m.first)} 首次记录到收盘价，之后有 ${m.lower} 个时点低于该价。</p>
        <p>09:30 累计成交 ${(m.opening/10000).toFixed(2)} 万元，14:59 至 15:00 新增 ${(m.last/10000).toFixed(2)} 万元。</p>
        <p class="sub">${esc(stamp(m.received).slice(5,16))} 补取。收盘价一致，成交额相差 ${money(Math.abs(m.delta))}。${m.volumeDiff?esc(row.minuteIssue):''}${m.lotMatch?'用五分钟线汇总均价乘分时整手股数，能复算到分，差异符合取整特征。':''}分钟之间的开板和撤单仍待核。</p>`:`<p>${esc(row.minuteIssue || '完整分时待核。')}</p>`}
        ${market?`<p><b>BaoStock 交叉核对</b>　开高低收和昨收一致，成交 ${market.shares.toLocaleString('zh-CN')} 股，${turnover(market.amount)}。</p>
          ${five?`<p>48 根五分钟线，上午成交 ${turnover(five.morning)}，下午成交 ${turnover(five.afternoon)}。${m&&m.noon!==five.noon?'午间报价不一致，待核。':''}</p><p class="sub">成交额包含买卖双方的交易，无法据此推算主力净流入。</p>`:'<p>五分钟线待核。</p>'}`:''}
      </details>${market?`<details class="market-proof"><summary>估值、经营与分红</summary>
        ${paragraphs([market.valuation,market.trend,market.operating,...market.dividends].filter(Boolean))}
        <p class="sub">BaoStock 事后补取。同比受上年基数影响。分红仅列年内已与除权日匹配的记录。</p></details>`:''}
      ${row.exchange?.length?`<details class="exchange-proof"><summary>交易所公开数据</summary>${paragraphs(row.exchange)}</details>`:''}
      ${after?`<details class="quote-follow"><summary>次日补取行情 · ${after.pct>0?'+':''}${after.pct.toFixed(2)}%</summary>
        <p>${short(after.day)} 开盘 ${money(after.opening)}，收盘 ${money(after.close)}。${esc(after.event)}</p>
        <p class="sub">腾讯事后报价，按当日昨收参考价计算。未计入个人收益或策略成绩。</p></details>`:''}
      ${docs}${row.peers?`<details class="company-proof"><summary>同行与财报</summary><p>${esc(row.peers)}</p>
        ${paragraphs(row.financial)}${paragraphs(row.need)}${!row.financial.length?'<p>财报或披露日期待核。</p>':''}</details>`:''}`;
  }

  function review(r, expanded = false) {
    const source = r.file.includes('/') ? r.file : 'decision/D1/plans/'+r.file;
    const cents = days[priceDay]?.prices[r.code];
    const reference = cents ? `正式收盘档 ${short(priceDay)} · ${(cents/100).toFixed(2)} 元` : '本股正式收盘价待核';
    return `<details${expanded?' open':''}><summary>${esc(r.name)} <small>${esc(r.code.slice(2))}</small><span>事后复盘</span></summary>
      <p>${esc(r.finding)}</p><p><b>反证</b>　${esc(r.counter)}</p><p><b>待核</b>　${esc(r.verify)}</p>
      <div class="sub">复盘 ${short(day)} · ${reference}</div>
      ${observations(r.code)}
      <div><a href="个股分析.html#${r.code}">个股试算</a>　<a href="决策.html#risk/${r.code}">组合风险</a></div>
      <p class="sub">${esc(r.analyst)} · ${esc(r.recorded.slice(0,19).replace('T',' '))} 录入</p>
      <details><summary>查看研究资料</summary>${paragraphs(r.facts)}
      <p class="sub">data/${esc(source)} · ${esc(r.code)}<br>输入摘要 SHA-256　${esc(r.digest)}</p></details></details>`;
  }

  let selectionFilter = 'all', watch = [], unsavedWatch = false;
  function selectedStudy() {
    const host = $('selected-study'), route = pickList.route(), item = days[day];
    const replay = route ? route.replay : !!item.recovered;
    host.hidden = false;
    if (route && (route.day!==day || (replay && !item.recovered))) {
      host.innerHTML = '<p>这份清单的日期或重建资料不在当前研究档中，请重新选择日期。</p>';
      return;
    }
    const {codes, note, hash} = pickList.read(route || {day,replay});
    const title = `${short(day)} ${replay?'事后清单':'复盘草稿'}`;
    const back = replay || day===priceDay ? `<a href="${pickList.back(day,replay)}">返回四榜</a>` : '';
    if (!route || !codes.length) {
      host.hidden = !route && !codes.length;
      host.innerHTML = !route ? `<a href="${hash}">${title} · 批量研究 ${codes.length} 只 ›</a>` :
        `<h2>${title}</h2><p>${note || '本浏览器没有当日勾选。请在同一个浏览器打开复盘并勾选。'}</p>${back}`;
      return;
    }
    let manual = {}, status = note;
    try {
      if (!unsavedWatch) watch = followCodes(JSON.parse(localStorage.getItem(FOLLOW_KEY)||'{}'));
      manual = JSON.parse(localStorage.getItem(ADV_KEY)||'{}') || {};
    } catch { status += '关注与手动持仓待核。'; }
    if (unsavedWatch) status += '关注仅在本页生效。';
    const base = dates.findLast(date=>date<=day && Object.keys(days[date].prices).length);
    const held = new Set();
    try {
      const rows = temporary===undefined ? JSON.parse(localStorage.getItem(accountKey)||'[]') : temporary;
      const {book,markConflict,later} = readBook(days[base],rows,base);
      if (!book.account || markConflict || book.checks.some(c=>c.money || c.qty)) throw Error();
      for (const lot of book.open) held.add(lot.code);
      status += `${temporary===undefined?'账本':'临时副本'}按 ${short(base)} 核对。${later?'之后流水未计入。':''}`;
    } catch { status += '账本持仓待核。'; }
    const reviews = new Map(item.reviews.map(r=>[r.code,r]));
    const picks = new Map(item.picks.map(r=>[r.code,r]));
    const extra = days[base]?.supplement;
    const next = days[item.target], filters = {all:'全部',watch:'关注',held:'持仓',missing:'缺研究'};
    const match = (c,key) => key==='all' || (key==='watch'?watch.includes(c):key==='held'?held.has(c)||!!manual[c]:!reviews.has(c));
    const rows = codes.filter(c=>match(c,selectionFilter));
    const buttons = Object.entries(filters).map(([k,label])=>`<button data-scope-list="${k}" aria-pressed="${selectionFilter===k}">${label} ${codes.filter(c=>match(c,k)).length}</button>`);
    const list = rows.map(c=>{
      const r = reviews.get(c), p = replay?null:picks.get(c), tags = [held.has(c)&&'账本持仓',manual[c]&&'手动标持仓',watch.includes(c)&&'已关注'].filter(Boolean);
      const previous = dates.findLast(date=>date<day && days[date].reviews.some(record=>record.code===c));
      const prior = days[previous]?.reviews.find(record=>record.code===c);
      const quote = extra?.prices[c], change = extra?.changed.includes(c);
      const price = days[base]?.prices[c];
      const marks = [price && `${short(base)} 正式 ${money(price/100)}`,quote && extra.day===day && `${short(day)} 补取 ${money(quote)}`,
        change && extra.day<=day && '昨收参考变化，权益待核',p && `${p.group} · ${p.flow==null?'资金待核':`净额 ${p.flow} 万元`}`].filter(Boolean);
      const nextMark = next?.prices[c] ? `正式收盘 ${money(next.prices[c]/100)}` : quote && extra.day===item.target ? `补取 ${money(quote)}${change?'，权益待核':''}` : '暂无收盘报价';
      const tracking = item.nextTracking, follow = next?.shortlist?.observations?.rows[c];
      const auction = tracking?.auction[c] ?? follow?.auction ?? tracking?.auction[c], sample = tracking?.samples[c];
      const check = tracking ? [auction===undefined?'竞价缺档':auction===null?'竞价与日线待核':`竞价 ${money(auction)}`,
        !tracking.through?'盘中缺档':!sample?'未采样':`盘中 ${sample[0]}/${sample[1]} 档，截至 ${tracking.through}`].join(' · ') : '竞价与盘中记录待更新';
      return `<article><div class="byline"><b>${esc(r?.name||p?.name||'资料待核')} ${c.slice(2)}</b><button data-follow-list="${c}" aria-pressed="${watch.includes(c)}">${watch.includes(c)?'取消关注':'加入关注'}</button></div>
        <div class="sub">${esc([...tags,...marks].join(' · ') || '暂无匹配报价')}</div>
        ${r?`<p>${esc(r.finding)}</p><details><summary>反证和资料来源</summary><p>${esc(r.counter)}</p>${paragraphs(r.facts)}<p class="sub">${esc(r.analyst)} · ${stamp(r.recorded)} 录入</p></details><p><b>待核</b>　${esc(r.verify)}</p>`:'<p>缺当日逐股复盘记录。</p>'}
        ${observations(c)}
        <p class="sub">${item.target?short(item.target)+' · '+nextMark+'<br>'+esc(check):'下个交易日待核'}${follow?.minute?' · 另有事后分时 '+follow.minute.points+' 点':''}</p>
        ${prior?`<details><summary>${short(previous)} 同股对照</summary><p>${esc(prior.finding)}</p><p>当时待核　${esc(prior.verify)}</p><a href="#${previous}/${c}">查看当日研究</a></details>`:''}
        <div class="list-actions">${price?`<a href="个股分析.html#${c}">个股试算</a>`:''}${next?.reviews.some(v=>v.code===c)?`<a href="#${item.target}/${c}">次日研究</a>`:''}</div></article>`;
    });
    host.innerHTML = `<h2>${title} · ${codes.length} 只</h2><div class="list-actions"><a href="决策.html${hash}">组合核对 ›</a>${back}</div>
      <div class="sub">${status}以下为事后研究，未计入事前成绩。</div><div class="list-actions">${buttons.join('')}</div>
      ${list.join('') || '<p>所选股票中没有这一类，点「全部」查看清单。</p>'}`;
  }
  $('selected-study').onclick = e=>{
    const b = e.target.closest('button');
    if (!b) return;
    const c = b.dataset.followList;
    if (c) {
      const result = toggleFollow(watch,c);
      watch = result.codes;
      unsavedWatch = !result.saved;
    } else selectionFilter = b.dataset.scopeList;
    selectedStudy();
    ($('selected-study').querySelector(`[data-follow-list="${c}"]`) || $('selected-study').querySelector('[data-scope-list][aria-pressed=true]'))?.focus({preventScroll:true});
  };

  function showReviews() {
    const panel = $('retrospective');
    if (!panel) return;
    if (!panel.open) {
      panel.addEventListener('toggle', showReviews, {once:true});
      return;
    }
    const search = $('review-search');
    if (search.value !== reviewQuery) search.value = reviewQuery;
    const q = reviewQuery.trim().toLowerCase();
    const records = days[day].reviews;
    const rows = q ? records.filter(r=>r.name.toLowerCase().includes(q) || r.code.includes(q)) : records;
    const count = new Set(rows.map(r=>r.code)).size;
    $('review-status').textContent = !records.length ? `${short(day)} 暂无逐股复盘记录。` :
      !count ? '没有匹配的复盘记录。' : q ? `${short(day)} · 找到 ${count} 只，共 ${new Set(records.map(r=>r.code)).size} 只` : '';
    $('review-list').innerHTML = rows.map(r=>review(r, !!q && rows.length===1)).join('');
  }

  function comparison(tracking) {
    const pct = v => v == null ? '—' : `${v>0?'+':''}${v.toFixed(2)}%`;
    const tables = Object.entries(tracking.groups).map(([label, days])=>{
      const rows = Object.values(days), first = rows[0];
      if (!first.total) return `<p>${esc(label)}${label==='明确错过'?'暂无记录':'无可核样本'}</p>`;
      if (!rows.some(r=>r.close.n)) return `<p>${esc(label)} · ${first.total} 只，收盘待核</p>`;
      const cell = (v,total) => `<td>${pct(v.median_pct)}<small>${v.n}/${total}</small></td>`;
      return `<table class="returns"><caption>${esc(label)} · ${first.total} 只</caption>
        <thead><tr><th scope="col">中位数</th><th scope="col">第 1 日</th><th scope="col">第 2 日</th><th scope="col">第 3 日</th></tr></thead>
        <tbody><tr><th scope="row">收盘变化</th>${rows.map(r=>cell(r.close,r.total)).join('')}</tr>
        <tr><th scope="row">模拟净收益</th><td>不可卖<small>T+1</small></td>${rows.slice(1).map(r=>cell(r.net,r.total)).join('')}</tr></tbody></table>
        <p class="sub">次日开盘 ${pct(first.open.median_pct)}（${first.open.n}/${first.total}）</p>`;
    });
    return `<details id="comparison"><summary>1～3 日表现与落选对照</summary>
      ${paragraphs(tracking.summary.filter(t=>t.startsWith('D+') || !tables.length))}
      <p class="sub">百分比下方为有效样本数 / 组内总数。收盘变化未扣费。</p>${tables.join('')}${paragraphs(tracking.notes)}</details>`;
  }

  function strategyComparison(strategies) {
    if (!strategies || !Object.keys(strategies).length) return '';
    const pct = v => `${v>0?'+':''}${v.toFixed(2)}`;
    const rows = Object.entries(strategies).map(([name,group])=>{
      const days = group.days.map((r,i)=>{
        if (!r.n) return `<p>第 ${i+2} 日 · 暂无可核退出</p>`;
        const index = scan.candidates.findIndex(c=>c.code===r.code);
        const peer = r.pairs ? `较未入选同行 ${pct(r.excess)} 个百分点（${r.pairs} 只可比）` : '未入选同行待核';
        return `<p><b>第 ${i+2} 日 · 净收益中位数 ${pct(r.net)}%</b><br>可核 ${r.n}/${group.total} 只，亏损 ${r.losses} 只。${peer}。<br>最差一笔 ${pct(r.worst)}%<span data-worst="${index}"></span></p>`;
      });
      const past = scan.history?.groups[name];
      return `<details><summary>${esc(name)} · ${group.total} 只</summary>${days.join('')}
        ${past?.length ? `<p><b>同类市场环境下的表现</b></p>${paragraphs(past)}` : ''}</details>`;
    });
    return `<details id="strategy-check"><summary>各类候选跑赢同行了吗</summary>
      ${scan.history ? `<p><b>${esc(scan.history.summary)}</b></p><details class="method"><summary>跨日样本与计算方法</summary>${paragraphs(scan.history.notes)}</details>` : ''}
      <p>按次日开盘试算，第 2、3 日分别收盘退出。每只股票减去同日、同业未入选股的净收益中位数，再取差值中位数。</p>
      <p class="sub">沿用选股日行业和日线扣费口径。缺可核退出不计收益，缺同行不计差值。分类可重叠，单日结果只供复盘。</p>${rows.join('')}</details>`;
  }

  function delayComparison(d) {
    if (!d) return '';
    const pct = v => `${v>0?'+':''}${v.toFixed(2)}%`;
    const reasons = {unknown:'缺档或待核',limit:'涨停',no_ask:'无卖一',insufficient:'不足一手或超限'};
    const gaps = [], pairs = [], tables = [], sources = [];
    for (const name of ['候选','落选']) {
      const rows = d.rows.filter(r=>r.groups?.[name]);
      if (!rows.length) continue;
      const total = rows[0].groups[name].total;
      const coverageRows = [];
      const body = rows.map(r=>{
        const {counts,d2,d3,fixed,rotating,matched} = r.groups[name];
        const observed = fixed+rotating>0;
        const paired = matched?.known ? `${matched.both}/${matched.known}<small>转受限 ${matched.lost} · 恢复 ${matched.gained}</small>` : matched?'无共同样本':'基准';
        coverageRows.push(`<tr><th scope="row">${r.at}</th><td>${observed?fixed:'—'}</td><td>${observed?rotating:'—'}</td><td>${paired}</td></tr>`);
        const missing = Object.entries(reasons).filter(([k])=>counts[k]).map(([k,v])=>`${v} ${counts[k]}`);
        if (missing.length) gaps.push(`${name} ${r.at}　${missing.join('，')}`);
        const cell = (s,i) => {
          if (!s) return '<td>—</td>';
          if (s.pairs) pairs.push(`${name} ${r.label} · 第 ${i} 日　${s.delta>0?'+':''}${s.delta.toFixed(2)} 个百分点（${s.pairs} 只）`);
          return `<td>${pct(s.net)}<small>${pct(s.worst)}</small><small>${s.n} 只</small></td>`;
        };
        const known = total - (counts.unknown || 0);
        const coverage = known ? `${counts.ok || 0}/${known}<small>共 ${total} 只</small>` : '待核';
        return `<tr><th scope="row">${esc(r.label)}<small>${r.at}</small></th><td>${coverage}</td>${cell(d2,2)}${cell(d3,3)}</tr>`;
      });
      if (rows.every(r=>r.groups[name].counts.unknown===total)) {
        tables.push(`<p>${name} ${total} 只，已到时点均缺可核盘口。</p>`);
      } else {
        sources.push(`<table class="returns"><caption>${name} · 盘口可核只数</caption><thead><tr><th scope="col">时点</th><th scope="col">固定</th><th scope="col">轮巡</th><th scope="col">两档都可试算</th></tr></thead><tbody>${coverageRows.join('')}</tbody></table>`);
        tables.push(`<table class="returns"><caption>${name} · ${total} 只</caption><thead><tr><th scope="col">延迟</th><th scope="col">可试算</th><th scope="col">第 2 日</th><th scope="col">第 3 日</th></tr></thead><tbody>${body.join('')}</tbody></table>`);
      }
    }
    const a = d.actual;
    return `<details id="delay"><summary>延迟多久还能买到</summary>
      <p><b>${d.forward?'前向模拟':'历史对照'}</b> · ${d.target} 09:30 起。${d.rows.length?'每档只看该分钟，卖一有量也可能排不到。':'尚未到开盘时间。'}</p>
      ${d.rows.length?'<p class="sub">可试算只数 / 盘口可核只数。第 2、3 日依次列扣费收益中位数、最差一笔和有效只数。缺退出依据显示 —。</p>':''}
      ${sources.length?`<details id="delay-coverage"><summary>盘口来源与同股变化</summary><p>固定名单和主板轮巡合并去重。轮巡每分钟换股，各档总数不能直接相减。</p>
        <p class="sub">末列为两档都可试算的只数 / 开盘和该时点都有可核盘口的只数。转受限和恢复均与开盘比较，缺档不计入变化。</p>${sources.join('')}</details>`:''}
      ${tables.join('')}${paragraphs(d.rows.filter(r=>r.issue).map(r=>`${r.label} · ${r.issue}`))}
      ${pairs.length?`<details><summary>同一只股票比即时多赚或少赚多少</summary><p>只比较两档均可退出的股票，取净收益差的中位数。</p>${paragraphs(pairs)}</details>`:''}
      ${gaps.length?`<details><summary>查看缺档、涨停和无卖一</summary>${paragraphs(gaps)}</details>`:''}
      <p><b>等待</b> · 留现金，按不计息试算，收益和股价损失均为零。未确认操作不计为等待。</p>
      <p><b>本人习惯</b> · ${d.prior?`按此前已确认的 ${d.prior} 次查看至委托时长取中位数，扣午休后向上取整。`:'缺此前确认的查看和委托时间。'}</p>
      <p><b>本人实盘</b> · ${a.n?`${a.n} 笔委托，延迟中位数 ${a.minutes} 分钟。成交 ${a.filled} 笔，其中 ${a.partial} 笔部分成交。${a.result?`已结清 ${a.result.n} 笔，净收益中位数 ${pct(a.result.net)}，最差 ${pct(a.result.worst)}。`:'没有可核的完整退出。'}`:'暂无本版本确认记录。'}${a.invalid?`另有 ${a.invalid} 项待核。`:''}</p>
      ${d.windows.length?`<details><summary>原计划的有效窗口</summary>${paragraphs(d.windows)}</details>`:'<p class="sub">没有可核的事前计划窗口。</p>'}
      <details><summary>试算依据与限制</summary><p>按封存名单逐股试算一手，落选指初筛未入选。只用腾讯同分钟固定跟踪和轮巡报价，缺档不算买不到。涨停、无卖一或不足一手不计入收益。</p>
      <p>买入按卖一加 1 分，T+1 后分别按收盘减 1 分退出，逐笔扣税费。跌停、停牌、昨收不衔接等不计该次退出。最差一笔只反映可核样本。原计划另按实际登记时间和截止条件核对。</p></details></details>`;
  }

  function evidenceFilters(e,count) {
    if (!e) return '';
    const companies = Object.values(scan.companies).filter(c=>c.why).length;
    const supplemented = Object.values(e.stocks).filter(s=>s.supplement.length).length;
    const source = scan.independent ? '同日补数' : 'D1';
    return `<p>去重 ${count} 只候选，当日查询公告 ${e.covered} 只，其中不完整 ${e.incomplete} 只。${source}企业资料覆盖 ${companies} 只。</p>
      <p class="sub">${scan.mode==='seal'?'封存':'日终回看'}截至 ${esc(e.cutoff)}。最近公告档 ${esc(e.last||'待核')}，后续资料仅供复核。</p>${paragraphs(e.gaps)}
      <label>公告与企业资料<select id="event-scope"><option value="">全部候选</option>
      <option value="risk">风险、修订或澄清待核 · ${e.risks} 只</option><option value="later">后续新增公告 · ${e.later} 只</option>
      <option value="gap">当日公告缺档或不完整 · ${count-e.covered+e.incomplete} 只</option>
      <option value="firm">缺${source}企业资料 · ${count-companies} 只</option>
      <option value="supplement">有本机补查资料 · ${supplemented} 只</option></select></label>`;
  }

  // 只解释原有排序的第一个差异项，避免把同一笔净额和占比当成两条独立证据。

  function shortlist(item) {
    const data = item.shortlist;
    if (!data) return '';
    if (data.issue) return `<p class="warn">${esc(data.issue)}</p>`;
    const {rows,count,source,replay} = data;
    if (!rows.length) return '<p>当日没有符合条件的四榜观察股。</p>';
    const proof = Object.values(data.observations?.rows || {});
    const notices = proof.flatMap(r=>r.notices || []);
    const total = match => proof.filter(match).length;
    const render = (r,i)=>{
      const follow = [];
      let target = item.target, previous = item;
      for (let n=1; n<=5 && target; ++n) {
        const next = days[target], formal = next?.prices[r.code];
        const extra = previous?.supplement?.day===target ? previous.supplement : null;
        const price = extra?.prices[r.code];
        if ([1,3,5].includes(n)) {
          const mismatch = formal && price && formal!==Math.round(price*100);
          const value = mismatch?'报价冲突待核':formal?money(formal/100):price?`${money(price)}（补取）`:'待更新';
          follow.push(`第 ${n} 日 ${short(target)}　${value}${extra?.changed.includes(r.code)?'，权益待核':''}`);
        }
        previous = next;
        target = next?.target;
      }
      const review = item.reviews.find(a=>a.code===r.code && a.name===r.name);
      const risk = r.risks.filter(x=>x.hit).map(x=>x.k);
      const failed = r.checks.filter(c=>c.ok===false).map(c=>c.k);
      const gap = r.checks.filter(c=>c.ok==null).map(c=>c.k);
      const groups = [...new Set(r.checks.map(c=>c.g))];
      const details = groups.map(g=>`<h4>${esc(g)}</h4>${r.checks.filter(c=>c.g===g).map(c=>
        `<div class="rank-check"><div>${esc(c.k)} <b>${esc(c.v)}</b><div class="sub">${esc(c.why)}</div></div><small>${c.ok==null?'待核':c.ok?'满足':'未满足'}</small></div>`).join('')}`).join('');
      const net = r.net_main==null?'净额待核':`净额 ${(r.net_main/10000).toLocaleString('zh-CN',{maximumFractionDigits:2})} 万元`;
      const text = r.checks.find(c=>c.k==='开板次数');
      const main = text ? `${r.reason.split(' · ').slice(0,3).join(' · ')} · 开板 ${text.v}` : r.reason;
      return `<details class="rank-stock"><summary><strong>${i+1}</strong><div><b>${esc(r.name)}</b> <small>${r.code.slice(2)} · ${esc(r.list_label)}</small>
        <div class="rank-reason">${esc(main)}</div>${risk.length?`<div class="warn">${esc(risk.join('、'))}</div>`:''}</div><small>${r.pass_n}/10</small></summary>
        <div class="rank-body"><p><b>为什么排第 ${i+1}</b>　${esc(window.desk.rankDifference(rows,i))}。</p>
        <p>收盘 ${money(r.close)} · ${net}。${failed.length?'未满足 '+esc(failed.join('、'))+'。':''}${gap.length?'待核 '+esc(gap.join('、'))+'。':''}</p>
        ${paragraphs(r.risks.filter(x=>x.hit && x.note).map(x=>x.note))}
        ${observations(r.code)}
        ${review?`<p><b>事后研究</b>　${esc(review.finding)}</p><p><b>反证</b>　${esc(review.counter)}</p><p><b>接下来核对</b>　${esc(review.verify)}</p>`:'<p>未取得同日逐股复盘，企业资料和独立复核待查。</p>'}
        <details><summary>逐项核对 10 个条件</summary>${details}</details>
        ${follow.length?`<details class="rank-follow"><summary>排名后的收盘价</summary>${paragraphs(follow)}<p class="sub">按交易日列出原始报价。未考虑除权和实际成交，不能据此计算个人收益。</p></details>`:''}
        ${review?`<a href="#${day}/${r.code}">查看研究原件与来源</a>　`:''}<a href="个股分析.html#${r.code}">最新个股试算</a></div></details>`;
    };
    return `<section id="rank-list"><div class="byline"><h3>${replay?'事后观察排名':'四榜观察排名'}</h3><small>从 ${count} 只中比较</small></div>
      <div class="sub">${replay?'缺当日事前封存，正式推荐暂空。':'沿用当天四榜顺序，独立于正式推荐。'}点股票查看排位差异、反证和原始数据。</div>
      ${rows.slice(0,5).map(render).join('')}
      ${data.observations?`<details class="coverage"><summary>当日资料覆盖 · ${count} 只</summary>
        <p>${[['竞价与开盘一致',r=>r.auction!=null],['原午间净额',r=>r.noon!=null],['含午间补查',r=>r.noon!=null||r.noonReplay!=null],['腾讯事后分时',r=>r.minute],['独立日线',r=>r.market],['五分钟线',r=>r.market?.five],['估值',r=>r.market?.valuation],['经营数据与披露日',r=>r.market?.operating]].map(([label,match])=>`${label} ${total(match)}/${count}`).join('，')}。</p>
        ${Object.entries(data.observations.rows).filter(([,r])=>r.minuteIssue).map(([code,r])=>`<p>${esc(code.slice(2))}　${esc(r.minuteIssue)}</p>`).join('')}
        ${total(r=>r.flowCheck)?`<p>新浪带日期的三日净额 ${total(r=>r.datedFlow)}/${count} 只，其中三天都与原档同源相符 ${total(r=>r.flowDates===3)} 只。${total(r=>r.tail)?`价额接近收盘 ${total(r=>r.tail==='close')} 只，更接近 14:59 的有 ${total(r=>r.tail==='early')} 只。`:''}尾盘净额仍待核。</p>`:''}
        ${total(r=>r.notices)?`<p>巨潮公告查询 ${total(r=>r.notices)}/${count} 只，共 ${notices.length} 份公告，已核关键段落 ${notices.filter(n=>n.level==='checked').length} 份。</p>`:''}
        ${total(r=>r.exchange)?`<p>交易所公开资料匹配 ${total(r=>r.exchange)} 只，含两融、龙虎榜或大宗交易。缺表或未匹配时留空。</p>`:''}
        ${data.observations.exchangeGaps?.length?`<p>${esc(data.observations.exchangeGaps.join('、'))}待补。</p>`:''}
        ${data.observations.outside?.length?`<details class="outside-flow"><summary>四榜外资金缺口 · ${data.observations.outside.length} 只</summary>${data.observations.outside.map(r=>`<p><b>${esc(r.name)} ${esc(r.code.slice(2))}</b></p>${paragraphs(r.notes)}`).join('')}</details>`:''}
        <p>事后补证只供复盘。正式推荐还需要事前封存、个股研究、独立复核、策略和风险核验。</p></details>`:''}
      ${rows.length>5?`<details><summary>其余 ${rows.length-5} 只观察股</summary>${rows.slice(5).map((r,i)=>render(r,i+5)).join('')}</details>`:''}
      <details><summary>排名依据与资料来源</summary><p>先比满足条件的项数，再依次看风险标记较少、缺项较少、净额占成交额较高、封单较大。相同则按代码排列。项数表示条件符合程度，不能换算成胜率。</p>
      <p>${esc(source)}</p><p>同日量价、资金和涨停形态可能相关。企业公告和事后复盘不参与这份排序。</p></details></section>`;
  }

  function marketCondition(row) {
    const range = row.high==null ? '' : ` · 观察区间 ${row.close.toFixed(2)}–${money(row.high)} · 一手情景盈亏比 ${row.ratio.toFixed(2)}`;
    return `<p><b>${esc(row.status)}</b>${row.method?' · '+esc(row.method):''}${range}${row.reasons.length?'。'+esc(row.reasons.join('，')):''}</p>`;
  }

  function marketSummary() {
    if (!scan.market) return '';
    const rows = Object.entries(scan.market), candidates = new Map(scan.candidates.map(c=>[c.code,c]));
    const groups = ['程序候选','待核','放弃'].map(status=>{
      const group = rows.filter(([,r])=>r.status===status);
      if (!group.length) return '';
      if (status==='程序候选') group.sort(([a,x],[b,y])=>y.score-x.score || y.ratio-x.ratio || a.localeCompare(b));
      return `<details><summary>${status} · ${group.length} 只</summary>${group.map(([code,r])=>{
        const c = candidates.get(code);
        return `<p><b>${esc(c.name)}</b> ${esc(code.slice(2))}</p>${marketCondition(r)}`;
      }).join('')}</details>`;
    });
    const links = dates.filter(d=>d>day && days[d].monitor?.batches.some(b=>b.version===scan.version));
    return `<div id="market-scan"><div class="byline"><b>首封市场核对</b>${stamp(scan.at)}</div>
      <p class="sub">${scan.independent?'同日决策补数':'同日 D1 资料'} · 程序筛查，不授予首选资格。区间取封存收盘价至情景上限。</p>
      ${groups.join('')}${links.length?`<p>后续观察 ${links.map(d=>`<a href="#${d}">${short(d)}</a>`).join('　')}</p>`:''}</div>`;
  }

  function monitorView(monitor) {
    if (!monitor) return '';
    const rows = monitor.batches.map(batch=>{
      const {source,stocks,changes,horizon} = batch;
      const name = c=>c ? esc(stocks[c].name)+' '+esc(c.slice(2)) : '—';
      const line = r=>[r.observe?`观察 ${name(r.observe)}`:'',r.backup?`候补 ${name(r.backup)}`:'',
        r.waiting?`等待核对 ${name(r.waiting)}`:''].filter(Boolean).join(' · ') || '观察条件均已失效';
      const details = Object.entries(stocks).map(([code,s])=>{
        const points = s.results.map(p=>`${short(p.day)} ${p.pct==null?esc(p.issue):`${p.pct>0?'+':''}${p.pct.toFixed(2)}%`}`);
        return `<p><b>${name(code)}</b>　${esc(s.state)}${s.price==null?'':' '+money(s.price)}${s.issue?' · '+esc(s.issue):''}<br><small>${points.join('　')}</small></p>`;
      });
      return `<div class="byline"><a href="#${source}">${short(source)} 首封 · 第 ${horizon} 个交易日</a><small>${batch.version.slice(0,8)}</small></div>
        <p>${details.length?line(changes.at(-1)):'该批次没有可观察的程序候选。'}</p>
        ${details.length?`<details><summary>候补变化与后续表现 · ${details.length} 只</summary>
        ${changes.map(r=>`<p>${esc(r.at)}　${line(r)}${r.lost.map(x=>`<br><small>${name(x.code)}　${money(x.price)} · ${esc(x.issue)}</small>`).join('')}</p>`).join('')}
        <p class="sub">相对选股日未复权收盘价，未扣费。${days[source].scout.market?'低于封存收盘价或超过情景上限时价格失效。':'旧档按初筛顺序，低于封存收盘价时价格失效。'}</p>${details.join('')}</details>`:''}`;
    });
    return `<section id="monitor" class="panel"><div class="byline"><h2>当日观察</h2>${day} ${esc(monitor.cutoff || '')}</div>
      <p class="sub">程序观察快照，缺报价时等待。仅作跟踪，不计入正式推荐或成交。</p>${rows.join('')}
      ${monitor.rejected?`<p class="warn">${monitor.rejected} 份跟踪记录的时间或来源待核，已隔离。</p>`:''}</section>`;
  }

  function discovery(item) {
    const {coverage, industries, candidates, gaps, tracking} = scan;
    const states = Object.values(scan.states), versions = [item.scout,...item.older];
    const count = new Set(candidates.map(c=>c.code)).size;
    const reviewed = [...new Map(item.reviews.map(r=>[r.code,r])).values()];
    const recorded = reviewed.length;
    const obs = item.shortlist?.observations;
    const evidence = reviewed.map(r=>obs?.rows[r.code] || obs?.extra?.[r.code]).filter(Boolean);
    const after = evidence.map(r=>r.after).filter(Boolean);
    const docs = evidence.flatMap(r=>r.notices || []);
    const priceOnly = evidence.filter(r=>r.priceOnly1459).length;
    const noonGaps = reviewed.filter(r=>{
      const row = obs?.rows[r.code] || obs?.extra?.[r.code];
      return row && row.noon==null && row.noonReplay==null;
    });
    const missing = coverage === '未完成收盘初筛';
    return `<section class="panel discovery"><div class="byline"><h2>${item.recovered && missing?'逐股研究':'主动选股'}</h2><span>${day} · ${item.recovered && missing?'事后重建':mode(scan)}</span></div>
      <div id="leaders"${item.recovered && missing?' hidden':''}></div>
      ${marketSummary()}
      ${shortlist(item)}
      ${evidence.length?`<details class="research-audit"><summary>逐股研究进度 · ${recorded} 只</summary>
        <p>事后复盘 ${recorded} 只。${scan.mode==='seal'?`事前研究 ${states.filter(s=>s.studied).length} 只，独立复核 ${states.filter(s=>s.independent).length} 只。`:'当日缺事前封存，无法核验正式首选。'}</p>
        <p>${[['行情交叉核对',r=>r.market],['午间净额含补查',r=>r.noon!=null||r.noonReplay!=null],['带日期的新浪三日净额',r=>r.datedFlow],['腾讯分时',r=>r.minute],['公告查询',r=>r.notices],['经营数据',r=>r.market?.operating]].map(([label,match])=>`${label} ${evidence.filter(match).length}/${recorded}`).join('，')}。</p>
        ${noonGaps.length?`<details><summary>午间净额待核 · ${noonGaps.length} 只</summary>${noonGaps.map(r=>`<p>${esc(r.name)} ${esc(r.code.slice(2))}　${esc((obs.rows[r.code] || obs.extra[r.code]).noonIssue || '缺可核对的同源午间记录。')}</p>`).join('')}</details>`:''}
        ${priceOnly?`<p>${priceOnly} 只的新浪资金附价与腾讯 14:59 一致，和收盘价不同。缺少新浪成交额原件，无法确认资金统计到几点。</p>`:''}
        <p>共 ${docs.length} 份公告，核过关键段落 ${docs.filter(d=>d.level==='checked').length} 份，摘录待复核 ${docs.filter(d=>d.level==='extract').length} 份。</p>
        <p class="sub">各股的补查记录见下方「AI 事后复盘」。同一股票只计一次。</p></details>`:''}
      ${after.length?`<details class="after-review"><summary>次日补取行情 · ${after.length}/${recorded} 只研究股</summary>
        <p>${short(item.target)} 相对当日昨收参考价，上涨 ${after.filter(r=>r.pct>0).length} 只，下跌 ${after.filter(r=>r.pct<0).length} 只，平盘 ${after.filter(r=>r.pct===0).length} 只。</p>
        ${reviewed.map(r=>{const a=(obs.rows[r.code] || obs.extra?.[r.code])?.after;return a?.event?`<p>${esc(r.name)}　${esc(a.event)}</p>`:''}).join('')}
        <p class="sub">包含四榜外的逐股研究，仅作事后价格对照。正式成绩仍以原始收盘档为准。</p></details>`:''}
      ${item.context?.length?`<details class="market-context"><summary>宏观与行业环境</summary>${paragraphs(item.context)}</details>`:''}
      ${item.world ? `<details><summary>海外收盘与沪深 300 · ${item.target} 盘前</summary>
        <p>${esc(item.world.summary)} 按可见收盘时间重建，未计入封存。</p>
        ${item.world.rows.map(r=>`<p><b>${esc(r.title)}</b>　${esc(r.take)}</p>`).join('')}
        ${paragraphs(item.world.gaps)}<a href="决策.html#insights//world">查看最新对照、样本和来源</a></details>` : ''}
      ${item.recovered ? `<p><a href="${day}-事后复盘.html">查看重建四榜与昨日涨停去向</a>　<a href="决策.html">返回决策</a></p>` : ''}
      <p class="sub">${missing ? item.recovered ? '收盘后补取行情和三池，原收盘初筛缺档。' : '收盘行情待补，缺少可核实的同日快照。' : `程序发现 ${count} 只线索。${scan.mode !== 'seal' ? '仅供回看，不计入事前成绩。' : '按封存资料核对次日资格。'}`}</p>
      ${versions.length > 1 ? `<label>查看版本 <select id="scout-version">${versions.map((s,i)=>`<option value="${i}" ${s===scan?'selected':''}>${mode(s)} ${stamp(s.at)} · ${s.version.slice(0,8)}</option>`).join('')}</select></label>` : ''}
      ${item.rejected || scan.invalid ? `<p class="warn">已隔离 ${item.rejected} 份封存和 ${scan.invalid} 份记录，原件待核。</p>` : ''}
      ${scan.changed.length ? `<p class="warn">原档有变，保留当时条件，暂停参评。${esc(scan.changed.join('、'))}</p>` : ''}
      ${day===lastRun && day<latest && days[latest].scout.coverage==='未完成收盘初筛' ? `<p class="warn">${days[latest].recovered ? `<a href="#${latest}">${short(latest)} 事后复盘与逐股研究</a>` : short(latest)+' 缺可核收盘行情'}。下方沿用 ${short(day)} 的研究记录。</p>` : ''}
      ${scan.evidence && count ? `<div id="quick-review">
        ${scan.evidence.risks ? `<button data-scope="risk">核对风险标题 · ${scan.evidence.risks} 只</button>` : ''}
        ${scan.evidence.later ? `<button data-scope="later">看后续公告 · ${scan.evidence.later} 只</button>` : ''}</div>` : ''}
      ${scan.version ? `<details><summary>${scan.mode==='seal'?'事前':'重演'}研究回执 ${states.filter(s=>s.studied).length} 只 · 独立复核 ${states.filter(s=>s.independent).length} 只</summary>
      <p>${mode(scan)}于 ${stamp(scan.at)} 北京时间，${scan.independent?'同日补数':'D1'}资料可核 ${Object.values(scan.companies).filter(c=>c.why).length} 只。没有有效回执的候选仍待研究。</p>
      <p>逐股输入和返回见候选详情。${states.filter(s=>s.ready).length} 只通过事前研究资料核对。</p>
      <p class="sub">版本 ${scan.version}<br>初筛源码 ${scan.program}</p>
      <details><summary>来源文件与 SHA-256</summary>${paragraphs(Object.entries(scan.sources).map(([file,hash])=>file+' · '+hash))}</details></details>` : ''}
      ${candidates.length ? `<details id="personal-list"><summary>筛选候选股与查看研究依据</summary>${evidenceFilters(scan.evidence,count)}<label>查找候选股<input type="search" id="stock-search" placeholder="名称、代码或行业"></label><div id="choices"></div></details>` : ''}
      ${tracking ? comparison(tracking) : ''}
      ${strategyComparison(tracking?.strategies)}
      ${delayComparison(tracking?.delay)}
      ${item.unverified ? `<p class="warn">${item.unverified} 份个股记录与资料无法核对，已隔离。</p>` : ''}
      ${recorded || reviewQuery ? `<details id="retrospective"${item.recovered || reviewQuery?' open':''}><summary>AI 事后复盘 · ${recorded} 只</summary><p>未计入事前选股成绩。补查结果见各股，原始研究保留当时的缺项。</p><label>查找复盘记录<input type="search" id="review-search" placeholder="名称或代码"></label><div id="review-status" class="sub" role="status"></div><div id="review-list"></div></details>` : ''}
      <details><summary>行业表现和资料缺口</summary><p>${esc(coverage)}</p>
      ${gaps.map(g=>`<p>${esc(g)}</p>`).join('')}
      ${industries.map(i=>`<p><b>${esc(i.name)}</b>　${esc(i.detail)}</p>`).join('')}</details>
      <details id="block-list"><summary>管理本机屏蔽</summary><p class="sub">屏蔽后隐藏候选并退出个人参评。保留市场对照和持仓风险。</p><div id="blocked"></div></details>
      <div class="sub" role="status" id="scout-status"></div></section>`;
  }

  function drawChoices(group = '') {
    const rows = scan.candidates, keys = [...hidden.keys()];
    $('blocked').innerHTML = keys.map((key,i)=>`<button data-restore="${i}">解除屏蔽 · ${esc(hidden.get(key))}</button>`).join('') || '暂无屏蔽项';
    $('scout-status').textContent = storageNote;
    if (!$('choices')) return;
    const blocked = c => hidden.has(c.code) || hidden.has('行业/'+c.industry);
    for (const label of document.querySelectorAll('#strategy-check [data-worst]')) {
      const c = rows[label.dataset.worst];
      label.textContent = c && !blocked(c) ? ` · ${c.name} ${c.code.slice(2)}` : '';
    }
    const groups = [...new Set(rows.map(c=>c.group))];
    const query = $('stock-search').value.trim().toLowerCase();
    const scope = $('event-scope')?.value;
    const matched = new Map();
    let clues = 0;
    rows.forEach((c,i)=>{
      if (query && ![c.name,c.code,c.industry].some(s=>s.toLowerCase().includes(query))) return;
      if ((group && group !== c.group) || blocked(c)) return;
      const e = scan.evidence?.stocks[c.code];
      if ((scope==='risk' && !e?.risk) || (scope==='later' && !e?.later.length) ||
          (scope==='gap' && e?.covered && !e.incomplete) || (scope==='firm' && scan.companies[c.code]?.why) ||
          (scope==='supplement' && !e?.supplement.length)) return;
      if (!matched.has(c.code)) matched.set(c.code,{i,items:[]});
      matched.get(c.code).items.push(c);
      clues++;
    });
    const list = [...matched.values()].map(({i,items})=>{
      const c = rows[i], e = scan.evidence?.stocks[c.code];
      return `<details data-row="${i}"><summary>${esc(c.name)} <small>${esc(c.code.slice(2))} · ${esc(items.map(r=>r.group).join('、'))}${e?.risk?' · 待复核':''}${e?.later.length?' · 有更新':''}</small></summary>
        <p><b>${esc(c.industry || '行业待核')}</b></p>
        ${scan.market?.[c.code]?marketCondition(scan.market[c.code]):''}
        ${items.map(r=>`<p><b>${esc(r.group)}</b>　${esc(r.reason)}</p>`).join('')}
        <p><b>反证与局限</b>　${esc([...new Set(items.map(r=>r.risk))].join('。'))}</p>
        <div class="timeline"></div><button data-hide="${i}">屏蔽这只股票</button>
        ${c.industry && !/未知|待核|未分类/.test(c.industry) ? `<button data-sector="${i}">屏蔽${esc(c.industry)}行业</button>` : ''}</details>`;
    });
    $('choices').innerHTML = `<label>研究方向 <select id="scout-group"><option value="">全部分类</option>${groups.map((g,i)=>`<option value="${i}" ${g===group?'selected':''}>${esc(g)}</option>`).join('')}</select></label>
      <p class="sub">显示 ${list.length} 只股票，合并 ${clues} 条线索。收盘涨跌未扣费，也未假设成交。</p>${list.join('') || '<p>没有匹配的候选，请核对分类、搜索词和屏蔽记录。</p>'}`;
    $('scout-group').onchange = e => { drawChoices(groups[e.target.value]); $('scout-group').focus(); };
    $('stock-search').oninput = () => drawChoices(group);
    if ($('event-scope')) $('event-scope').onchange = () => drawChoices(group);
  }

  $('report').addEventListener('toggle', e=>{
    const row = e.target;
    if (!row.open || !row.hasAttribute('data-row')) return;
    const target = row.querySelector('.timeline');
    if (!target.childElementCount) target.innerHTML = follow(scan.candidates[row.dataset.row].code);
  }, true);

  $('report').addEventListener('click', e=>{
    const quick = e.target.closest('button[data-scope]');
    if (quick) {
      $('personal-list').open = true;
      $('event-scope').value = quick.dataset.scope;
      $('stock-search').value = '';
      drawChoices();
      $('event-scope').focus({preventScroll:true});
      $('personal-list').querySelector('summary').scrollIntoView({block:'start'});
      return;
    }
    const btn = e.target.closest('button[data-hide],button[data-sector],button[data-restore]');
    if (!btn) return;
    const {hide,sector,restore} = btn.dataset, row = scan.candidates[hide ?? sector];
    const select = $('scout-group'), group = select?.value ? select.selectedOptions[0].text : '';
    if (restore != null) hidden.delete([...hidden.keys()][restore]);
    else if (hide != null) hidden.set(row.code, `${row.name} ${row.code.slice(2)}`);
    else hidden.set('行业/'+row.industry, row.industry+'行业');
    storageNote = restore != null ? '已解除屏蔽。' : '已从候选列表隐藏，可在「管理本机屏蔽」中恢复。';
    try { localStorage.setItem(hiddenKey,JSON.stringify([...hidden])); }
    catch { storageNote = '仅本次打开有效，浏览器无法保存设置。'; }
    drawChoices(group);
    showPlan();
    $(restore != null ? 'block-list' : 'personal-list').querySelector('summary').focus();
  });

  function context(item) {
    if (item.recovered && !item.picks.length) return `<section class="panel"><h2>行业与个股</h2><a href="${day}-事后复盘.html#lists">查看重建四榜与新浪个股净额</a></section>`;
    const rows = item.picks.map(p => `<li><div><b>${esc(p.name)}</b> ${esc(p.code.slice(2))}
      <small>${esc(p.group)} · ${esc(p.industry || '行业待核')}</small></div><span>${p.flow == null ? '净额待核' : `${p.flow > 0 ? '+' : ''}${p.flow} 万元`}</span></li>`);
    return `<section class="panel"><h2>行业与个股 <small>程序整理 · 独立于 AI 输入</small></h2>
      <p>行业涨停家数　${esc(item.hot.slice(0,3).join('，') || '待核')}。</p>
      <p>行业资金净额待核。${item.source.includes('新浪') ? '新浪资金只用于同日个股对比。' : ''}</p>
      <details><summary>四榜个股与主力净额${rows.length ? ` · ${rows.length} 条` : '待核'}</summary>
      <p class="sub">${esc(item.source)} · data/daily/${day}/ 下的 summary.json、picks.csv 和 market.csv。按原榜顺序展示。</p>
      ${rows.length ? `<ul>${rows.join('')}</ul>` : '<p>缺同日可核的榜单或行情。</p>'}</details></section>`;
  }

  function readBook(item, rows, asOf) {
    const {accountDay:end=day,prices=item.prices} = asOf ? {accountDay:asOf} : scan.eligibility;
    const history = dates.filter(d => d <= end);
    const quotes = Object.create(null);
    if (!Array.isArray(rows)) throw Error();
    for (const row of rows) {
      if (['买入','卖出'].includes(row.type) && !window.desk.bookDates.includes(row.date)) throw RangeError();
      if (!row.code || row.date > end) continue;
      const c = String(row.code).trim().toLowerCase().replace(/^(\d{6})$/, (_, n) => (n.startsWith('6') ? 'sh' : 'sz') + n);
      quotes[c] = {close:prices[c] / 100, rawCents:history.map(d => days[d].prices[c])};
    }
    const book = window.desk.reviewBook(rows,end,history,quotes);
    const unfilled = rows.filter(r=>r.type==='未成交' && r.date===end).length;
    return {book,unfilled,later:rows.some(r=>r.date>end),markConflict:window.desk.markConflict(book,quotes)};
  }

  function plan(item, book, account, conflict) {
    const source = temporary === undefined ? '此浏览器的「我的账本」' : '临时账本副本' + (temporaryPlans?.length ? '与研究记录副本' : '');
    const {accountDay,minute} = scan.eligibility;
    const stamp = `<p class="sub">${source} · ${accountDay ? `交易日 ${accountDay} ${minute.slice(11,16)} 分钟估值` : `截至 ${day}，按流水日期回算`}</p>`;
    if (!book.account) return stamp + '<p><b>未读取到已入金记录。</b> 现金、持仓和回撤待核。若浏览器隔离了本机网页，可在「核对资金和持仓」读取账本和研究记录副本。</p>';
    const a = book.account, held = account.held;
    const positions = [...held].map(([code,p]) => {
      const candidate = item.picks.find(r => r.code === code), mark = conflict ? null : a.marks[code];
      const cost = p.cost;
      const check = mark == null ? '补核估值' : Math.round(mark * 100) * p.qty < cost ? '低于含费成本，优先核对风险' : '核对原持有依据';
      const flow = candidate?.flow == null ? '个股资金待核' : `选股日主力净额 ${candidate.flow} 万元`;
      const name = candidate?.name || scan.candidates.find(c=>c.code===code)?.name;
      const field = fields[code], source = esc(field.dataset.source || '');
      const estimate = conflict || !p.mark ? '估值或账本待核，暂停持仓试算。' : p.loss!=null ?
        `${source || '本次填写'} ${amount(p.stop)}，从估值到保护价含卖费风险 ${amount(p.loss)}。` :
        `${source || (field.value ? '保护价无效或已触及' : '缺可核保护价')}。按含费成本试算，不计入风险预算。` +
        p.scenarios.map(r=>`<br>−${r.pct}% 线 ${amount(r.price)} · ${r.loss==null?'估值已触及':`从估值算含卖费风险 ${amount(r.loss)}`}`).join('');
      return `<p><b>${esc(name || '')} ${code} · ${p.qty} 股</b><br>当日买入 ${p.today} 股，待卖 ${p.pending} 股，剩余可卖 ${p.sellable} 股。<br>含费成本 ${money(cost/100/p.qty)}，${accountDay?'分钟价':'收盘'} ${money(mark)}。${flow}。${check}。<br>${estimate}</p>${announcements(code,true)}`;
    });
    const gap = book.history[0].date < dates[0] || book.checks.some(c => c.money || c.qty);
    const drawdown = gap || conflict ? null : book.last.drawdown;
    const risk = drawdown != null && a.equity > 0 ? `<details><summary>风险预算参考</summary>
      ${[['单笔',0.5,1.5],['单股累计',1.5,3],['组合',2,5]].map(([label,lo,hi],i)=>
        `<p>${label} ${lo}%～${hi}%<br>${money(a.equity*lo/100)} ～ ${money(a.equity*hi/100)}<br>本次上限 ${amount(account.limits[i])}</p>`).join('')}
      <p>持仓按估值至保护价的差额和卖费计，委托按剩余股数与估计费用计。跳空、跌停可能导致实际损失更高。</p></details>` : '';
    return stamp + `<p>账面现金 ${money(conflict?null:a.cash)}，净资产 ${money(conflict?null:a.equity)}。${held.size ? '' : '账面空仓。'}</p>${conflict?'<p>估值或流水存在差异，风险预算待核。</p>':risk}
      <p>当前回撤 ${drawdown == null ? '待核' : (-drawdown*100).toFixed(2)+'%'}，回撤管理目标 10%。${gap ? '流水早于本页行情范围或对账有差异。' : ''}</p>${positions.join('')}`;
  }

  const form = $('availability'), fields = form.elements;
  const amount = n => money(n==null ? null : n/100);
  const beijing = new Intl.DateTimeFormat('zh-CN',{timeZone:'Asia/Shanghai',hourCycle:'h23',hour:'2-digit',minute:'2-digit',second:'2-digit'});
  let expiry, countdown;
  function leaders(result,now) {
    const {market,personal,rows,marketReasons,personalReasons} = result;
    const title = r => `${esc(r.name)} ${r.code.slice(2)}`;
    const why = marketReasons[0] || rows[0]?.market[0] || '策略准入或逐股复核待完成';
    const reason = personalReasons[0] || market?.personal[0] || '等待市场资格通过';
    const {minute,checked,refresh} = scan.eligibility;
    const opened = $('qualification')?.open;
    const timing = r => {
      if (!Number.isFinite(r.end)) return '计划期限待核。';
      const end = `计划 ${beijing.format(r.end)} 截止`;
      if (now>=r.end) return `${end}，已过期。`;
      if (marketReasons.length || r.market.length) return `${end}，暂停计时。`;
      const left = `<span aria-live="off" data-end="${r.end}"></span>`;
      if (r.startBefore==null) return `${end}，还剩 ${left}。操作延迟待核。`;
      const margin = now<r.startBefore ? `扣除 ${Number(fields.delay.value)} 分钟延迟，需在 ${beijing.format(r.startBefore)} 前开始。` : '按预计延迟已来不及。';
      return `${end}，还剩 ${left}。${margin}`;
    };
    const focus = personal || market;
    const qualified = marketReasons.length ? [] : rows.filter(r=>!r.market.length);
    const suitable = personalReasons.length ? [] : qualified.filter(r=>!r.personal.length);
    const recommendations = qualified.map((r,i)=>{
      const position = suitable.indexOf(r);
      if (i>=5 && (position<0 || position>=5)) return '';
      const label = position>=0 ? `个人第 ${position+1}` : '个人暂缓';
      const personalCheck = position>=0 ? `一手含费 ${amount(r.cash)}，计划风险 ${amount(r.loss)}` : [...personalReasons,...r.personal].join('、');
      return `<details class="official-pick"><summary>市场第 ${i+1}　${title(r)} <small>${label}</small></summary>
        <p><b>${esc(r.strategy)}</b>　${esc(r.why)}</p><p>${esc(personalCheck)}。${timing(r)}</p>
        ${scan.candidates.filter(c=>c.code===r.code).map(c=>`<p><b>${esc(c.group)}</b>　${esc(c.reason)}<br>风险　${esc(c.risk)}</p>`).join('')}
        ${scan.states[r.code].history.map(receipt).join('')}</details>`;
    }).join('');
    $('leaders').innerHTML = `<p class="conclusion">个人首选　${personal ? title(personal) : '等待'}</p>
      <p>${personal ? `一手含费试算 ${amount(personal.cash)}，计划风险 ${amount(personal.loss)}。` : esc(reason)+'。'}</p>
      <p><b>市场首选　${market ? title(market) : '空缺'}</b>${market ? '' : ' · '+esc(why)}</p>
      ${focus ? `<p><b>${personal?'个人':'市场'}首选</b>　${timing(focus)}</p>` : ''}
      ${recommendations?`<h3>正式推荐排名</h3>${recommendations}`:''}
      ${minute ? `<p class="sub">行情 ${stamp(minute)} · 核验 ${checked.slice(11,19)}（北京）<br>离线快照，最迟 ${refresh.slice(11,16)} 重新生成核验。</p>` : ''}
      <details id="qualification"${opened?' open':''}><summary>首选资格与取舍</summary>
      ${paragraphs([...marketReasons,...personalReasons])}
      ${!rows.length ? '<p>没有可核的策略参评记录。程序线索或通过研究核对的股票仍需策略准入和风险复核。</p>' : ''}
      ${rows.map(r=>`<p><b>${title(r)} · ${esc(r.strategy)}</b><br>原计划第 ${r.rank} 位　${esc(r.why)}<br>市场　${esc(r.market.join('、') || (marketReasons.length?'暂停参评':`第 ${qualified.indexOf(r)+1} 位`))}<br>
        个人　${esc(r.personal.join('、') || (suitable.includes(r)?`第 ${suitable.indexOf(r)+1} 位`:'待核'))}<br>
        ${timing(r)}${r.extra.length ? `单笔、单股、组合超额分别为 ${r.extra.map(amount).join('、')}。` : ''}</p>`).join('')}
      <p>按综合顺序逐一核对个人条件。候补共用同一笔可用资金，只比较一手，不同时分配。</p></details>`;
    const clocks = $('leaders').querySelectorAll('[data-end]');
    clearInterval(countdown);
    if (clocks.length) {
      const tick = () => {
        const t = Date.now();
        for (const el of clocks) {
          const seconds = Math.max(0,Math.ceil((Number(el.dataset.end)-t)/1000));
          el.textContent = `${Math.floor(seconds/60)} 分 ${seconds%60} 秒`;
        }
      };
      tick();
      countdown = setInterval(tick,1000);
    }
  }

  function stressPanel(account,personal) {
    const s = window.desk.scoutStress(account,personal);
    if (!s) return '';
    return `<details id="stress"${$('stress')?.open?' open':''}><summary>如果持仓都卖不出</summary>
      <p>持仓市值 ${amount(s.value)}，其中当日买入 ${amount(s.today)} 受 T+1 限制，待卖 ${amount(s.pending)} 仍在仓。</p>
      ${s.buys ? `<p>假设剩余买单全部按上限成交，增加 ${amount(s.buys)}。正式预留不算持仓。</p>` : ''}
      ${s.lot ? `<p>再单独比较多买一手个人首选 ${esc(personal.name)} 的情况，增加 ${amount(s.lot)}。</p>` : ''}
      ${s.scenarios.map(r=>`<p><b>同跌 ${r.pct}%</b>　现有持仓损失 ${amount(r.held)}${s.buys?`<br>余单全成后合计 ${amount(r.filled)}`:''}${s.lot?`<br>再加一手后合计 ${amount(r.added)}`:''}</p>`).join('')}
      <p class="sub">从当前估值或假设成交价算市值减少额，未扣费用。情景只供对照，风险预算仍按保护价核算。</p></details>`;
  }

  let previousRows, previousScan, temporaryPlans;
  function prefill(field, price, source) {
    if (field.dataset.edited) return;
    const value = price ? (price/100).toFixed(2) : '';
    if (field.value!==value || field.dataset.source!==source) fields.confirmed.checked = false;
    field.value = value;
    field.dataset.source = source;
  }

  function showPlan() {
    clearTimeout(expiry);
    const now = Date.now();
    let book, later, markConflict, unfilled, raw, saved;
    try {
      raw = temporary === undefined ? localStorage.getItem(accountKey) ?? '[]' : temporary;
      ({book,later,markConflict,unfilled} = readBook(days[day],temporary === undefined ? JSON.parse(raw) : raw));
    }
    catch (error) { $('plan').textContent = error instanceof RangeError ? '成交日期为休市日或超出已核交易日历。请核对本机流水，个人计划待核。' : '账本无法读取或核算。请核对本机流水，个人计划待核。'; }
    try { saved = temporary === undefined ? JSON.parse(localStorage.getItem(plansKey) ?? '[]') : temporaryPlans; }
    catch { saved = null; }
    const conflict = later || markConflict || book?.checks.some(c=>c.money || c.qty);
    const defaults = window.desk.scoutDefaults(conflict ? null : book,saved,scan,now);
    const codes = [...new Set(book?.open.map(l=>l.code) || [])];
    if (previousRows!==raw || previousScan!==scan) {
      previousRows = raw;
      previousScan = scan;
      form.reset();
      $('orders').replaceChildren();
      $('held-stops').innerHTML = codes.map(c=>`<label>${c} 持仓保护价（元）<input name="${c}" inputmode="decimal"><small></small></label>`).join('');
    }
    for (const c of codes) {
      const f = fields[c], t = defaults.held.get(c);
      prefill(f,t?.stop,t?.source || t?.issue || '');
      f.nextElementSibling.textContent = f.dataset.source || '';
    }
    for (const el of $('orders').children) {
      const [code,stage,qty,filled,price,stop] = el.querySelectorAll('[name]');
      const key = code.value.trim().toLowerCase().replace(/^(\d{6})$/,(_,n)=>(n.startsWith('6')?'sh':'sz')+n);
      if (/^(sh60[0135]|sz00[0-3])\d{3}$/.test(el.dataset.code) && el.dataset.code!==key) {
        for (const f of [stage,qty,filled,price,stop]) {
          f.value = f===stage ? '未知' : f===filled ? '0' : '';
          delete f.dataset.edited;
        }
      }
      el.dataset.code = key;
      const t = defaults.orders.get(key);
      prefill(price,t?.price,t?.price ? t.source : '');
      prefill(stop,t?.stop,t?.stop ? t.source : '');
      const auto = [price.dataset.source && '上限',stop.dataset.source && '保护价'].filter(Boolean);
      el.querySelector('small').textContent = auto.length ? `${auto.join('、')}取自${t.source}，请按实际委托核对。` : t?.issue || '';
    }
    const input = {later,markConflict,hiddenUnknown,confirmed:fields.confirmed.checked,delay:fields.delay.value,available:fields.available.value,
      rates:['single','stock','portfolio'].map(k=>fields[k].value),stops:Object.fromEntries(codes.map(c=>[c,fields[c].value])),
      orders:[...$('orders').children].map(el=>Object.fromEntries([...el.querySelectorAll('[name]')].map(f=>[f.name,f.value])))};
    const account = window.desk.scoutAccount(book,input,dates[0]);
    const execution = window.desk.scoutExecution(scan,book,account,input);
    $('execution-lines').innerHTML = paragraphs(execution);
    const {free,used,reserved,orders,lines,reasons} = account;
    const delay = scan.tracking?.delay, actual = delay?.target===book?.last?.date && delay?.forward && delay.actual;
    const totals = account.cashKnown && !conflict && (input.orders.length || input.confirmed);
    const occupancy = totals ? `${input.confirmed?'核对后':'按已填项试算'} · 买单占用 ${amount(orders)}，正式预留 ${amount(reserved)}。` : '买单占用和正式预留待核。';
    const notes = [defaults.issue,unfilled && `账本有 ${unfilled} 条未成交记录，缺少余单状态`,
      actual?.n && `本批确认过 ${actual.n} 笔委托，其中部分成交 ${actual.partial} 笔，仅有汇总，需核实剩余占用`].filter(Boolean);
    $('allocation').innerHTML = book?.account ? `<p><b>可用现金 ${amount(conflict?null:free)}</b> · 已占风险 ${amount(conflict?null:used)}<br>${occupancy}</p>` +
      (notes.length || reasons.length ? `<p>${esc([...notes,...reasons].join('。'))}。</p>` : '') : '';
    $('allocation-result').innerHTML = (book?.account ? `<p>${occupancy}</p>` : '') +
      lines.map(l=>`<p>${l.code} · ${l.stage} · 已成交 ${l.done} 股<br>占用 ${l.left} 股，含费 ${amount(l.cash)}，风险 ${amount(l.loss)}。</p>`).join('') +
      `<p>${reasons.length ? esc(reasons.join('。')) : `剩余现金 ${amount(free)}，已占风险 ${amount(used)}`}。</p>`;
    const result = window.desk.scoutChoices(scan,account,input,hidden,now);
    if (book) {
      $('plan').innerHTML = plan(days[day],book,account,conflict) + (conflict ? '' : stressPanel(account,result.personal));
    }
    leaders(result,now);
    const midnight = Math.floor((now+28800000)/86400000+1)*86400000-28800000;
    const due = [midnight,Date.parse(scan.eligibility.refresh),...result.rows.flatMap(r=>[r.end,r.startBefore])].filter(t=>t>now);
    if (due.length) expiry = setTimeout(showPlan,Math.min(2147483647,Math.min(...due)-now+1));
  }

  function invalidate() {
    fields.confirmed.checked = false;
    showPlan();
  }
  $('add-order').onclick = () => {
    $('orders').insertAdjacentHTML('beforeend',`<fieldset><legend>买单或预留</legend>
      <div class="pair"><label>股票代码<input name="code" placeholder="六位代码"></label>
      <label>状态<select name="stage">${window.desk.orderStages.map(s=>`<option>${s}</option>`).join('')}</select></label>
      <label>原股数<input name="qty" inputmode="numeric"></label><label>已入账股数<input name="filled" inputmode="numeric" value="0"></label>
      <label>委托上限（元）<input name="price" inputmode="decimal"></label><label>保护价（元）<input name="stop" inputmode="decimal"></label></div>
      <small></small><button type="button">移除此项</button></fieldset>`);
    invalidate();
    $('orders').lastElementChild?.querySelector('input').focus();
  };
  $('orders').onclick = e => { if (e.target.matches('button')) { e.target.closest('fieldset').remove(); invalidate(); } };
  form.oninput = e => {
    if (e.target===fields.confirmed) return showPlan();
    if (e.target.matches('[inputmode="decimal"]')) {
      e.target.dataset.edited = '1';
      e.target.dataset.source = '';
    }
    invalidate();
  };
  form.onsubmit = e => { e.preventDefault(); showPlan(); };
  $('jump-plan').onclick = () => {
    const plan = document.querySelector('.personal');
    plan.focus();
    plan.scrollIntoView({block:'start'});
  };
  fields.confirmed.closest('label').lastChild.textContent = '已核实该日账本、保护价、全部委托及预留（含自动带入值）';
  $('reset-book').insertAdjacentHTML('beforebegin',`<div id="plan-copy" hidden><label>配套研究记录副本（可选）<input id="plans-file" type="file" accept=".json,application/json"></label></div>`);
  let reading = 0;
  $('book-file').onchange = $('plans-file').onchange = async e => {
    const file = e.target.files[0], ledger = e.target===$('book-file');
    if (!file) return;
    const request = ++reading;
    if (ledger) {
      temporary = null;
      $('plans-file').value = '';
      $('plan-copy').hidden = true;
    }
    temporaryPlans = [];
    $('reset-book').hidden = false;
    invalidate();
    let data;
    try { data = JSON.parse(await file.text()); } catch { data = null; }
    if (request!==reading) return;
    if (ledger) {
      temporary = data;
      $('plan-copy').hidden = !Array.isArray(data);
      selectedStudy();
    } else temporaryPlans = data;
    invalidate();
  };
  $('reset-book').onclick = () => {
    reading++;
    temporary = undefined;
    selectedStudy();
    temporaryPlans = undefined;
    $('plans-file').value = '';
    $('plan-copy').hidden = true;
    $('book-file').value = '';
    $('reset-book').hidden = true;
    invalidate();
  };
  window.addEventListener('pageshow', showPlan);
  document.addEventListener('visibilitychange',()=>{ if (!document.hidden) showPlan(); });
  window.addEventListener('storage', e => {
    if (e.key===hiddenKey || e.key===null) {
      try {
        const saved = new Map(JSON.parse(localStorage.getItem(hiddenKey) || '[]'));
        hidden.clear();
        for (const [key,label] of saved) hidden.set(key,label);
        hiddenUnknown = false;
      } catch { hiddenUnknown = true; }
      drawChoices();
      showPlan();
    }
    if (temporary===undefined && (e.key===accountKey || e.key===plansKey || e.key===null)) invalidate();
    if ([null,FOLLOW_KEY,ADV_KEY,accountKey,pickList.key(day,true),pickList.key(day,false)].includes(e.key)) selectedStudy();
  });

  function forward(data) {
    if (data === undefined) return '';
    if (!data || data.invalid) return `<section class="panel sub" id="forward">R21 前向模拟 · ${data ? '封存校验未通过，结果待核' : '当日暂无封存'}</section>`;
    const {groups, candidates, tracked, timely, observed, at} = data;
    const empty = groups.filter(g=>g.status==='空仓').length;
    const selected = candidates.filter(c=>c.groups.length).length;
    const headline = empty===5 ? '五组均空仓' : ['持仓','在途','空仓'].map(status=>{
      const count = groups.filter(g=>g.status===status).length;
      return count ? `${count} 组${status}` : '';
    }).filter(Boolean).join('，');
    const result = !timely ? '仅核算已有持仓' : !candidates.length ? '无原始候选' :
      selected ? `${candidates.length} 条候选，${selected} 条入选` : `${candidates.length} 条候选均未入选`;
    const point = p => p.change == null ? p.status : `<i class="${p.change>0?'up':p.change<0?'down':''}">${p.change>0?'+':''}${p.change.toFixed(2)}%</i>`;
    const rows = candidates.map(c=>`<div class="forward-pick">
      <div class="byline"><b>${c.code} · ${c.kind}</b><small>${c.groups.join('、') || '未入选'}</small></div>
      <p>${c.reason}。</p>${c.missing ? `<p class="sub">同业相对强度缺测，未计入。${c.kind==='趋势'?'趋势的市场占比筛选不依赖此项。':''}</p>` : ''}
      <div class="forward-days">${[1,2,3].map(n=>{
        const p = c.follow.find(x=>x.horizon===n);
        return `<div><small>第 ${n} 日${p?' · '+short(p.day):''}</small>${p?point(p):'待跟踪'}</div>`;
      }).join('')}</div></div>`).join('');
    return `<details class="panel" id="forward"><summary>R21 前向模拟 · ${headline}
      <small>${result} · 登记后新样本 ${observed} 天</small></summary>
      ${rows}${tracked.length ? `<h3>前期候选跟踪</h3>${tracked.map(t=>`<div class="byline">${short(t.signal)} ${t.code} · ${t.kind}　${short(t.day)} 第 ${t.horizon} 日 ${point(t)}</div>`).join('')}` : ''}
      ${rows || tracked.length ? '<p class="sub">从候选日收盘起累计涨跌，按逐日昨收衔接，未扣费用。</p>' : ''}
      <table class="returns"><caption>${short(day)} 收盘 · 五组独立模拟</caption>
       <thead><tr><th>方案</th><th>状态</th><th>已结笔数</th><th>最大回撤</th><th>回撤暂停</th></tr></thead>
       <tbody>${groups.map(g=>`<tr><th scope="row">${g.name}</th><td>${g.status}</td><td>${g.closed}</td><td>${g.drawdown.toFixed(2)}%</td><td>${g.pause?`${short(g.pause)} 起`:'—'}</td></tr>`).join('')}</tbody></table>
      ${groups.filter(g=>g.declined).map(g=>`<p class="sub">${g.name}放弃意向 · ${g.declined}</p>`).join('')}
      <p class="sub">${at} ${timely?'按时封存':'未按时封存或缺交易日历，不新增意向'}。${groups.some(g=>g.status==='在途')?'在途意向尚未成交。':''}仅用于规则观察。</p></details>`;
  }

  $('dates').innerHTML = dates.map(d => {
    const item = days[d], status = item.runs.at(-1)?.status || (item.invalid ? '待核' : item.recovered ? '事后重建' : item.scout.market ? '已封存' : item.monitor ? '跟踪' : '缺档');
    return `<button data-day="${d}">${short(d)}<small>${status}</small></button>`;
  }).join('');
  function render() {
    form.reset();
    $('orders').replaceChildren();
    const [date, code] = location.hash.slice(1).split('/');
    day = Object.hasOwn(days,date) ? date : lastRun;
    selectionFilter = 'all';
    if (pickList.route()) reviewQuery = '';
    if (date===day && /^s[hz]\d{6}$/.test(code)) reviewQuery = code.slice(2);
    if ($('study-link')) $('study-link').hash = day;
    if (storageNote.startsWith('已')) storageNote = '';
    for (const btn of $('dates').children) btn.setAttribute('aria-pressed', String(btn.dataset.day === day));
    const item = days[day], prev = days[dates[dates.indexOf(day)-1]];
    scan = item.scout;
    selectedStudy();
    const previous = prev?.target === day ? prev.runs.at(-1) : null;
    const missing = item.invalid ? `<p class="warn">${item.invalid} 份原件待核，未引用。</p>` : '';
    const articles = item.runs.map((run,i) => article(run,i ? item.runs[i-1] : previous,item.target)).join('');
    $('report').innerHTML = monitorView(item.monitor) + forward(item.forward) + discovery(item) + missing + (articles || `<article class="panel"><h2>${day} · 无可用 AI 收盘记录</h2>
      <p>${item.recovered?'原收盘时段未见 AI 回执。以上逐股研究按实际补录时间保存。':'无法给出当日判断、反证或次日条件。请选择有记录的日期回看。'}</p></article>`) + context(item);
    drawChoices();
    showReviews();
    showPlan();
    if (reviewQuery) $('retrospective').scrollIntoView({block:'start'});
    else window.scrollTo(0,0);
  }
  $('report').addEventListener('input', e=>{
    if (e.target.id !== 'review-search') return;
    reviewQuery = e.target.value;
    showReviews();
  });
  $('report').addEventListener('change', e=>{
    if (e.target.id !== 'scout-version') return;
    const item = days[day];
    scan = [item.scout,...item.older][e.target.value];
    fields.confirmed.checked = false;
    e.target.closest('.discovery').outerHTML = discovery(item);
    showReviews();
    drawChoices();
    showPlan();
    $('scout-version').focus();
  });
  $('dates').onclick = e => { const b = e.target.closest('button'); if (b) location.hash = b.dataset.day; };
  window.addEventListener('pageshow', e=>{ if (e.persisted) selectedStudy(); });
  window.addEventListener('hashchange', render);
  render();
  if (!reviewQuery) $('dates').querySelector('[aria-pressed=true]').scrollIntoView({block:'nearest', inline:'center'});
})();
