(() => {
  const $ = id => document.getElementById(id);
  const {days, kinds} = JSON.parse($('radar-data').textContent);
  $('radar-data').textContent = '';
  const esc = s => String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
  const names = ids => ids.map(i => kinds[i]).join('、');
  const hits = (s, value) => kinds.flatMap((_,i) => i !== 6 && s.checks?.[i] === value ? [i] : []);
  const label = ids => [names(ids.filter(i => i < 5)), names(ids.filter(i => i >= 5))].map((s,i) =>
    s && (i ? '时机线索：' : '形态：') + s).filter(Boolean).join(' · ');
  const interval = s => s.lastValid ? `末次有效 ${s.lastValid} · 接收延迟 ${s.delay} 秒` +
    (s.age ? ` · 距回放 ${s.age} 档` : '') : s.valid ? '末次有效时间待核' : s.expected ? '未见有效报价' : '未采样';
  let rows, limit;
  days.forEach(({day},i) => $('date').add(new Option(day,i)));
  for (const [title,start,end] of [['五类机会',0,5],['三种时机',5,8]]) {
    const group = document.createElement('optgroup');
    group.label = title;
    for (let i = start; i < end; i++) group.append(new Option(kinds[i],i));
    $('kind').append(group);
  }
  function changeDay() {
    const d = days[$('date').value];
    $('inbox').href = '消息中心.html#'+d.day;
    rows = Object.entries(d.stocks).sort(([a,x],[b,y]) => Number(!!y.rising)-Number(!!x.rising) ||
      (y.events.at(-1)?.at || '').localeCompare(x.events.at(-1)?.at || '') || a.localeCompare(b));
    const valid = rows.filter(([,s]) => s.valid).length, changes = rows.filter(([,s]) => s.events.length);
    const outside = rows.filter(([,s]) => s.outside), seen = outside.filter(([,s]) => s.valid).length;
    $('as-at').textContent = `腾讯 · 北京时间 ${d.day} ${d.through} 档 · ` + (d.reconstructed ? '旧档回放' : d === days[0] ? '刷新看新档' : '历史回看');
    const stats = [['主板已见',valid],['尚未见',rows.length-valid],['有变化',changes.length],['名单外变化',seen ? changes.filter(([,s])=>s.outside).length : '—']];
    const rounds = d.rounds || [], finished = rounds.filter(r => r.batches === d.period);
    const complete = finished.filter(r => r.valid === r.expected).length;
    $('coverage').innerHTML = `<div class="metrics">${stats.map(([k,v]) => `<div>${k}<strong>${v}</strong></div>`).join('')}</div>` +
      `<p>固定名单 ${valid-seen} / ${rows.length-outside.length} 只，名单外 ${seen} / ${outside.length} 只。` +
      (d.reconstructed ? '旧档未轮巡，范围按现有资料表估算。' : d.period ? `从 ${d.start} 起每 ${d.period} 档一轮，已到期 ${finished.length} 轮，完整 ${complete} 轮。` : '无额外轮巡代码。') +
      (d.uncovered ? `逐股统计截至 ${d.through}，其后 ${d.uncovered} 档未覆盖。` : '') + '</p>';
    $('rounds').textContent = rounds.map((r,i) => `第 ${i+1} 轮 ${r.start}–${r.end}：${r.batches}/${d.period} 档到期，有效 ${r.valid}/${r.expected} 只`).join('；');
    $('gaps').textContent = `日线截至 ${d.prior || '待核'}。午间资金${d.funds ? d.funds+'可核 '+d.nets+' 只' : '待核'}。缺档 ${d.missing.length} 次：${d.missing.join('、') || '无'}。` +
      `逐股计次：${Object.entries(d.issues).map(([k,n]) => k+' '+n).join('，') || '无异常'}。`;
    render();
  }
  function detail(code,s) {
    const now = hits(s,true), last = s.events.at(-1);
    const off = last?.off.length ? `失效：${names(last.off)}` : '';
    const summary = s.issue || label(now) || off || (s.checks ? '可核项未符合' : '尚无记录');
    const groups = [[0,5,'五类机会'],[5,8,'三种时机 · 仅量价']].map(([a,b,title]) =>
      `<p><b>${title}</b><br>` + kinds.slice(a,b).map((k,i) => i+a === 6 ? '突破跟进：同平台突破，只计一次' : `${k}：${s.checks?.[i+a] == null ? '待核' : s.checks[i+a] ? '符合' : '未符合'}`).join('　') + '</p>').join('');
    const timeline = s.events.slice().reverse().map(e => {
      const text = [label(e.on), e.off.length && '失效：'+names(e.off), e.lost?.length && '转待核：'+names(e.lost)].filter(Boolean).join(' · ');
      return `<p><b>${e.at} ${e.label}</b>${e.received ? ' · 收到 '+e.received : ''}<br>${text} ${esc(e.basis)}</p>`;
    }).join('');
    return `<details><summary><b>${esc(s.name)} ${code.slice(2)}</b>　<span>${esc(summary)}</span>
      <small>${interval(s)} · ${s.outside ? '固定名单外' : '固定名单'}${s.expected ? ` · 有效 ${s.valid}/${s.expected} 档 · 缺 ${s.expected-s.valid} 档` : ''}${s.checks && s.rising ? ' · 明显上行' : ''}</small></summary>
      ${s.lastValid ? `<p>腾讯报价 ${s.lastValid} · 收到 ${s.lastReceived}。${s.checks ? esc(s.basis) : '最新条件待核。'}</p>` : ''}
      ${s.missed?.length ? `<details><summary>缺失或无效的 ${s.missed.length} 档</summary><p>${s.missed.join('、')}</p></details>` : ''}${groups}${timeline}
      <a href="个股分析.html#${code}">查看最近收盘分析</a></details>`;
  }
  function render(more=false) {
    limit = more === true ? limit+25 : 25;
    const scope = $('scope').value, kind = $('kind').value, q = $('query').value.trim().toUpperCase();
    const matched = rows.filter(([code,s]) => {
      if (q && !(code+s.name).toUpperCase().includes(q)) return false;
      const includes = a => kind === '' ? a.length : a.includes(kind === '6' ? 4 : +kind);
      if (scope === 'missed') return (s.valid < s.expected || !s.expected) && (kind === '' || s.events.some(e => includes(e.on)));
      if (scope === 'gap') return !s.checks || (kind === '' ? s.checks.includes(null) : s.checks[+kind] == null);
      if (scope === 'now') return includes(hits(s,true));
      if (scope === 'lost') return s.events.some(e => includes(e.off));
      if (scope === 'all' && kind === '') return true;
      return (scope !== 'outside' || s.outside) && s.events.some(e => includes(e.on));
    });
    $('count').textContent = matched.length ? `${matched.length} 只 · 明显上行优先，点开看依据与变化` : '此范围暂无可列记录。可切换到全部主板核对缺档。';
    $('changes').innerHTML = matched.slice(0,limit).map(([code,s]) => detail(code,s)).join('');
    $('more').hidden = matched.length <= limit;
  }
  $('more').onclick = () => render(true);
  function syncLink() {
    if (window !== window.top) return;
    const d = days[$('date').value], term = $('query').value.trim().toLowerCase();
    const match = term && rows.find(([code,s]) => term === code || term === code.slice(2) || term === s.name);
    const hash = '#'+d.day+(match ? '/'+match[0] : '');
    if (location.hash !== hash) history.replaceState(null, '', hash);
  }
  $('date').onchange = () => { changeDay(); syncLink(); };
  $('scope').onchange = $('kind').onchange = render;
  $('query').oninput = () => { render(); syncLink(); };
  const [day,code] = location.hash.slice(1).split('/');
  const index = days.findIndex(d => d.day === day);
  if (index >= 0) {
    $('date').value = index;
    if (Object.hasOwn(days[index].stocks,code)) {
      $('scope').value = 'all';
      $('query').value = code;
    }
  }
  changeDay();
  if (day && index < 0) $('as-at').textContent += ' · 链接日期已不在回看范围，显示最近一档';
  else if (code && !$('query').value) $('as-at').textContent += ' · 此档没有链接中的股票，显示默认范围';
  if ($('query').value) $('changes').querySelector('details')?.setAttribute('open','');
})();
