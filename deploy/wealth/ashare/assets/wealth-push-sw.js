'use strict';

const kinds = new Map([
  ['risk', '风险提醒'], ['opportunity', '机会提醒'], ['channel', '通知渠道异常'],
]);
const levels = new Map([['low', '低'], ['medium', '中'], ['high', '高']]);
const inbox = new URL('/desk.html?messages', self.location.origin);

self.addEventListener('push', event => {
  let payload;
  try {
    payload = event.data?.json();
  } catch {
    // 即使载荷无法解析，也要履行 userVisibleOnly 的承诺。
  }
  const kind = kinds.has(payload?.kind) ? payload.kind : 'general';
  const level = levels.get(payload?.level) || '未标明';
  event.waitUntil(self.registration.showNotification(kinds.get(kind) || '消息提醒', {
    body: `风险等级：${level}`,
    tag: `wealth-${kind}`,
    renotify: false,
  }));
});

async function openInbox() {
  const windows = await self.clients.matchAll({type: 'window', includeUncontrolled: true});
  for (const client of windows) {
    const url = new URL(client.url);
    if (url.origin !== inbox.origin || url.pathname !== inbox.pathname) continue;
    if (url.href === inbox.href) return client.focus();
    if (url.search) continue;
    const page = await client.navigate(inbox.href);
    if (page) return page.focus();
  }
  return self.clients.openWindow(inbox.href);
}

self.addEventListener('notificationclick', event => {
  event.notification.close();
  event.waitUntil(openInbox());
});
