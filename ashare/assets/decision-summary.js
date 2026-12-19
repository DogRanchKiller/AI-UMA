// 四榜试算情景独立保存在浏览器，不回写 D1、仓位草稿或成交账本。
(() => {
  const d = window.desk, {esc, stocks, feed, candidates, breadth:b} = d;
  const root = document.getElementById('daily-desk');
  const defaults = {cash:20000, cap:400, fall:7, gap:10};
  let cfg = d.read('batch', null) || defaults;
  const fmt = (v,n=2) => Number.isFinite(v) ? v.toLocaleString('zh-CN',{minimumFractionDigits:n,maximumFractionDigits:n}) : '—';
  const money = x => fmt(x/100);
  const amount = x => x == null ? '—' : Math.abs(x) >= 1e8 ? fmt(x/1e8)+' 亿' : fmt(x/1e4)+' 万';
  const percent = x => x == null ? '—' : fmt(x)+'%';
  const metrics = list => `<div class="metrics">${list.map(([k,v])=>`<div><span>${k}</span><b>${v}</b></div>`).join('')}</div>`;
  const table = (title,headers,rows) => `<div class="tbl" role="region" aria-label="${title}" tabindex="0"><table><thead><tr>${headers.map((h,i)=>`<th scope="col"${i?'':' class="name"'}>${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
  const link = c => `<a href="#overview/${c}">${esc(stocks[c].name)}</a>`;
  const valuation = v => ['pe','pb'].map(k=>fmt(v?.[k])+(v?.[k+'Source']?.endsWith('估算')?'*':'')).join(' / ');
  const count = predicate => candidates.filter(predicate).length;
  const newsCount = c => feed.news[c] ? feed.news[c].rows.length+' 条' : '未核';
  const flow = c => d.flows[c]?.net;
  const tag = title => ['业绩预告','业绩快报','减持','增持','解除限售','上市流通','分红','权益分派','回购','风险提示','担保'].find(t=>title.includes(t));

  d.dailyCompany = c => {
    const r = feed.reports[c], v = feed.values[c], n = feed.news[c];
    if (!r && !v && !n) return '';
    const profit = r?.profit;
    return `<div class="panel pad"><h3>盘后摘要 · ${esc(stocks[c].name)}</h3>
      ${r ? `<p class="note">${esc(r.source)} · ${esc(r.period)} 累计，${esc(r.published)} 披露</p>
      ${metrics([['营业总收入',amount(r.revenue)],['归母净利润',amount(profit)],['归母同比',percent(r.yoy)],['扣非净利润',amount(r.core)],
        ['经营现金净额',amount(r.ocf)],['资产负债率',percent(r.debt)],['加权 ROE',percent(r.roe)],['每股净资产',fmt(r.bv)]])}
      <p class="note">${profit>0 && r.ocf!=null ? `经营现金净额为归母净利润的 ${fmt(r.ocf/profit)} 倍。` : ''}${r.ocfps!=null ? `每股经营现金流 ${fmt(r.ocfps)} 元。` : ''}金融企业的现金流及负债口径与一般企业不同。</p>` : '<p>当期财报未核。</p>'}
      <p>PE / PB　<b>${valuation(v)}</b></p><p class="note">${esc(v?.peSource || 'PE 未核')} / ${esc(v?.pbSource || 'PB 未核')}。估算用未复权收盘除以滚动四季基本每股收益或期末每股净资产；股本变动可能造成差异。负倍数不作低估解释。</p>
      <h3>近七日公告 · ${newsCount(c)}</h3>${n ? `<p class="note">${esc(n.source)} · ${esc(feed.start)} 至 ${d.day}，按披露日期，分类来自标题。</p>`+
        n.rows.map(a=>`<p class="news-row">${esc(a.day.slice(5))}　${tag(a.title)?`<b>${tag(a.title)}</b> · `:''}<a target="_blank" rel="noopener noreferrer" href="${esc(a.url)}">${esc(a.title)}</a></p>`).join('') : '<p class="note">缺完整公告清单。</p>'}</div>`;
  };

  function account() {
    const a = d.account();
    if (!a) return `<p class="note"><a href="#journal">我的持仓</a>　${d.ledgerError ? '账本未能核算，请检查成交归因。' : '本机暂无成交记录'}</p>`;
    const conflicts = d.ledgerConflicts();
    if (conflicts.length) return `<p class="note"><a href="#journal">核对我的账本</a>　${esc(conflicts.join('。'))}。持仓占比与风险预算待核。</p>`;
    if (!a.positions.length) return `<p><a href="#journal">我的账本</a>　现金 ${fmt(a.cash)} 元 · 空仓</p>`;
    const heading = `<h3>我的持仓 <small><a href="#journal">持仓变化与组合风险</a></small></h3>`;
    const summary = `<p>${new Set(a.positions.map(r=>r.code)).size} 只 · 现金 ${fmt(a.cash)} 元 · ${a.equity == null ? '总资产待核' : `持仓占总资产 ${percent(100*(a.equity-a.cash)/a.equity)}`}</p>`;
    if (a.equity == null || d.ledgerIssues().length) return heading + summary +
      `<p class="note">${esc(d.ledgerIssues().join('。'))}。请核对账本后再比较加减仓。</p>`;
    let result;
    try { result = d.accountRisk(a,cfg); }
    catch (error) { return heading + summary + `<p>试算待核：${esc(error.message)}</p>`; }
    const {rows,total,equity} = result;
    const line = rows.map(({before:p,add,cut}) => {
      const hit = p.value*10000 <= p.cost*(10000-Math.round(cfg.fall*100));
      const action = x => `${fmt(x.after.basis/x.after.shares/100)} / ${money(x.after.stressLoss-x.realized)}`;
      return `<tr><th scope="row" class="name">${link(p.code)}</th><td>${p.qty}</td><td>${money(p.value-p.cost)}</td>
        <td>${percent(100*p.value/equity)}</td><td>${amount(flow(p.code))}</td><td>${hit?'达到跌幅':'未达到'}</td>
        <td>${money(p.stressLoss)}</td><td>${action(add)}${add.why.length?' · '+esc(add.why.join('、')):''}</td>
        <td>${cut ? `${cut.q} 股 · ${action(cut)}` : '无可卖股数'}</td></tr>`;
    });
    return `${heading}${summary}<p class="note">以下套用${cfg===defaults?'默认':'已保存的'}四榜假设，计划跌 ${cfg.fall}%，压力跌 ${cfg.gap}%，单股压力上限 ${fmt(cfg.cap)} 元。原始退出条件另核。</p>
      ${metrics([['持仓浮盈亏',money(total.value-total.cost)],['最大单股占净值',percent(100*Math.max(...rows.map(x=>x.before.value))/equity)],
        ['计划情景损失',money(total.plan)],['压力情景损失',money(total.stress)]])}
      <details><summary>${rows.length} 只持仓 · 资金、跌幅和加减仓对比</summary>
      ${table('持仓与试算',['股票','股数','浮盈亏','权重','主力净额','较含费成本跌 '+cfg.fall+'%','压力净损失','增一手 · 均价 / 损失','减仓 · 均价 / 损失'],line)}
      <p>按当日收盘试算，增一手包括低于成本时补仓；减仓受 T+1 和冻结量限制。均价计买费，压力净损失含本次已实现损益，负值为盈利。组合损失逐股取正再加总，不用盈利抵销。</p></details>`;
  }

  d.portfolioReview = focus => {
    const a = d.account();
    if (!a || !focus.length) return '';
    const rows = focus.filter(c=>stocks[c]).map(c=>{
      try {
        const x = stockAccount(d,c,d.read), q=stocks[c];
        const t = entryBudget({cash:0,cap:0,budget:0,...x,shares:100});
        const flags = [x.cost && q.close<=x.cost*.93+1e-9 && '收盘达到成本 −7% 线',
          flow(c)<0 && '主力净流出', q.close<q.ma20 && '收在 20 日线下',
          !feed.news[c] && '缺公告记录', !feed.reports[c] && '财报待补'].filter(Boolean);
        const detail = x.blocked || `新增一手压力损失 ${money(t.chosen.pressure)} 元，${t.chosen.reasons.join('、')||'在试算额度内'}。情景上限 ${t.max} 股`;
        return `<div>${link(c)}　${esc(x.holding)}<p>${esc(detail)}。</p>
          ${d.supplement?.prices[c]?`<p>${esc(supplementalMark(d.supplement,c,x.qty))}</p>`:''}
          <p class="note">${flags.length ? esc(flags.join('，'))+'。' : ''}${esc(x.notes.join('。'))}。</p>
          <a href="#risk/${c}">核对组合约束</a>　<a href="个股分析.html#${c}">个股试算</a></div>`;
      } catch (e) { return `<p>${link(c)}　${esc(e.message)}</p>`; }
    });
    return `<details class="brief-watch" id="portfolio-review" ${rows.length<=3?'open':''}><summary>持仓与关注试算 · ${rows.length} 只 · ${d.day} 收盘</summary>
      <p class="note">逐只独立试算，额度不能相加。未确认委托和操作时间，不能据此认定可交易。</p>${rows.join('')}</details>`;
  };

  d.dailyRisk = c => {
    let batch;
    try { batch = d.batchRisk(cfg,[c]); }
    catch { cfg = defaults; batch = d.batchRisk(cfg,[c]); }
    const r = batch.rows.get(c);
    if (!r) return '<p>当日收盘价待核，暂缺自动试算。</p>';
    return `<div class="panel pad"><h2>收盘自动试算 <small>${esc(stocks[c].name)}</small></h2>
      <p class="note">按空仓、可用 ${fmt(cfg.cash)} 元、单股压力上限 ${fmt(cfg.cap)} 元试算。计划跌 ${cfg.fall}%，压力跌 ${cfg.gap}%。</p>
      ${metrics([['一手含费成本',money(r.one.basis)],['一手计划损失',money(r.one.planLoss)],['一手压力损失',money(r.one.stressLoss)],['情景上限',r.max+' 股']])}
      <p>${r.max?`按上限含费占用 ${money(r.cost)} 元，压力损失 ${money(r.loss)} 元。`:'当前假设下容纳不了一手。'}再加一手将触及以下限制。${esc(r.next)}。</p>
      <p class="note"><a href="#overview">概览里可调整假设</a>。下方草稿单独保存。</p>${account()}</div>`;
  };

  function render() {
    let batch;
    try { batch = d.batchRisk(cfg); }
    catch (e) { cfg = defaults; batch = d.batchRisk(cfg); }
    const {rows,cap,cash,basket} = batch;
    const over = count(c=>rows.get(c)?.one.stressLoss>cap);
    const fits = count(c=>rows.get(c)?.max>=100);
    const checks = feed.complete || candidates.length ? `${rows.size} / ${candidates.length}` : '未核';
    const width = k=>b.n ? fmt(100*b[k]/b.n,1)+'%' : '—';
    const sources = key => [...new Set(candidates.map(c=>feed[key][c]?.source).filter(Boolean))].map(esc).join('、') || '未核';
    const notices = count(c=>!!feed.news[c]);
    const reports = count(c=>!!feed.reports[c]);
    const values = count(c=>feed.values[c]?.pe!=null && feed.values[c]?.pb!=null);
    const ready = feed.complete && rows.size===candidates.length && reports===rows.size && notices===rows.size && values===rows.size && !!feed.updated;
    const coverage = n => feed.updated ? `${n} 只` : '待补';
    const due = d.dueCount();
    const detail = c => {
      const r=rows.get(c), q=stocks[c];
      if (!r) return `<tr data-state="missing"><th scope="row" class="name">${esc(c)}</th><td colspan="6">缺当日有效收盘，未计算</td></tr>`;
      const {one,max,cost,loss,next}=r;
      return `<tr data-state="${one.stressLoss>cap?'over':max>=100?'fit':'other'}"><th scope="row" class="name"><button type="button" class="link" data-row="${c}" aria-controls="calc-${c}" aria-expanded="false">${esc(q.name)}<small>${c.slice(2)}</small></button></th>
        <td${one.stressLoss>cap?' class="over-cap"':''}>${money(one.stressLoss)}${one.stressLoss>cap?' 超限':''}</td><td>${fmt(max,0)}</td>
        <td>${percent(q.r20)}</td><td>${amount(flow(c))}</td><td>${valuation(feed.values[c])}</td>
        <td><a href="#company/${c}">${newsCount(c)}</a></td></tr>
        <tr id="calc-${c}" hidden><td colspan="7" class="calc-cell"><b>${c.slice(2)} · ${esc(q.lists)}</b>　收盘 ${fmt(q.close)} 元，100 股含费 ${money(one.basis)} 元。<br>
        <span class="compact-facts">20 日 ${percent(q.r20)} · 主力 ${amount(flow(c))} · PE / PB ${valuation(feed.values[c])} · 七日公告 ${newsCount(c)}</span>
        计划价 ${money(one.plan)} 元，损失 ${money(one.planLoss)} 元；压力价 ${money(one.stress)} 元，损失 ${money(one.stressLoss)} 元。<br>
        ${max ? `上限 ${max} 股，占用 ${money(cost)} 元，压力损失 ${money(loss)} 元。` : ''}多一手：${esc(next)}。<br>${esc(d.flows[c]?.summary || '资金未核')}<br>
        <a href="#overview/${c}">走势与同行</a>　<a href="#company/${c}">财报、估值与公告</a>　<a href="#risk/${c}">单独试算</a></td></tr>`;
    };
    root.innerHTML = `${d.simSummary()}<h2>四榜风险检查 <small>${ready?'风险、财报、估值和公告已核对':'部分资料待核'}${feed.complete?'':' · 名单完整性未核'}</small></h2>
      <div class="risk-filters" role="group" aria-label="筛选候选">${[['all','已算 / 候选',checks],['over','一手超限',rows.size?over+' 只':'—'],['fit','可容纳一手',rows.size?fits+' 只':'—']].map(([k,label,v])=>`<button type="button" data-risk="${k}" aria-pressed="${k==='all'}">${label}<b>${v}</b></button>`).join('')}</div>
      <details><summary>假设情景 · ${fmt(cfg.cash,Number.isInteger(cfg.cash)?0:2)} 元 · 上限 ${fmt(cfg.cap)} 元 · 跌 ${cfg.fall}% / ${cfg.gap}%</summary>
      <form id="batch-form"><div class="fields">${Object.entries({cash:'可用资金（元）',cap:'单股压力上限（元）',fall:'计划跌幅（%）',gap:'压力跌幅（%）'}).map(([k,label])=>`<label>${label}<input type="number" step="0.01" min="0.01" ${['fall','gap'].includes(k)?'max="100"':''} value="${esc(cfg[k])}" name="${k}" required></label>`).join('')}</div>
      <button class="more pri" type="submit">保存并重算全部</button><span role="status"></span></form>
      <p>按收盘价各自独立从空仓试算，不可把股数上限相加。每手 100 股，佣金万 2.5、最低 5 元，过户费十万分之一，卖出印花税万 5。压力情景不代表最大可能损失。</p>
      ${basket?`<p>明日页前八各一手：含费 ${money(basket.cost)} 元，占资金 ${percent(100*basket.cost/cash)}${basket.cost>cash?'（超过可用资金）':''}。计划损失 ${money(basket.plan)} 元，压力损失 ${money(basket.stress)} 元。</p>`:''}</details>
      ${account()}${due?`<p><a href="#plans">${due} 条研究记录到期复核</a></p>`:''}
      <details><summary>市场与数据来源${ready?'':' · 有待核项'}</summary>
      <p>财报 ${coverage(reports)}，估值 ${coverage(values)}，公告 ${coverage(notices)}，资金 ${feed.flow ? count(c=>flow(c)!=null)+' 只':'未核'}</p>
      <p class="market-width">连续 61 日样本 ${fmt(b.n,0)} 只　站上 20 日线 <b>${width('above20')}</b>　站上 60 日线 <b>${width('above60')}</b>　60 日收盘新高 ${b.n?b.high60+' 只':'—'}　<a href="发现.html">市场与行业</a></p>
      <p>${d.day} 行情 ${esc(feed.quote || '未核')} · 资金 ${esc(feed.flow || '未核')}。行情东财优先、腾讯备用，资金东财优先、新浪备用。异源不累计。</p>
      <p>${feed.updated?'补数时间 '+esc(feed.updated.replace('T',' ')):'当日补数未到'}。财报 ${sources('reports')}（新浪 → 东财），近七日公告 ${sources('news')}（巨潮 → 东财）。PE / PB 腾讯优先，缺项按财报估算，标 *。未取到的值显示 — 或未核。</p>
      <p>${d.allocation.funds.map(f=>`${esc(f.name)} 截至 ${f.rows.at(-1)[0]}${f.rows.at(-1)[0]!==d.day?'（待更新）':''} · ${esc(f.latestSource||'存档')}收盘，${esc(f.navSource||'存档')}净值 ${f.rows.at(-1)[2]??'未核'}，中证全收益 ${f.rows.at(-1)[3]??'未核'}`).join('<br>')}</p>
      ${feed.failures?.length?`<p>本轮有 ${feed.failures.length} 项请求异常，已用可用备源或同日存档。${esc(feed.failures.slice(0,3).join('、'))}</p>`:''}
      <p><a href="#study">方法验证</a> 截至 ${esc(d.study.end || '未核')}。${d.errors.map(esc).join(' ')}</p></details>
      <h3>候选明细 <small id="risk-count" role="status">点名称查看计算和公告</small></h3>
      ${rows.size?table('四榜候选风险',['股票','一手压力损失','上限（股）','20 日涨跌','主力净额','PE / PB','七日公告'],candidates.map(detail)):'<p>暂无可计算的四榜候选。</p>'}`;
    const form = document.getElementById('batch-form');
    form.onsubmit = e => {
      e.preventDefault();
      const next = Object.fromEntries(Object.keys(defaults).map(k=>[k,form.elements.namedItem(k).valueAsNumber]));
      try { d.batchRisk(next); }
      catch (err) { form.querySelector('[role=status]').textContent = err.message; return; }
      if (d.save('batch',next)) { cfg=next; render(); }
    };
  }
  root.addEventListener('click', e=>{
    const filter = e.target.closest('[data-risk]');
    if (filter) {
      for (const item of root.querySelectorAll('[data-risk]')) item.setAttribute('aria-pressed',String(item===filter));
      let n = 0;
      for (const row of root.querySelectorAll('tr[data-state]')) {
        row.hidden = filter.dataset.risk !== 'all' && filter.dataset.risk !== row.dataset.state;
        if (!row.hidden) n++;
        const btn = row.querySelector('[data-row]');
        if (btn) row.nextElementSibling.hidden = row.hidden || btn.getAttribute('aria-expanded') !== 'true';
      }
      document.getElementById('risk-count').textContent = n ? `显示 ${n} 只 · 点名称看详情` : '没有符合条件的候选';
      return;
    }
    const button = e.target.closest('[data-row]');
    if (!button) return;
    const row = document.getElementById(button.getAttribute('aria-controls'));
    row.hidden = !row.hidden;
    button.setAttribute('aria-expanded',String(!row.hidden));
  });
  document.addEventListener('desk:view',()=>{ if (!root.hidden) render(); });
})();
