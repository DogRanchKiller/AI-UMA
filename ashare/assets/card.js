
// —— 个股卡：点名单里的一行、梯队里的一行或「去哪了」里的名字，弹出近 60 个交易日的 K 线、均线、量和几句走势描述 ——
const CARDS = JSON.parse((document.getElementById('cards') || {}).textContent || '{}');
const DLG = document.getElementById('card');
const C = {list: [], i: 0};
const esc = s => String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'})[c]);
const pc = (v, d = 1) => v == null ? '—' : (v > 0 ? '+' : '') + v.toFixed(d) + '%';
const cls = v => v > 0 ? 'up' : v < 0 ? 'down' : '';

function svg(k) {
  const n = k.c.length, W = 640, H = 210, G = 10, VH = 54, R = 50, P = 6;
  const vals = [...k.h, ...k.l, ...k.ma5, ...k.ma10, ...k.ma20].filter(v => v != null);
  const hi = Math.max(...vals), lo = Math.min(...vals), span = (hi - lo) || 1;
  const step = (W - P - R) / n, bw = Math.max(1, step * 0.64), vmax = Math.max(...k.v, 1);
  const x = i => P + i * step + (step - bw) / 2, xc = i => P + (i + .5) * step;
  const y = v => P + (H - 2 * P) * (hi - v) / span, vy = v => H + G + VH - v / vmax * VH;
  let g = '';
  for (let i = 0; i < n; i++) {
    const o = k.o[i], c = k.c[i];
    const s = c > o ? 'up' : c < o ? 'down' : (k.pct[i] > 0 ? 'up' : k.pct[i] < 0 ? 'down' : 'flat');
    const top = y(Math.max(o, c)), h = Math.max(1, Math.abs(y(o) - y(c)));
    g += `<line class="${s}" x1="${xc(i)}" x2="${xc(i)}" y1="${y(k.h[i])}" y2="${y(k.l[i])}"/>` +
         `<rect class="${s}${c > o ? ' hollow' : ''}" x="${x(i)}" y="${top}" width="${bw}" height="${h}"/>` +
         `<rect class="${s} vol" x="${x(i)}" y="${vy(k.v[i])}" width="${bw}" height="${H + G + VH - vy(k.v[i])}"/>`;
    if (k.zt[i]) g += `<circle class="zt" cx="${xc(i)}" cy="${Math.max(3, y(k.h[i]) - 5)}" r="2.4"/>`;
  }
  const line = (m, c) => '<polyline class="' + c + '" points="' +
    m.map((v, i) => v == null ? '' : xc(i).toFixed(1) + ',' + y(v).toFixed(1)).filter(Boolean).join(' ') + '"/>';
  g += line(k.ma5, 'l5') + line(k.ma10, 'l10') + line(k.ma20, 'l20');
  const ax = (v, t) => `<text class="ax" x="${W - R + 6}" y="${t}">${v.toFixed(2)}</text>`;
  g += ax(hi, P + 8) + ax(lo, H - P) + `<line class="grid" x1="${P}" x2="${W - R}" y1="${H + G / 2}" y2="${H + G / 2}"/>`;
  const days = [0, Math.floor((n - 1) / 2), n - 1].filter((v, i, a) => a.indexOf(v) === i);
  const anchor = i => i === 0 ? 'start' : i === n - 1 ? 'end' : 'middle';
  g += days.map(i => `<text class="ax" text-anchor="${anchor(i)}" x="${i === 0 ? P : i === n - 1 ? W - R : xc(i)}" ` +
                     `y="${H + G + VH + 14}">${k.d[i]}</text>`).join('');
  g += `<line id="card-x" class="cross" x1="0" x2="0" y1="${P}" y2="${H + G + VH}" visibility="hidden"/>`;
  return `<svg viewBox="0 0 ${W} ${H + G + VH + 18}" role="img" aria-label="近 ${n} 个交易日 K 线">${g}</svg>`;
}

function tip(k, i) {
  const p = x => x == null ? '—' : x.toFixed(2);
  const v = k.v[i] == null ? '—' : k.v[i] >= 1e4 ? (k.v[i] / 1e4).toFixed(1) + ' 万手' : k.v[i] + ' 手';
  return `<b>${k.d[i]}</b> 开 ${p(k.o[i])} 高 ${p(k.h[i])} 低 ${p(k.l[i])} ` +
         `收 ${p(k.c[i])} <span class="${cls(k.pct[i])}">${pc(k.pct[i])}</span> 量 ${v}` + (k.zt[i] ? ' · 涨停' : '');
}

