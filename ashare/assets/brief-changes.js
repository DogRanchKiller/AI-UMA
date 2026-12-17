
// 个人标记只在设备里合并。折叠时不创建股票和行业明细。
const briefChanges = (() => {
  let last, marks;
  const titles = {short:'短线', pull:'回调突破', trend:'趋势', value:'价值'};
  const group = keys => keys?.map(k => titles[k]).join('、') || '未列';
  const money = n => Number.isFinite(n) ? (n < 0 ? '−' : '') + wan(Math.abs(n)) : '待核';
  const stock = (code, text) => `<a data-stock="${esc(code)}" href="${CFG.online ? '#v=个股分析' : '个股分析.html#'+esc(code)}">${esc(text)}</a>`;
  const panel = (key, title, note) => `<details data-section="${key}"><summary>${title}</summary><p>${note}</p><div></div></details>`;

  function sector(name, data) {
    const r = data.rows[name], ranks = r.history;
    const path = n => `近 ${n} 日${ranks.length < n ? `（仅 ${ranks.length} 日）` : ''} · ${ranks.slice(0,n).reverse().join(' → ')}`;
    const before = r.previous == null ? '上日待核' : p2(r.previous) + '%';
    return `<details><summary>${esc(name)}　${before} → ${p2(r.share)}%<small>上涨 ${r.up}/${r.n} 家 · 最大股占 ${p2(r.weight)}%</small></summary>` +
      `<p>涨跌中位数 ${pc(r.mid)}，剔除成交最大股后 ${r.rest == null ? '无其他可核同行' : pc(r.rest)}。</p>` +
      `<p>成交份额排名（从早到晚）<br>${path(5)}<br>${path(20)}</p>` +
      (r.changed ? '<p>分类来源或成分有变，轨迹在变动处中断。</p>' : '') + stock(r.top, `查看最大股 ${r.top.slice(2)}`) + '</details>';
  }

  return (b, tags, labels) => {
    const root = $('brief-changes'), d = b.changes;
    root.hidden = !d;
    if (!d) { last = null; return; }
    const marked = [...tags].filter(([c, tag]) => c && tag !== '四榜').map(([c]) => c);
    const key = JSON.stringify([...marked.map(c => [c, tags.get(c)]), tags.get('')]);
    if (last === d && marks === key) return;
    last = d; marks = key;
    const {current, before, previous, evidence, flags, industry, flow} = d;
    const today = Object.keys(current), codes = [...new Set([...today, ...Object.keys(before)])];
    const state = c => !previous ? '待核' : !current[c] ? (before[c] ? '未列' : '两日未列') : !before[c] ? '新列' :
      group(before[c]) === group(current[c]) ? '同组' : '换组';
    const selected = new Map(Object.values(b.groups).flatMap(gs => gs.flatMap(g => g.rows.map(r => [r.code,r.name]))));
    const reasons = new Map(b.valueReview?.changes.map(r => [r.code,r.reason]));
    const lists = new Map();
    for (const k of ['short','pull']) for (const g of b.groups[k]) for (const r of g.rows) {
      const why = r.basis.map(x => x.list === 'ladder' ? `${x.boards} 连板` : labels[x.list]);
      lists.set(r.code, [...(lists.get(r.code) || []), ...why]);
    }
    const opposite = c => ['上午进下午出','上午出下午进'].includes(flow.labels[c]);
    const priority = c => (tags.get(c) === '持仓' ? 8 : marked.includes(c) ? 4 : 0) + (flags[c] ? 2 : 0) + Number(opposite(c));
    const order = (a,z) => priority(z) - priority(a) || a.localeCompare(z);
    const changed = codes.filter(c => state(c) !== '同组'), events = codes.filter(c => flags[c] || opposite(c) || reasons.has(c));
    const count = label => codes.filter(c => state(c) === label).length;
    const names = previous ? `新列 ${count('新列')} · 换组 ${count('换组')} · 未列 ${count('未列')}` : '查看当日名单';
    const narrow = industry?.narrow || [], rise = industry?.rising || [];
    const detail = c => {
      const q = evidence[c], name = q?.name || selected.get(c) || '';
      const title = [marked.includes(c) && tags.get(c), name, c.slice(2), state(c)].filter(Boolean).join(' · ');
      const line = [...(flags[c] || []), opposite(c) && flow.labels[c], reasons.get(c)].filter(Boolean).join(' · ');
      const basis = (previous ? group(before[c]) + ' → ' : '') + group(current[c]);
      const quote = q ? `<p>1–3 日 · ${esc(lists.get(c)?.join('、') || '四榜未列')}，当日净额 ${money(q.net)}，${esc(flow.labels[c] || '早午待核')}。</p>` +
        `<p>5–20 日 · 近 5 日 ${pc(q.r5)}，成交量为前 5 日均量的 ${p2(q.vx)} 倍。收盘 ${p2(q.close)}，前低 ${p2(q.low)}，此前 20 日高点 ${p2(q.high)}。</p>` +
        `<p>20–60 日 · 近 20 日相对同行 ${p2(q.peer)} 个百分点，近 60 日 ${pc(q.r60)}。20 日线 ${p2(q.ma20)}，60 日线 ${p2(q.ma60)}。</p>` +
        `<p>${esc(q.period || '报告期待核')} · ${esc(q.label || '利润')} ${money(q.profit)}，经营现金流 ${money(q.cash)}。</p>` +
        `<p>近 7 日公告${q.news == null ? '未覆盖' : `收录 ${q.news} 条${q.checked ? '' : '，窗口待核'}`}。当日披露仅供盘后参考。</p>` : '';
      return `<details><summary>${esc(title)}<small>${esc(line || basis)}</small></summary>` +
        (line ? `<p>${esc(basis)}</p>` : '') + quote +
        (q || b.industries[c] ? stock(c,'查看个股依据、反证与 K 线') : '<p>同日个股资料待核</p>') + '</details>';
    };
    const rows = [panel('mine', `持仓与关注 · ${marked.length} 只`, esc(tags.get('') || '包括本机已选，仅在此设备匹配。')),
      panel('stocks', names, previous ? `与 ${esc(previous.slice(5))} 对照。多组按代码合并，未列可能因缺资料。次日收盘复核组别和前低。` :
        `${d.ready ? '上日' : '当日'}资料待核，暂停比较进出。`),
      panel('industry', `行业成交${rise.length ? ` · 份额升、上涨不足半数 ${narrow.length}/${rise.length}` : '与上涨家数'}`,
        industry ? `${esc(industry.source)} · ${industry.comparable ? `当日有效交易至少 10 只且可比的 ${industry.comparable} 个行业中，${rise.length} 个成交份额上升。` : '上日可比资料不足。'}份额按主板成交额计算，不能据此判断资金净流入。` : '同日行情或行业资料待核。'),
      panel('flow', flow.covered ? `早午资金反向 ${flow.out+flow.into}/${flow.covered} · 待核 ${flow.missing}` : '早午资金待核',
        flow.covered ? `${esc(flow.source)}四榜股次 · 上午进下午出 ${flow.out}，上午出下午进 ${flow.into}。下方按代码合并。` : esc(flow.issue || '暂无同源分时数据。'))];
    root.innerHTML = `<h2>每日变化<small>${esc(b.day.slice(5))} 收盘 · ${today.length} 只</small></h2><div class="panel">${rows.join('')}</div>`;
    for (const block of root.querySelectorAll('[data-section]')) block.ontoggle = () => {
      if (!block.open || block.dataset.loaded) return;
      block.dataset.loaded = '1';
      const section = block.dataset.section, body = block.lastElementChild;
      const all = Object.keys(industry?.rows || {});
      const choices = section === 'mine' ? [['本机',marked]] : section === 'industry' ?
        [...(rise.length ? [['上涨不足半数',narrow],['份额上升',rise]] : []),['全部行业',all]] :
        section === 'flow' ? [['方向相反',[...lists.keys()].filter(opposite)],['全部四榜',[...lists.keys()]]] :
        [...(previous ? [['组别变化',changed], ...['新列','换组','未列'].map(t => [t,codes.filter(c => state(c) === t)])] : []),
          ['事件与分歧',events],['当日全部',today]];
      body.innerHTML = (choices.length > 1 ? `<select aria-label="筛选${section === 'industry' ? '行业' : '股票'}">` +
        choices.map(([label,items],i) => `<option value="${i}">${label} · ${items.length}</option>`).join('') + '</select>' : '') + '<div class="change-items"></div>';
      const select = body.querySelector('select'), box = body.lastElementChild;
      const paint = () => {
        const items = choices[select?.selectedIndex || 0][1];
        box.innerHTML = (section === 'industry' ? items.map(k => sector(k,industry)) : [...items].sort(order).map(detail)).join('') || '<p>当前没有可列项目</p>';
        box.scrollTop = 0;
      };
      if (select) select.onchange = paint;
      paint();
    };
  };
})();
