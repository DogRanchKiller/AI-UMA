
// 仅本机页。关注与持仓取自同一浏览器，交给后台的是去重后的代码数组。
S.watch = (() => {
  let held = [], followed = [], unreadable = false, expanded = false;
  let day = '', lastSlot = -1, restarted = false;
  const current = new Map(), events = new Map();
  const api = {codes: [], start, observe, render};

  function readSelection() {
    const previous = api.codes.join();
    held = [];
    followed = [];
    unreadable = false;
    try {
      const positions = JSON.parse(localStorage.getItem(ADV_KEY) || '{}');
      const saved = JSON.parse(localStorage.getItem(FOLLOW_KEY) || '{}');
      const object = x => x && typeof x === 'object' && !Array.isArray(x);
      if (!object(positions) || !object(saved) || ('watch' in saved && !Array.isArray(saved.watch))) throw Error();
      held = Object.keys(positions).filter(c => followCode(c) && object(positions[c]));
      followed = followCodes(saved);
      unreadable = held.length !== Object.keys(positions).length || (saved.watch || []).some(c => !followCode(c));
    } catch { unreadable = true; }
    api.codes = [...new Set([...held, ...followed])];
    if (previous !== api.codes.join()) {
      $('watch-receipt').textContent = '';
      const active = new Set([...allRows().map(r => r.code), ...api.codes]);
      for (const c of current.keys()) if (!active.has(c)) current.delete(c);
    }
    render();
  }

  function send() {
    const before = api.codes.join();
    readSelection();
    const receipt = $('watch-receipt');
    if (unreadable) return;
    if (before !== api.codes.join()) {
      receipt.textContent = '名单刚刚变动，本次未交接。';
      return;
    }
    const codes = [...api.codes].sort();
    const a = document.createElement('a');
    const url = URL.createObjectURL(new Blob([JSON.stringify(codes)], {type: 'application/json'}));
    a.href = url;
    a.download = `ashare-watch-${Date.now()}.json`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 60e3);
    receipt.textContent = `${hms(Date.now())} 已请求下载${codes.length ? ' ' + codes.length + ' 只股票的代码' : '空清单'}，` +
      '等待本机下次首采从 Windows「下载」读取。';
  }

  function start() {
    readSelection();
    $('watch-send').addEventListener('click', send);
    $('watch-clear').addEventListener('click', send);
    $('watch-more').addEventListener('click', () => { expanded = !expanded; render(); });
    window.addEventListener('storage', e => {
      if (!e.key || e.key === ADV_KEY || e.key === FOLLOW_KEY) readSelection();
    });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) readSelection(); });
  }

  function reset(date) {
    day = date;
    current.clear();
    events.clear();
    lastSlot = -1;
    expanded = restarted = false;
  }

  // 缺交易日凭据时，不能把更早一天的最低价充作昨低。
  function previousBase() {
    const prior = new Date(day + 'T00:00:00Z');
    do { prior.setUTCDate(prior.getUTCDate() - 1); } while ([0, 6].includes(prior.getUTCDay()));
    return S.data?.day === prior.toISOString().slice(0, 10) ? S.data.watchBase : null;
  }

  function observe(q) {
    const at = q.error ? Date.now() : q.at, slot = Math.floor(at / MIN);
    if (day !== bj(at).day) reset(bj(at).day);
    const session = bookSession(at);
    if (!['上午', '下午'].includes(session) || slot === lastSlot) return render();
    restarted = lastSlot >= 0 && lastSlot + 1 !== slot;
    lastSlot = slot;
    const base = previousBase();
    if (!q.error && q.day === day && Math.floor(q.requestedAt / MIN) === slot) {
      for (const [code, x] of q.data) {
        const row = current.get(code) || {recent: []}, prev = row.last;
        if (q.duplicate.has(code) || x.suspended || !traded(x) || !(x.amount > 0) || x.ts > at ||
            Math.floor(x.ts / MIN) !== slot || (prev && (x.ts <= prev.ts || x.vol < prev.vol || x.amount < prev.amount))) continue;
        if (prev && row.slot === slot - 1 && x.ts - prev.ts <= BOOK_GAP && at - row.at <= BOOK_GAP) {
          compareWatch(events, code, row, x, base?.[code], at, bj(at).min);
        } else {
          if (prev) restarted = true;
          row.recent.length = 0;
          row.broken = false;
        }
        row.recent.push(x);
        if (row.recent.length > 6) row.recent.shift();
        current.set(code, Object.assign(row, {slot, at, last: x}));
      }
    }
    render();
  }

  const rank = c => held.includes(c) ? 0 : followed.includes(c) ? 1 : 2;
  const label = c => ['持仓', '关注', '四榜'][rank(c)];

  function render() {
    if (day !== today()) reset(today());
    const q = S.quotes, listed = new Set(allRows().map(r => r.code)), active = new Set([...listed, ...api.codes]);
    const rows = [...events.values()].filter(e => active.has(e.code)).sort((a, b) => rank(a.code) - rank(b.code) || b.at - a.at);
    const status = [], session = bookSession(Date.now());
    const valid = [...active].map(c => current.get(c)).filter(r => r?.slot === lastSlot);
    const pairs = valid.filter(r => r.recent.length > 1);
    const lowCount = pairs.filter(r => r.lowComparable).length;
    if (!active.size) status.push('暂无可跟踪的股票');
    else if (q.error) status.push('本次行情未取到');
    else if (['开盘集合竞价', '收盘集合竞价'].includes(session)) status.push(session);
    else if (['上午', '下午'].includes(session)) {
      if (lastSlot < 0) status.push('等待首档报价');
      else if (Math.floor(Date.now() / MIN) > lastSlot + 1) status.push('行情有间断，等待新报价');
      else if (!valid.length) status.push('本档无有效报价');
      else if (!pairs.length) status.push(restarted ? '报价有间断，已重新开始比较' : '首档报价已到，等待连续报价');
      else status.push(`${hm(lastSlot * MIN)} 连续报价 ${pairs.length}/${active.size} 只` +
        (lowCount < pairs.length ? `，其中昨低可比 ${lowCount} 只` : '') + (restarted ? '，部分报价重新开始比较' : ''));
    }
    if (unreadable) status.push('浏览器名单读取不完整，暂不能交接');
    $('watch-state').textContent = status.join(' · ');
    $('watch-state').hidden = !status.length;
    $('watch-note').textContent = (rows.length ? `本页今日 ${rows.length} 项 · ` : pairs.length ? '本页暂未观察到变化 · ' : '') +
      `四榜 ${listed.size} 只` + (api.codes.length ? ` · 持仓 ${held.length} 只 · 关注 ${followed.length} 只` : '');
    $('watch-events').innerHTML = (expanded ? rows : rows.slice(0, 5)).map(e =>
      `<li><time>${hm(e.at)}</time><span><b>${esc(e.name)}</b> <small>${label(e.code)} · ${e.code.slice(2)}</small></span>` +
      `<strong class="${e.color}">${e.kind}</strong><b>${p2(e.price)}</b><span class="watch-basis">${esc(e.basis)}</span></li>`).join('');
    const more = $('watch-more');
    more.hidden = rows.length <= 5;
    more.textContent = expanded ? '收起' : `显示全部 ${rows.length} 项`;
    more.ariaExpanded = String(expanded);
    $('watch-count').textContent = api.codes.length ? `持仓和关注共 ${api.codes.length} 只` : '当前浏览器未读到持仓和关注';
    $('watch-stocks').innerHTML = api.codes.map(c => {
      const x = q.data?.get(c), name = x?.name || S.data?.watchBase?.[c]?.[2] || '';
      const latest = current.get(c), live = latest && latest.slot === lastSlot && !q.error;
      const quote = q.excluded?.has(c) ? '名称不适用' : x?.suspended ? '停牌' : live ? `${hm(latest.at)}　${p2(latest.last.price)}` : '暂无有效报价';
      return `<div><span>${label(c)}　${esc(name)} ${c.slice(2)}</span><span>${quote}</span></div>`;
    }).join('') || '<div class="watch-links"><a href="最新.html">复盘</a><a href="发现.html">发现</a></div>';
    $('watch-send').hidden = !api.codes.length;
    $('watch-send').disabled = unreadable;
    $('watch-clear').hidden = unreadable || !!api.codes.length;
  }
  return api;
})();
