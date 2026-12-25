
// 收盘依据只在换批或换方向时重排。盘中只更新数字，保留展开位置和焦点。
const briefView = (() => {
  const root = $('brief'), box = $('brief-groups'), more = $('brief-more');
  const labels = Object.fromEntries(LISTS), events = new Map(), bids = new Map();
  let kind = 'short', source, day, expanded = false, lastAlert = '', lastQuote = 0, lastBreadth = '';

  function basis(row) {
    const x = row.basis[0];
    if (kind === 'trend') return `收盘 ${p2(row.close)} ＞ 20 日线 ${p2(x.ma20)} ＞ 60 日线 ${p2(x.ma60)} · 近 20 日跑赢同行 ${p2(x.peer)} 个百分点`;
    if (kind === 'value') return `${esc(x.period)} ${esc(x.label || '净利润')} ${wan(x.profit)}，同比 ${pc(x.yoy)} · ${esc(x.published)} 披露 · 市盈率 ${p2(x.pe)} 倍（${esc(x.source || '来源待核')}）`;
    return row.basis.map(o => o.list === 'ladder' ? `连板 · ${o.boards} 板` : labels[o.list]).join('、') + ` · 收盘 ${p2(row.close)}`;
  }

  function groups(b) {
    const items = b.groups[kind], c = b.cover, n = items.reduce((a, g) => a + g.rows.length, 0);
    const rules = {short: '首板和连板', pull: '涨停后回调和放量突破', trend: '收盘高于 20 日线，20 日线高于 60 日线，近 20 日跑赢其他同行',
      value: '已披露利润为正、同比增长且市盈率为正。正市盈率不代表低估'};
    const missing = !c.total && ['trend','value'].includes(kind) || kind === 'short' && b.poolMissing;
    const coverage = kind === 'value' ? `市盈率覆盖 ${c.pe}/${c.total} 只，缺 ${c.total - c.pe} 只` :
      kind === 'trend' ? `可比 ${c.trend}/${c.total} 只` : '按入选数排列';
    $('brief-count').textContent = missing ? (kind === 'short' ? '涨停池缺失，短线名单待核' : '缺少同日个股资料，暂不能筛选') :
      `${items.length} 个行业 · ${n} 只　${coverage}`;
    $('brief-rule').textContent = `${rules[kind]}。${kind === 'value' ? `可核利润及同比 ${c.reports} 只，其中 ${c.both} 只有市盈率。` : ''}${b.fallback ? '行业含补充资料。' : ''}仅供观察，效果待验证。`;
    const audit = $('brief-value'), v = b.valueReview;
    audit.hidden = kind !== 'value' || !v || missing;
    if (!audit.hidden) {
      const origin = v.quoted === c.pe ? '腾讯市盈率' : '筛选用市盈率';
      $('brief-count').textContent = `${items.length} 个行业 · ${n} 只　${origin} ${c.pe}/${c.total} 只`;
      const coverage = (v.quoted === c.pe ? '' : `其中腾讯报价 ${v.quoted} 只。`) +
        (v.extra ? `另有 ${v.extra} 只可在个股页查滚动估算。` : '暂无额外滚动估算。');
      audit.innerHTML = `<p class="note">${coverage}</p>` + (v.previous ?
        `<details><summary>较 ${esc(v.previous.slice(5))} 新列 ${v.added} 只，未列 ${v.removed} 只</summary>` +
        `<p class="note">两日均入选 ${v.retained} 只。全主板有同比的股票中，${v.switched} 只切换利润口径，其中 ${v.flips} 只同比反号。缺资料时无法判断条件是否改变。</p>` +
        v.changes.map(r => `<div class="brief-stock"><b>${esc(r.name)} <small>${esc(r.code.slice(2))}</small></b>` +
          `<span>${esc(r.state)}</span><p>${esc(r.reason)}</p></div>`).join('') + '</details>' :
        '<p class="note">上个交易日资料待核，暂不比较进出。</p>');
    }
    box.hidden = !items.length;
    box.innerHTML = items.map((g, i) => `<details${i >= 5 ? ' hidden' : ''}><summary><strong>${esc(g.industry)}</strong>` +
      `<span data-sector="${i}"></span><b>${g.rows.length} 只</b></summary>` + g.rows.map(r => {
        const href = CFG.online ? '#v=个股分析' : '个股分析.html#' + r.code;
        const name = `${esc(r.name)} <small>${esc(r.code.slice(2))}</small>`;
        return `<div class="brief-stock">${r.detail ? `<a href="${href}" data-stock="${esc(r.code)}">${name}</a>` : `<b>${name}</b>`}` +
          `<span data-quote="${esc(r.code)}"></span><p>${basis(r)}</p></div>`;
      }).join('') + '</details>').join('');
    more.hidden = items.length <= 5;
    expanded = false;
    toggleMore();
  }

  function toggleMore() {
    const items = source.groups[kind];
    for (const el of box.querySelectorAll('details:nth-child(n+6)')) el.hidden = !expanded;
    more.textContent = expanded ? '收起行业' : `查看全部 ${items.length} 个行业`;
    more.setAttribute('aria-expanded', String(expanded));
  }

  function priorities(b) {
    const tags = new Map(allRows().map(r => [r.code, '四榜']));
    try {
      const read = key => JSON.parse(localStorage.getItem(key) || '{}');
      const picks = read('ashare-picks:' + b.day)?.picks;
      if (Array.isArray(picks)) for (const c of picks) if (tags.has(c)) tags.set(c, '已选');
      for (const c of followCodes(read(FOLLOW_KEY))) tags.set(c, '关注');
      for (const c of Object.keys(read(ADV_KEY))) if (followCode(c)) tags.set(c, '持仓');
    } catch { tags.set('', '本设备的关注或持仓读取不完整'); }
    return tags;
  }

  function changes(b, now, active, live, tags) {
    const p = S.pools, f = S.flow, q = S.quotes, time = Date.now();
    const add = (code, what, at, name) => {
      const key = code + what;
      if (!events.has(key)) events.set(key, {code, what, at, name});
    };
    if (b.target === day && q.day === day && q.at <= time && !q.error && lastQuote !== q.at) {
      lastQuote = q.at;
      for (const r of allRows()) {
        const x = q.data?.get(r.code);
        if (q.duplicate?.has(r.code)) continue;
        if (q.excluded?.has(r.code)) add(r.code, '名称已不符合观察范围', q.at, r.name);
        else if (x?.suspended && x.ts <= q.at && bj(x.ts).day === day) add(r.code, '停牌，暂停对照', q.at, r.name);
      }
      for (const [code, x] of live) {
        const {prev} = bookSnapshot(code);
        if (!prev || !tags.has(code)) continue;
        const old = state(prev), next = state(x);
        if (old === 'unk' || next === 'unk' || old === next) continue;
        if (next === 'dt') add(code, '跌停', x.ts, x.name);
        else if (old === 'zt') add(code, '炸板', x.ts, x.name);
        else if (next === 'zt') add(code, old === 'zb' ? '回封' : '封住涨停', x.ts, x.name);
      }
      for (const r of allRows()) {
        const x = live.get(r.code), t = x && r.trigger && trigNow(r.trigger, x);
        if (t && ((x.open > 0 && cents(x.open) < t.price) || (x.low > 0 && cents(x.low) <= t.cut)))
          add(r.code, '已到昨晚的观察条件', x.ts, r.name);
      }
    }
    for (const e of S.watch?.events?.values() || []) {
      if (active && bj(e.at).day === day && ['跌破昨低','尾盘急跌'].includes(e.kind)) add(e.code, e.kind, e.at, e.name);
    }
    if (active && p.day === day && !p.error && p.data && p.at <= time && time - p.at < 3 * MIN) {
      for (const [pool, what] of [['dt','跌停'], ['zb','炸板']]) {
        for (const x of p.data[pool]) if (tags.has(x.code)) add(x.code, what, p.at, x.name);
      }
      // 同一行业表、两次独立快照，只有涨停家数的唯一领先行业发生更替才提示。
      const before = base('pools');
      if (before && bookSession(before.at) === bookSession(p.at)) {
        const leader = codes => {
          const counts = new Map();
          for (const code of codes) {
            const name = b.industries[code];
            if (!name) return '';
            counts.set(name, (counts.get(name) || 0) + 1);
          }
          const [a, z] = [...counts].sort((a, b) => b[1] - a[1]);
          return a && a[1] > (z?.[1] || 1) ? a[0] : '';
        };
        const old = leader(before.snap.zt), next = leader(p.data.zt.map(x => x.code));
        if (old && next && old !== next) add('', `涨停家数领先行业由${old}变为${next}`, p.at, '');
      }
    }
    if (active && !f.error && f.day === day && f.rows.length && f.at <= time && time - f.at < 3 * MIN) {
      const rows = [{main:0, hm:'09:30'}, ...f.rows], end = rows.at(-1), leg = lastLeg(rows);
      const at = Date.parse(day + 'T' + end.hm + ':00+08:00');
      if (leg.start && at <= time && time - at < 4 * MIN)
        add('', `主板主力资金自 ${rows[leg.start].hm} 转为净${way(leg.dir)}`, at, '');
    }
    const notices = [];
    if (tags.has('')) notices.push(tags.get(''));
    if (!b.target) notices.push('下一交易日待核，暂不对照实时行情。');
    else if (day > b.target || (day === b.target && now.min >= 990)) notices.push('收盘名单未更新，以下只供回看。请重新打开最新版。');
    else if (sentLate()) notices.push(sentLate());
    if (active) for (const k of srcKeys()) {
      if (S[k].fails >= 2) notices.push(`${SOURCES[k][0]}连续取数失败，相关变化暂不能核对`);
    }
    const rank = c => ({持仓:0, 关注:1, 已选:2, 四榜:4})[tags.get(c)] ?? 3;
    for (const [code, tag] of [...tags].sort(([a], [b]) => rank(a) - rank(b))) {
      const r = b.risks[code];
      if (r && rank(code) < 2 && day <= b.target) notices.push(`${b.day.slice(5)} ${tag} · ${r[0]} 收盘 ${p2(r[1])}，低于前低 ${p2(r[2])}`);
    }
    for (const e of [...events.values()].sort((a, b) => rank(a.code) - rank(b.code) || b.at - a.at)) {
      if (!e.code || tags.has(e.code)) notices.push(`${hm(e.at)} ${e.code ? tags.get(e.code) + ' · ' + e.name + ' ' : ''}${e.what}`);
    }
    const html = notices.map(n => `<p>${esc(n)}</p>`);
    const text = html.slice(0, 2).join('') + (html.length > 2 ? `<details><summary>另有 ${html.length - 2} 条重要变化</summary>${html.slice(2).join('')}</details>` : '');
    if (text !== lastAlert) {
      const el = $('brief-alert'), open = el.querySelector('details')?.open;
      el.innerHTML = text;
      if (open && el.querySelector('details')) el.querySelector('details').open = true;
      lastAlert = text;
    }
  }

  function render() {
    const b = S.data?.brief;
    if (S.data?.briefTag && $('brief-sync').hidden) {
      // 交易时段即使停在总览也要记录竞价和盘中变化。
      const now = bj(Date.now());
      if (viewName() === '盘中' || (now.day === b.target && now.min >= 565 && now.min <= 900)) loadBrief(S.data);
    }
    root.hidden = !b || b.day !== S.data.day;
    if (root.hidden) { $('brief-title').textContent = '盘中'; return; }
    const now = bj(Date.now()), p = phase(now), q = S.quotes, session = bookSession(Date.now());
    if (day !== now.day || source?.day !== b.day) {
      day = now.day; events.clear(); bids.clear(); lastQuote = 0;
    }
    if (source !== b) {
      const changed = source?.day !== b.day || source.poolMissing !== b.poolMissing || source.fallback !== b.fallback ||
        JSON.stringify(source.cover) !== JSON.stringify(b.cover) || JSON.stringify(source.groups) !== JSON.stringify(b.groups);
      source = b;
      if (changed) groups(b);
    }
    const target = day === b.target, active = target && ['am','pm'].includes(p), pre = target && p === 'pre';
    const headline = pre ? '竞价对照' : active ? '盘中跟踪' : target && p === 'lunch' ? '午间简报' :
      day > b.day && (!b.target || day >= b.target) ? '收盘回看' : '收盘简报';
    $('brief-title').textContent = headline;
    const live = new Map(), tags = priorities(b);
    briefChanges(b, tags, labels);
    if (target && now.min >= 565) {
      for (const [code, pct] of Object.entries(b.auction)) bids.set(code, pct);
      if (!q.error && q.day === day && q.at <= Date.now() && q.data && fresh()) {
        for (const [code, x] of q.data) {
          if (q.duplicate?.has(code) || x.suspended || !traded(x) || !(x.amount > 0) || !Number.isFinite(x.pct) ||
              !Number.isFinite(x.ts) || x.ts > q.at || bj(x.ts).day !== day || bookSession(x.ts) !== session) continue;
          if (pre && auction(q)) bids.set(code, x.pct);
          if (active && Date.now() - x.ts <= BOOK_GAP) live.set(code, x);
        }
      }
    }
    changes(b, now, active, live, tags);
    const items = b.groups[kind], rows = items.flatMap(g => g.rows), count = rows.length;
    const saved = rows.filter(r => bids.has(r.code)), valid = rows.filter(r => live.has(r.code));
    const last = own(b.day), num = x => Number.isFinite(x) ? x : '—';
    const breadth = $('breadth');
    breadth.hidden = target && (pre || active || p === 'lunch');
    if (!breadth.hidden) {
      const split = Number.isFinite(b.up) && Number.isFinite(b.down) && b.up + b.down > 0;
      const stats = [['上涨', b.up, 'up'], ['下跌', b.down, 'down'], ['涨停', last?.zt, '']];
      const html = `<div class="breadth-label">${md(b.day)} 收盘 · 家数</div><div class="breadth-counts">` +
        stats.map(([label, n, color]) => `<div>${label}<strong class="${color}">${num(n).toLocaleString('zh-CN')}</strong></div>`).join('') + '</div>' +
        (split ? `<div class="breadth-bar" aria-hidden="true"><i style="width:${100 * b.up / (b.up + b.down)}%"></i></div>` : '') +
        `<dl class="breadth-detail"><div><dt>炸板</dt><dd>${num(last?.zb)} 家</dd></div>` +
        `<div><dt>炸板率</dt><dd>${Number.isFinite(last?.zb_rate) ? (100 * last.zb_rate).toFixed(1) + '%' : '—'}</dd></div>` +
        `<div><dt>跌停</dt><dd>${num(last?.dt)} 家</dd></div></dl>`;
      if (lastBreadth !== html) { breadth.innerHTML = html; lastBreadth = html; }
    }
    let lead = '';
    if (pre) lead = saved.length ? `竞价可比 ${saved.length}/${count} 只，${saved.filter(r => bids.get(r.code) > 0).length} 只高开。` : '等待今天的有效竞价，先看上次收盘依据。';
    else if (active) lead = `${valid.length ? `${hm(q.at)} 报价 ${valid.length}/${count} 只，${valid.filter(r => live.get(r.code).pct > 0).length} 只上涨。` : '暂无有效实时报价。'}${saved.length ? `竞价可比 ${saved.length} 只。` : ''}` +
      (kind === 'trend' || kind === 'value' ? (CFG.online ? '实时行情仅覆盖四榜。' : '实时行情仅覆盖四榜及本机关注、持仓。') : '');
    else if (target) lead = p === 'lunch' ? '午休中，13:00 继续跟踪。' : '今日已收盘，等待新的收盘简报。';
    else if (b.target && day < b.target) lead = `${md(b.target)} 看竞价`;
    $('brief-lead').textContent = lead;
    for (const el of box.querySelectorAll('[data-sector]')) {
      const members = items[+el.dataset.sector].rows;
      const values = members.map(r => active ? live.get(r.code)?.pct : bids.get(r.code)).filter(Number.isFinite);
      el.textContent = values.length ? `${values.filter(v => v > 0).length}/${values.length} ${active ? '上涨' : '高开'}` : '';
    }
    for (const el of box.querySelectorAll('[data-quote]')) {
      const code = el.dataset.quote, x = live.get(code);
      const text = [bids.has(code) && '竞价 ' + pc(bids.get(code)), active && (x ? hm(x.ts) + ' ' + pc(x.pct) : '暂无实时报价')].filter(Boolean).join(' · ');
      if (el.innerHTML !== text) el.innerHTML = text;
    }
  }
  root.addEventListener('click', e => {
    const stock = e.target.closest('[data-stock]');
    if (stock && CFG.online) $('view-f').dataset.stock = stock.dataset.stock;
    const tab = e.target.closest('button[data-kind]');
    if (tab && kind !== tab.dataset.kind) {
      kind = tab.dataset.kind;
      for (const btn of root.querySelectorAll('[data-kind]')) btn.setAttribute('aria-pressed', String(btn === tab));
      groups(source); render();
    }
    if (e.target === more) { expanded = !expanded; toggleMore(); }
  });
  return render;
})();
