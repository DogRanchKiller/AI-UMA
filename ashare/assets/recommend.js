// 仅在已核对的目标交易日取报价；未覆盖的年份、旧回执日期冲突时留空。
(() => {
  const {target, codes} = JSON.parse(document.getElementById('rc-data').textContent);
  const tip = document.getElementById('rc-live-tip');
  if (!tip) return;
  const cells = new Map([...document.querySelectorAll('.rc-now')].map(el => [el.dataset.c, el]));
  function reveal(hash) {
    const item = document.getElementById(hash.slice(1));
    if (!item || !item.matches('.rc-item')) return;
    item.open = true;
    item.querySelector('summary').focus({preventScroll: true});
    item.scrollIntoView({block: 'start'});
  }
  document.querySelectorAll('.rc-row a').forEach(a => a.addEventListener('click', () => reveal(a.hash)));
  addEventListener('hashchange', () => reveal(location.hash));
  reveal(location.hash);
  if (!target) {
    tip.textContent = '目标交易日待核，现价留空。';
    return;
  }

  const bj = () => new Date(Date.now() + 8 * 3600e3).toISOString();
  let busy = false, lastTry = -Infinity, timer;
  function clear() {
    for (const cell of cells.values()) {
      cell.textContent = '—';
      cell.title = '';
      cell.className = 'rc-now';
    }
  }
  function show(text, now) {
    clear();
    const date = target.replaceAll('-', '');
    let got = 0;
    for (const line of text.split(';')) {
      const pair = line.trim().match(/^v_(s[hz]\d{6})="([^"]*)"$/);
      if (!pair || !cells.has(pair[1])) continue;
      const v = pair[2].split('~'), stamp = v[30] || '', price = Number(v[3]);
      if (v[2] !== pair[1].slice(2) || !/^\d{14}$/.test(stamp) || !stamp.startsWith(date)
          || v[40] === 'S' || !Number.isFinite(price) || price <= 0) continue;
      const time = stamp.slice(8, 10) + ':' + stamp.slice(10, 12) + ':' + stamp.slice(12, 14);
      const lag = now - Date.parse(target + 'T' + time + '+08:00');
      if (!(lag >= -30000 && lag <= 120000) || time < '09:25:00') continue;
      const cell = cells.get(pair[1]), pct = Number(v[32]);
      cell.classList.add(pct > 0 ? 'up' : pct < 0 ? 'down' : 'muted');
      cell.textContent = price.toFixed(2);
      cell.title = '腾讯报价 ' + time;
      got++;
    }
    tip.textContent = `腾讯报价 ${bj().slice(11, 16)} · ${got}/${codes.length} 只 · 缺失或过期显示 —`;
  }
  async function refresh() {
    clearTimeout(timer);
    if (document.hidden || busy) return;
    const now = bj(), date = now.slice(0, 10), time = now.slice(11, 16);
    const trading = date === target && ((time >= '09:25' && time <= '11:30') || (time >= '13:00' && time <= '15:00'));
    if (!trading) {
      clear();
      const past = date > target || (date === target && time > '15:00');
      tip.textContent = past ? `${target} 报价时段已结束。` : `${target} 交易时段更新现价，休市时留空。`;
      if (!past) timer = setTimeout(refresh, 60000);
      return;
    }
    const delay = lastTry + 60000 - Date.now();
    if (delay > 0) { timer = setTimeout(refresh, delay); return; }
    busy = true;
    lastTry = Date.now();
    const ctl = new AbortController(), timeout = setTimeout(() => ctl.abort(), 10000);
    try {
      const res = await fetch('https://qt.gtimg.cn/q=' + codes.join(','), {cache: 'no-store', signal: ctl.signal});
      if (!res.ok) throw Error();
      show(new TextDecoder('gbk').decode(await res.arrayBuffer()), Date.now());
    } catch {
      clear();
      tip.textContent = '腾讯报价暂不可用，一分钟后重试。';
    } finally {
      busy = false;
      clearTimeout(timeout);
      timer = setTimeout(refresh, 60000);
    }
  }
  document.addEventListener('visibilitychange', refresh);
  refresh();
})();

