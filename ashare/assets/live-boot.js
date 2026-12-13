
// —— 线上版：data.json 用密码加密（online.seal），这里一步步对着解开 ——
const UTF8 = new TextEncoder(), KEY_STORE = 'ashare-live-key';
const b64 = s => Uint8Array.from(atob(s), c => c.charCodeAt(0));
const unb64 = b => btoa(String.fromCharCode(...b));
function cat(...xs) {
  const out = new Uint8Array(xs.reduce((n, x) => n + x.length, 0));
  let i = 0;
  for (const x of xs) { out.set(x, i); i += x.length; }
  return out;
}
const hmacKey = raw => crypto.subtle.importKey('raw', raw, {name: 'HMAC', hash: 'SHA-256'}, false, ['sign', 'verify']);
const hmac = async (k, msg) => new Uint8Array(await crypto.subtle.sign('HMAC', k, msg));

async function derive(pw, salt, iter) {
  const k = await crypto.subtle.importKey('raw', UTF8.encode(pw), 'PBKDF2', false, ['deriveBits']);
  return new Uint8Array(await crypto.subtle.deriveBits({name: 'PBKDF2', hash: 'SHA-256', salt: b64(salt), iterations: iter}, k, 256));
}

// 密钥不对、或者文件不完整时返回 null
async function unseal(box, raw) {
  const k = await hmacKey(raw);
  const encK = await hmacKey(await hmac(k, UTF8.encode('enc'))), macK = await hmacKey(await hmac(k, UTF8.encode('mac')));
  const nonce = b64(box.nonce), ct = b64(box.data);
  if (!(await crypto.subtle.verify('HMAC', macK, b64(box.tag), cat(nonce, ct)))) return null;
  const blocks = await Promise.all(Array.from({length: Math.ceil(ct.length / 32)}, (_, i) => {
    const n = new Uint8Array(4);
    new DataView(n.buffer).setUint32(0, i);
    return hmac(encK, cat(nonce, n));
  }));
  let plain = ct.map((b, i) => b ^ blocks[i >> 5][i & 31]);
  if (box.z === 'gzip') {     // pages.json 加密前先压缩过（iPhone 要 iOS 16.4 起才有 DecompressionStream）
    if (typeof DecompressionStream !== 'function') throw new Error('gzip');
    const s = new Blob([plain]).stream().pipeThrough(new DecompressionStream('gzip'));
    plain = new Uint8Array(await new Response(s).arrayBuffer());
  }
  return JSON.parse(new TextDecoder().decode(plain));
}

function savedKey() {
  try {
    const k = JSON.parse(localStorage.getItem(KEY_STORE));
    return k && typeof k.key === 'string' ? k : null;
  } catch (e) {
    return null;
  }
}

function saveKey(box, raw) {
  try {
    localStorage.setItem(KEY_STORE, JSON.stringify({salt: box.salt, iter: box.iter, key: unb64(raw)}));
  } catch (e) { /* 无痕模式存不下：这次照样能看，下次打开再输 */ }
}

async function fetchBox(name = 'data.json') {
  const r = await fetch(name + '?' + Date.now(), {cache: 'no-store'});
  if (!r.ok) throw new Error('HTTP ' + r.status);
  const box = await r.json();
  const isB64 = s => typeof s === 'string' && s.length % 4 === 0 && /^[A-Za-z0-9+\/]+={0,2}$/.test(s);
  if (!box || box.v !== 1 || !(Number.isInteger(box.iter) && box.iter > 0) || ![undefined, 'gzip'].includes(box.z) ||
      !['salt', 'nonce', 'data', 'tag'].every(k => isB64(box[k]))) throw new Error('format');
  box.sent = Date.parse(r.headers.get('Last-Modified') || '');     // 网站部署这一版的时间；没有这个头是 NaN
  return box;
}

function dataWhy(e) {
  if (e && /^HTTP /.test(e.message)) return 'data.json 取不到（' + e.message + '）';
  if (e instanceof SyntaxError || (e && e.message === 'format')) return 'data.json 的格式不对';
  return '连不上网站，取不到 data.json';
}

