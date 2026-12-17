// 只加速本目录的主文档。名单、栏目、外部行情继续走页面自己的校验和刷新流程。
const root = self.registration.scope, version = '__SHELL__';
const index = root + 'index.html', name = 'ashare-shell-' + root;
self.addEventListener('install', event => event.waitUntil((async () => {
  const matches = async r => r.ok && (await r.clone().text()).includes(`"shell": "${version}"`);
  let response = await fetch(root, {cache: 'force-cache'});
  if (!await matches(response)) {
    response = await fetch(index + '?v=' + version, {cache: 'reload'});
    if (!await matches(response)) throw Error('shell');
  }
  await (await caches.open(name)).put(index, response);
  await self.skipWaiting();
})()));
self.addEventListener('activate', event => event.waitUntil(self.clients.claim()));
self.addEventListener('fetch', event => {
  const request = event.request;
  if (request.mode !== 'navigate' || request.method !== 'GET') return;
  const url = new URL(request.url), page = url.origin + url.pathname;
  if (page !== root && page !== index) return;
  // 新版跳转和强制刷新必须能越过旧外壳。
  if ((url.search && url.search !== '?v=' + version) || request.cache === 'reload') return;
  event.respondWith(caches.match(index, {cacheName: name}).catch(() => null).then(hit => hit || fetch(request)));
});