function descs(k) {
  const d = k.desc || {}, out = [];
  if (k.stale) return `<li>本日无有效日线，图表截至 ${esc(k.d[k.d.length - 1])}</li>`;
  const order = {多头: '均线多头排列（5 日 > 10 日 > 20 日）', 空头: '均线空头排列（5 日 < 10 日 < 20 日）', 缠绕: '均线缠绕'};
  if (d.order) out.push([order[d.order] || d.order, d.order === '多头' ? 'up' : d.order === '空头' ? 'down' : '']);
  if (d.r20 != null) out.push([`近 20 个交易日 ${pc(d.r20)}`, cls(d.r20)]);
  if (d.hi60 != null) out.push([`距近 ${k.c.length} 根日线盘中最高（含当日）约 ${pc(d.hi60)}`, '']);
  if (d.vol != null) out.push([`近 5 天的量是之前 20 天的 ${d.vol.toFixed(2)} 倍`, '']);
  if (d.last_zt === 0) out.push(['今天涨停', 'up']);
  else if (d.last_zt != null) out.push([`${d.last_zt} 个交易日前涨停过`, '']);
  else out.push([`近 ${k.c.length} 天没涨停`, '']);
  if (d.zt60) out.push([`近 ${k.c.length} 天涨停 ${d.zt60} 次`, '']);
  return out.map(([t, c]) => `<li class="${c}">${esc(t)}</li>`).join('');
}

function show(code) {
  const m = CARDS[code];
  if (!m) return;
  const k = m.k;
  const study = document.getElementById('card-review');
  if (study) {
    study.hidden = !document.querySelector(`#l-all tr[data-code="${code}"]`);
    study.href = `AI研究.html#${study.dataset.day}/${code}`;
  }
  const stock = document.getElementById('card-stock');
  if (stock && document.querySelector('.views a[data-v="个股分析"]')) {
    stock.hidden = false;
    stock.dataset.stock = code;
    stock.href = `个股分析.html#${code}`;
  }
  const detail = document.getElementById('card-decision');
  if (detail && document.querySelector('.views a[data-v="决策"]')) detail.href = `决策.html#overview/${code}`;
  else if (detail) detail.hidden = true;
  document.getElementById('card-name').innerHTML = esc(m.name) + ` <small>${esc(code.slice(2))}${m.ind ? ' · ' + esc(m.ind) : ''}</small>`;
  document.getElementById('card-tags').innerHTML = m.tags.map(t => `<span class="pill">${esc(t)}</span>`).join('');
  const box = document.getElementById('card-chart'), tipEl = document.getElementById('card-tip');
  if (k && k.c && k.c.length) {
    box.innerHTML = svg(k);
    tipEl.innerHTML = tip(k, k.c.length - 1);
    document.getElementById('card-desc').innerHTML = descs(k);
    const el = box.querySelector('svg'), cross = box.querySelector('#card-x');
    const at = e => {
      const r = el.getBoundingClientRect(), W = 640, P = 6, R = 50;
      const i = Math.max(0, Math.min(k.c.length - 1, Math.floor(((e.clientX - r.left) * W / r.width - P) / ((W - P - R) / k.c.length))));
      const cx = P + (i + .5) * (W - P - R) / k.c.length;
      cross.setAttribute('x1', cx); cross.setAttribute('x2', cx); cross.setAttribute('visibility', 'visible');
      tipEl.innerHTML = tip(k, i);
    };
    el.addEventListener('pointermove', at);
    el.addEventListener('pointerdown', at);
  } else {
    box.innerHTML = '<p class="empty">本地没有这只票的日线。</p>';
    tipEl.textContent = '';
    document.getElementById('card-desc').innerHTML = '';
  }
  document.getElementById('card-facts').innerHTML =
    m.facts.map(([t, v, c]) => `<div><dt>${esc(t)}</dt><dd class="${c}">${esc(v)}</dd></div>`).join('');
  const sealNote = document.getElementById('card-seal');
  if (sealNote) sealNote.hidden = !m.facts.some(f => f[0] === '末封' && f[1] !== '—');
  document.getElementById('card-pos').textContent = C.list.length > 1 ? (C.i + 1) + ' / ' + C.list.length : '';
  DLG.querySelectorAll('[data-step]').forEach(b => b.hidden = C.list.length < 2);
}

function step(d) {
  if (C.list.length < 2) return;
  C.i = (C.i + d + C.list.length) % C.list.length;
  show(C.list[C.i]);
}

document.addEventListener('click', e => {
  if (!DLG || e.target.closest('button[data-sort], button[data-more], button[data-rows], button[data-ind], a, dialog, input, label')) return;
  const el = e.target.closest('[data-code]');
  if (!el || !CARDS[el.dataset.code]) return;
  const scope = el.closest('table, .fgrp, .ladder-chips') || document;
  C.list = [...scope.querySelectorAll('[data-code]')].filter(x => !x.closest('[hidden]') && CARDS[x.dataset.code]).map(x => x.dataset.code);
  C.i = Math.max(0, C.list.indexOf(el.dataset.code));
  show(el.dataset.code);
  if (!DLG.open) {
    const trigger = el.querySelector('.stock-name') || el;
    trigger.focus({preventScroll: true});
    DLG.showModal();
  }
});

if (DLG) {
  DLG.addEventListener('click', e => {
    if (e.target === DLG || e.target.closest('[data-close]')) DLG.close();
    const s = e.target.closest('[data-step]');
    if (s) step(Number(s.dataset.step));
  });
  DLG.addEventListener('keydown', e => {
    if (e.key === 'ArrowLeft') step(-1);
    if (e.key === 'ArrowRight') step(1);
  });
  document.querySelectorAll('tr[data-code]').forEach(tr => { if (CARDS[tr.dataset.code]) tr.classList.add('pick'); });
}
