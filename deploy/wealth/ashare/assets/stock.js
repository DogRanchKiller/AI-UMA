(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const data = JSON.parse($('stock-data').textContent);
  $('stock-data').textContent = '';
  const {day, days, stocks, sources} = data;
  window.desk.bookDates.push(...data.bookDates);
  const prefix = 'ashare.decision.v1.';
  const read = (key, fallback) => JSON.parse(localStorage.getItem(prefix + key)) ?? fallback;
  let copy = null;
  const shortlist = $('local-shortlist') ? JSON.parse($('local-shortlist').textContent) : undefined;
  const codes = Object.keys(stocks).sort();
  const esc = v => String(v ?? '').replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
  const num = n => n == null ? '—' : n.toFixed(2);
  const pct = (n, unit = '%') => n == null ? '—' : `${n > 0 ? '+' : ''}${num(n)}${unit}`;
  const color = n => n > 0 ? 'up' : n < 0 ? 'down' : '';
  const money = n => n == null ? '—' : Math.abs(n) >= 1e8 ? num(n / 1e8) + ' 亿' :
    Math.abs(n) >= 1e4 ? num(n / 1e4) + ' 万' : num(n) + ' 元';
  const metrics = pairs => `<dl class="stock-values">${pairs.map(([k,v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join('')}</dl>`;
  const query = $('query'), output = $('analysis'), matches = $('matches');
  let selected = '';
  const manual = new Set();

  function compare() {
    const q = stocks[selected], picks = new Set(manual);
    const mine = personalStocks(day, data.bookDates);
    const warning = mine.warnings.length ? esc(mine.warnings.join('；')) + '。' : '';
    for (const c of mine.selected) if (stocks[c]?.lists) picks.add(c);
    for (const c of [...mine.followed, ...mine.positions]) if (stocks[c]) picks.add(c);
    const follow = $('stock-follow');
    follow.textContent = mine.followed.includes(selected) ? '取消关注' : '加入关注';
    follow.setAttribute('aria-pressed', String(mine.followed.includes(selected)));
    $('stock-mine').textContent = [mine.labels(selected), ...mine.warnings].filter(Boolean).join(' · ');
    follow.onclick = () => {
      const result = toggleFollow(mine.followed, selected);
      if (result.saved) compare();
      else $('stock-mine').textContent = '关注未保存，请检查浏览器存储。';
    };
    const {groups, rows} = stockComparison(stocks, selected, picks);
    const fmt = (v, u) => u === 'money' ? money(v) : u === 'ratio' ? num(v) : pct(v);
    const header = groups.map(([label, members]) => `<th scope="col">${label}<small>${members.length} 只</small></th>`).join('');
    const body = rows.map(({title, value, unit, peers}) => `<tr><th scope="row">${title}</th><td>${fmt(value,unit)}</td>` +
      peers.map(({mid,n}) => `<td>${fmt(mid,unit)}${n ? `<small>${n} 只</small>` : ''}</td>`).join('') + '</tr>').join('');
    const names = groups.map(([label, members]) => members.length ? `<optgroup label="${label}">${members.map(c =>
      `<option value="${c}">${esc(stocks[c].name)} ${c.slice(2)}</option>`).join('')}</optgroup>` : '').join('');
    const dates = cycleDates(data.closed, data.market[day].periodEnd);
    const moves = [q.r5,q.r20,q.r60];
    const state = moves.some(v => v == null) ? '短中长期样本不足' : Math.min(...moves) < 0 && Math.max(...moves) > 0 ?
      '短中长期涨跌不一' : moves.every(v => v > 0) ? '短中长期均涨' : moves.every(v => v < 0) ? '短中长期均跌' : '短中长期有持平';
    $('peer-body').innerHTML = `<p><strong>${state}</strong> · ${dates}</p>
      <p>同行${q.industry ? '取' + esc(q.industry) : '归属待核'}${data.industryFallback ? '（含本机行业表补充）' : ''}。${q.theme?.group ? '同题材取近五日最近涨停关联的首个概念「' + esc(q.theme.name) + '」。' : '缺少可关联题材。'}</p>
      <p>各组剔除本股，逐项取中位数。数字下方是有效样本数，— 表示缺数。${sources.at(-1) ? esc(sources.at(-1)) + '当日资金。' : '当日资金未核。'}</p>
      <div class="tbl"><table><thead><tr><th scope="col">指标</th><th scope="col">本股</th>${header}</tr></thead><tbody>${body}</tbody></table></div>
      <p>距前高按此前 20 日盘中高点相对现价计算，负数表示已越过。${q.earnings && !q.earnings.stale ? `利润只比同源同口径的 ${esc(q.earnings.period)} ${esc(q.earnings.label)}。` : '本股近期财报待核，利润不可比。'}</p>
      <div class="actions">${names ? `<select id="peer-open" aria-label="查看组内个股"><option value="">查看组内个股</option>${names}</select>` : ''}
      <button class="more" id="pin-stock">${manual.has(selected) ? '移除本页标记' : '加入本页对比'}</button></div>
      <p>${warning}我的选股合并本设备当日复盘勾选、关注、持仓和本页标记。可标记本股后再查询另一只对照，刷新清除本页标记。</p>`;
    if (names) $('peer-open').onchange = e => { if (e.target.value) show(e.target.value, true); };
    $('pin-stock').onclick = () => {
      if (manual.has(selected)) manual.delete(selected); else manual.add(selected);
      compare();
      $('pin-stock').focus({preventScroll:true});
    };
  }
  window.addEventListener('storage', e => {
    if ($('peer-view') && personalKey(e.key, day)) compare();
  });

  function flowSummary(q) {
    const net = q.nets.at(-1), source = sources.at(-1);
    if (net == null || !source) return '当日主力净额未核';
    if (net === 0) return `${source}主力净额为零`;
    const direction = net > 0 ? '净流入' : '净流出';
    let count = 1;
    if (source === '东财') {
      for (let i = days.length - 2; i >= 0 && data.linked[i+1] && sources[i] === source && q.nets[i] * net > 0; i--) count++;
    }
    return `${source}主力${direction} ${money(Math.abs(net))}${count > 1 ? `，连续 ${count} 日${direction}` : ''}`;
  }

  function context(q) {
    const g = data.groups[q.industry], t = q.theme;
    const peer = g ? `${esc(q.industry)} ${g.up}/${g.n} 家上涨，${g.zt == null ? '涨停家数未核' : `${g.zt} 家涨停`}。本股涨幅排第 ${q.rank}。` : '行业归属未核。';
    const theme = t ? `<p>${t.day.slice(5)} ${esc(t.board)} · ${esc(t.reason || '涨停原因未核')}</p>` +
      (t.name ? `<p>${esc(t.name)} · 近 ${days.length} 日主板涨停家数（由早到晚）：${t.counts.map(n => n ?? '—').join(' → ')}</p>` : '') :
      `<p>近 ${days.length} 日没有可关联的涨停题材记录。</p>`;
    return `<section><h3>行业与题材</h3><p>${peer}</p>${g ? metrics([
      ['行业涨幅中位数（含本股）',pct(g.mid)], ['同期主板中位数',pct(data.mid)],
      ['20 日相对其他同行',pct(q.peer20,' 个百分点')], ['20 日相对主板',pct(q.market20,' 个百分点')]]) : ''}
      ${theme}<p class="note">排名按当日涨幅，同涨幅并列。题材取同花顺最近一次涨停记录，概念按当时榜单取首个；仅作关联，不能据此认定涨跌原因。</p></section>`;
  }

  function risks(q) {
    const e = q.earnings, news = q.events, other = e?.consolidated;
    const tags = new Set(news?.rows.filter(r => r.day < day).flatMap(r => r.tags));
    const flags = [];
    if (q.ft * q.nets.at(-1) < 0) flags.push('两种资金口径方向相反');
    const priorLow = priorLowRisk(q);
    if (priorLow) flags.push(priorLow);
    if (q.vx >= 1.5 && q.pct <= 0) flags.push('放量未涨');
    if (tags.size) flags.push([...tags].join('、') + '相关公告');
    if (news?.rows.some(r => r.day === day)) flags.push('同日公告仅供盘后参考');
    if (!e) flags.push('业绩未核');
    else if (e.stale) flags.push('财报已过期');
    else if (e.published === day) flags.push('同日财报仅供盘后参考');
    else {
      if (e.profit < 0) flags.push(e.label === '净利润' ? '报告期亏损' : '归母亏损');
      else if (e.yoy < 0) flags.push('利润同比下降');
      if (other?.published < day && other.profit * e.profit < 0) flags.push('两种利润口径正负相反');
      if (e.profit > 0 && e.ocf < 0) flags.push('盈利但经营现金净流出');
    }
    if (!news?.complete) flags.push('近七日公告未核全');
    const links = news?.rows.map(r => {
      const title = `${r.day.slice(5)}　${esc(r.title)}${r.day === day ? '（同日，仅盘后参考）' : ''}`;
      return `<li>${/^https:\/\/(static\.cninfo\.com\.cn|data\.eastmoney\.com)\//.test(r.url) ?
        `<a target="_blank" rel="noopener noreferrer" href="${esc(r.url)}">${title}</a>` : title}</li>`;
    }).join('');
    const valuation = [['pe','市盈率'],['pb','市净率']].map(([k,label]) => {
      const v = q.valuation[k];
      return [label, v == null ? '待核' : `${num(v)} 倍 · ${esc(q.valuation[k+'Source'])}`];
    });
    if (q.valuation.rollingPe != null) {
      valuation.push(['滚动市盈率估算', `${num(q.valuation.rollingPe)} 倍 · BaoStock ${esc(e.period)}`]);
    }
    const fields = [['净资产收益率',pct(e?.roe)]];
    if (e?.label === '归母净利润') fields.push(['营收',money(e.revenue)],['扣非归母',money(e.core)],['经营现金净额',money(e.ocf)]);
    return {brief:flags.join('、'), html:`<section><h3>基本面与公告</h3>
      ${e ? `<p>${e.period} · ${esc(e.label)} <b class="${color(e.profit)}">${money(e.profit)}</b>，同比 ${pct(e.yoy)}</p>
        <p class="note">${esc(e.source)} · ${e.published} 披露，年内累计。${e.stale ? '报告期距今超过 185 天，仅作历史参考。' : ''}</p>
        ${metrics(fields)}
        ${other ? `<p>BaoStock 存档 · ${other.published} 披露，同期净利润 ${money(other.profit)}，包含少数股东损益，与归母口径不同。</p>` : ''}
        ${other || e.label === '净利润' ? '<p class="note">BaoStock 历史快照可能含修订。净利润上年同期非正时不算增速。</p>' : ''}` : '<p>没有可核实的财报。</p>'}
      ${metrics(valuation)}
      <p class="note">${day} 收盘估值。${q.valuation.rollingPe != null ? `滚动估算用收盘价除以近四季每股收益 ${esc(String(e.epsTtm))} 元，历史存档可能含修订。` : ''}${Object.keys(q.valuation).length ? '非正倍数不能当作低估。' : '缺同日估值和可核算的每股数据。'}</p>
      ${news ? `<p>${esc(news.source)} · ${news.start} 至 ${day}，${news.complete ? `${news.rows.length} 条公告` : '覆盖不全，仅列存档标题'}</p>
        ${links ? `<ul>${links}</ul>` : ''}` : '<p>未覆盖该股公告，解禁和异常波动待核。</p>'}
      <p class="note">${day} 决策补数：${esc(data.updated)}。披露无时刻按日终看。只核对公告标题，未覆盖媒体新闻；标题不能确认事项已发生或解释当天涨跌。</p></section>`};
  }

  function entryPanel(q, code) {
    const checks = entryChecks(q, sources.at(-1));
    const rows = checks.map(r => `<details><summary>${r.name}<span>${r.status}</span></summary>
      <p>${r.rule}</p><p>${r.evidence}。${r.failed.length ? `未满足：${r.failed.join('、')}。` : ''}${r.missing.length ? `待核：${r.missing.join('、')}。` : ''}${r.conflict ? 'FTShare 与主力净额方向相反。' : ''}</p>
      <p>${r.space}。${r.down}。</p><p class="note">${r.risk}。资金转出时重新核对。</p></details>`).join('');
    const field = (key, label, min = 0, step = .01, extra = '') => `<label>${label}<input name="${key}" type="number" min="${min}" step="${step}" inputmode="${step >= 1 ? 'numeric' : 'decimal'}" autocomplete="off" ${extra}></label>`;
    return `<section id="entry-panel"><h3>建仓时机</h3>${rows}
      <p class="note">${day} 收盘 ${num(q.close)} 元，20 日涨跌 ${pct(q.r20)}，20 日线 ${num(q.ma20)}，量比前 5 日 ${q.vx == null ? '待核' : num(q.vx)+' 倍'}。${flowSummary(q)}。</p>
      <p class="note">按收盘价一手含费比较，突破前高后用 14 日平均真实波幅估算上行情景。历史名单未明显胜过随机，涨停可能买不到。</p>
      <details id="entry-trial" open><summary>新建仓试算<span id="entry-mode"></span></summary>
      <div id="entry-result" role="status"></div><p id="entry-note" class="note"></p>
      <details><summary>调整试算参数</summary>
      <div class="stock-inputs">${field('cash','试算资金（元）')}${field('cap','投入上限（元）')}
      ${field('budget','亏损预算（元）')}${field('drop','压力跌幅（%）',.01,.01,'max="99.99"')}
      ${field('entry','假设买价（元）',.01,.01,`value="${num(q.close)}"`)}${field('batch','每批最多几手',1,1)}
      ${field('shares','自定股数（选填）',100,100,'placeholder="留空按上限"')}</div>
      <button class="more" id="reset-entry">恢复自动试算</button>
      <p class="note">各批同价，默认每批一手，共用亏损预算。佣金万 2.5，每单至少 5 元，过户费 0.001%，卖出另收印花税 0.05%。</p>
      <p class="note">今日买入最早下个交易日卖出。假设全部可卖后合并卖出，跳空或连续跌停可能使实际亏损超过预算。</p></details>
      <p class="local"><a href="决策.html#risk/${code}">核对本股持仓与组合风险</a></p></details></section>`;
  }

  function updateEntry() {
    const values = {}, missing = [], result = $('entry-result');
    for (const input of $('entry-trial').querySelectorAll('input')) {
      const label = input.labels[0].textContent;
      if (!input.validity.valid) {
        result.textContent = `请核对${label}。` + (input.name === 'shares' ? '股数须为 100 的正整数倍。' : input.name === 'batch' ? '请填正整数。' : input.name === 'drop' ? '跌幅须大于 0 且小于 100，最多两位小数。' : '金额最多两位小数，买价须为正。');
        return;
      }
      if (input.value) values[input.name] = input.valueAsNumber;
      else if (input.name !== 'shares') missing.push(label.split('（')[0]);
    }
    const yuan = v => (v / 100).toFixed(2);
    try {
      if (missing.length) {
        const x = entryBudget({cash:0,cap:0,budget:0,...values,shares:values.shares??100}).chosen;
        result.innerHTML = `<p><strong>假设 ${x.qty} 股，含费 ${yuan(x.cost)} 元</strong> · 买价 ${num(values.entry)} 元</p>
          <p>股价跌 7% / 10%，含费约亏 ${yuan(x.seven)} / ${yuan(x.ten)} 元。</p>
          <p class="note">${missing.join('、')}待核，暂不计算资金上限。</p>`;
        return;
      }
      const {max, next, chosen:x} = entryBudget(values);
      const batches = [x.full && `${x.full} 批各 ${values.batch*100} 股`, x.rest && `1 批 ${x.rest*100} 股`].filter(Boolean);
      result.innerHTML = `<p><strong>情景上限 ${max} 股</strong> · 试算买价 ${num(values.entry)} 元</p>` +
        (x.reasons.length ? `<p class="stock-alert">自定 ${x.qty} 股超限：${x.reasons.join('、')}。</p>` : '') +
        (x.qty ? `<p>${x.qty} 股分 ${x.full + Number(x.rest > 0)} 批，${batches.join('，')}。含费占用 ${yuan(x.cost)} 元，其中买费 ${yuan(x.fee)} 元。</p>
          <p>股价跌 ${values.drop}% 至 ${yuan(x.stress)} 元，含费约亏 <strong>${yuan(x.pressure)} 元</strong>，预算 ${num(values.budget)} 元。</p>
          <p>股价跌 7% / 10%，分别约亏 ${yuan(x.seven)} / ${yuan(x.ten)} 元。</p>` : '') +
        `<p class="note">${max ? '上限再加一手' : '一手也超限'}：${next.reasons.join('、')}。${next.qty} 股需 ${yuan(next.cost)} 元，压力损失 ${yuan(next.pressure)} 元。</p>`;
    } catch (err) { result.textContent = err.message; }
  }

  function position(q) {
    const cost = $('cost').valueAsNumber, size = $('weight').valueAsNumber, result = $('stock-risk');
    if (!$('cost').value && !$('weight').value) {
      const cents = Math.round(q.close*100);
      result.textContent = `假设按 ${num(q.close)} 元持有一手，股价再跌 7% / 10%，市值约减少 ${num(cents-Math.round(cents*.93))} / ${num(cents-Math.round(cents*.90))} 元。`;
      return;
    }
    if (!(cost > 0) || $('weight').validity.badInput || ($('weight').value && !(size > 0 && size <= 100))) {
      result.textContent = '成本须大于 0，仓位须大于 0 且不超过 100%。';
      return;
    }
    const stop = cost * .93, low = q.change?.[4];
    const breached = q.close <= stop * (1 + 1e-9);
    const touched = low != null && low <= stop * (1 + 1e-9);
    const risk = breached ? '收盘已到或低于成本 −7% 线' : touched ? '盘中触及 −7% 线，收盘已收回' :
      low == null ? '盘中最低待核' : '当日最低未触及 −7% 线';
    const signals = [priorLowRisk(q), q.change?.[11] < 0 && '收在 5 日线下', q.nets.at(-1) < 0 && '主力净流出'].filter(Boolean);
    result.innerHTML = `<strong>${risk}</strong><p>成本 ${num(cost)} 元 · 浮盈亏 ${pct((q.close / cost - 1) * 100)}</p>
      <p>−7% 线 ${num(stop)} 元 · −10% 线 ${num(cost * .9)} 元</p>
      ${signals.length ? `<p>需留意：${signals.join('、')}。</p>` : ''}
      <p>${size > 0 ? `当前仓位 ${num(size)}%，股价再跌 10%，账户约损失 ${num(size * .1)}%。` +
        (!breached ? `从收盘跌到 −7% 线，账户约再损失 ${num((1 - stop / q.close) * size)}%。` : '') : '补充仓位可估算账户影响。'}</p>`;
  }

  let lastAccount;
  function fillAccount(reset = 'both') {
    const q = stocks[selected];
    let a;
    try { a = stockAccount(data,selected,read,copy); }
    catch (err) { a = {entry:q.close,drop:10,batch:1,notes:[],blocked:`账本待核 · ${err.message}`}; }
    if (!copy && a.blocked==='未读到账本') {
      try {
        const manual = JSON.parse(localStorage.getItem(ADV_KEY))?.[selected];
        if (manual?.cost>0 && Number.isFinite(+manual.cost)) {
          a.cost=+manual.cost;
          if (Number.isInteger(+manual.size) && manual.size>0 && manual.size<=10) a.weight=manual.size*10;
          a.holding='取自复盘手动持仓标记，股数与日期待核';
        }
      } catch { a.blocked='本机持仓标记待核'; }
    }
    const snapshot = JSON.stringify(a);
    if (reset==='resume' && snapshot===lastAccount) return;
    if (reset==='both' || reset==='resume') lastAccount = snapshot;
    const inputs = [...$('entry-trial').querySelectorAll('input')];
    if (reset!=='position') {
      for (const input of inputs) input.value = a[input.name] ?? '';
      $('entry-mode').textContent = a.blocked?'独立情景':a.cost?'新增仓位':'账本情景';
      $('entry-note').textContent = [a.stale && `${day} 收盘，仅供回看`,a.blocked,...a.notes].filter(Boolean).join('。')+'。';
      updateEntry();
    }
    if (reset!=='entry') {
      $('cost').value = a.cost ?? '';
      $('weight').value = a.weight ?? '';
      $('position-note').textContent = `${day}${a.stale?' 仅供回看':''} · ${a.holding || a.blocked}${copy?' · 临时副本':''}`;
      position(q);
    }
    $('supplement-mark').textContent = supplementalMark(data.supplement,selected,a.qty);
    $('supplement-mark').hidden = !$('supplement-mark').textContent;
    $('trial-link').textContent = a.cost ? `查看持仓试算 · 成本 ${num(a.cost)} 元` : '查看建仓和持仓试算';
    $('remove-copy').hidden = !copy;
  }

  function distribution(q, bars) {
    const n = q.profile?.days;
    if (!n) return '连续可比成交不足 60 日，未估算。';
    const window = bars.slice(-n-1, -1);
    if (window.length !== n || window.some(b => b.gap)) return '成交记录不完整，未估算。';
    const lo = Math.min(...window.map(b => b.close)), hi = Math.max(...window.map(b => b.close));
    const step = (hi - lo) / 6;
    const bins = Array(step ? 6 : 1).fill(0);
    for (const b of window) bins[step ? Math.min(5, Math.floor((b.close - lo) / step)) : 0] += b.volume;
    const total = bins.reduce((a,b) => a+b), max = Math.max(...bins);
    return `<p>此前 ${n} 日，${num(q.profile.above)}% 的成交量对应收盘价高于现价。</p>` +
      bins.map((v,i) => `<div class="volume-bin"><span>${num(lo + i * step)}–${num(lo + (i+1) * step)}</span>
        <meter min="0" max="${max}" value="${v}" aria-label="区间成交量（手）"></meter><span>${(v / total * 100).toFixed(1)}%</span></div>`).reverse().join('');
  }

  async function plot(code, q) {
    const host = $('candlesticks'), bins = $('stock-bins');
    try {
      if (!q.change || !data.candles[code]) throw Error('缺日线');
      const bars = await discoverBars(data, code, day);
      if (!host.isConnected) return;
      const group = $('candle-period');
      group.onchange = () => discoverPlot(host, bars, group.querySelector(':checked').value, day);
      group.onchange();
      bins.innerHTML = distribution(q, bars);
    } catch {
      host.textContent = '日线缺失或浏览器无法解压，暂不能画图。';
      bins.textContent = '缺少可用日线，未估算。';
    }
    if (host.isConnected) $('export-stock').disabled = false;
  }

  function syncLocation(code) {
    if (window === window.top && location.hash !== (code ? '#'+code : '')) {
      history.replaceState(null, '', code ? '#'+code : location.href.split('#')[0]);
    }
  }

  const loaded = new Set();
  async function loadDetail(code, host, retry) {
    const group = Number(code.slice(2)) % data.detailTags.length;
    if (!loaded.has(group)) {
      const part = await stockDetail(group, data.detailTags, host, retry);
      if (!part) return false;
      for (const [c, fields] of Object.entries(part.stocks)) Object.assign(stocks[c], fields);
      Object.assign(data.candles ??= {}, part.candles);
      loaded.add(group);
    }
    return host.isConnected;
  }
  async function show(code, peer = false) {
    const q = stocks[code];
    syncLocation(code);
    selected = code;
    matches.replaceChildren();
    query.value = q.name;
    output.hidden = false;
    if (data.detailTags) {
      output.innerHTML = `<h2>${esc(q.name)}<small>${code.slice(2)} · ${day}</small></h2><p class="note" role="status">正在加载个股详情和 K 线…</p>`;
      if (!await loadDetail(code, output.querySelector('p'), () => show(code, peer))) return;
    }
    const risk = risks(q), change = dailyChange(q.change), low = q.change?.[9];
    const trend = q.cross ? '收盘越过前 20 日高点' : low != null && q.close < low ? '收盘跌破前 20 日低点' : change.title;
    const volume = q.vx == null ? '量能待核' : `成交量为前 5 日均量的 ${num(q.vx)} 倍`;
    const level = q.cross ? '已突破，留意回踩前高' : low != null && q.close < low ? '已跌破，留意能否收回前低' :
      low == null || q.high20 == null ? '区间待核' : '收盘仍在此前区间内';
    const support = q.cross ? q.high20 : low <= q.close ? low : null;
    const resistance = low > q.close ? low : q.high20 >= q.close ? q.high20 : null;
    const flow = flowSummary(q);
    const am = q.am, pm = q.pm;
    const split = am * pm < 0 ? (pm > 0 ? '午后转为净流入' : '午后转为净流出') : '';
    const net = q.nets.at(-1);
    const divergence = net * q.pct < 0 ? (net < 0 ? '，股价上涨但资金净流出' : '，股价下跌但资金净流入') : '';
    output.innerHTML = `<section class="stock-lead panel"><div class="stock-head"><h2>${esc(q.name)}<small>${code.slice(2)} · ${esc(q.industry || '行业待核')} · ${esc(q.lists ?? '名单待核') || '四榜之外'}</small></h2>
      <div class="stock-price"><b>${num(q.close)}</b> <span class="${color(q.pct)}">${pct(q.pct)}</span></div></div>
      <div class="actions"><button type="button" id="stock-follow" class="more"></button><span id="stock-mine" role="status"></span></div>
      <p>${trend}，${volume}。${flow}${split ? '，' + split : ''}${divergence}。</p>
      ${risk.brief ? `<p class="stock-alert">需留意：${esc(risk.brief)}</p>` : ''}
      <p><strong>${cycleSummary(q)}</strong></p><p id="supplement-mark" hidden></p><button class="more" id="trial-link"></button>　<a class="local" href="行情问答.html#${code}">追问这只股票</a></section>
      <details id="stock-file"><summary>个股档案与对比</summary>
        <form><input type="search" aria-label="对比股票名称或代码" placeholder="另一只股票的全名或代码" autocomplete="off" required>
        <button class="more" type="submit">对比</button><button class="more" type="button" hidden>清除</button></form>
        <p role="status"></p><div class="file-body"></div></details>
      <div class="stock-layout"><section class="stock-chart"><div class="stock-head"><h3>量价走势</h3>
      <div class="seg" id="candle-period" role="group" aria-label="K 线周期">${[['day','日 K'],['week','周 K'],['month','月 K']].map(([k,v]) =>
        `<label><input type="radio" name="period" value="${k}" ${k === 'day' ? 'checked' : ''}><span>${v}</span></label>`).join('')}</div></div>
      <div id="candlesticks">正在载入日线…</div>
      <p>${change.title}</p><p>${change.lines[0] || '均线未核'}</p>
      <p class="note">${day} · ${esc(data.quote)}收盘快照，本机日线按当日前复权。成交 ${q.volume == null ? '待核' : q.volume.toLocaleString('zh-CN') + ' 手'}，量能对比不含当日。</p>
      ${metrics([20,60,120,250].map(n => [n+' 日涨跌',pct(q['r'+n])]))}</section>
      <div>
      <section><h3>主力资金</h3><p>${day} · ${q.splitIssue ? esc(q.splitIssue) + '，不拆分上下午' : `${esc(sources.at(-1))}上午 ${money(am)} · 下午 ${money(pm)}（收盘减午间）`}</p>
      ${q.ft == null ? '' : `<p>FTShare 同日 15:30 对照 ${money(q.ft)}，口径不同，不合并或补缺。</p>`}
      ${days.map((d,i) => `<div class="flow-day"><span>${d.slice(5)}</span><span>${esc(sources[i] || '未核')}</span><b class="${color(q.nets[i])}">${money(q.nets[i])}</b></div>`).join('')}
      <p class="note">只比较连续同源的东财净额，缺日或换源即中断。新浪只列各日快照，不跨日累加或判断连续流入。</p></section>
      <section><h3>支撑与压力</h3><p>${level}。</p>${metrics([['参考支撑',num(support)],['参考压力',num(resistance)],
        ['上一交易日低点',num(q.change?.[5])],['14 日平均真实波幅',num(q.atr)]])}
      <p class="note">此前 20 日区间 ${num(low)} 至 ${num(q.high20)}，不含当日。突破或跌破后，区间外一侧不推算。图表和历史价按 ${day} 前复权。</p></section></div>
      <details id="peer-view"><summary>周期与横向对比</summary><div id="peer-body"></div></details>
      ${entryPanel(q, code)}
      <section><h3>持仓试算</h3><p id="position-note"></p><div id="stock-risk" role="status"></div>
      <details><summary>调整成本与仓位</summary><div class="stock-inputs"><label>成本（元）<input id="cost" type="number" inputmode="decimal" min="0" step="any" autocomplete="off"></label>
      <label>当前仓位（%）<input id="weight" type="number" inputmode="decimal" min="0" max="100" step="any" autocomplete="off"></label></div>
      <button class="more" id="reset-position">恢复自动持仓</button></details>
      <p class="note">账本成本含买费，浮盈亏未扣卖费。全天最低可能早于买入，触线不保证成交。手改仅本页有效，换股重算。</p>
      <details class="local"><summary>浏览器未共享账本？</summary><p>可从<a href="决策.html#journal">成交归因</a>导出账本，临时读取后仅本页使用。</p>
      <label>读取账本副本<input id="stock-book" type="file" accept=".json"></label><button class="more" id="remove-copy" hidden>恢复本机记录</button></details></section>
      <section><h3>筹码分布估算</h3><div id="stock-bins">正在计算…</div><p class="note">按前复权收盘价归集整日成交量，最多取此前 120 日。反映成交密集区，不代表真实持仓成本。</p></section>
      ${context(q)}${risk.html}</div>
      <div class="actions"><button type="button" class="more pri" id="export-stock" disabled>导出报告</button>
      <a class="local" href="决策.html#overview/${code}">投资决策</a><span>报告包含已填的试算结果</span></div>`;
    stockFile(data, code, shortlist, {esc, num, pct, money, loadDetail});
    compare();
    fillAccount();
    $('trial-link').onclick = () => { $('entry-trial').open=true; $('entry-trial').querySelector('summary').focus(); $('entry-trial').scrollIntoView({block:'center'}); };
    $('entry-trial').oninput = () => { $('entry-mode').textContent='手动情景'; $('entry-note').textContent='本页手动假设，未核对账户约束。'; updateEntry(); };
    for (const id of ['cost','weight']) $(id).oninput = () => { $('position-note').textContent='本页手动假设'; position(q); };
    $('reset-entry').onclick = () => fillAccount('entry');
    $('reset-position').onclick = () => fillAccount('position');
    $('stock-book').onchange = async e => {
      const file = e.target.files[0];
      if (!file) return;
      try { copy = JSON.parse(await file.text()) ?? {}; } catch { copy = {}; }
      fillAccount();
    };
    $('remove-copy').onclick = () => { copy=null; $('stock-book').value=''; fillAccount(); };
    $('export-stock').onclick = () => {
      const lines = [`${q.name} ${code} · ${day} 收盘`];
      for (const section of output.querySelectorAll('section, #peer-view, #stock-file')) {
        const rows = [];
        if (section.id === 'stock-file') {
          lines.push(['个股档案与对比', ...Array.from(section.querySelectorAll('.file-body tr, .file-body h3, .file-body p'), el =>
            el.matches('tr') ? Array.from(el.cells, cell => cell.textContent).join('\t') : el.textContent)].join('\n'));
          continue;
        }
        if (section.id === 'peer-view') {
          lines.push(['周期与横向对比', ...Array.from(section.querySelectorAll('p,tr'), el => el.matches('tr') ?
            Array.from(el.cells, cell => Array.from(cell.childNodes, n => n.textContent).join(' ')).join('\t') : el.textContent)].join('\n'));
          continue;
        }
        for (const el of section.querySelectorAll('h3, .stock-price, p, output, #stock-risk strong, dt, .flow-day, .volume-bin, li, #entry-panel summary, #entry-result')) {
          if (el.id === 'entry-result' && el.childElementCount) continue;
          if (el.matches('dt')) rows.push(`${el.textContent}：${el.nextElementSibling.textContent}`);
          else if (el.matches('.flow-day, .volume-bin')) rows.push(Array.from(el.children, x => x.textContent).filter(Boolean).join('　'));
          else if (el.matches('li')) rows.push(`${el.innerText} ${el.querySelector('a')?.href || ''}`);
          else if (el.matches('summary')) rows.push(el.firstChild.textContent + ' · ' + el.lastChild.textContent);
          else if (section.id === 'entry-panel') rows.push(el.textContent);
          else rows.push(el.innerText);
        }
        lines.push(rows.join('\n'));
      }
      const a = document.createElement('a');
      a.href = URL.createObjectURL(new Blob(['\ufeff',lines.join('\n\n')], {type:'text/plain;charset=utf-8'}));
      a.download = `个股分析-${code}-${day}.txt`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    };
    plot(code,q);
    if (peer) {
      $('peer-view').open = true;
      $('peer-view').querySelector('summary').focus();
    }
  }

  function search(submit) {
    const term = query.value.trim().toLowerCase();
    const found = term ? codes.filter(c => c.includes(term) || stocks[c].name.toLowerCase().includes(term)) : [];
    const exact = found.find(c => c === term || c.slice(2) === term || stocks[c].name.toLowerCase() === term);
    if (submit && (exact || found.length === 1)) {
      const code = exact || found[0];
      if (selected !== code) show(code);
      else { syncLocation(code); query.value = stocks[code].name; matches.replaceChildren(); output.hidden = false; }
      query.blur();
      return;
    }
    syncLocation('');
    output.hidden = true;
    if (term && !found.length) {
      matches.textContent = '未找到当日有效主板行情，请换用六位代码或名称。';
      return;
    }
    const examples = ['sh600519','sz000001','sh600036'].filter(c => stocks[c]);
    const options = term ? found.slice(0,8) : examples.length ? examples : codes.slice(0,3);
    matches.innerHTML = `<p>${term ? `找到 ${found.length} 只${found.length > 8 ? '，显示前 8 只，请补充关键词' : ''}` : '输入名称或六位代码，或选择示例查看报告'}</p>` +
      `<div class="actions">${options.map(c => `<button class="more" data-code="${c}">${esc(stocks[c].name)} · ${c.slice(2)}</button>`).join('')}</div>`;
  }
  $('stock-search').onsubmit = e => { e.preventDefault(); search(true); };
  query.oninput = () => search(false);
  query.onfocus = () => query.select();
  matches.onclick = e => {
    const code = e.target.closest('button')?.dataset.code;
    if (code) { query.value = code; search(true); }
  };
  const frame = window.frameElement;
  function openStock() {
    const initial = frame?.dataset.stock || location.hash.slice(1);
    if (frame) delete frame.dataset.stock;
    if (initial && Object.hasOwn(stocks, initial)) show(initial);
    else {
      query.value = initial;
      search(false);
    }
  }
  window.addEventListener('hashchange', openStock);
  function resumeAccount() {
    if ($('entry-trial') && !document.hidden) fillAccount('resume');
  }
  window.addEventListener('pageshow', e => { if (e.persisted) resumeAccount(); });
  document.addEventListener('visibilitychange', resumeAccount);
  window.addEventListener('storage', e => {
    if (!copy && (!e.key || e.key===ADV_KEY || ['journal','plans','sizing'].some(k=>e.key===prefix+k))) resumeAccount();
  });
  openStock();
})();
