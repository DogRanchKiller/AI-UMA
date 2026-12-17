const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');

const origin = 'https://wealth.example';
const inbox = origin + '/desk.html?messages';
const workerURL = origin + '/wealth-push-sw.js';
const source = name => readFileSync(join(__dirname, '../ashare/assets', name), 'utf8');

function worker(clients = {}) {
  const handlers = {};
  const notices = [];
  const self = {
    location: {origin}, clients,
    registration: {showNotification: async (title, options) => notices.push({title, ...options})},
    addEventListener: (type, handle) => { handlers[type] = handle; },
  };
  vm.runInNewContext(source('wealth-push-sw.js'), {self, URL});
  return {notices, async fire(type, event) {
    let work;
    handlers[type]({...event, waitUntil: p => { work = p; }});
    assert.ok(work);
    await work;
  }};
}

test('only enum labels reach notification, with one replacement tag per category', async () => {
  const sw = worker();
  for (const level of ['medium', 'high']) {
    await sw.fire('push', {data: {json: () => ({kind: 'risk', level, title: '测试公司', body: '模拟成本', url: 'https://invalid.example'})}});
  }
  assert.deepEqual(sw.notices, [
    {title: '风险提醒', body: '风险等级：中', tag: 'wealth-risk', renotify: false},
    {title: '风险提醒', body: '风险等级：高', tag: 'wealth-risk', renotify: false},
  ]);
  await sw.fire('push', {data: {json: () => ({kind: 'channel', level: 'low'})}});
  assert.equal(sw.notices[2].tag, 'wealth-channel');
});

test('missing, corrupt or unknown push still shows a generic visible notification', async () => {
  const sw = worker();
  for (const data of [null, {json: () => JSON.parse('!')}, {json: () => ({kind: '__proto__', level: '未知原文'})}]) {
    await sw.fire('push', {data});
  }
  assert.equal(sw.notices.length, 3);
  for (const n of sw.notices) assert.deepEqual(n, {title: '消息提醒', body: '风险等级：未标明', tag: 'wealth-general', renotify: false});
});

test('click always uses fixed same-origin inbox and preserves unrelated windows', async () => {
  const actions = [];
  const windows = [{url: 'https://other.example/desk.html'}, {url: origin + '/other.html'}];
  const sw = worker({matchAll: async () => windows, openWindow: async url => actions.push(['open', url])});
  const event = {notification: {data: {url: 'https://invalid.example'}, close: () => actions.push('close')}};
  await sw.fire('notificationclick', event);
  const desk = {url: origin + '/desk.html#plan', focus: async () => actions.push('focus'),
    navigate: async url => { actions.push(['navigate', url]); desk.url = url; return desk; }};
  windows.push(desk);
  await sw.fire('notificationclick', event);
  await sw.fire('notificationclick', event);
  assert.deepEqual(actions, ['close', ['open', inbox], 'close', ['navigate', inbox], 'focus', 'close', 'focus']);
});

function browser() {
  const calls = [];
  const json = {endpoint: 'https://web.push.apple.com/synthetic', keys: {p256dh: 'fixture', auth: 'fixture'}};
  const sub = {endpoint: json.endpoint, toJSON: () => json, unsubscribe: async () => { calls.push('revoke'); return true; }};
  const ready = {scope: origin + '/desk.html', active: {scriptURL: workerURL}, pushManager: {
    subscribe: async options => { calls.push(['subscribe', options.userVisibleOnly, options.applicationServerKey.length]); return sub; },
    getSubscription: async () => sub,
  }};
  const Notification = {permission: 'default'};
  const window = {isSecureContext: true, Notification, PushManager: {}, matchMedia: () => ({matches: true})};
  const navigator = {serviceWorker: {register: async (url, options) => { calls.push(['register', url, options.scope]); return ready; }, ready}};
  const response = {ok: true};
  const fetch = async (url, req) => { calls.push([url, req.method, req.credentials, req.redirect, JSON.parse(req.body)]); return response; };
  vm.runInNewContext(source('wealth-push.js'), {window, Notification, navigator, fetch, location: {origin}, URL, atob, Uint8Array});
  const key = Buffer.concat([Buffer.from([4]), Buffer.alloc(64)]).toString('base64url');
  return {window, calls, key, json, response};
}

test('prepare does not request permission, enable and disable synchronize via same-origin endpoint', async () => {
  const {window, calls, key, json} = browser();
  const ui = await window.WealthPush.prepare(key);
  assert.deepEqual(calls, [['register', '/wealth-push-sw.js', '/desk.html']]);
  await ui.enable();
  await ui.disable();
  const post = ['/wealth-push/subscription', 'POST', 'same-origin', 'error'];
  assert.deepEqual(calls.slice(1), [['subscribe', true, 65], [...post, {op: 'subscribe', subscription: json}],
    [...post, {op: 'unsubscribe', endpoint: json.endpoint}], 'revoke']);
});

test('denied, unavailable and sync failure are surfaced and a failed sync can be retried', async () => {
  const {window, calls, key, response} = browser();
  window.isSecureContext = false;
  await assert.rejects(window.WealthPush.prepare(key), /环境/);
  window.isSecureContext = true;
  window.matchMedia = () => ({matches: false});
  await assert.rejects(window.WealthPush.prepare(key), /主屏/);
  window.matchMedia = () => ({matches: true});
  await assert.rejects(window.WealthPush.prepare('bad'), /公钥/);
  assert.deepEqual(calls, []);
  const ui = await window.WealthPush.prepare(key);
  window.Notification.permission = 'denied';
  await assert.rejects(ui.enable(), /允许/);
  assert.equal(calls.length, 1);
  window.Notification.permission = 'granted';
  response.ok = false;
  await assert.rejects(ui.enable(), /同步/);
  await assert.rejects(ui.disable(), /同步/);
  assert.ok(!calls.includes('revoke'));
  response.ok = true;
  await ui.enable();
});
