(() => {
  const $ = id => document.getElementById(id);
  const {days, kinds, next} = JSON.parse($('messages').textContent);
  $('messages').textContent = '';
  const esc = s => String(s).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;');
  const names = ids => ids.map(i => kinds[i]).join('、');
  const storageKey = 'ashare.messages.read.v1';
  const unavailable = () => $('storage').textContent = '浏览器无法保存已读，关闭页面后可能丢失。';
  let saved = {}, read, day, filtered, limit, minute = '';
  try {
    const stored = JSON.parse(localStorage.getItem(storageKey) || '{}');
    for (const d of days) saved[d.day] = Array.isArray(stored[d.day]) ? stored[d.day] : [];
  } catch { unavailable(); }
  // 每日只存当前五日窗口内的已读键。主板代码和时分秒均为六位，合并后仍是安全整数。
  function readKey(row) {
    return row.code ? Number(row.code.slice(2)+row.at.replaceAll(':','').padEnd(6,'0')).toString(36) : row.key;
  }
  function mark(rows) {
    for (const row of rows) read.add(readKey(row));
    saved[day.day] = [...read];
    try { localStorage.setItem(storageKey, JSON.stringify(saved)); } catch { unavailable(); }
  }
  function sampling(now) {
    const stamp = new Date(now+8*3600000).toISOString(), date = stamp.slice(0,10), hm = stamp.slice(11,16);
    const head = days[0];
    if (day === head && date > head.day && (!next || date > next || (date === next && hm > '09:30')))
      return next ? `自 ${next} 开盘后未见新档，刷新核对是否停采。` : '跨日开市时间待核，当前仅供回看。';
    if (date !== day.day) return '历史回看 · 仅代表当时状态。';
    if (hm < day.through) return '设备时间早于记录，请核对时钟。';
    const lunch = hm > '11:30' && hm <= '13:00', close = hm > '15:00';
    const due = close ? '15:00' : lunch ? '11:30' : new Date(now+8*3600000-60000).toISOString().slice(11,16);
    if (day.through < due) return `本页未更新到 ${due} 档，刷新后仍落后可能已停采。`;
    const status = close ? '已收盘' : lunch ? '午休' : '盘中';
    if (!day.usable) return status+' · 本档无可核报价，无法判断有无变化。';
    const changed = day.rows.some(r => r.code && r.at.slice(0,5) === day.through);
    return `${status} · 本档可核 ${day.usable}/${day.sampled} 只` +
      (changed ? '，有观察变化。' : '，可核范围内无新变化。');
  }
  function updateClock() {
    const now = Date.now(), bj = new Date(now + 8*3600000).toISOString();
    $('sampling').textContent = minute ? `回看 ${minute} · 以下为该分钟的新变化和持续缺数。` : sampling(now);
    for (const [i, el] of $('preview').querySelectorAll('small').entries()) {
      const p = day.previews[i];
      const current = day === days[0] && !day.reconstructed && day.day === bj.slice(0,10) &&
        p.time === day.through && p.time === bj.slice(11,16);
      el.textContent = !p.active.length ? '机会已撤下' : current ? '当前分钟' : '已过期';
    }
  }
  function detail(row, index) {
    const {at, end, code, tags, changes, current} = row;
    const title = esc(row.title) + (code ? ' '+code.slice(2) : '');
    const time = end && end !== at ? at+'–'+end : at;
    const status = !code ? `缺数 · ${esc(row.reason)} · ${row.slots} 档` : changes.map(([tag,text,ids]) =>
      (tag === '重观' ? '' : tag+' · ')+text+(ids.length ? '：'+names(ids) : '')).join('；');
    let state = '';
    if (code && (tags.includes('机会') || tags.includes('重观')))
      state = `<span class="meta">${current.length ? row.checked+' 时符合：'+names(current) : '这次观察已结束或中断'}</span>`;
    const source = code ? `${row.outside ? '主板轮巡' : '固定名单'} · 腾讯${row.received ? '报价，收到 '+row.received : '采样'} · 日线截至 ${day.prior || '待核'}` : '腾讯 · 本机分钟档';
    const basis = code ? esc(row.basis) : (row.hits ? `该时段共 ${row.hits} 股次无法核对。` : '无法确认缺档期间的条件变化。');
    return `<details data-index="${index}"><summary><span class="row"><b>${title}</b><small><span class="new">${read.has(readKey(row)) ? '' : '未读 · '}</span>${time}</small></span>
      <span class="meta">${status}</span>${state}</summary><p>${source}</p><p>${basis}</p>
      <a class="link" href="盘中跟踪.html#${day.day}${code ? '/'+code : ''}">${code ? '查看该股当日记录' : '查看当日覆盖'}</a></details>`;
  }
  function counts() {
    const remaining = filtered.filter(r => !read.has(readKey(r))).length;
    $('count').textContent = (minute ? minute+' · ' : '') + `${filtered.length} 条 · ${remaining} 未读`;
    $('mark').disabled = !remaining;
    $('mark').hidden = !remaining;
  }
  function render(more=false) {
    limit = more === true ? limit+30 : 30;
    const tag = $('category').value, q = $('search').value.trim().toUpperCase();
    // 筛选仅随本标签的刷新和返回保留，不写入已读账本或分享地址。
    const hash = minute || day !== days[0] ? '#'+day.day+(minute ? '/'+minute : '') : '';
    history.replaceState({tag, query:$('search').value, unread:$('unread').checked}, '', hash || location.href.split('#')[0]);
    $('reset').hidden = !minute && !q && tag === '全部' && !$('unread').checked;
    filtered = day.rows.filter(r => (!minute || r.at.slice(0,5) === minute || continues(r, minute)) && (tag === '全部' || r.tags.includes(tag)) &&
      (!$('unread').checked || !read.has(readKey(r))) && (r.title+(r.code || '')).toUpperCase().includes(q));
    counts();
    $('feed').innerHTML = filtered.slice(0,limit).map(detail).join('') || '<p class="note">没有符合筛选的记录。</p>';
    $('more').hidden = filtered.length <= limit;
  }
  // 后续分钟回看共用缺口起点的记录和已读键，不追加通知。
  function continues(row, hm) {
    return row.end && row.at < hm && hm <= row.end;
  }
  function changeDay() {
    day = days[$('date').selectedIndex];
    read = new Set(saved[day.day]);
    $('asof-note').textContent = `腾讯 · 北京时间 ${day.day} · 记录截至 ${day.through}`+(day.reconstructed ? ' · 旧档回放' : '');
    $('radar').href = '盘中跟踪.html#'+day.day;
    const gaps = day.rows.filter(r => r.slots > 1);
    const times = new Set(day.rows.map(r => r.at.slice(0,5)));
    for (const gap of gaps) {
      const start = Date.parse(`${day.day}T${gap.at}:00Z`);
      for (let i = 1; i < gap.slots; i++) times.add(new Date(start+i*60000).toISOString().slice(11,16));
    }
    $('minute').replaceChildren(new Option('全部',''));
    for (const time of [...times].sort().reverse()) $('minute').add(new Option(time,time));
    if (minute && !times.has(minute)) {
      minute = '';
      $('asof-note').textContent += ' · 该分钟没有可回看的记录，已取消分钟筛选';
    }
    $('minute').value = minute;
    $('preview').innerHTML = day.previews.map(p => {
      const tags = p.text.split('有变化')[0];
      const withdrawn = tags.includes('机会') && !p.active.includes('机会') && p.active.length;
      const ongoing = !tags.includes('缺数') && gaps.some(r => continues(r, p.time));
      return `<button class="link" data-minute="${p.time}"><span>${p.time}　${esc(tags)}${withdrawn ? '（机会已撤下）' : ''}${ongoing ? ' · 仍有缺数' : ''}</span><small></small></button>`;
    }).join('') || '<p>当日暂无通知预览。</p>';
    $('preview').scrollTop = 0;
    updateClock();
    render();
  }
  days.forEach(d => $('date').add(new Option(d.day,d.day)));
  function openRoute() {
    const [date, hm] = location.hash.slice(1).split('/');
    const match = days.find(d => d.day === date);
    const state = match || !date ? history.state : null;
    $('date').value = (match || days[0]).day;
    minute = match && hm || '';
    $('category').value = state?.tag || '全部';
    $('search').value = state?.query || '';
    $('unread').checked = !!state?.unread;
    changeDay();
    if (date && !match) $('asof-note').textContent += ' · 链接日期不在回看范围，显示最近一档';
  }
  $('date').onchange = () => { minute = ''; changeDay(); };
  function selectMinute(time) {
    $('minute').value = minute = time;
    updateClock();
    render();
  }
  $('minute').onchange = () => selectMinute($('minute').value);
  function showMinute(time) {
    $('category').selectedIndex = 0;
    $('unread').checked = false;
    $('search').value = '';
    $('phone').open = false;
    selectMinute(time);
    $(time ? 'reset' : 'search').focus();
  }
  $('preview').onclick = e => {
    const b = e.target.closest('[data-minute]');
    if (b) showMinute(b.dataset.minute);
  };
  $('reset').onclick = () => showMinute('');
  $('category').onchange = $('unread').onchange = $('search').oninput = render;
  $('more').onclick = () => render(true);
  $('feed').addEventListener('toggle', e => {
    const el = e.target;
    if (!el.isConnected) return;
    if (!el.open) {
      if ($('unread').checked) render();
      return;
    }
    mark([filtered[el.dataset.index]]);
    el.querySelector('.new').textContent = '';
    counts();
  }, true);
  $('mark').onclick = () => { mark(filtered); render(); };
  $('refresh').onclick = () => location.reload();
  window.addEventListener('hashchange', openRoute);
  openRoute();
  setInterval(updateClock, 30000);
  window.addEventListener('pageshow', updateClock);
})();
