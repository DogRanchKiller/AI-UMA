
// —— 线上版：data.json 用密码加密（online.seal），这里一步步对着解开 ——
const UTF8 = new TextEncoder(), KEY_STORE = 'ashare-live-key';
function b64(s) {
  if (Uint8Array.fromBase64) return Uint8Array.fromBase64(s);
  const text = atob(s), bytes = new Uint8Array(text.length);
  for (let i = 0; i < bytes.length; i++) bytes[i] = text.charCodeAt(i);
  return bytes;
}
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
async function unseal(box, raw, progress) {
  const k = await hmacKey(raw);
  const encK = await hmacKey(await hmac(k, UTF8.encode('enc'))), macK = await hmacKey(await hmac(k, UTF8.encode('mac')));
  const nonce = b64(box.nonce), ct = b64(box.data);
  if (!(await crypto.subtle.verify('HMAC', macK, b64(box.tag), cat(nonce, ct)))) return null;
  // 发现页有三十多万个块，分批解密，避免同时分配几十万个 Promise 和结果数组。
  const count = Math.ceil(ct.length / 32);
  for (let first = 0; first < count; first += 512) {
    if (progress && first % 16384 === 0) progress(`正在解密 ${Math.floor(first * 100 / count)}%`);
    const blocks = await Promise.all(Array.from({length: Math.min(512, count - first)}, (_, i) => {
      const n = new Uint8Array(4);
      new DataView(n.buffer).setUint32(0, first + i);
      return hmac(encK, cat(nonce, n));
    }));
    for (let i = first * 32; i < Math.min(ct.length, (first + blocks.length) * 32); i++) {
      ct[i] ^= blocks[(i >> 5) - first][i & 31];
    }
  }
  let plain = ct;
  if (progress) progress('正在展开行情');
  if (box.z === 'gzip') {     // 栏目加密前先压缩过（iPhone 要 iOS 16.4 起才有 DecompressionStream）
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

const transfers = new Set();
let destination = '';
function leavePage(next) {
  if (destination === next) return;
  destination = next;
  for (const task of transfers) task.abort();
  pageLoads.clear();
}

async function downloadBox(url, split, progress) {
  const controller = new AbortController();
  if (url.startsWith('page-')) transfers.add(controller);
  // 同网址的分段请求可能排队。只在整个下载都没有进展时中止。
  let size = 0, total = 0, sent, timer;
  const reset = () => {
    clearTimeout(timer);
    timer = setTimeout(() => controller.abort(), 30000);
  };
  async function part(start, end) {
    const headers = split ? {Range: `bytes=${start}-${end}`} : {};
    const r = await fetch(start ? url + '&part=' + start : url, {cache: split ? 'no-store' : 'no-cache', signal: controller.signal, headers});
    if (!r.ok) throw new Error('HTTP ' + r.status);
    if (!start) sent = Date.parse(r.headers.get('Last-Modified') || '');
    if (r.status === 206) {
      const range = r.headers.get('Content-Range') || '';
      if (!start) total = Number(range.split('/')[1]);
      end = Math.min(end, total - 1);
      if (!split || !Number.isSafeInteger(total) || total < 1 || range !== `bytes ${start}-${end}/${total}`) throw new Error('format');
    } else {
      if (start) throw new Error('old');
      if (!r.headers.get('Content-Encoding')) total = Number(r.headers.get('Content-Length'));
    }
    reset();
    if (!r.body?.getReader) return r.blob();
    const reader = r.body.getReader(), chunks = [];
    while (true) {
      const {done, value} = await reader.read();
      if (done) break;
      reset();
      chunks.push(value);
      size += value.byteLength;
      if (progress) progress(`已下载 ${total ? Math.floor(size * 100 / total) + '%' : (size / 1e6).toFixed(1) + ' MB'}`);
    }
    const blob = new Blob(chunks);
    if (r.status === 206 && blob.size !== end - start + 1) throw new Error('format');
    return blob;
  }
  reset();
  try {
    // 首段确认站点支持 Range。返回整包时直接使用，仍由原流程核对版本和完整性。
    const first = await part(0, 131071), parts = [first];
    if (split && first.size < total) {
      const step = Math.ceil((total - first.size) / 3), rest = [];
      for (let i = first.size; i < total; i += step) rest.push(part(i, i + step - 1));
      parts.push(...await Promise.all(rest));
    }
    return {box: await new Response(new Blob(parts)).json(), sent};
  } catch (e) {
    if (controller.signal.aborted) throw new Error('stalled');
    controller.abort();
    throw e;
  } finally { clearTimeout(timer); transfers.delete(controller); }
}

async function fetchBox(name = 'data.json', revision = '', progress) {
  const url = revision ? name + '?v=' + encodeURIComponent(revision) : name;
  const split = ['page-发现.json', 'page-个股分析.json'].includes(name);
  const {box, sent} = await downloadBox(url, split, progress);
  const isB64 = s => typeof s === 'string' && s.length % 4 === 0 && /^[A-Za-z0-9+\/]+={0,2}$/.test(s);
  if (!box || box.v !== 1 || !(Number.isInteger(box.iter) && box.iter > 0) || ![undefined, 'gzip'].includes(box.z) ||
      !['salt', 'nonce', 'data', 'tag'].every(k => isB64(box[k]))) throw new Error('format');
  box.sent = sent;
  return box;
}

function dataWhy(e) {
  if (window.navigator?.onLine === false) return '当前离线，连接恢复后会自动更新';
  if (e?.message === 'gzip') return '请使用支持解压的浏览器（iPhone 需 iOS 16.4 或以上）';
  if (e?.message === 'stalled') return '连续 30 秒没有收到数据，请检查网络后重试';
  if (e && /^HTTP /.test(e.message)) return 'data.json 取不到（' + e.message + '）';
  if (e instanceof SyntaxError || (e && e.message === 'format')) return 'data.json 的格式不对';
  return '连不上网站，取不到 data.json';
}

// 按文件名覆盖上一版，只缓存密文。浏览器禁用 CacheStorage 时，小入口走本地存储，栏目走 IndexedDB。
let pageDB;
async function cachedBox(name, box) {
  try {
    const channel = name.startsWith('page-');
    try {
      const store = await caches.open(channel ? 'ashare-pages-v2' : 'ashare-brief-v1');
      if (box) return await store.put(name, new Response(JSON.stringify(box)));
      const hit = await store.match(name);
      if (hit) return await hit.json();
    } catch { /* CacheStorage 不可用时仍可重开 */ }
    if (!channel) {
      const id = 'ashare-brief-v1/' + name;
      if (box) return localStorage.setItem(id, JSON.stringify(box));
      return JSON.parse(localStorage.getItem(id));
    }
    if (!window.indexedDB) return;
    pageDB ??= new Promise((resolve, reject) => {
      const req = indexedDB.open('ashare-encrypted-pages', 1);
      req.onupgradeneeded = () => req.result.createObjectStore('pages');
      req.onsuccess = () => resolve(req.result);
      req.onerror = req.onblocked = reject;
    });
    const db = await pageDB;
    return await new Promise((resolve, reject) => {
      const tx = db.transaction('pages', box ? 'readwrite' : 'readonly');
      const store = tx.objectStore('pages');
      const req = box ? store.put(box, name) : store.get(name);
      tx.oncomplete = () => resolve(req.result);
      tx.onabort = reject;
    });
  } catch { /* 存储空间不足时继续联网 */ }
}

const ENTRY = 'pages-index.json';
let openingBox, openingAt;
async function fetchEntry() {
  try { return await fetchBox(ENTRY); }
  catch (e) {
    if (e.message !== 'HTTP 404') throw e;
    return fetchBox();
  }
}

async function openEntry(box, key) {
  let data = await unseal(box, key);
  // 旧版索引只有栏目校验码，首页仍须读完整包。
  if (data?.tags && !data.home) {
    box = await fetchBox();
    data = await unseal(box, key);
  }
  if (data?.home && data.home.pages_v !== data.v) throw Error('format');
  return {box, data};
}

function take(box, data, cached = false) {
  const index = data.home ? data : null;
  if (index) { pageIndex = index; data = index.home; }
  const codes = d => d && Array.isArray(d.lists) ? d.lists.map(r => r.code).join() : '';
  const changed = S.ready && codes(S.data) !== codes(data);
  const pagesChanged = !S.data || S.data.pages_v !== data.pages_v;   // pages_v：全部栏目内容的摘要
  Object.assign(S, {box, data, dataError: '', sent: box.sent, cached});
  if ($('brief-sync')) $('brief-sync').hidden = true;
  if (!cached) cachedBox(index ? ENTRY : 'data.json', box);
  if (pagesChanged) S.pagesStale = true;
  if (changed) autoRun('quotes');   // 换名单也遵守交易时段和上一轮安排的取数间隔
  if (S.ready && viewName() !== '盘中' && (pagesChanged || !$('twilight').hidden)) route();
}

// 密码换过、或者记住的密钥解不开时回到密码框
function gate(msg) {
  leavePage('');
  if ($('twilight')) {
    $('twilight').hidden = true;
    $('twilight').innerHTML = '';
  }
  $('opening').hidden = true;
  if ($('book').open) $('book').close();
  Object.assign(S, {ready: false, key: null, keyFor: '', box: null, data: null, pages: null, view: ''});
  pageIndex = null;
  pageLoads.clear();
  $('view-f').srcdoc = '';
  try { localStorage.removeItem(KEY_STORE); } catch (e) { /* 同上 */ }
  $('view').hidden = true;
  $('main').hidden = false;
  $('app').hidden = true;
  $('gate').hidden = false;
  $('gate-msg').textContent = msg;
}

// 返回 false 表示已经回到密码框
async function loadData(incoming) {
  S.dataAt = Date.now();
  try {
    const box = await (incoming || fetchEntry());
    if (S.keyFor !== box.salt + '/' + box.iter) { gate('密码换过了，请输入新密码。'); return false; }
    if (S.box && ['data', 'nonce', 'tag'].every(k => box[k] === S.box[k])) {
      Object.assign(S, {dataError: '', sent: box.sent, cached: false});
      return true;
    }
    const opened = await openEntry(box, S.key);
    if (opened.data) take(opened.box, opened.data);
    else if (S.box) S.dataError = '新的 data.json 校验不过，先用之前的';
    else { gate('记住的密码解不开，请重新输入。'); return false; }
  } catch (e) {
    S.dataError = dataWhy(e) + (window.navigator?.onLine === false ? '' : '，' + hm(Date.now() + dataEvery(Date.now())) + ' 自动再试');
  }
  return true;
}

async function reloadData(incoming) {
  if (S.dataBusy) return;
  S.dataBusy = true;
  const ok = await loadData(incoming);
  S.dataBusy = false;
  if (ok && S.ready) render();
  else if (ok && S.data) start();
  else if (ok) {
    $('opening-text').textContent = S.dataError;
    $('opening-retry').hidden = false;
  }
}

// 网站上的页面代码换了新版（data.json 里的 shell 和这一页的 CFG.shell 不一样）：自己重新载入换新，密钥记在本机，不用再输密码。
// 交易时间（9:25–15:00）正开着看的先不换，免得打断、清掉内存里的涨停走势和「变化」对比：开盘前、午休、收盘以后，
// 或者刚打开、刚切回这一页的 1 分钟内才换。网址带上新版本号，绕开浏览器缓存的旧页面；同一版在这个标签页只试一次，不会来回刷
const SHELL_TRY = 'ashare-shell-try';
function upgrade() {
  const want = S.data && S.data.shell, now = bj(Date.now()), p = phase(now);
  if (S.cached || !CFG.shell || !want || want === CFG.shell) return;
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
  if (CFG.online) { $('opening').hidden = $('gate').hidden = true; $('app').hidden = false; route(); }
  render();
  for (const k in LOADERS) autoRun(k);
  if (!S.timer) S.timer = setInterval(tick, 5e3);
}

// —— 线上栏目：核对同批索引，再按栏目校验码取密文 ——
const viewLinks = [...document.querySelectorAll('.site a[data-v]')];
const VIEWS = viewLinks.map(a => a.dataset.v);
const pageLoads = new Map();
let pageIndex = null;

function viewName() {
  const m = /^#v=([^&]+)/.exec(location.hash);
  if (!location.hash && S.data?.entry) return S.data.entry;
  let v = '盘中';
  try { if (m) v = decodeURIComponent(m[1]); } catch (e) { /* 手改坏的网址：回到盘中 */ }
  if ((S.data?.recoveredDay || S.data?.channels?.includes(v)) && ['决策','AI研究','事后复盘'].includes(v)) return v;
  if (CFG.online && S.data?.lists?.some(r => 'pct' in r)) {
    if (!location.hash) return '总览';
    if (['总览','资产','AI助手','消息','完整复盘','完整发现','完整个股分析'].includes(v)) return v;
  }
  return VIEWS.includes(v) ? v : '盘中';
}

function pagesWhy(e) {
  if (e && e.message === 'HTTP 404') return '网站上还没有这一页，等下一次更新';
  if (e && e.message === 'tag') return '栏目校验不过';
  if (e && e.message === 'old') return '栏目还是上一版的，网站正在更新，过一两分钟再试';
  if (e && e.message === 'gzip') return '这个浏览器太旧，解不开栏目（iPhone 要 iOS 16.4 以上）';
  return dataWhy(e).replace('data.json', '栏目文件');
}

function sharedLoad(id, load) {
  if (!pageLoads.has(id)) {
    const task = load().finally(() => { if (pageLoads.get(id) === task) pageLoads.delete(id); });
    pageLoads.set(id, task);
  }
  return pageLoads.get(id);
}

async function openPageBox(box, key, tag, progress) {
  if (key !== S.key || box.salt + '/' + box.iter !== S.keyFor || (tag && box.tag !== tag)) throw new Error('old');
  const got = await unseal(box, key, progress);
  if (!got) throw new Error('tag');
  return got;
}

// 只接受首页指定的完整简报，避免发布过程中把两批行情拼在一起。
async function loadBrief(data) {
  const key = S.key, tag = data.briefTag, status = $('brief-sync'), retry = $('brief-retry');
  status.hidden = false;
  retry.hidden = true;
  status.firstElementChild.textContent = '正在加载行业与风险明细…';
  try {
    const saved = await cachedBox('data.json');
    let full = saved?.tag === tag && await openPageBox(saved, key, tag).catch(() => null);
    if (!full && data === S.data) {
      const box = await fetchBox('data.json', tag);
      full = await openPageBox(box, key, tag);
      if (data === S.data) cachedBox('data.json', box);
    }
    if (data !== S.data) return;
    data.brief = full.brief;
    delete data.briefTag;
    status.hidden = true;
    render();
  } catch (e) {
    if (data !== S.data) return;
    status.firstElementChild.textContent = e.message === 'old' ? '简报正在更新，请稍后重试。' :
      e.message === 'tag' ? '简报校验失败。' : dataWhy(e);
    retry.hidden = false;
  }
}

async function readPage(v, tag, key) {
  const name = 'page-' + v + '.json', owner = destination;
  const progress = text => {
    if (key !== S.key || pageIndex?.tags?.[v] !== tag || viewName().replace(/^完整/, '') !== v || !$('view-f').hidden) return;
    const msg = $('view-msg'), next = `${v} · ${text}。可先切回简报。`;
    if (msg.textContent !== next) msg.textContent = next;
  };
  const hit = await cachedBox(name);
  if (hit?.tag === tag) {
    try { return await openPageBox(hit, key, tag, progress); }
    catch { /* 校验失败时重新取密文 */ }
  }
  if (owner !== destination) throw Error('left');
  const box = await fetchBox(name, tag, progress), got = await openPageBox(box, key, tag, progress);
  if (!got.pages || typeof got.pages[v] !== 'string') throw new Error('format');
  if (key === S.key && pageIndex?.tags?.[v] === tag) cachedBox(name, box);
  return got;
}

async function getPages(v, expectedTag) {
  const key = S.key, version = S.data?.pages_v, owner = destination;
  if (!version) return {};
  const current = () => key === S.key && version === S.data?.pages_v;
  if (pageIndex?.v !== version) {
    const next = await sharedLoad('index/' + version, async () => {
      const saved = await cachedBox('pages-index.json');
      if (saved) {
        try {
          const index = await openPageBox(saved, key);
          if (index.v === version && index.tags) return index;
        } catch (e) { /* 换密或损坏时取线上索引 */ }
      }
      const box = await fetchBox('pages-index.json');
      const index = await openPageBox(box, key);
      if (index.v !== version) throw new Error('old');
      if (!index.tags) throw new Error('format');
      if (current()) cachedBox('pages-index.json', box);
      return index;
    });
    if (owner !== destination) throw Error('left');
    if (!current()) throw new Error('old');
    pageIndex = next;
  }
  const tag = pageIndex.tags[v];
  if (expectedTag && expectedTag !== tag) throw new Error('old');
  if (!tag) return {};
  if (S.pages?.[v]?.tag === tag) return S.pages[v].pages;
  const got = await sharedLoad(v + '/' + tag, () => readPage(v, tag, key));
  if (!current()) throw new Error('old');
  S.pages ??= {};
  S.pages[v] = {tag, pages: got.pages};
  return got.pages;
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
  const target = S.ready ? viewName() : '盘中';
  const v = target.replace(/^完整/, '');
  leavePage(target);
  if (v !== '盘中' && $('book').open) $('book').close();
  viewLinks.forEach(a => {
    if (a.dataset.v === v) a.setAttribute('aria-current', 'page'); else a.removeAttribute('aria-current');
  });
  const view = $('view'), f = $('view-f'), msg = $('view-msg');
  const list = /&list=(\d{4}-\d\d-\d\d\/(?:picks|replay))$/.exec(location.hash)?.[1];
  if (f.dataset?.destination && f.dataset.destination!==v) delete f.dataset.fragment;
  if (list && ['决策','AI研究'].includes(v)) f.dataset.fragment = list;
  const legacy = ['总览','资产','AI助手','消息'].includes(target);
  const quick = CFG.online && (legacy || !S.data?.entry) && S.data?.lists?.some(r => 'pct' in r) &&
    ['总览','资产','复盘','AI助手','消息','发现','个股分析'].includes(target) && !(target === '个股分析' && f.dataset.stock);
  if (CFG.online) {
    if (!quick && $('tw-dialog')?.open) $('tw-dialog').close();
    $('twilight').hidden = !quick;
    if (!quick && !S.data?.entry && S.data?.lists?.some(r => 'pct' in r)) twilight.connect(document, '盘中');
  }
  $('main').hidden = v !== '盘中';
  view.hidden = v === '盘中';
  document.title = v;
  if (quick) {
    view.hidden = true;
    twilight.show(target);
    return;
  }
  if (v === '盘中') { briefView(); return; }
  if (S.view === v && !S.pagesStale && !f.hidden) {
    if (v === '个股分析' && f.dataset.stock) f.contentWindow.dispatchEvent(new Event('hashchange'));
    if (f.dataset?.fragment) {
      f.contentWindow.location.hash = f.dataset.fragment;
      delete f.dataset.fragment;
      delete f.dataset.destination;
    }
    return;
  }
  // iframe 里的页面自带栏目，显示时铺满窗口；取数中或取不到时让出外层的栏目，好切到别处
  const frame = on => { f.hidden = !on; view.classList.toggle('wait', !on); };
  const fail = text => {
    S.view = '';
    frame(false);
    msg.innerHTML = esc(text) + ' <button type="button" class="btn" id="view-retry">再试一次</button>';
  };
  // 有旧内容时先留着，取到新版再换；没有才显示「正在取」
  if (S.view !== v) { frame(false); msg.textContent = `正在打开${v}… 可先切回简报。`; }
  const key = S.key, version = S.data?.pages_v;
  const current = () => S.ready && key === S.key && viewName() === target && version === S.data?.pages_v;
  let pages;
  try {
    pages = await getPages(v);
  } catch (e) {
    if (!current()) return;
    if (e.message === 'old' && !S.dataBusy) await reloadData();
    if (current()) fail(window.navigator?.onLine === false ? '网络已断开，恢复连接后会自动重试。' : pagesWhy(e) + '。');
    return;
  }
  if (!current()) return;
  S.pagesStale = false;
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
    const frame = $('view-f'), doc = frame.contentDocument;
    if (S.view === '今天') quoteStatus();
    const nav = doc.querySelector('.site .views');
    if (!nav) return;
    if ((S.data?.recoveredDay || S.data?.entry) && ['决策','AI研究','事后复盘','复盘'].includes(S.view)) {
      const routes = {最新:'完整复盘',决策:'决策',AI研究:'AI研究',个股分析:'个股分析',发现:'完整发现',历史:'历史',盘中:'盘中',模拟:'模拟',
        [S.data.recoveredDay+'-事后复盘']:'事后复盘'};
      // srcdoc 中普通相对链接会在子框里重新打开站点。页内路由只改子框的 hash。
      doc.addEventListener('click', e => {
        const a = e.target.closest('a[href]');
        if (!a || a.dataset.v) return;
        const [file, hash] = a.getAttribute('href').split('#'), name = file.replace(/\.html$/, '');
        if (!file && ['决策','AI研究'].includes(S.view)) {
          e.preventDefault();
          frame.contentWindow.location.hash = hash || '';
        } else if (Object.hasOwn(routes, name)) {
          e.preventDefault();
          if (hash && name === '个股分析') frame.dataset.stock = hash;
          else if (hash && name !== '盘中') {
            frame.dataset.fragment = hash;
            frame.dataset.destination = routes[name].replace(/^完整/,'');
          }
          const list = /^\d{4}-\d\d-\d\d\/(picks|replay)$/.test(hash) ? '&list='+hash : '';
          location.hash = '#v=' + routes[name] + list;
        }
      });
      doc.getElementById('study-link')?.remove();
      for (const a of doc.querySelectorAll('.top a[href="趋势研究.html"], .top a[href="自动运行.html"]')) {
        if (a.previousSibling?.nodeType === 3) a.previousSibling.textContent = a.previousSibling.textContent.replace(/ · $/, '');
        a.remove();
      }
    }
    if (frame.dataset.fragment) {
      const hash = frame.dataset.fragment;
      delete frame.dataset.fragment;
      delete frame.dataset.destination;
      if (['事后复盘','复盘'].includes(S.view)) doc.getElementById(hash)?.scrollIntoView();
      else frame.contentWindow.location.hash = hash;
    }
    if (S.data?.entry) {
      if (!nav.querySelector('[data-v="今天"]')) {
        nav.replaceChildren(...viewLinks.filter(a=>a.closest('.views')).map(a=>a.cloneNode(true)));
        nav.after(document.querySelector('.site .shelf').cloneNode(true));
      }
      return;
    }
    if (S.data?.lists?.some(r => 'pct' in r)) twilight.connect(nav.ownerDocument, S.view);
    for (const a of viewLinks) {
      if (nav.querySelector(`[data-v="${a.dataset.v}"]`)) continue;
      const link = a.cloneNode(true), style = getComputedStyle(a);
      for (const key of ['--ico', '--tile']) link.style.setProperty(key, style.getPropertyValue(key));
      nav.append(link);
    }
  });
  addEventListener('hashchange', () => { if (S.ready) route(); });
  $('opening-retry').addEventListener('click', () => {
    $('opening-text').textContent = '正在重新连接…';
    $('opening-retry').hidden = true;
    reloadData();
  });
  $('sync-retry').addEventListener('click', () => reloadData());
  $('brief-retry').addEventListener('click', async () => {
    const data = S.data;
    $('brief-retry').hidden = true;
    await reloadData();
    if (data === S.data && data?.briefTag) loadBrief(data);
  });
  addEventListener('online', async () => {
    if (S.data?.briefTag && !$('brief-retry').hidden) return $('brief-retry').click();
    if (!S.key || (!S.dataError && !$('view-retry'))) return;
    await reloadData();
    if ($('view-retry') && S.ready) route();
  });
  $('view').addEventListener('click', e => {
    if (e.target.id === 'view-retry') { S.pagesStale = true; route(); }
  });
  // 刚打开、刚切回这一页的时刻：交易时间里只在这之后 1 分钟内换新版（upgrade）
  S.shownAt = Date.now();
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
  if (window.navigator?.serviceWorker) {
    window.navigator.serviceWorker.register('brief-worker.js').catch(() => {});
  }
  // 密文下载与输密码、读离线副本并行。失败交给实际使用它的入口显示。
  openingAt = Date.now();
  openingBox = fetchEntry();
  openingBox.catch(() => { openingBox = null; });
  const k = savedKey();
  if (!k) return gate('');
  try { Object.assign(S, {key: b64(k.key), keyFor: k.salt + '/' + k.iter}); }
  catch (e) { return gate('请重新输入密码。'); }
  const incoming = openingBox;
  openingBox = null;
  const box = await cachedBox(ENTRY);
  if (box && S.keyFor === box.salt + '/' + box.iter) {
    const data = await unseal(box, S.key).catch(() => null);
    if (data?.home?.shell === CFG.shell && data.home.pages_v === data.v) {
      take(box, data, true);
      start();
    }
  }
  await reloadData(incoming);
}

$('gate') && $('gate').addEventListener('submit', async e => {
  e.preventDefault();
  const go = $('pw-go'), msg = $('gate-msg');
  go.disabled = true;
  msg.textContent = '正在连接…';
  try {
    const pending = openingBox && Date.now() - openingAt < dataEvery(Date.now()) ? openingBox : fetchEntry();
    openingBox = null;
    const entry = await pending;
    msg.textContent = '正在解锁…';
    const raw = await derive($('pw').value, entry.salt, entry.iter), {box, data} = await openEntry(entry, raw);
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
    msg.textContent = window.navigator?.onLine === false ? '当前离线，请联网后再次打开。' : dataWhy(err) + '，请重试。';
  }
  go.disabled = false;
});

boot().catch(e => {
  $('status-text').textContent = '页面出错了：' + e.message;
  if (CFG.online) {
    $('opening-text').textContent = '简报未能打开，请重新加载。';
    $('opening-retry').hidden = false;
  }
});
