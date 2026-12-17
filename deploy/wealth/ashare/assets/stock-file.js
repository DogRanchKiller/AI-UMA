// 一次对照两只股票，换股或刷新时清空对照，不改变自选和分组中位数。
function stockFile(data, selected, local, {esc, num, pct, money, loadDetail}) {
  const {day, stocks, timeline:t, sources} = data;
  const root = document.getElementById('stock-file');
  const form = root.querySelector('form'), field = form.querySelector('input');
  const result = root.querySelector('[role=status]'), body = root.querySelector('.file-body');
  const hit = value => value == null ? '待核' : value ? '符合' : '不符合';
  const label = row => row ? `${row.day} ${row.label}` : '档内未见';
  const name = c => `${stocks[c].name} ${c.slice(2)}`;
  const rec = c => local?.rows[c];

  function review(r) {
    if (!r.plan) return `<p>${esc(label(r))} · ${r.published ? '有发布记录' : '发布待核'}，原预案待核。</p>`;
    const head = `<p><strong>${esc(label(r))} → ${r.target}</strong> · ${esc(r.reason)}</p><p>${esc(planReview.describe(r.plan))}</p>`;
    if (r.target > day) return head + '<p>下一交易日待核验。</p>';
    let invalid = false;
    const lines = [['auction','竞价'],['am','上午'],['pm','下午'],['close','收盘']].map(([key,title]) => {
      const q = r.quote[key];
      let [state, text] = planReview.check(r.plan,r.quote,q,key,r.mood);
      if (invalid && state !== '失效') {
        state = '失效';
        text = '此前已触及放弃条件；' + (q ? '本档 '+num(q.price ?? q.close)+' 元' : '本档缺失');
      }
      invalid = state === '失效';
      const stamp = key === 'auction' && q && state !== '数据不足' ? ` ${pct(q.pct)}` : q?.n ? ` ${q.n}/121 档` : '';
      const low = key === 'close' && r.plan.trigger === 'dip' && q?.preclose === r.quote.pre && q?.low > 0 ? `，全天最低 ${num(q.low)}` : '';
      return `<p>${title}${stamp} · ${state} · ${esc(text+low)}</p>`;
    });
    return head + lines.join('');
  }

  function history(c) {
    const q = stocks[c], rows = t.rows[c] || [], first = t.first[c] || {}, e = q.earnings, v = q.valuation;
    const old = rows.filter(r => r.day < day).reverse(), latest = rows.at(-1);
    const trend = `收盘 ${num(q.close)}，20 日线 ${num(q.ma20)}，60 日线 ${num(q.ma60)}；20 日相对同行 ${pct(q.peer20,' 个百分点')}`;
    const value = e && !e.stale ? `${e.period} ${e.source}${e.label} ${money(e.profit)}，同比 ${pct(e.yoy)}，${e.published} 披露` : '近期利润待核';
    const item = rec(c), edge = local && rec(local.top.at(-1));
    const reason = item ? `<p>明日复算 · 通过 ${item.passed} 项，风险 ${item.risk} 项，缺 ${item.missing.length} 项，净额占成交额 ${pct(item.ratio == null ? null : item.ratio*100)}。</p>
      ${item.failed.length ? `<p>未达标：${esc(item.failed.join('；'))}。</p>` : ''}
      ${item.missing.length ? `<p>缺数：${esc(item.missing.join('、'))}。</p>` : ''}
      ${edge && !local.top.includes(c) ? `<p>入选末位通过 ${edge.passed} 项，风险 ${edge.risk} 项，缺 ${edge.missing.length} 项，净额占比 ${pct(edge.ratio == null ? null : edge.ratio*100)}。</p>` : ''}` : '';
    return `<div class="file-history"><h3>${esc(name(c))}</h3>
      ${latest?.day === day ? review(latest) : '<p>当日没有可核对的四榜预案。</p>'}
      ${old.length ? review(old[0]) : '<p>此前档内未见四榜记录。</p>'}
      ${old.length > 1 ? `<details><summary>更早的四榜记录 · ${old.length-1} 日</summary>${old.slice(1).map(review).join('')}</details>` : ''}
      <p>趋势 · ${esc(trend)}。</p><p>盈利与估值 · ${esc(value)}；${esc(v.peSource || '')} PE ${num(v.pe)}。</p>
      <p>${t.briefs ? `此前简报有 ${t.briefs} 日可核，按各日末版，最早见于：趋势 ${first.trend || '未见'}，盈利与估值 ${first.value || '未见'}。` : '缺少此前简报，无法确认趋势和盈利估值条件最早何时符合。'}</p>
      ${reason}</div>`;
  }

  function research(codes) {
    const cover = data.coverage, panels = codes.map(c => stockResearch(stocks,c,t.due));
    const fmt = (v,unit) => v == null ? '—' : unit === 'multiple' ? `${num(v)} 倍` : pct(v);
    const cells = panels[0].map(({title},i) => `<tr><th scope="row">${title}</th>${panels.map(panel => {
      const {value,mid,n,unit} = panel[i];
      return `<td>${fmt(value,unit)} <small>${n ? `${fmt(mid,unit)} · ${n} 家` : '同行待核'}</small></td>`;
    }).join('')}</tr>`).join('');
    const notes = codes.map(c => {
      const q = stocks[c], a = q.quality, e = q.earnings, v = q.valuation;
      const issues = [];
      if (q.screens[0] == null) issues.push('趋势条件缺数');
      else {
        if (q.close <= q.ma20) issues.push('收盘未站上 20 日线');
        if (q.ma20 <= q.ma60) issues.push('20 日线未高于 60 日线');
        if (q.peer20 <= 0) issues.push('20 日未跑赢同行');
      }
      if (v.pe == null) issues.push('缺简报 PE，盈利估值待核');
      else if (v.pe <= 0) issues.push(`简报 PE ${num(v.pe)} 倍，不作正倍数比较`);
      if (a?.eps_ttm != null && a.eps_ttm <= 0) issues.push('滚动每股收益非正，不估 PE');
      if (!e || e.stale) issues.push('近期利润待核');
      else {
        if (e.profit < 0) issues.push('报告期亏损');
        if (e.profit > 0 && e.ocf < 0) issues.push('盈利但经营现金净流出');
        if (e.profit > 0 && e.core < 0) issues.push('归母盈利但扣非亏损');
        if (e.yoy < 0) issues.push('利润同比下降');
        if (e.consolidated?.profit * e.profit < 0) issues.push('归母与合并净利润异号');
      }
      const basis = a ? `${a.period}，${a.published} 披露，滚动每股收益 ${a.eps_ttm == null ? '待核' : a.eps_ttm.toFixed(4)+' 元'}` : '近 185 天内的报告期待核';
      return `<p><strong>${esc(q.name)}</strong> · ${esc(q.industry || '行业待核')} · 简报 PE 来源：${esc(v.peSource || '待核')}。存档：${esc(basis)}。${esc(issues.join('；'))}${issues.length ? '。' : ''}</p>`;
    }).join('');
    const group = g => !g.total ? '无入选' : `${g.n ? pct(g.mid) : '待核'}（${g.n}/${g.total}）`;
    const due = t.due.map(r => `<p>${r.days} 日${r.start ? ' · '+r.start : ''}：${r.issue || `首版 ${r.recorded.replace('T',' ')}，趋势 ${group(r.trend)}，盈利估值 ${group(r.value)}，同期主板 ${group(r.market)}`}。</p>`).join('');
    return `<details id="stock-research" ${body.querySelector('#stock-research')?.open ? 'open' : ''}><summary>趋势波段与长期研究</summary>
      <p>上行为本股，下行为其他同行中位数与家数。涨跌看截至 ${day} 的前复权收盘。PE 只比同来源正倍数，存档指标只比同一报告期。</p>
      <table><thead><tr><th scope="col">指标</th>${codes.map(c=>`<th scope="col">${esc(stocks[c].name)}</th>`).join('')}</tr></thead><tbody>${cells}</tbody></table>
      ${notes}<p>存档 PE 用收盘价除以 BaoStock 滚动每股收益。存档可能修订，无披露时刻按日终可见；累计 ROE 未年化。现金流与负债仅有小样本，缺项不代表没有风险。</p>
      <h3>估值覆盖</h3><p>主板 ${Object.keys(stocks).length} 只，利润与同比可核 ${cover.reported} 只。简报有 PE 的 ${cover.pe} 只中，${cover.listed} 只在四榜，样本偏向重点补数对象。盈利估值符合 ${cover.hit} 只。</p>
      <p>利润和同比均为正但缺简报 PE 的有 ${cover.gap} 只，其中 ${cover.gapEstimates} 只可按存档估算。主板共可估 ${cover.estimates} 只，独立列示，不补入简报。</p>
      <h3>今天到期的原版对照</h3><p>今日名单尚未到期。以下核对过去收盘至今天的涨跌中位数（有效 / 原数），不代表可成交收益。</p>${due}
      <p>首版须在当日 15:00 至次交易日 09:15 前留档。对照取起点主板，缺连续行情或期末不在有效范围的只计入原数，结果可能有幸存偏差。</p></details>`;
  }

  function draw(other) {
    const codes = other ? [selected,other] : [selected];
    const rows = [
      ['当日四榜', (q,c) => t.rows[c]?.at(-1)?.day === day ? t.rows[c].at(-1).label : q.lists ?? '待核'],
      ['最早名单', (q,c) => label(t.rows[c]?.[0])],
      ['发布留档', (q,c) => label(t.rows[c]?.find(r=>r.published))],
      ['趋势', q => hit(q.screens[0])], ['盈利估值', q => hit(q.screens[1])],
      ['全天净额', q => money(q.nets.at(-1))],
      ['资金分段', q => q.splitIssue ? '待核：'+q.splitIssue : `上午 ${money(q.am)}，下午 ${money(q.pm)}${q.am*q.pm<0?'（异号）':''}`]
    ];
    if (local !== undefined) rows.push(['明日候选', (q,c) => !local ? '原档或复算待核' : !rec(c) ? '未列入复算' :
      `${local.top.includes(c) ? '入选' : '未入选'} · 复算第 ${rec(c).rank}`]);
    const cells = rows.map(([key,read]) => `<tr><th scope="row">${key}</th>${codes.map(c=>`<td>${esc(read(stocks[c],c) || '榜外')}</td>`).join('')}</tr>`).join('');
    body.innerHTML = `<table><thead><tr><th scope="col">${day.slice(5)}</th>${codes.map(c=>`<th scope="col">${esc(name(c))}</th>`).join('')}</tr></thead><tbody>${cells}</tbody></table>
      <p>${esc(sources.at(-1) || '来源待核')}个股净额。${sources.at(-1)==='新浪'?'新浪不拼接三日净额。':''}分段待核时只看有效的全天值。</p>
      <p>趋势看收盘价高于 20 日线、20 日线高于 60 日线且跑赢同行；盈利、同比和 PE 均为正才符合盈利与估值条件，不能据此认定低估。</p>
      ${research(codes)}
      ${local ? `<p>明日候选另按四榜逐项核对。${esc(local.made)} 原档 ${local.top.length} 只，复算 ${Object.keys(local.rows).length} 只。先比通过数，再比风险、缺项、净额占比、封单额及代码。</p>` : ''}
      <div class="file-grid">${codes.map(history).join('')}</div>
      <p>四榜从 ${t.start} 至 ${day} 共 ${t.days} 个交易日，${t.gaps.length ? `缺档或不全：${t.gaps.join('、')}` : '均有完整名单'}。最早名单只看现存记录；发布留档取其中最早带发布标记的一天，不能证明事前时刻。采样有间隔，触价不代表成交。</p>`;
  }
  const clear = form.querySelector('[type=button]');
  function reset() {
    result.textContent = '';
    if (!clear.hidden) draw();
    clear.hidden = true;
  }
  field.oninput = reset;
  clear.onclick = () => { field.value = ''; reset(); field.focus(); };
  form.onsubmit = async event => {
    event.preventDefault();
    reset();
    const term = field.value.trim().toLowerCase();
    const matches = Object.keys(stocks).filter(c => c===term || c.slice(2)===term || stocks[c].name.toLowerCase()===term);
    if (matches.length !== 1 || matches[0]===selected) {
      result.textContent = matches[0]===selected ? '请选择另一只股票。' : '未找到唯一匹配，请输入完整名称或六位代码。';
      return;
    }
    const other = matches[0];
    clear.hidden = false;
    if (data.detailTags) {
      const pending = document.createElement('span');
      pending.textContent = `正在加载${stocks[other].name}的对比资料…`;
      result.replaceChildren(pending);
      if (!await loadDetail(other, pending, () => form.requestSubmit())) return;
    }
    result.textContent = `${stocks[selected].name} 与 ${stocks[other].name} · 同日对比`;
    draw(other);
  };
  draw();
}