function take(box, data) {
  const codes = d => d && Array.isArray(d.lists) ? d.lists.map(r => r.code).join() : '';
  const changed = S.ready && codes(S.data) !== codes(data);
  const pagesChanged = !S.data || S.data.pages_v !== data.pages_v;   // pages_v：pages.json 内容的摘要
  Object.assign(S, {box, data, dataError: '', sent: box.sent});
  if (pagesChanged) S.pagesStale = true;
  if (changed) autoRun('quotes');   // 换名单也遵守交易时段和上一轮安排的取数间隔
  if (pagesChanged && S.ready && S.view) route();   // 正看着别的栏目时换成新版
}

// 密码换过、或者记住的密钥解不开时回到密码框
function gate(msg) {
  if ($('book').open) $('book').close();
  Object.assign(S, {ready: false, key: null, keyFor: '', box: null, pages: null, view: ''});
  try { localStorage.removeItem(KEY_STORE); } catch (e) { /* 同上 */ }
  $('view').hidden = true;
  $('main').hidden = false;
  $('app').hidden = true;
  $('gate').hidden = false;
  $('gate-msg').textContent = msg;
}

// 取 data.json 并解开。返回 false 表示已经回到密码框
async function loadData() {
  S.dataAt = Date.now();
  try {
    const box = await fetchBox();
    if (S.keyFor !== box.salt + '/' + box.iter) { gate('密码换过了，请输入新密码。'); return false; }
    if (S.box && ['data', 'nonce', 'tag'].every(k => box[k] === S.box[k])) {
      Object.assign(S, {dataError: '', sent: box.sent});
      return true;
    }
    const data = await unseal(box, S.key);
    if (data) take(box, data);
    else if (S.box) S.dataError = '新的 data.json 校验不过，先用之前的';
    else { gate('记住的密码解不开，请重新输入。'); return false; }
  } catch (e) {
    S.dataError = dataWhy(e) + '，' + hm(Date.now() + dataEvery(Date.now())) + ' 自动再试';
  }
  return true;
}

async function reloadData() {
  if (S.dataBusy) return;
  S.dataBusy = true;
  const ok = await loadData();
  S.dataBusy = false;
  if (ok) render();
}

// 网站上的页面代码换了新版（data.json 里的 shell 和这一页的 CFG.shell 不一样）：自己重新载入换新，密钥记在本机，不用再输密码。
// 交易时间（9:25–15:00）正开着看的先不换，免得打断、清掉内存里的涨停走势和「变化」对比：开盘前、午休、收盘以后，
// 或者刚打开、刚切回这一页的 1 分钟内才换。网址带上新版本号，绕开浏览器缓存的旧页面；同一版在这个标签页只试一次，不会来回刷
const SHELL_TRY = 'ashare-shell-try';
function upgrade() {
  const want = S.data && S.data.shell, now = bj(Date.now()), p = phase(now);
  if (!CFG.shell || !want || want === CFG.shell) return;
  if (!savedKey()) return;      // 密钥没存住（有的无痕模式存不了）：重新载入会要密码，不换
  const busy = p === 'am' || p === 'pm' || (p === 'pre' && now.min >= 565);
  if (busy && !(Date.now() - S.shownAt < MIN)) return;
  try {
    if (sessionStorage.getItem(SHELL_TRY) === want) return;
    sessionStorage.setItem(SHELL_TRY, want);
  } catch (e) { return; }
  location.replace(location.pathname + '?v=' + want + location.hash);
  return true;
}

function start() {
  S.ready = true;
  if (CFG.online) { $('gate').hidden = true; $('app').hidden = false; route(); }
  render();
  for (const k in LOADERS) autoRun(k);
  if (!S.timer) S.timer = setInterval(tick, 5e3);
}

// —— 线上版的其余栏目整页加密在 pages.json，第一次点开时取，解开后放进 iframe ——
const viewLinks = [...document.querySelectorAll('.site a[data-v]')];
const VIEWS = viewLinks.map(a => a.dataset.v);
let pagesLoad = null;