// 日期下标是唯一横轴，缩短区间时不截断均线的计算历史。
document.querySelectorAll('.rc-chart').forEach(chart => {
  const k = JSON.parse(chart.querySelector('.rc-series').textContent);
  const plot = chart.querySelector('.rc-plot'), read = chart.querySelector('.rc-read');
  const n = k.d.length, periods = [5, 10, 20];
  const price = v => v == null ? '—' : v.toFixed(2);
  const direction = v => v > 0 ? 'up' : v < 0 ? 'down' : 'rc-flat';
  let first = 0, index = n - 1, step, guide;
  const x = i => 3 + (i - first + .5) * step;

  function select(i) {
    index = Math.min(n - 1, Math.max(first, i));
    const latest = index === n - 1 && k.closePct != null;
    const p = latest ? k.closePct : k.pct[index], v = k.v[index];
    const pct = p == null ? '—' : (p > 0 ? '+' : '') + p.toFixed(latest ? 2 : 1) + '%';
    const ma = periods.map(m => `<span><i class="l${m}"></i>MA${m} <b>${price(k['ma' + m][index])}</b></span>`);
    read.innerHTML = `<div class="rc-current"><span>${k.d[index]}</span> <span>收盘 <strong>${price(k.c[index])}</strong></span>
      <b class="${direction(p)}">${pct}</b> ${k.zt[index] ? '<b class="up">涨停</b>' : ''}</div>
      <div class="rc-ohl"><span>开 <b>${price(k.o[index])}</b></span> <span>高 <b>${price(k.h[index])}</b></span>
      <span>低 <b>${price(k.l[index])}</b></span> <span>量 <b>${v == null ? '—' : v.toLocaleString('zh-CN') + ' 手'}</b></span></div>
      <div class="rc-ma">${ma.join(' ')}</div>`;
    plot.setAttribute('aria-valuenow', index - first + 1);
    plot.setAttribute('aria-valuetext', read.textContent.trim().replace(/\s+/g, '，'));
    guide.setAttribute('transform', `translate(${x(index)} 0)`);
  }

  function draw() {
    const w = plot.clientWidth, h = plot.clientHeight;
    if (!w) return; // 折叠的候选等展开后再画
    const right = w - 54, bottom = h - 26, volumeH = h >= 310 ? 68 : 54;
    const top = 12, end = bottom - volumeH - 18;
    const count = Number(chart.querySelector('.rc-range input:checked')?.value || n);
    first = n - count;
    step = (right - 3) / count;
    const bw = Math.min(24, step * .64);
    const values = ['o', 'h', 'l', 'c', 'ma5', 'ma10', 'ma20'].flatMap(key => k[key].slice(first)).filter(Number.isFinite);
    const low = Math.min(...values), high = Math.max(...values);
    const pad = Math.max((high - low) * .04, high * .002, .02);
    const lo = Math.max(0, low - pad), hi = high + pad;
    const y = v => top + (hi - v) / (hi - lo) * (end - top);
    const volumes = k.v.slice(first).filter(Number.isFinite);
    const peak = Math.max(0, ...volumes);
    const vmax = peak >= 10000 ? Math.ceil(peak / 10000) * 10000 : peak;
    const bars = [], grid = [], lines = [], dots = [];
    const tick = (v, label) => {
      grid.push(`<path d="M3 ${v}H${right}"/><text x="${w - 1}" y="${v + 4}" text-anchor="end">${label}</text>`);
    };
    // 用整分确定刻度，平盘和几分钱的小波动也不会出现相同的价签。
    const gap = Math.max(1, (hi - lo) * 100 / 4.5), base = 10 ** Math.floor(Math.log10(gap));
    const unit = Math.round([1, 2, 2.5, 5, 10].map(m => m * base)
      .reduce((a, b) => Math.abs(b - gap) < Math.abs(a - gap) ? b : a));
    for (let v = Math.ceil(lo * 100 / unit) * unit; v <= hi * 100; v += unit) tick(y(v / 100), price(v / 100));
    if (vmax) tick(bottom - volumeH, vmax >= 10000 ? `${vmax / 10000} 万手` : `${vmax} 手`);
    tick(bottom, volumes.length ? '0' : '量缺失');
    const ticks = Math.min(count, Math.max(2, Math.min(7, Math.floor(right / 65))));
    for (let t = 0; t < ticks; t++) {
      const i = first + Math.round(t * (count - 1) / Math.max(1, ticks - 1));
      if (t && t < ticks - 1) grid.push(`<path class="rc-vline" d="M${x(i)} ${top}V${bottom}"/>`);
      grid.push(`<text x="${Math.max(20, Math.min(right - 17, x(i)))}" y="${h - 5}" text-anchor="middle">${k.d[i]}</text>`);
    }
    for (let i = first; i < n; i++) {
      const o = k.o[i], c = k.c[i], v = k.v[i], mid = x(i), left = mid - bw / 2;
      const dir = direction(o == null || c == null || c === o ? k.pct[i] : c - o);
      if (v > 0) {
        const height = v / vmax * volumeH;
        bars.push(`<rect class="rc-vol ${dir}" x="${left}" y="${bottom - height}" width="${bw}" height="${height}"/>`);
      }
      if (c == null) continue;
      if (o != null && k.h[i] != null && k.l[i] != null) {
        const height = Math.max(1, Math.abs(y(o) - y(c)));
        bars.push(`<path class="${dir}" d="M${mid} ${y(k.h[i])}V${y(k.l[i])}"/>
          <rect class="rc-body-k ${dir}${c > o ? ' hollow' : ''}" x="${left}" y="${y(Math.max(o, c))}" width="${bw}" height="${height}"/>`);
      } else {
        bars.push(`<circle class="${dir}" cx="${mid}" cy="${y(c)}" r="2"/>`);
      }
      if (k.zt[i]) dots.push(`<circle class="rc-zt" cx="${mid}" cy="${y(k.h[i] ?? c) - 6}" r="${Math.min(3, step * .48)}"/>`);
    }
    for (const m of periods) {
      const ma = k['ma' + m];
      let d = '';
      for (let i = first; i < n; i++) {
        if (ma[i] != null) d += `${i === first || ma[i - 1] == null ? 'M' : 'L'}${x(i)} ${y(ma[i])}`;
      }
      if (d) lines.push(`<path class="l${m}" d="${d}"/>`);
    }
    plot.innerHTML = `<svg aria-hidden="true" viewBox="0 0 ${w} ${h}"><g class="rc-grid">${grid.join('')}</g>
      <g class="rc-bars">${bars.join('')}</g><g class="rc-lines">${lines.join('')}</g>${dots.join('')}
      <path class="rc-guide" d="M0 4V${bottom}"/></svg>`;
    guide = plot.querySelector('.rc-guide');
    const flags = k.zt.slice(first);
    const zt = flags.length && flags.every(v => v != null) ? flags.filter(Boolean).length : '—';
    chart.querySelector('.rc-limit').textContent = `近 ${count} 日收盘涨停 ${zt} 次`;
    plot.setAttribute('aria-valuemax', count);
    select(index);
  }

  function point(e) {
    const i = first + Math.floor((e.clientX - plot.getBoundingClientRect().left - 3) / step);
    if (i !== index) select(i);
  }
  chart.addEventListener('change', () => { index = n - 1; draw(); });
  plot.addEventListener('pointerdown', point);
  plot.addEventListener('pointermove', point);
  plot.addEventListener('pointerleave', e => { if (e.pointerType === 'mouse') select(n - 1); });
  plot.addEventListener('pointercancel', () => select(n - 1));
  plot.addEventListener('keydown', e => {
    const next = {ArrowLeft: index - 1, ArrowRight: index + 1, ArrowDown: index - 1, ArrowUp: index + 1,
      Home: first, End: n - 1, Escape: n - 1}[e.key];
    if (next == null || e.altKey || e.metaKey || e.ctrlKey) return;
    e.preventDefault();
    select(next);
  });
  chart.hidden = false;
  new ResizeObserver(draw).observe(plot);
});
