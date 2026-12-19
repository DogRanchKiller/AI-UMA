(() => {
  'use strict';
  const d = window.desk, {esc, stocks, breadth:b, insights:reports} = d;
  const brief = document.getElementById('desk-brief'), root = document.getElementById('insights');
  if (d.world) {
    const w=d.world;
    reports.world = {label:'海外市场',title:'海外收盘与沪深 300',summary:w.summary,
      tables:w.rows.map(r=>({title:r.title,note:r.take,columns:['海外市场分组与随后沪深 300 表现'],rows:r.detail.split('；').map(s=>[s])})),
      gaps:w.gaps,notes:w.sources};
  }
  const topics = Object.keys(reports);
  const href = (key,code='') => `#insights/${code}/${key}`;
  const display = v => v == null || v === '' ? '—' : esc(v);
  const metrics = pairs => `<div class="metrics">${pairs.map(([k,v])=>`<div><span>${esc(k)}</span><b>${display(v)}</b></div>`).join('')}</div>`;
  const stockLink = code => `<a href="#overview/${code}">${esc(stocks[code].name)} ${code.slice(2)}</a>`;
  const route = (key,code) => `<a href="${href(key,code)}">${esc(reports[key].label)}</a>`;

  function overview() {
    const account = d.account(), due = d.dueCount();
    const holdings = new Set(account?.positions.map(p=>p.code));
    const focus = [...new Set([...holdings,...d.tracked()])];
    const coverage = focus.filter(c=>d.feed.news[c]);
    const notices = coverage.filter(c=>d.feed.news[c].rows.some(r=>r.day===d.day));
    const issues = topics.filter(k=>reports[k].unavailable);
    const width = v => b.n && v!=null ? (v*100/b.n).toFixed(1)+'%' : null;
    const fmt = x => x==null?'待核':x.toLocaleString('zh-CN',{minimumFractionDigits:2,maximumFractionDigits:2});
    const plan = d.simulation.plan;
    const watch = d.world?.rows.filter(r=>r.movement) || [];
    const stale = d.fallback || !d.nextSession || Date.now()>=Date.parse(d.nextSession+'T15:00:00+08:00');
    const checks = [...(stale ? [`个股收盘仅到 ${d.day}，等待更新`] : []),...d.ledgerIssues(),
      ...(due ? [`${due} 条计划已到复核日`] : []),...(focus.length>coverage.length ? [`${focus.length-coverage.length} 只持仓或关注股缺公告记录`] : [])];
    brief.innerHTML = `<div class="brief-heading"><h2>短期盘面 · ${esc(reports.market.title)}</h2><a href="${href('market')}">市场依据</a></div>
      <div class="brief-width">${[['站上 20 日线',b.above20],['站上 60 日线',b.above60]].map(([label,n])=>
        `<div><span>${label}</span><b>${display(width(n))}</b>${b.n && n!=null?`<meter min="0" max="${b.n}" value="${n}" aria-label="${label}"></meter>`:''}</div>`).join('')}
        <div><span>60 日新高 / 新低</span><b>${display(b.high60)} / ${display(b.low60)}</b><small>连续样本 ${display(b.n)} 只</small></div></div>
      <div class="brief-row"><b>决策前核对</b><span>${checks.length ? esc(checks.join('。')) : '已核到账本和收盘，继续核对委托、保护价和研究依据'}。</span><a href="AI研究.html">主动选股</a></div>
      ${d.supplement ? `<div class="brief-row"><b>补取行情</b><span>${esc(d.supplement.day)} · ${Object.keys(d.supplement.prices).length} 只主板股票，${esc(d.supplement.source)}。仅作估值对照。</span><a href="个股分析.html">查收盘价</a></div>`:''}
      ${d.supplement?.recap ? `<div class="brief-row"><b>${esc(d.supplement.day.slice(5))} 事后复盘</b><span>四榜与昨日涨停去向　<a href="AI研究.html#${esc(d.supplement.day)}">逐股研究</a></span><a href="${esc(d.supplement.recap)}">查看四榜</a></div>`:''}
      ${d.world ? `<div class="brief-row"><b>海外市场</b><span>${esc(d.world.summary)} ${watch.length ? `可比指数 ${watch.filter(r=>r.movement==='up').length} 涨、${watch.filter(r=>r.movement==='down').length} 跌。` : ''}</span><a href="${href('world')}">查看海外行情</a></div>` : ''}
      <div class="brief-row"><b>我的账户</b><span>${d.ledgerError?'流水待核':d.ledgerConflicts().length?'总资产与现金待核，请核对账本':account?`总资产 ${fmt(account.equity)} 元 · 账面现金 ${fmt(account.cash)} 元 · ${holdings.size} 只持仓`:'当前浏览器暂无入金记录，可查看假设示例'}</span><a href="#journal">成交归因</a></div>
      ${d.portfolioReview(focus)}
      <div class="brief-row"><b>重点变化</b><span>${focus.length ? `持仓与关注 ${focus.length} 只，今日公告 ${notices.length} 只，公告待核 ${focus.length-coverage.length} 只`:'搜索股票加入关注，跟踪每日涨跌与公告'}${due?` · ${due} 条研究到期`:''}</span><a href="#plans">研究记录</a></div>
      ${focus.length ? `<details class="brief-watch"><summary>逐只查看变化</summary>${focus.map(c=>{
        const q=stocks[c], news=d.feed.news[c];
        if (!q) return `<p>${esc(c)} · 当日行情待核</p>`;
        return `<div>${stockLink(c)}　${holdings.has(c)?'账本持仓':d.holdings[c]?'持仓标记':'关注'}　${q.pct==null?'涨跌待核':q.pct.toFixed(2)+'%'}　${route('trend',c)}
          <p class="note">${display(reports.trend.byCode?.[c]?.title)} · ${news?news.rows.filter(r=>r.day===d.day).map(r=>esc(r.title)).join('、')||'当日未见新公告':'公告待核'}</p></div>`;
      }).join('')}</details>`:''}
      <div class="brief-row"><b>数据核对</b><span>${esc(reports.flow.title)} · ${d.feed.updated?'资料已更新':'资料待补'}${d.fallback?' · 行情已回退':''}${issues.length?' · '+issues.map(k=>esc(reports[k].label)).join('、')+'待核':''}</span><a class="local" href="自动运行.html">运行记录</a></div>
      <div class="brief-row"><b>综合研究</b><div class="brief-links">${topics.slice(1).filter(k=>k!=='world').map(k=>route(k)).join('')}</div></div>
      <div class="brief-row"><b>模拟跟踪</b><span>D1 · ${esc(plan.target||'日期待核')} · ${d.simulation.fills} 笔历史成交</span><a href="模拟.html">A1 与 A2</a></div>`;
  }

  function cell(value) {
    if (typeof value==='string' && /^(sh|sz)\d{6}$/.test(value) && stocks[value]) {
      const key=location.hash.split('/')[2];
      return reports[key]?.byCode?.[value] ? `<a href="${href(key,value)}">${value.slice(2)}</a>` : stockLink(value);
    }
    return display(value);
  }

  function reportBody(report) {
    const table = (t,i) => `<details${i===0?' open':''}><summary>${esc(t.title)}</summary>
      ${t.note?`<p class="note">${esc(t.note)}</p>`:''}
      ${t.rows.length ? `<div class="tbl" tabindex="0" role="region" aria-label="${esc(t.title)}"><table><thead><tr>${t.columns.map(h=>`<th scope="col">${esc(h)}</th>`).join('')}</tr></thead>
        <tbody>${t.rows.map(row=>`<tr>${row.map(v=>`<td${String(v??'').length>16?' class="prose"':''}>${cell(v)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`:'<p class="note">本期没有可展示的样本。</p>'}</details>`;
    return `<h2>${esc(report.title)}</h2><p>${esc(report.summary)}</p>${report.metrics?.length?metrics(report.metrics):''}
      ${(report.gaps||[]).map(gap=>`<p>${esc(gap)}</p>`).join('')}
      ${(report.tables||[]).map(table).join('')}${(report.notes||[]).map(note=>`<p class="note">${esc(note)}</p>`).join('')}`;
  }

  function research() {
    const [,target,topic] = location.hash.split('/');
    const key = topics.includes(topic)?topic:'market', report = reports[key];
    const code = target && Object.hasOwn(stocks,target) ? target : '';
    const detail = code && report.byCode?.[code];
    const firms = key==='fundamentals' ? Object.keys(d.company.companies||{}) : [];
    const candidates = [...new Set([...firms,...d.tracked(), ...d.top, ...d.candidates, ...Object.keys(report.byCode||{})])]
      .filter(c=>stocks[c] && report.byCode?.[c]).slice(0,5);
    root.innerHTML = `<nav class="lens-nav" aria-label="研究方向">${topics.map(k=>`<a href="${href(k,code)}"${k===key?' aria-current="page"':''}>${esc(reports[k].label)}</a>`).join('')}</nav>
      ${code?`<div class="lens-context">${stockLink(code)}<a href="${href(key)}">查看全体</a><a href="#risk/${code}">试算仓位</a></div>`:''}
      ${report.byCode && !detail?`<div class="lens-examples"><p class="note">${code?'该股本期缺少独立结果，下方显示整体研究。':'在页顶搜股票查看个股，或选择已有样本。'}</p>${candidates.map(c=>`<a href="${href(key,c)}">${esc(stocks[c].name)}</a>`).join('')}</div>`:''}
      ${!report.byCode && code?'<p class="note">此项按整体样本统计。</p>':''}
      ${reportBody(detail||report)}
      <div class="brief-links"><a href="#overview">返回概览</a><a href="#lab">模型研究</a><a href="#study">方法验证</a><a href="#allocation">指数配置</a></div>`;
  }

  document.addEventListener('desk:view', e=>{
    if (e.detail==='overview' && !brief.hidden) overview();
    if (e.detail==='insights') research();
  });
})();