function viewName() {
  const m = /^#v=(.+)$/.exec(location.hash);
  let v = '盘中';
  try { if (m) v = decodeURIComponent(m[1]); } catch (e) { /* 手改坏的网址：回到盘中 */ }
  return VIEWS.includes(v) ? v : '盘中';
}

function pagesWhy(e) {
  if (e && e.message === 'HTTP 404') return '网站上还没有这一页，等下一次更新';
  if (e && e.message === 'tag') return 'pages.json 校验不过';
  if (e && e.message === 'old') return '栏目还是上一版的，网站正在更新，过一两分钟再试';
  if (e && e.message === 'gzip') return '这个浏览器太旧，解不开栏目（iPhone 要 iOS 16.4 以上）';
  return dataWhy(e).replace('data.json', 'pages.json');
}

// 同一时间只取一次；data.json 换过以后（S.pagesStale）下次点开栏目时重取
function getPages() {
  if (S.pages && !S.pagesStale) return Promise.resolve(S.pages);
  if (!pagesLoad) {
    pagesLoad = (async () => {
      const box = await fetchBox('pages.json');
      if (box.salt + '/' + box.iter !== S.keyFor) throw new Error('key');
      const got = await unseal(box, S.key);
      if (!got) throw new Error('tag');
      // 现在的格式是 {v, pages}，v 要和 data.json 的 pages_v 一样：网站更新到一半时，别把旧栏目当新的。
      // data.json 隔几分钟才重取一次（dataEvery），对不上时先重取它一次（旧的可能是它）
      const same = () => !got.pages || got.v === (S.data && S.data.pages_v);
      if (!same() && await loadData()) render();
      if (!same()) throw new Error('old');
      return Object.assign(S, {pages: got.pages || got, pagesStale: false}).pages;
    })().finally(() => { pagesLoad = null; });
  }
  return pagesLoad;
}

// 换版前记下正在读的地方：窗口顶上落在哪一节（带 id 的 section、footer）、往下读了多少；换版后回到同一节的同一处。
// 只记 scrollY 不够：9:26 复盘顶上多出竞价表，同一个 scrollY 就是别的内容了
function spot(w) {
  const secs = [...w.document.querySelectorAll('main section[id], main footer[id]')]
    .filter(e => e.getClientRects().length && e.getBoundingClientRect().top <= 1);
  const e = secs.pop();
  return {y: w.scrollY, id: e ? e.id : '', off: e ? -e.getBoundingClientRect().top : 0};
}
function back(w, k) {
  const e = k.id && w.document.getElementById(k.id);
  w.scrollTo(0, e ? e.getBoundingClientRect().top + w.scrollY + k.off : k.y);
}

