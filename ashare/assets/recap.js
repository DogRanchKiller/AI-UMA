
document.addEventListener('click', e => {
  const t5b = e.target.closest('[data-t5-more]');
  if (t5b) {
    const box = t5b.closest('.t5');
    const open = box.classList.toggle('open');
    t5b.setAttribute('aria-expanded', String(open));
    t5b.textContent = open ? '收起' : `展开其余 ${box.querySelectorAll('li').length - 3} 个题材`;
    return;
  }
  const b = e.target.closest('button[data-more]');
  if (!b) return;
  const t = document.getElementById(b.dataset.more);
  t.hidden = !t.hidden;
  b.setAttribute('aria-expanded', String(!t.hidden));
  b.textContent = t.hidden ? b.dataset.label : '收起';
});

// —— 名单：标签切换、按行业 / 资金 / 名称筛选、点表头排序。筛选时列出全部符合的，不筛时前 SHOW 行之外收起 ——
const SHOW = __SHOW__;
const LT = document.getElementById('lt');
const F = {tab: 'all', ind: '', flow: '', q: ''}, OPEN = {};
const num = s => (s === '' || s == null) ? NaN : Number(s);

function hit(tr) {
  const d = tr.dataset;
  if (F.ind && d.ind !== F.ind) return false;
  if (F.q) {
    const q = F.q.trim().toLowerCase(), name = (tr.querySelector('td.name') || tr).textContent.toLowerCase();
    if (q && !name.includes(q) && !d.code.includes(q)) return false;
  }
  const net = num(d.net), am = num(d.am), pm = num(d.pm);
  switch (F.flow) {
    case 'in': return net > 0;
    case 'out': return net < 0;
    case 'in-out': return am > 0 && pm < 0;
    case 'out-in': return am < 0 && pm > 0;
  }
  return true;
}

function applyLists() {
  if (!LT) return;
  const on = !!(F.ind || F.flow || F.q.trim());
  let shown = 0, total = 0;
  document.getElementById('lt-copy').textContent = '';
  document.querySelectorAll('.list[data-list]').forEach(box => {
    const key = box.dataset.list, rows = [...box.querySelectorAll('tbody tr')];
    let n = 0;
    rows.forEach(tr => {
      const ok = hit(tr);
      if (ok) n++;
      tr.hidden = !ok || (!on && !OPEN[key] && n > SHOW);
    });
    const tab = document.getElementById('t-' + key);
    if (tab) tab.querySelector('b').textContent = on ? n + '/' + rows.length : rows.length;
    const none = box.querySelector('[data-none]'), more = box.querySelector('[data-rows]');
    if (none) none.hidden = n > 0 || !rows.length;
    if (more) {
      more.hidden = on || rows.length <= SHOW;
      more.setAttribute('aria-expanded', String(!!OPEN[key]));
      more.textContent = OPEN[key] ? '收起' : '展开其余 ' + (rows.length - SHOW) + ' 只';
    }
    box.hidden = key !== F.tab;
    if (key === F.tab) { shown = n; total = rows.length; }
  });
  document.querySelectorAll('#lt [role=tab]').forEach(t => {
    const active = t.dataset.tab === F.tab;
    t.setAttribute('aria-selected', String(active));
    t.tabIndex = active ? 0 : -1;
  });
  LT.querySelector('[data-f=reset]').hidden = !on;
  document.getElementById('lt-cnt').textContent = on ? '符合条件的 ' + shown + ' 只，这张名单一共 ' + total + ' 只' : '';
}

// 复制当前标签下符合筛选的全部代码（含收起的行），6 位、一行一个，可以直接粘进看盘软件的自选股
async function copyCodes() {
  const box = document.getElementById('l-' + F.tab), msg = document.getElementById('lt-copy');
  const codes = box ? [...box.querySelectorAll('tbody tr')].filter(hit).map(tr => tr.dataset.code.slice(2)) : [];
  if (!codes.length) { msg.textContent = '这张名单没有符合条件的，没复制'; return; }
  copyText(codes, msg);
}

// —— 勾选：看完一只顺手勾上，跨名单同一只票一起勾，「复制所选」按勾的先后一次复制。只在这次打开的页面里记着，刷新就没了 ——
const PICKED = new Set();
function syncPicked() {
  document.querySelectorAll('.pick-cb').forEach(cb => { cb.checked = PICKED.has(cb.closest('tr').dataset.code); });
  document.querySelectorAll('[data-auction-code]').forEach(tag => { tag.hidden = !PICKED.has(tag.dataset.auctionCode); });
  const bar = document.getElementById('lt-picked');
  if (!bar) return;
  bar.hidden = !PICKED.size;
  document.getElementById('lt-picked-n').textContent = '已选 ' + PICKED.size + ' 只';
}
document.addEventListener('change', e => {
  const cb = e.target.closest('.pick-cb');
  if (!cb) return;
  const code = cb.closest('tr').dataset.code;
  if (cb.checked) PICKED.add(code); else PICKED.delete(code);
  syncPicked();
});

