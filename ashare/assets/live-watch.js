
// 仅本机页。关注与持仓取自同一浏览器，交给后台的是去重后的代码数组。
S.watch = (() => {
  let held = [], followed = [], unreadable = false, expanded = false;
  let day = '', lastSlot = -1, restarted = false;
  const current = new Map(), events = new Map(), coverage = new Map();
  const api = {codes: [], start, observe, render, events};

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
      for (const c of coverage.keys()) if (!api.codes.includes(c)) coverage.delete(c);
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
      if (!e.key || e.key === ADV_KEY || e.key === FOLLOW_KEY || e.key === 'ashare-picks:'+S.data?.day) readSelection();
    });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) readSelection(); });
  }

  function reset(date) {
    day = date;
    current.clear();
    coverage.clear();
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

  // 只统计该股进入本页自选后的观察时段。跳过的交易分钟也算缺档，午休切开两段。
  function recordCoverage(minute, slot) {
    for (const code of api.codes) {
      const item = coverage.get(code) || {minute: minute - 1, total: 0, valid: 0, gap: 0, longest: 0};
      if (item.minute <= 690 && minute >= 780) {
        const missed = 690 - item.minute;
        item.total += missed;
        item.longest = Math.max(item.longest, item.gap + missed);
        item.gap = 0;
        item.minute = 779;
      }
      const steps = minute - item.minute, good = current.get(code)?.slot === slot;
      item.total += steps;
      item.gap += steps - Number(good);
      item.longest = Math.max(item.longest, item.gap);
      if (good) { item.valid++; item.gap = 0; }
      item.minute = minute;
      coverage.set(code, item);
    }
  }

  function observe(q) {
    const at = q.error ? Date.now() : q.at, slot = Math.floor(at / MIN);
    if (day !== bj(at).day) reset(bj(at).day);
    const session = bookSession(at);
    if (!['上午', '下午'].includes(session) || slot === lastSlot) return render();
    const afterLunch = lastSlot >= 0 && session === '下午' && bookSession(lastSlot * MIN) === '上午';
    restarted = lastSlot >= 0 && lastSlot + 1 !== slot && !afterLunch;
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
          if (prev && !afterLunch) restarted = true;
          row.recent.length = 0;
          row.broken = false;
        }
        row.recent.push(x);
        if (row.recent.length > 6) row.recent.shift();
        current.set(code, Object.assign(row, {slot, at, last: x}));
      }
    }
    recordCoverage(bj(at).min, slot);
    render();
  }

  const rank = c => held.includes(c) ? 0 : followed.includes(c) ? 1 : 2;
  const label = c => ['持仓', '关注', '四榜'][rank(c)];

  function render() {
    if (day !== today()) reset(today());
    const q = S.quotes, listed = new Set(allRows().map(r => r.code)), active = new Set([...listed, ...api.codes]);
    const rows = [...events.values()].filter(e => active.has(e.code)).sort((a, b) => rank(a.code) - rank(b.code) || b.at - a.at);
    const now = Date.now(), status = [], session = bookSession(now);
    const trading = ['上午', '下午'].includes(session);
    const fresh = trading && !q.error && lastSlot >= 0 && bookSession(lastSlot * MIN) === session &&
      Math.floor(now / MIN) <= lastSlot + 1;
    const valid = fresh ? [...active].map(c => current.get(c)).filter(r => r?.slot === lastSlot && now - r.last.ts <= BOOK_GAP) : [];
    if (S.data?.planReview) {
      const batch = S.data.planReview, quotes = {};
      if (day === batch.target && session === '开盘集合竞价' && !q.error && auction(q)) {
        for (const [code,x] of q.data) {
          if (x.suspended || q.duplicate.has(code) || !traded(x) || !(x.amount > 0) || !Number.isFinite(x.pct) ||
              x.ts > q.at || bj(x.ts).day !== day || bookSession(x.ts) !== session || x.pre !== batch.rows?.[code]?.pre) continue;
          quotes[code] = {auction:{price:x.price, pct:x.pct, at:hms(x.ts)}};
        }
      }
      if (fresh && day === batch.target && lastSlot === Math.floor(now / MIN)) {
        for (const [code, r] of current) {
          if (r.slot !== lastSlot || now - r.last.ts > BOOK_GAP) continue;
          const x = r.last;
          quotes[code] = {at:hms(x.ts), price:x.price, pre:x.pre, open:x.open, low:x.low, high:x.high};
        }
      }
      planReview.live($('watch-plans'), batch, day, quotes, session);
    }
    const pairs = valid.filter(r => r.recent.length > 1);
    const lowCount = pairs.filter(r => r.lowComparable).length;
    if (!active.size) status.push('暂无可跟踪的股票');
    else if (q.error) status.push('本次行情未取到');
    else if (['开盘集合竞价', '收盘集合竞价'].includes(session)) status.push(session);
    else if (trading) {
      if (lastSlot < 0 || bookSession(lastSlot * MIN) !== session) status.push('等待本时段首档报价');
      else if (!fresh) status.push('行情有间断，等待新报价');
      else if (!valid.length) status.push('本档无有效报价');
      else if (!pairs.length) status.push(restarted ? '报价有间断，已重新开始比较' : '首档报价已到，等待连续报价');
      else status.push(`${hm(lastSlot * MIN)} 连续报价 ${pairs.length}/${active.size} 只` +
        (lowCount < pairs.length ? `，其中昨低可比 ${lowCount} 只` : '') + (restarted ? '，部分报价重新开始比较' : ''));
    }
    if (unreadable) status.push('浏览器名单读取不完整，暂不能交接');
    $('watch-state').textContent = status.join(' · ');
    $('watch-state').hidden = !status.length;
    $('watch-note').textContent = (rows.length ? `本页今日 ${rows.length} 项 · ` : '') +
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
      const latest = current.get(c), live = valid.includes(latest), item = coverage.get(c);
      const quote = q.excluded?.has(c) ? '名称不适用' : x?.suspended ? '停牌' : live ? `${hms(latest.last.ts)}　${p2(latest.last.price)}` : trading ? '暂无有效报价' : session;
      const state = !trading ? '本页记录' : !live || latest.recent.length < 2 || !latest.comparable ? '数据不足' :
        latest.triggered ? '本档有变化' : '可比项未触发';
      const delay = live ? ` · 延迟 ${Math.floor((latest.at - latest.last.ts) / 1000)} 秒` : '';
      const info = item ? `<small>${state} · 有效 ${item.valid}/${item.total} 档 <span>最长缺 ${item.longest} 档${delay}</span></small>` : '';
      return `<div><span>${label(c)}　${esc(name)} ${c.slice(2)}</span><span>${quote}</span>${info}</div>`;
    }).join('') || '<div class="watch-links"><a href="最新.html">复盘</a><a href="发现.html">发现</a></div>';
    $('watch-send').hidden = !api.codes.length;
    $('watch-send').disabled = unreadable;
    $('watch-clear').hidden = unreadable || !!api.codes.length;
  }
  return api;
})();