async function route() {
  const v = S.ready ? viewName() : '盘中';
  if (v !== '盘中' && $('book').open) $('book').close();
  viewLinks.forEach(a => {
    if (a.dataset.v === v) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  const view = $('view'), f = $('view-f'), msg = $('view-msg');
  $('main').hidden = v !== '盘中';
  view.hidden = v === '盘中';
  document.title = v;
  if (v === '盘中') return;
  if (S.view === v && !S.pagesStale && !f.hidden) return;     // iframe 里就是这一页
  // iframe 里的页面自带栏目，显示时铺满窗口；取数中或取不到时让出外层的栏目，好切到别处
  const frame = on => { f.hidden = !on; view.classList.toggle('wait', !on); };
  const fail = text => {
    S.view = '';
    frame(false);
    msg.innerHTML = esc(text) + ' <button type="button" class="btn" id="view-retry">再试一次</button>';
  };
  // 有旧内容时先留着，取到新版再换；没有才显示「正在取」
  if (S.view !== v) { frame(false); msg.textContent = '正在取「' + v + '」…'; }
  let pages;
  try {
    pages = await getPages();
  } catch (e) {
    if (e.message === 'key') return gate('密码换过了，请输入新密码。');
    // 网站更新到一半：手上有上一版就接着显示，下次点开栏目再取
    if (e.message === 'old' && S.pages && S.pages[v]) {
      S.pagesStale = true;
      if (S.view === v && !f.hidden) return;
      pages = S.pages;
    } else {
      if (viewName() === v) fail(pagesWhy(e) + '。');
      return;
    }
  }
  if (viewName() !== v) return;      // 等的时候又点了别的栏目
  if (!pages[v]) return fail('网站上还没有「' + v + '」这一页，等下一次更新。');
  // 推送以后正看着的这一栏：内容没变就不重载；变了换成新版，再回到原来读的那一节（不然会跳回顶上）
  const same = S.view === v && !f.hidden;
  if (!same || f.srcdoc !== pages[v]) {
    const keep = same ? spot(f.contentWindow) : null;
    // 用 srcdoc：iPhone Safari 不显示 blob 网址的 iframe（白屏）。页内 #锚点、栏目链接由页面自己的 EMBED 脚本接管
    f.srcdoc = pages[v];
    if (keep) f.addEventListener('load', () => back(f.contentWindow, keep), {once: true});
  }
  frame(true);
  msg.textContent = '';
  S.view = v;
}

if (CFG.online) {
  // 存档的复盘等页面可能早于新增栏目。只给嵌入页补缺少的入口和图标。
  $('view-f').addEventListener('load', () => {
    const nav = $('view-f').contentDocument.querySelector('.site .views');
    if (!nav) return;
    for (const a of viewLinks) {
      if (nav.querySelector(`[data-v="${a.dataset.v}"]`)) continue;
      const link = a.cloneNode(true), style = getComputedStyle(a);
      for (const key of ['--ico', '--tile']) link.style.setProperty(key, style.getPropertyValue(key));
      nav.append(link);
    }
  });
  addEventListener('hashchange', () => { if (S.ready) route(); });
  $('view').addEventListener('click', e => {
    if (e.target.id === 'view-retry') { S.pagesStale = true; route(); }
  });
  // 刚打开、刚切回这一页的时刻：交易时间里只在这之后 1 分钟内换新版（upgrade）
  S.shownAt = Date.now();
  document.addEventListener('visibilitychange', () => { if (!document.hidden) S.shownAt = Date.now(); });
}

async function boot() {
  if (!CFG.online) {
    const el = $('page-data');
    S.data = el ? JSON.parse(el.textContent) : null;
    S.watch.start();
    return start();
  }
  if (!(window.isSecureContext && window.crypto && crypto.subtle)) {
    gate('这个浏览器解不了密：要用 https 打开，或者换一个新一点的浏览器。');
    $('pw').disabled = $('pw-go').disabled = true;      // 不然输了密码，解密那一步出错会报成「连不上网站」
    return;
  }
  const k = savedKey();
  if (!k) return gate('');
  Object.assign(S, {key: b64(k.key), keyFor: k.salt + '/' + k.iter});
  if (await loadData()) start();
}

$('gate') && $('gate').addEventListener('submit', async e => {
  e.preventDefault();
  const go = $('pw-go'), msg = $('gate-msg');
  go.disabled = true;
  msg.textContent = '正在解密…';
  try {
    const box = await fetchBox(), raw = await derive($('pw').value, box.salt, box.iter), data = await unseal(box, raw);
    if (!data) {
      msg.textContent = '密码不对。确认没输错的话，可能是网站上的数据文件坏了，过几分钟再试。';
    } else {
      Object.assign(S, {key: raw, keyFor: box.salt + '/' + box.iter, dataAt: Date.now()});
      saveKey(box, raw);
      take(box, data);
      $('pw').value = '';
      msg.textContent = '';
      start();
    }
  } catch (err) {
    msg.textContent = dataWhy(err) + '，过一会儿再试。';
  }
  go.disabled = false;
});

boot().catch(e => {
  $('status-text').textContent = '页面出错了：' + e.message;
  if (CFG.online) $('gate-msg').textContent = '页面出错了：' + e.message;
});