async function copyText(codes, msg) {
  const text = codes.join('\n');
  let ok = false;
  try { await navigator.clipboard.writeText(text); ok = true; } catch (err) {
    // 线上版在 iframe 里、或者浏览器不给剪贴板权限时，退回老办法
    const t = document.createElement('textarea');
    t.value = text; t.readOnly = true; t.className = 'sr';
    document.body.appendChild(t); t.select();
    try { ok = document.execCommand('copy'); } catch (err2) { ok = false; }
    t.remove();
  }
  msg.textContent = ok ? '已复制 ' + codes.length + ' 只的代码，一行一个' : '浏览器不让复制，请手动选：' + codes.join(' ');
}

function setFilter(k, v) {
  F[k] = v;
  const el = LT.querySelector('[data-f=' + k + ']');
  if (el && el.value !== v) el.value = v;
  applyLists();
}

if (LT) {
  LT.addEventListener('click', e => {
    const t = e.target.closest('[data-tab]');
    if (t) { F.tab = t.dataset.tab; applyLists(); }
    if (e.target.closest('[data-f=reset]')) {
      for (const key of ['ind', 'flow', 'q']) { F[key] = ''; LT.querySelector('[data-f=' + key + ']').value = ''; }
      applyLists();
      LT.querySelector('[data-f=q]').focus();
    }
    if (e.target.closest('[data-f=copy]')) copyCodes();
    if (e.target.closest('[data-f=copy-picked]')) copyText(Array.from(PICKED, c => c.slice(2)), document.getElementById('lt-copy'));
    if (e.target.closest('[data-f=clear-picked]')) { PICKED.clear(); syncPicked(); document.getElementById('lt-copy').textContent = ''; }
  });
  LT.addEventListener('keydown', e => {
    const t = e.target.closest('[role=tab]');
    if (!t || !['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return;
    e.preventDefault();
    const tabs = [...LT.querySelectorAll('[role=tab]')], i = tabs.indexOf(t);
    const next = e.key === 'Home' ? tabs[0] : e.key === 'End' ? tabs[tabs.length - 1]
      : tabs[(i + (e.key === 'ArrowRight' ? 1 : tabs.length - 1)) % tabs.length];
    next.focus(); next.click();
  });
  LT.querySelectorAll('select[data-f]').forEach(el => el.addEventListener('change', () => setFilter(el.dataset.f, el.value)));
  LT.querySelector('input[data-f]').addEventListener('input', e => setFilter('q', e.target.value));
  applyLists();
}

document.addEventListener('click', e => {
  const more = e.target.closest('[data-rows]');
  if (more) { const k = more.closest('.list').dataset.list; OPEN[k] = !OPEN[k]; applyLists(); return; }
  const jump = e.target.closest('button[data-jump]');
  if (jump && LT) {
    F.tab = jump.dataset.jump;
    applyLists();
    document.getElementById('t-' + F.tab).focus({preventScroll: true});
    document.getElementById('lists').scrollIntoView({block: 'start'});
    return;
  }
  const ind = e.target.closest('button[data-ind]');
  if (ind && LT) {
    F.tab = 'all';
    setFilter('ind', ind.dataset.ind);
    document.getElementById('t-all').focus({preventScroll: true});
    document.getElementById('lists').scrollIntoView({block: 'start'});
    return;
  }
  const b = e.target.closest('button[data-sort]');
  if (!b) return;
  const th = b.closest('th'), table = th.closest('table'), body = table.tBodies[0], i = Number(b.dataset.sort);
  const dir = th.getAttribute('aria-sort') === 'descending' ? 'ascending' : 'descending';
  table.querySelectorAll('thead th').forEach(x => x.setAttribute('aria-sort', 'none'));
  th.setAttribute('aria-sort', dir);
  const val = tr => tr.cells[i].dataset.v ?? '';
  const sign = dir === 'ascending' ? 1 : -1;
  const rows = [...body.rows].sort((a, c) => {
    const x = val(a), y = val(c), nx = num(x), ny = num(y);
    if (x === '' || y === '') return (x === '') - (y === '');          // 空的总在最后
    if (!isNaN(nx) && !isNaN(ny)) return (nx - ny) * sign;
    return x.localeCompare(y, 'zh-CN') * sign;
  });
  rows.forEach(tr => body.appendChild(tr));
  applyLists();
});

// —— 最新.html 过期提示：复盘日之后又有工作日过了 16:30（北京时间），复盘还没换。存档页（日期.html）不提示 ——
(() => {
  const el = document.getElementById('stale');
  if (!el || /\d{4}-\d{2}-\d{2}\.html$/.test(decodeURIComponent(location.pathname))) return;
  const DAY = 86400e3, now = new Date(Date.now() + 8 * 3600e3), today = now.toISOString().slice(0, 10);
  const late = now.getUTCHours() * 60 + now.getUTCMinutes() >= 990;
  const wk = d => d.slice(5) + ' 周' + '日一二三四五六'[new Date(d + 'T00:00:00Z').getUTCDay()];
  let n = 0;
  for (let t = Date.parse(el.dataset.day + 'T00:00:00Z') + DAY; ; t += DAY) {
    const d = new Date(t), iso = d.toISOString().slice(0, 10);
    if (iso > today || (iso === today && !late)) break;
    if (![0, 6].includes(d.getUTCDay())) n += 1;
  }
  if (!n) return;
  el.innerHTML = '这是 ' + wk(el.dataset.day) + ' 收盘的复盘，之后又过了 ' + n + ' 个工作日的收盘。不是放假的话，'
    + '就是复盘没更新，去<a href="历史.html" data-v="历史">历史页</a>看运行状态。';
  el.hidden = false;
})();
