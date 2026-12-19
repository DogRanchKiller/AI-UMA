(() => {
  const $ = id => document.getElementById(id);
  const input = JSON.parse($('discover-data').textContent);
  for (const m of Object.values(input.market)) {
    if (!m.trail) continue;
    m.rows = {};
    for (const [code, pair] of Object.entries(m.trail)) m.rows[code] = Array(5).concat(pair);
    delete m.trail;
  }
  const R = research({...input, changes:{}});
  $('discover-data').textContent = '';
  const {market, days, dates, changes} = R;
  const detailIndex = $('detail-index') && JSON.parse($('detail-index').textContent);
  $('detail-index')?.remove();
  const loaded = new Set();
  $('setup-options').innerHTML = Object.entries(R.setups).map(([key, [title]]) => `<option value="${key}">${title}</option>`).join('');
  const esc = s => String(s).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
  const pct = (v, n = 2, unit = '%') => v == null ? '—' : `<span class="${v > 0 ? 'up' : v < 0 ? 'down' : ''}">${v > 0 ? '+' : ''}${v.toFixed(n)}${unit}</span>`;
  const flow = v => v == null ? '—' : Math.abs(v) >= 1e8 ? pct(v / 1e8, 2, '亿') : pct(v / 1e4, 1, '万');
  const ratio = v => v == null ? '—' : v.toFixed(2);
  const label = v => v == null ? '未核实' : v || '未上榜';
  const empty = text => `<p class="empty">${text}</p>`;
  const option = s => `<option>${esc(s)}</option>`;
  const stats = items => `<div class="metrics">${items.map(([k, v]) => `<div>${k}<strong>${v}</strong></div>`).join('')}</div>`;
  const table = (heads, rows) => `<div class="tbl"><table><thead><tr>${heads.map(h => `<th scope="col">${h}</th>`).join('')}</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
  const name = (r, day) => `<button class="link company" data-stock="${esc(r.code)}" data-day="${day}">${esc(r.name)}<small>${r.code.slice(2)}${r.ind ? ' · ' + esc(r.ind) : ''}</small></button>`;
  let saved = [], watch = [], held = [], mode = 'finder', active = '', back = null;
  let day, rows, groups, screened, review, sort, lastPreset, desc = true, limit = 30, caseLimit = 30;
  const fields = ['preset', 'list', 'ind', 'min', 'ratio', 'flow'];
  const filters = () => Object.fromEntries(fields.map(id => [id, $(id).value]));
  const storageError = '浏览器存储不可用或空间不足，本次更改只在当前页面有效。';
  const validCode = c => typeof c === 'string' && /^s[hz]\d{6}$/.test(c);
  const validSample = s => s && typeof s.day === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(s.day)
    && typeof s.title === 'string' && s.f && fields.every(k => typeof s.f[k] === 'string')
    && ['yes', 'no'].every(k => Array.isArray(s[k]) && s[k].every(validCode));
  let incomplete = false;
  try {
    const store = JSON.parse(localStorage.getItem(FOLLOW_KEY) || '{}');
    const samples = store?.saved ?? [], codes = store?.watch ?? [];
    saved = Array.isArray(samples) ? samples.filter(validSample) : [];
    watch = followCodes(store);
    incomplete = !store || typeof store !== 'object' || Array.isArray(store) || !Array.isArray(samples)
      || !Array.isArray(codes) || saved.length !== samples.length || watch.length !== codes.length;
    for (const s of saved) {
      if (!dates.includes(s.day) && s.outcomes && !['yes', 'no'].every(k => {
        const a = s.outcomes[k];
        return Array.isArray(a) && a.length === 3 && a.every(v => v === null || (Number.isInteger(v?.n)
          && v.n >= 0 && v.n <= s[k].length && (v.n ? Number.isFinite(v.mid) : v.mid === null)));
      })) {
        delete s.outcomes;
        incomplete = true;
      }
    }
    if (incomplete) $('storage').textContent = '部分样本、统计或关注记录损坏，已跳过无效数据。';
  } catch { $('storage').textContent = storageError; }
  function loadHeld() {
    held = [];
    try {
      const positions = JSON.parse(localStorage.getItem(ADV_KEY) || '{}');
      held = Object.keys(positions).filter(c => followCode(c) && positions[c] && typeof positions[c] === 'object');
      const D = window.desk, rows = JSON.parse(localStorage.getItem('ashare.decision.v1.journal') || '[]');
      if (D?.day && rows.length) {
        const book = D.reviewBook(rows,D.day,D.bookDates,{});
        if (book.checks.some(c=>c.money || c.qty)) throw Error('对账有差异');
        held = [...new Set([...book.open.map(l=>l.code),...held])];
      }
    } catch { $('storage').textContent = storageError; }
  }
  loadHeld();
  window.addEventListener('storage', e => {
    if (!e.key || e.key === ADV_KEY || e.key === 'ashare.decision.v1.journal') loadHeld();
    else if (e.key === FOLLOW_KEY) {
      try { watch = followCodes(JSON.parse(e.newValue)); } catch { $('storage').textContent = storageError; }
    } else return;
    if (mode === 'stock') stock();
  });
  function persist() {
    try {
      const store = JSON.parse(localStorage.getItem(FOLLOW_KEY) || '{}');
      localStorage.setItem(FOLLOW_KEY, JSON.stringify({...store, saved}));
      $('storage').textContent = '';
    } catch { $('storage').textContent = storageError; }
  }
  function setDay(d) {
    day = $('day').value = d;
    rows = R.snapshot(day);
    groups = R.breadth(day);
    const eligible = rows.filter(r => r.list === '' && r.aligned != null);
    $('outside').innerHTML = eligible.length ? `<button class="link" data-preset="aligned" data-list="out">榜外日周月同涨 · ${eligible.filter(r => r.aligned).length} 只</button>` :
      `<span class="note">榜外同涨待核 · ${market[day].complete ? '缺可比样本' : '四榜不全'}</span>`;
    const chosen = $('ind').value;
    $('ind').innerHTML = '<option value="">全部行业</option>' + [...groups.keys()].sort((a, b) => a.localeCompare(b, 'zh')).map(option).join('');
    if (chosen && !groups.has(chosen)) $('ind').add(new Option(chosen));
    $('ind').value = chosen;
    limit = 30;
    showWidth();
  }
  function showWidth() {
    const w = market[day].width, n = w.n, host = $('width');
    const rate = (v, total) => total ? (100 * v / total).toFixed(1) + '%' : '—';
    const line = (text, value, size) => `<div><span>${text}</span><strong>${size ? value : '—'}</strong><small>${rate(value,size)}</small>
      <svg viewBox="0 0 100 3" preserveAspectRatio="none" aria-hidden="true"><rect width="100" height="3" rx="1.5"/><rect width="${size ? 100*value/size : 0}" height="3" rx="1.5"/></svg></div>`;
    const jump = (key, text, list = '') => `<button class="link" data-preset="${key}" data-list="${list}">${text}</button>`;
    const recent = days.filter(d => d <= day).slice(-5).reverse().map(d => {
      const a = market[d].width;
      return `<tr><td>${d.slice(5)}</td><td>${a.up} / ${Object.keys(market[d].rows).length}</td><td>${pct(a.mid)}</td><td>${a.n}</td>
        <td>${rate(a.above20,a.n)}</td><td>${rate(a.above60,a.n)}</td><td>${a.n ? a.high60 + ' / ' + a.low60 : '—'}</td><td>${a.n ? a.out60 ?? '—' : '—'}</td></tr>`;
    });
    const windows = w.windows.map(a => `<tr><td>${a.days} 日</td><td>${a.n}</td><td>${pct(a.mid)}</td>
      <td>${a.n ? a.above : '—'}<small>${rate(a.above,a.n)}</small></td><td>${a.n ? jump('new'+a.days,a.high) : '—'}</td>
      <td>${a.n ? a.low : '—'}</td><td>${a.n && a.out != null ? jump('new'+a.days,a.out,'out') : '—'}</td></tr>`);
    host.innerHTML = `<h2>市场宽度<small>连续 61 日有效 ${n} 只 · 当日上涨 ${w.up} / ${rows.length}</small></h2>` +
      (n ? `<div class="width-bars">${line('MA20 上方', w.above20,n)}${line('MA60 上方',w.above60,n)}</div>
        <p>站在 MA20 上的 ${w.above20} 只中，${jump('fall',w.fall20+' 只近 20 日仍跌')}。60 日收盘新高 ${jump('new60',w.high60+' 只')}，${w.out60 == null ? '四榜不全' : jump('new60',w.out60+' 只在榜外','out')}。</p>` :
        '<p class="note">连续 61 日日线不足，可展开查看短周期。</p>') +
      `<details><summary>各周期宽度与近五个研究日</summary>
        ${n ? `<p>MA20 上、MA60 下 ${jump('split',w.split+' 只')}。MA20 上近 20 日上涨 ${w.rise20} 只、平 ${w.above20-w.rise20-w.fall20} 只、下跌 ${w.fall20} 只。20 日和 60 日均上涨 ${w.both} 只。</p>` : ''}
        <p>下表各周期单独要求连续 N+1 日。点新高或榜外家数，查看对应股票。</p>
        ${table(['周期','有效','涨幅中位','均线上方','新高','新低','新高榜外'],windows)}
        <h3>近五个研究日<small>均线上方占比和新高低均用 61 日样本</small></h3>
        ${table(['日期','上涨 / 主板','当日中位','有效','MA20 上','MA60 上','新高 / 低','新高榜外'],recent)}</details>`;
  }
  function switchTo(view) {
    mode = view;
    if (window === window.top) {
      const route = view === 'stock' && active ? `#stock/${active}/${day}` :
        ['finder','rotation'].includes(view) && day !== days.at(-1) ? `#${view}/${day}` : '';
      if (location.hash !== route) history.replaceState(null, '', route || location.href.split('#')[0]);
    }
    for (const input of document.querySelectorAll('[name=view]')) {
      input.checked = input.value === view;
      $(input.value).hidden = !input.checked;
    }
    $('asof').hidden = view === 'review';
    $('width-panel').hidden = !['finder', 'rotation'].includes(view);
    $('width-panel').querySelector('summary').textContent = `市场宽度 · 上涨 ${market[day].width.up} / ${rows.length}`;
    const m = market[day];
    $('coverage').textContent = view === 'review' ? `事后观察 · 行情截至 ${dates.at(-1)}` :
      `${rows.length.toLocaleString('zh-CN')} 只有效行情 · ${m.complete ? '四榜 ' + rows.filter(r => r.list).length + ' 只' : '四榜不全'} · ${m.flow ? m.flow + '资金' : '资金未核实'}`;
    if (view === 'finder') finder();
    if (view === 'rotation') rotation();
    if (view === 'stock') stock();
    if (view === 'review') reverse();
  }
  function apply(f) {
    $('within').value = '';
    for (const field of fields) $(field).value = f[field] || '';
    if (f.ind && !$('ind').value) $('ind').add(new Option(f.ind, f.ind, true, true));
    limit = 30;
    switchTo('finder');
  }
  function finder() {
    const f = filters();
    const opportunity = R.opportunity(f.preset);
    if (f.preset !== lastPreset) {
      sort = opportunity ? 'rising' : 'five';
      desc = true;
      lastPreset = f.preset;
    }
    const active = fields.slice(1).filter(k => f[k]).length;
    $('refine').querySelector('summary').textContent = active ? `筛选与保存 · 已选 ${active} 项` : '筛选与保存';
    screened = R.screen(rows, f, groups);
    const {yes, missing} = screened, unknown = yes.filter(r => r.seen == null).length;
    const unseen = yes.filter(r => r.seen === false).length;
    const count = unknown === yes.length && yes.length ? '—' : unseen;
    const info = R.conditions[f.preset] ? [R.conditions[f.preset]] : [];
    if (opportunity) {
      const setup = R.setups[f.preset];
      if (setup) info.push(setup[1], setup[2]);
      else info.push('五类独立筛选，同股只列一次。四榜是复盘名单，D1 仅对部分股票补充财报、估值和公告。');
      if ((f.preset === 'setups' || f.preset === 'returnIn') && rows.every(r => r.yesterday == null)) {
        const prev = market[day].previous;
        info.push(`前一交易日${market[prev]?.flow || '来源待核'}，当日${market[day].flow || '来源待核'}，缺相邻两日东财净额，回流待核。`);
      }
      if ((f.preset === 'setups' || f.preset === 'flatIn') && market[day].flow === '新浪') info.push('新浪只看当日。');
      if (['leader','setups'].includes(f.preset) && !market[day].ladder) info.push('当日涨停池或行业板数不全。');
    }
    if (['aligned','diverged'].includes(f.preset)) {
      if (f.list === 'out') info.push('限当日四榜之外');
      info.push(cycleDates(market[day].closed, market[day].periodEnd));
    }
    if (unknown) info.push(`${unknown} 只的五日名单不全`);
    if (f.preset === 'streak' && missing.length === rows.length) info.push('连续五日快照不足，可切换「全部主板」');
    if (f.flow && !market[day].flow) info.push('当日资金来源未核实');
    if (['counter','stronger'].includes(f.preset) || f.ind) info.push(industrySource());
    const enough = missing.length < rows.length;
    $('found').innerHTML = stats(opportunity ? [['符合条件', enough ? yes.length : '—'], ['其中明显上行', enough ? yes.filter(r => r.rising).length : '—'],
      ['多类重叠', enough ? yes.filter(r => r.hits.length > 1).length : '—'], ['资料不足', missing.length]] :
      [['符合条件', yes.length], ['近五日均未上榜', count], ['当日上榜', market[day].complete ? yes.filter(r => r.list).length : '—'], ['缺少条件数据', missing.length]]) +
      (info.length ? `<details class="screen-notes" ${enough ? '' : 'open'}><summary>筛选说明与数据缺口</summary><p class="note">${info.join(opportunity ? '' : ' · ')}</p></details>` : '');
    $('save').disabled = !yes.length;
    renderRows();
    tracking();
  }
  function renderRows() {
    const query = $('within').value.trim().toLowerCase();
    const data = query ? screened.yes.filter(r => r.code.includes(query) || r.name.toLowerCase().includes(query)) : screened.yes;
    $('visible-count').textContent = query ? `匹配 ${data.length} 只 · 保存时仍按全部筛选结果` : '';
    const opportunity = R.opportunity($('preset').value);
    if (!data.length) {
      $('results').innerHTML = query ? '<button class="link" id="clear-query">未匹配，清除搜索</button>' :
        empty(opportunity && screened.missing.length === rows.length ? '资料不足，暂不能判断。' : '没有可列出的股票。');
      return;
    }
    const heads = [['code', '股票'], ['pct', '当日涨幅'], ['five', '五日涨幅'], ['r20','20 日'], ['r60','60 日'],
      ['peer20','20 日对同行'], ['market20','20 日对主板'], ['r120','120 日'], ['r250','250 日'], ['ratio', '量比'], ['net', '主力净额'], ['list', '当日四榜']];
    const cycles = ['aligned','diverged'].includes($('preset').value);
    if (opportunity) heads.splice(1, 0, [null, '符合条件'], ['rising', '趋势']);
    if (cycles) heads.splice(2, 0, ['week', '周涨幅'], ['month', '月涨幅']);
    if (!heads.some(([key]) => key === sort)) { sort = 'five'; desc = true; }
    const title = heads.map(([k, t]) => k ? `<button class="sort" data-by="${k}">${t}${sort === k ? desc ? ' ↓' : ' ↑' : ''}</button>` : t);
    data.sort((a, b) => {
      const x = a[sort], y = b[sort];
      if (x == null || y == null) return Number(x == null) - Number(y == null);
      return (desc ? -1 : 1) * (typeof x === 'string' ? x.localeCompare(y, 'zh') : x - y) || a.code.localeCompare(b.code);
    });
    $('results').innerHTML = table(title, data.slice(0, limit).map(r => `<tr><td>${name(r, day)}</td>
      ${opportunity ? `<td class="setup-labels">${r.hits.map(k => R.setups[k][0]).join('<br>')}</td><td>${trendLabel(r)}</td>` : ''}<td>${pct(r.pct)}</td>
      ${cycles ? `<td>${pct(r.week)}</td><td>${pct(r.month)}</td>` : ''}
      <td>${pct(r.five)}</td><td>${pct(r.r20)}</td><td>${pct(r.r60)}</td><td>${pct(r.peer20,2,' 点')}</td><td>${pct(r.market20,2,' 点')}</td>
      <td>${pct(r.r120)}</td><td>${pct(r.r250)}</td><td>${ratio(r.ratio)}</td><td>${flow(r.net)}</td><td>${label(r.list)}</td></tr>`)) +
      (limit < data.length ? `<button class="more" id="next">更多股票 · ${limit} / ${data.length}</button>` : '');
    $('results').querySelector(`[data-by="${sort}"]`).parentElement.setAttribute('aria-sort', desc ? 'descending' : 'ascending');
  }
  const trendLabel = r => r.rising == null ? '待核' : r.rising ? '明显上行' : '未确认';
  function setupDetail(r) {
    const m = market[day], prior = dates[dates.indexOf(day) - 1];
    const mid = `20 日 ${pct(r.r20)}，收盘 ${ratio(r.close)}，20 日线 ${ratio(r.ma20)}（较 5 日前 ${pct(r.slope20)}）`;
    const money = `${day.slice(5)} ${m.flow || '来源待核'} ${flow(r.net)}`;
    const pair = r.yesterday == null ? `${prior?.slice(5) || '上日'} ${market[prior]?.flow || '来源待核'}、${day.slice(5)} ${m.flow || '来源待核'}，缺可比的相邻交易日东财净额` :
      `${prior.slice(5)} 东财 ${flow(r.yesterday)} → ${money}`;
    const evidence = {
      leader: r.ladder ? `涨停池 · ${esc(r.ladder[0])}，${r.ladder[1]} 板，同行最高 ${r.ladder[2]} 板` :
        r.sealed === false ? '不在当日涨停池' : '缺当日涨停池、行业或板数',
      steady: `近 5 日上涨 ${r.up5 ?? '—'} 天，累计 ${pct(r.r5)}，${mid}`,
      flatIn: `近 5 日 ${pct(r.r5)}，收盘区间幅度 ${r.range5 == null ? '—' : ratio(r.range5) + '%'}，${money}`,
      returnIn: `昨日较前高 ${pct(r.dip)}，今日 ${pct(r.pct)}，${mid}。${pair}`,
      platform: `收盘 ${ratio(r.close)}，前 20 日高点 ${ratio(r.high20)}，成交量为前 5 日均量的 ${ratio(r.vx)} 倍`
    };
    const hits = r.hits.map(k => R.setups[k][0]);
    return `<div class="setup-detail"><h3>${hits.join(' · ') || '五类机会'}<small>${trendLabel(r)}</small></h3>
      ${r.hits.length ? `<p class="note">${r.hits.map(k => R.setups[k][2]).join('')}</p>` : ''}
      <details class="levels"><summary>逐项核对五类机会</summary>
      <p>明显上行：5 日、20 日涨幅均超过 1%，收盘高于上行的 20 日线。${!r.seasoned ? '有效日线不足 30 天。' : m.sessions < 24 ? '交易日历不连续或窗口不足。' : ''}</p>
      ${Object.entries(R.setups).map(([k,[title,rule]]) => `<p><b>${title} · ${r.checks[k] == null ? '资料不足' : r.checks[k] ? '成立' : '不成立'}</b><br>${evidence[k]}。<br>${rule}</p>`).join('')}
      </details></div>`;
  }
  function followTable(s) {
    const lines = ['yes', 'no'].map((k, i) => {
      const results = s.outcomes?.[k] || R.follow(s.day, s[k]);
      const cells = results.map(a => !a ? '<td>未到期</td>' : `<td>${pct(a.mid)}<small>${a.n} 有效 · ${s[k].length - a.n} 缺数</small></td>`);
      return `<tr><td>${i ? '未命中' : '命中'} · ${s[k].length}</td>${cells.join('')}</tr>`;
    });
    return table(['样本', '后 1 日', '后 2 日', '后 3 日'], lines);
  }
  const codes = set => set.map(r => r.code);
  function tracking() {
    $('saved-link').hidden = !saved.length;
    $('saved-link').textContent = `已保存 ${saved.length} 份`;
    if (!$('tracking').open) return;
    const now = {day, yes: codes(screened.yes), no: codes(screened.no)};
    $('saved').innerHTML = `<p class="note">从研究日收盘起的复权涨跌幅中位数，缺条件数据的股票不进入两组。</p>
      <h3>${day} · 当前条件</h3>${followTable(now)}` + saved.map((s, i) => `<article>
      <h3>${esc(s.day)} · ${esc(s.title)}</h3>
      <div class="actions"><button class="link" data-apply="${i}">套用到 ${day.slice(5)}</button><button class="link" data-remove="${i}">移除记录</button></div>
      ${followTable(s)}${!dates.includes(s.day) ? '<p class="note">原日期已离开日线窗口，以上为上次打开时的记录。</p>' : ''}
      <details><summary>原始样本 · ${s.yes.length} 只命中，${s.no.length} 只未命中</summary>
      <p>命中：${esc(s.yes.join('、'))}</p><p>未命中：${esc(s.no.join('、') || '无')}</p></details></article>`).join('');
  }
  function refreshSaved() {
    for (const s of saved) {
      if (!dates.includes(s.day)) continue;
      s.outcomes = {yes: R.follow(s.day, s.yes), no: R.follow(s.day, s.no)};
    }
    if (saved.length && !incomplete) persist();
  }
  function showSaved() {
    $('tracking').open = true;
    tracking();
    $('tracking').scrollIntoView({block: 'start'});
  }
  $('save').onclick = () => {
    const f = filters();
    const title = fields.filter(k => f[k]).map(k => $(k).selectedOptions?.[0]?.textContent ||
      (k === 'min' ? `涨幅 ≥ ${f.min}%` : `量比 ≥ ${f.ratio}`)).join(' · ');
    saved.unshift({day, f, title, yes: codes(screened.yes), no: codes(screened.no)});
    refreshSaved();
    if (incomplete) persist();
    showSaved();
  };
  $('saved-link').onclick = showSaved;
  $('tracking').ontoggle = tracking;
  $('clear').onclick = () => apply({preset: 'all'});
  $('within').oninput = () => { limit = 30; renderRows(); };
  $('within').onkeydown = e => {
    if (e.key !== 'Enter' || e.isComposing) return;
    e.preventDefault();  // 避免同一次回车再触发详情中刚获得焦点的关注按钮。
    $('results').querySelector('[data-stock]')?.click();
  };
  $('conditions').oninput = () => { limit = 30; finder(); };
  function industrySource() {
    return market[day].fallback ? `${market[day].fallback} 只行业来自本机映射` : '按当日行业归类';
  }
  function rotation() {
    const exclude = $('exclude').checked, rank = $('rank').value, q = $('sector').value.trim().toLowerCase();
    const i = dates.indexOf(day), recent = dates.slice(Math.max(0, i - 4), i + 1);
    const period = Number($('period').value), range = period === 1 ? '当日' : `${period} 日`;
    const trend = recent.map(d => R.breadth(d, exclude, period));
    const data = [...trend.at(-1).values()].filter(g => g.ind.toLowerCase().includes(q));
    for (const g of data) {
      const prev = trend.at(-2)?.get(g.ind)?.rate;
      g.delta = g.rate == null || prev == null ? null : g.rate - prev;
    }
    data.sort((a, b) => (b[rank] ?? -Infinity) - (a[rank] ?? -Infinity) || b.n - a.n);
    const cell = v => v == null ? '—' : `<span class="breadth">${v.toFixed(1)}%<svg viewBox="0 0 100 4" aria-hidden="true"><rect width="100" height="4" rx="2"/><rect width="${v}" height="4" rx="2"/></svg></span>`;
    if (rank === 'inRate') {
      const m = market[day];
      $('industry-note').textContent = `${data.length} 个行业 · 当日净入家数 / 有值家数，按占比排序。${industrySource()}${exclude ? ' · 逐日剔除涨停' : ''}。` +
        (m.splitNote ? `${m.splitNote}，不拆上下午。` : '上午、午后只比同股同源且分段成交额可核的样本。') + '各日独立，家数不代表金额。';
      const count = g => g?.covered ? `${g.inflow} / ${g.covered}` : '—';
      const heads = ['行业','净入占比','有值 / 样本','上午净入','午后净入', ...recent.map(d => `${d.slice(5)}<small>${market[d]?.flow || '待核'}</small>`)];
      $('sectors').innerHTML = data.length ? table(heads, data.map(g => `<tr>
        <td><button class="link" data-sector="${esc(g.ind)}">${esc(g.ind)}</button></td><td>${cell(g.inRate)}</td>
        <td>${g.covered} / ${g.eligible}</td><td>${g.pairs ? `${g.amIn} / ${g.pairs}` : '—'}</td>
        <td>${g.pairs ? `${g.pmIn} / ${g.pairs}` : '—'}</td>${trend.map(t => `<td>${count(t.get(g.ind))}</td>`).join('')}</tr>`)) :
        empty(exclude && !m.zt ? '当日涨停池没取到，无法核实剔除后的成分。' : '没有匹配的行业。');
      return;
    }
    $('industry-note').textContent = `${data.length} 个行业 · ${range}涨幅与上涨占比，右侧按近五个交易日逐日回看 · ${industrySource()}${exclude ? ' · 各日剔除当日涨停池' : ''}`;
    const heads = ['行业', '上涨 / 样本', `${range}中位`, '当日涨停', '较上日', '相对主板', ...recent.map(d => d.slice(5))];
    $('sectors').innerHTML = data.length ? table(heads, data.map(g => `<tr>
      <td><button class="link" data-sector="${esc(g.ind)}">${esc(g.ind)}</button></td>
      <td>${g.n ? `<b>${g.rate.toFixed(1)}%</b>` : '—'}<small>${g.up} / ${g.n}</small></td><td>${pct(g.mid)}</td><td>${g.zt ?? '—'}</td>
      <td>${pct(g.delta, 1, ' 点')}</td><td>${pct(g.diff, 2, ' 点')}</td>${trend.map(m => `<td>${cell(m.get(g.ind)?.rate)}</td>`).join('')}</tr>`)) :
      empty(exclude && !market[day].zt ? '当日涨停池没取到，无法核实剔除后的成分。' : '没有匹配的行业。');
  }
  $('sector').oninput = $('exclude').onchange = $('period').onchange = rotation;
  $('rank').onchange = () => {
    $('period').disabled = $('rank').value === 'inRate';
    rotation();
  };

  function fallbackGraph(r) {
    const series = R.chart(r.code, day), last = series.at(-1).price;
    if (!last || !changes[day]?.[r.code]) return empty('研究日日线缺失或与快照不符，无法对齐复权价格。');
    const values = series.map(p => p.price ? p.price / last * r.close : null);
    const valid = values.filter(Number.isFinite), hi = Math.max(...valid), lo = Math.min(...valid);
    const vmax = Math.max(...series.map(p => p.volume || 0), 1);
    const width = 560 / series.length, x = i => (i + .5) * width;
    const y = p => hi === lo ? 81 : 12 + (hi - p) / (hi - lo) * 135;
    const points = values.map((p, i) => {
      if (p == null) return '';
      const v = series[i].volume, h = v / vmax * 46;
      const t = `${series[i].date} · 收盘 ${p.toFixed(2)} · ${(v / 1e4).toFixed(2)} 万手`;
      const line = values[i - 1] == null ? '' : `<line x1="${x(i - 1)}" y1="${y(values[i - 1])}" x2="${x(i)}" y2="${y(p)}"/>`;
      return `<g><title>${t}</title>${line}<circle cx="${x(i)}" cy="${y(p)}" r="3"/>
        <rect x="${x(i) - width * .3}" y="${212 - h}" width="${.6 * width}" height="${h}"/></g>`;
    });
    return `<figure><figcaption>前复权收盘与成交量 · ${valid.length} / ${series.length} 日</figcaption>
      <svg viewBox="0 0 630 245" class="price-line" role="img" aria-label="截至 ${day}，收盘区间 ${lo.toFixed(2)} 至 ${hi.toFixed(2)} 元">
      <path d="M0 12H560 M0 147H560 M0 213H560"/>${points.join('')}
      <text x="568" y="18">${hi.toFixed(2)}</text><text x="568" y="151">${lo.toFixed(2)}</text>
      <text x="0" y="236">${series[0].date.slice(5)}</text><text x="560" y="236" text-anchor="end">${day.slice(5)}</text>
      </svg></figure>`;
  }
  let chartPeriod = 'day';
  async function drawChart(r) {
    const host = $('candlesticks');
    if (!changes[day]?.[r.code]) {
      host.innerHTML = empty('研究日日线缺失或与快照不符，无法对齐价格。');
      return;
    }
    const asof = day;
    try {
      const bars = await discoverBars(R, r.code, asof);
      if (!host.isConnected) return;
      if (bars.at(-1)?.gap) {
        host.innerHTML = empty('研究日开高低收不全，无法绘制 K 线。');
        return;
      }
      const selector = $('candle-period');
      selector.hidden = false;
      selector.onchange = e => {
        chartPeriod = e.target.value;
        discoverPlot(host, bars, chartPeriod, asof);
      };
      discoverPlot(host, bars, chartPeriod, asof);
    } catch {
      host.innerHTML = '<p class="note">无法展开完整 K 线，改看近 20 日收盘。</p>' + fallbackGraph(r);
    }
  }
  function trendSummary(r, t) {
    if (!t) return empty('日线缺失或与快照不符，暂不判断趋势。');
    const periods = [['短期', 5, t.short, t.recent], ['中期', 20, t.mid, r.r20], ['长期', 60, t.long, r.r60]];
    const volume = r.vx == null ? '量能待核' : r.vx >= 1.5 ? '放量' : r.vx <= 0.8 ? '缩量' : '量能平稳';
    const price = r.pct > 0 ? '上涨' : r.pct < 0 ? '下跌' : '平盘';
    const money = r.net == null ? '资金缺数' : r.net === 0 ? '主力净额为零' :
      `主力${t.continuous ? '连续两日' : ''}${r.net > 0 ? '净流入' : '净流出'}`;
    const limit = t.mid === '上行' ? '收盘回到 20 日线或以下，或 20 日涨幅不再为正，中期上行条件失效。' :
      t.mid === '下行' ? '收盘回到 20 日线或以上，或 20 日跌幅归零或转涨，中期下行条件失效。' :
      t.mid === '震荡' ? '收盘相对 20 日线的位置与 20 日涨跌方向一致时，才确认中期方向。' : '连续 21 个交易日数据不足，暂不判断中期方向。';
    const level = v => v != null ? `${ratio(v)} 元` : r.low20 == null || r.high20 == null ? '待核' : '区间外无参考';
    return `<div class="trend-summary"><h3>${t.stage}<small>截至 ${day}</small></h3>
      <div class="trend-periods">${periods.map(([title, n, direction, ret]) =>
        `<div><span>${title} · ${n} 日</span><strong>${direction}</strong>${pct(ret)}</div>`).join('')}</div>
      <dl><dt>短线力度</dt><dd>${t.pace}${t.prior != null && t.recent != null ? `（前 5 日 ${pct(t.prior)} → 近 5 日 ${pct(t.recent)}）` : ''}</dd>
      <dt>量价资金</dt><dd>当日${price}，${volume}，${money}${t.divergence ? '，当日资金与股价背离' : ''}</dd>
      <dt>关键价</dt><dd>支撑 ${level(t.support)}　压力 ${level(t.resistance)}</dd>
      <dt>判断条件</dt><dd>${limit}${r.ma20 != null ? `当日 20 日线 ${ratio(r.ma20)} 元。` : ''}</dd></dl></div>`;
  }
  function horizons(r, trend) {
    const n = r.n1, prices = [20, 60, 120, 250];
    const history = [r.short && '历史不足 251 日', r.gap && '缺日或停牌',
      r.seam === 1 ? '复权接缝已校验' : r.seam === 0 ? '复权接缝未核实' : '单段日线'];
    const describe = (test, yes, no) => test == null ? '数据不足' : test ? yes : no;
    const breakout = describe(r.new60, '60 日收盘新高', '未创 60 日收盘新高');
    const cross = describe(r.cross, '已越过盘中前高', '未过盘中前高');
    const move = r.atr > 0 && r.top60 != null ? ` · 距前高 ${((r.close-r.top60)/r.atr).toFixed(2)} 倍 ATR` : '';
    const rows = prices.map(p => {
      const ma = r['ma'+p], slope = r['slope'+p], top = r['top'+p], count = r['n'+p];
      const high = r['new'+p] ? '新高' : top ? `距高 ${pct((r.close/top-1)*100)}` : '';
      return `<tr><td>${p} 日</td><td>${pct(r['r'+p])}</td><td>${pct(r['peer'+p],2,'')}<small>另 ${count} 只</small></td>
        <td>${pct(r['market'+p],2,'')}</td><td>${ratio(ma)}<small>${ma ? pct((r.close/ma-1)*100) : ''}</small></td>
        <td>${pct(slope)}</td><td>${ratio(top)}<small>${high}</small></td></tr>`;
    });
    const controls = [['day','日 K'],['week','周 K'],['month','月 K']].map(([k,t]) =>
      `<label><input type="radio" name="candles" value="${k}"${chartPeriod === k ? ' checked' : ''}><span>${t}</span></label>`).join('');
    return `${trendSummary(r, trend)}<p>${cycleSummary(r)} · 日 ${pct(r.pct)} / 周 ${pct(r.week)} / 月 ${pct(r.month)}</p>
      <p class="note">${cycleDates(market[day].closed, market[day].periodEnd)}</p><details class="levels"><summary>判断依据与原始指标</summary>
      <p>${breakout} · ${cross}。前 60 日最高收盘 ${ratio(r.top60)} 元${move}。此前 20 日盘中低点 / 高点：${ratio(r.low20)} / ${ratio(r.high20)} 元。</p>
      <p>ATR14 ${r.atr == null ? '—' : r.atr.toFixed(4)+' 元（收盘的 '+(100*r.atr/r.close).toFixed(2)+'%）'} · 当日量 / 前 5 日均量 ${r.vx == null ? '—' : r.vx.toFixed(3)+' 倍'} · ${label(r.list)}</p>
      <p>各周期上涨且收盘高于同周期均线，记为上行；下跌且收盘低于均线，记为下行。其余为震荡，缺日待核。短线力度比较相邻两个 5 日涨跌幅。</p>
      <p>先看收盘是否越过此前 20 日盘中高低点，再看昨日突破或跌破收盘区间后，今天是否回踩守住或收复，最后比较短中期方向。收盘下方或等价的区间端点作支撑，上方或等价的作压力，只是历史参考。</p>
      <p>当日量达到此前 5 日均量的 1.5 倍算放量，不超过 0.8 倍算缩量。背离指当日涨跌和主力净额方向相反，连续两日只比较相邻交易日的东财净额。新浪仅看当日。以上描述截至研究日的走势，不代表后续收益。</p></details>
      <figure><figcaption>截至 ${day} · 复权价格与成交量（手）</figcaption>
        <div class="seg" id="candle-period" role="group" aria-label="K 线周期" hidden>${controls}</div>
        <div id="candlesticks">正在展开日线…</div></figure>
      <p class="note">${history.filter(Boolean).join(' · ')} · 快照：${esc(market[day].quote)} · ${r.seam === 1 ? `BaoStock 历史与 ${R.seam} 起本机日线` : '本机日线'}</p>
      <h3>各周期表现<small>相对涨幅单位：百分点</small></h3>
      <p class="note">当日较同行 ${pct(r.peer1,2,' 点')}（另 ${n} 只），较主板 ${pct(r.market1,2,' 点')}。同行不含本股，主板含本股。</p>
      ${table(['周期','涨幅','对同行','对主板','均线 / 偏离','均线较 5 日前','此前最高收盘'],rows)}`;
  }
  function matches() {
    const q = $('search').value.trim().toLowerCase();
    if (!q) { $('matches').innerHTML = ''; return; }
    const found = rows.filter(r => r.code.includes(q) || r.name.toLowerCase().includes(q));
    $('matches').innerHTML = found.length ? `<div class="actions"><span>${found.length} 只匹配</span>${found.slice(0, 10).map(r => name(r, day)).join('')}</div>` :
      empty('研究日没有匹配的有效主板行情。');
  }
  async function loadDetails(group, host) {
    const part = await stockDetail(group, detailIndex.tags, host, stock);
    if (!part) return;
    for (const [date, quotes] of Object.entries(part.changes)) Object.assign(changes[date] ??= {}, quotes);
    for (const [date, quotes] of Object.entries(part.past || {})) {
      if (market[date]?.archive) Object.assign(market[date].rows, quotes);
    }
    Object.assign(R.candles ??= {}, part.candles);
    loaded.add(group);
    // 切换研究日或股票时，旧请求只补缓存，不覆盖当前内容。
    if (host.isConnected && mode === 'stock') stock();
  }
  function stock() {
    if ($('detail-changes')) {
      Object.assign(changes, JSON.parse($('detail-changes').textContent));
      R.candles = JSON.parse($('detail-candles').textContent);
      $('detail-changes').remove();
      $('detail-candles').remove();
    }
    matches();
    $('return').hidden = !back;
    $('return').textContent = back?.view === 'review' ? '返回反向复盘' : '返回筛选结果';
    $('watch').innerHTML = trackedRows(held, watch, code => {
      const a = market[day].rows[code];
      const brief = detailIndex?.summaries[day]?.[code];
      return {name: a?.[0], pct: a?.[2], values: changes[day]?.[code] || (brief && Array(10).concat(brief))};
    }, esc);
    const r = rows.find(s => s.code === active);
    const toggle = `<button class="more" id="follow">${watch.includes(active) ? '取消关注' : '加入关注'}</button>`;
    if (!r) {
      $('profile').innerHTML = active ? empty(`${esc(active)} 当日没有有效报价。`) + (watch.includes(active) ? toggle : '') :
        `<h2>当日成交量较大的股票</h2><div class="actions">${rows.filter(s => s.vol)
          .sort((a, b) => b.vol - a.vol).slice(0, 6).map(s => name(s, day)).join('')}</div>`;
      return;
    }
    const heading = `<h2>${esc(r.name)}<small>${r.code.slice(2)} · ${esc(r.ind || '行业不明')} · ${day}</small></h2>`;
    if (detailIndex) {
      const group = Number(r.code.slice(2)) % detailIndex.tags.length;
      if (!loaded.has(group)) {
        $('profile').innerHTML = `${heading}<p id="detail-status" class="note" role="status">正在加载个股详情和 K 线…</p>`;
        loadDetails(group, $('detail-status'));
        return;
      }
    }
    const industry = groups.get(r.ind), i = dates.indexOf(day);
    const records = dates.slice(Math.max(0, i - 19), i + 1).reverse().filter(d => market[d]);
    const trend = R.trend(day, r.code);
    const lines = records.map(d => {
      const m = market[d], a = m.rows?.[r.code];
      const past = d === day ? trend : R.trend(d, r.code);
      const brief = a ? dailyChange(changes[d]?.[r.code]).brief : '缺行情';
      return `<tr><td>${d.slice(5)}</td><td>${pct(a?.[2])}</td><td>${past?.stage ?? '待核'}<small>${esc(brief)}</small></td><td>${label(R.listed(r.code, d))}</td>
        <td>${flow(a?.[5])}<small>${a?.[5] != null ? m.flow : ''}</small></td><td>${ratio(a?.[4])}</td><td>${a?.[3].toFixed(2) ?? '—'}</td></tr>`;
    });
    $('profile').innerHTML = `<div class="actions">${heading}${toggle}
      <a href="个股分析.html#${r.code}" data-v="个股分析" data-stock="${r.code}">个股分析</a>
      <a class="local" href="决策.html#overview/${r.code}">打开决策分析</a>${day !== days.at(-1) ? '<span>个股分析和决策使用最新行情</span>' : ''}</div>
      ${stats([['收盘', r.close.toFixed(2)], ['当日涨幅', pct(r.pct)], ['五日涨幅', pct(trend?.recent)], ['主力净额', flow(r.net)]])}
      ${setupDetail(r)}${horizons(r, trend)}
      ${industry ? `<p class="note">${esc(r.ind)} · ${industry.up}/${industry.n} 家上涨，行业中位数（含本股）${pct(industry.mid)} · ${industrySource()}</p>` : ''}
      <details><summary>短期均线和量价变化</summary>${changeDetail(changes[day]?.[r.code], esc)}</details>
      <h3>逐日记录<small>截至 ${day} · ${records.length} 个复盘日</small></h3>
      <div class="records">${table(['日期', '涨幅', '趋势与日线变化', '四榜', '主力净额', '量比', '收盘'], lines)}</div>
      <p class="note">历史快照缺失时仅列存档名单。资金以各日来源为准。</p>`;
    drawChart(r);
  }
  $('search').oninput = matches;
  $('search').onkeydown = e => {
    if (e.key !== 'Enter' || e.isComposing) return;
    e.preventDefault();  // 打开详情后焦点在关注按钮，不能让同一次回车再触发它。
    $('matches').querySelector('button')?.click();
  };
  $('return').onclick = () => {
    const origin = back;
    back = null;
    if (origin.day !== day) setDay(origin.day);
    switchTo(origin.view);
    if (origin.peer) compare(origin.peer, false);
    window.scrollTo({top: origin.y, behavior: 'instant'});
    document.querySelector(`#${mode} [data-stock="${origin.code}"]`)?.focus({preventScroll: true});
  };

  function reverse() {
    const start = $('start').value, h = Number($('horizon').value), target = Number($('threshold').value);
    review = R.reverse(start, h, target);
    $('contrast').innerHTML = $('cases').innerHTML = '';
    if (!review) {
      $('outcome').innerHTML = empty(`从 ${start} 起尚未满 ${h} 个交易日。`);
      return;
    }
    const {hits, gap, end, baseline, later} = review, filter = $('stage').value;
    const rates = (title, groups) => table([title, '达标 / 样本', '达标率'], groups.map(g =>
      `<tr><td>${g.label}</td><td>${g.hits} / ${g.total}</td><td><b>${g.total ? (100 * g.hits / g.total).toFixed(2) + '%' : '—'}</b></td></tr>`));
    $('outcome').innerHTML = `<p class="note">${start} 至 ${end} · 复权收盘涨幅 ≥ ${target}%。缺行情 ${gap.length} 只不计，未扣费用，未模拟买卖。</p>` +
      rates('起点分组', baseline.filter(g => g.label !== '起点未知' || g.total)) +
      (baseline[2].total ? rates('事后细分', later.filter(g => g.label !== '名单不全' || g.total)) +
        '<p class="note">事后细分只看起点未上榜的股票，起点时还不知道谁会入榜。</p>' : '');
    const visible = hits.filter(r => !filter || r.stage === filter).sort((a, b) => b.result - a.result);
    if (!visible.length) { $('cases').innerHTML = empty('这个范围没有达标股。'); return; }
    $('cases').innerHTML = table(['股票', '后续涨幅', '同类对照', '当时涨幅', '四榜覆盖', '区间首见'], visible.slice(0, caseLimit).map(r => `<tr>
      <td>${name(r, start)}</td><td>${pct(r.result)}</td><td><button class="link" data-peer="${r.code}" aria-label="对照${esc(r.name)}">看对照</button></td>
      <td>${pct(r.pct)}</td><td>${r.stage}</td><td>${r.debut || '—'}</td></tr>`)) +
      (visible.length > caseLimit ? `<button id="more-cases" class="more">更多达标股 · ${caseLimit} / ${visible.length}</button>` : '');
    compare(visible[0].code, false);
  }
  function compare(code, scroll) {
    const r = review.hits.find(s => s.code === code), peers = R.peers(r, review.rest), start = $('start').value;
    const tr = s => `<tr><td>${name(s, start)}</td><td>${pct(s.pct)}</td><td>${pct(s.result)}</td><td>${label(s.list)}</td><td>${ratio(s.ratio)}</td><td>${flow(s.net)}</td></tr>`;
    $('contrast').innerHTML = `<h2>${esc(r.name)}的同类对照<small>起点 ${start} · ${market[start].flow || '无'}资金</small></h2>
      <p class="note">${esc(r.ind || '行业不明')} · 当日同方向 · 仅选事后未达标的 ${peers.length} 只，后续涨幅中位数 ${pct(R.median(peers.map(s => s.result)))}。不能用这组差距估计筛选效果。</p>
      ${table(['股票', '起点涨幅', '后续涨幅', '起点四榜', '量比', '主力净额'], [tr(r), ...peers.map(tr)])}
      ${!peers.length ? empty('没有可比的未达标样本。') : ''}<button id="back-case" class="link" data-origin="${code}">返回达标股</button>`;
    if (scroll) {
      $('contrast').scrollIntoView({block: 'start'});
      $('contrast').querySelector('button').focus({preventScroll: true});
    }
  }
  // 切换日期前保留上次完整结果，避免把仅供跨日计算的摘要当成全量行情。
  let request = 0;
  function study(view, date = day) {
    const stamp = ++request, start = $('start').value;
    const needed = view === 'review' ? [start] : view === 'rotation' ?
      dates.slice(Math.max(0, dates.indexOf(date) - 4), dates.indexOf(date) + 1) : [date];
    const missing = needed.filter(d => market[d]?.archive);
    const finish = () => {
      back = null;
      if (day !== date) setDay(date);
      if (view === 'review') caseLimit = 30;
      switchTo(view);
    };
    if (!missing.length) return finish();
    $('coverage').textContent = `正在读取 ${missing.length} 个研究日…`;
    $('day').value = day;
    document.querySelector(`[name=view][value="${mode}"]`).checked = true;
    Promise.all(missing.map(async d => {
      const m = market[d], [name, tag] = m.archive;
      const part = JSON.parse((await parent.getPages(name, tag))[name]);
      if (part.day !== d || !part.rows) throw Error('old');
      m.rows = part.rows;
      delete m.archive;
    })).then(() => {
      if (stamp === request) finish();
    }).catch(() => {
      if (stamp !== request) return;
      $('coverage').textContent = '研究日加载失败，仍显示上次结果。';
      const b = document.createElement('button');
      b.className = 'more'; b.textContent = '重新加载';
      b.onclick = () => study(view, date);
      $('coverage').append(b);
    });
  }
  $('review').onchange = () => study('review');
  $('day').onchange = () => study(mode, $('day').value);
  document.querySelector('.modes').onchange = e => study(e.target.value);
  document.querySelector('.discover').addEventListener('click', e => {
    const b = e.target.closest('button');
    if (!b) return;
    const d = b.dataset;
    if (b.id === 'clear-query') {
      $('within').value = '';
      $('within').oninput();
      $('within').focus();
    } else if (d.by) {
      desc = d.by === sort ? !desc : d.by !== 'code';
      sort = d.by;
      renderRows();
      document.querySelector(`[data-by="${sort}"]`).focus({preventScroll: true});
    } else if (d.preset) {
      apply({preset:d.preset, list:d.list});
      if (!b.closest('#outside')) $('finder').scrollIntoView({block:'start'});
      $('preset').focus({preventScroll:true});
    } else if (b.id === 'next') { limit += 50; renderRows(); }
    else if (d.sector) {
      apply({ind: d.sector, preset: $('exclude').checked ? 'unsealed' : 'all'});
      $('finder').scrollIntoView({block: 'start'});
    } else if (d.stock || d.tracked) {
      if (mode !== 'stock') back = {view: mode, day, code: d.stock, y: scrollY,
        peer: b.closest('#contrast') ? $('back-case').dataset.origin : ''};
      active = d.stock || d.tracked;
      $('search').value = '';
      if (d.day && d.day !== day) setDay(d.day);
      switchTo('stock');
      if ($('profile').getBoundingClientRect().top > innerHeight / 2) $('profile').scrollIntoView({block: 'start'});
      else window.scrollTo({top: 0, behavior: 'instant'});
      $('profile').querySelector('button')?.focus({preventScroll: true});
    } else if (b.id === 'follow') {
      const result = toggleFollow(watch, active);
      watch = result.codes;
      if (!result.saved) $('storage').textContent = storageError;
      stock();
      $('follow')?.focus({preventScroll: true});
    } else if (d.apply) {
      apply(saved[Number(d.apply)].f);
      $('finder').scrollIntoView({block: 'start'});
    } else if (d.remove) {
      saved.splice(Number(d.remove), 1);
      persist();
      tracking();
    } else if (b.id === 'more-cases') { caseLimit += 50; reverse(); }
    else if (d.peer) compare(d.peer, true);
    else if (d.origin) document.querySelector(`[data-peer="${d.origin}"]`).focus();
  });
  $('day').innerHTML = $('start').innerHTML = [...days].reverse().map(option).join('');
  $('start').value = days.filter(d => dates.indexOf(d) + 3 < dates.length).at(-1) || days[0];
  refreshSaved();
  function openRoute() {
    const [view, value, date] = location.hash.slice(1).split('/');
    const stock = view === 'stock' && validCode(value);
    const wanted = stock ? date : ['finder','rotation'].includes(view) ? value : '';
    const expired = wanted && !days.includes(wanted);
    back = null;
    active = stock && !expired ? value : '';
    $('search').value = '';
    setDay(!expired && wanted || days.at(-1));
    switchTo(active ? 'stock' : view === 'rotation' ? 'rotation' : 'finder');
    if (expired) $('coverage').textContent = `该研究日不在回看范围，已返回 ${day}，请重新选择。`;
    if (view === 'width-panel') $('width-panel').open = true;
    if (active && $('profile').getBoundingClientRect().top > innerHeight / 2) $('profile').scrollIntoView({block:'start'});
  }
  window.addEventListener('hashchange', openRoute);
  openRoute();
})();
