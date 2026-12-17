'use strict';

window.WealthPush = (() => {
  async function update(body) {
    const response = await fetch('/wealth-push/subscription', {
      method: 'POST', mode: 'same-origin', credentials: 'same-origin', redirect: 'error',
      cache: 'no-store', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error('同步订阅失败，可重试');
  }

  async function prepare(publicKey) {
    if (!window.isSecureContext || !navigator.serviceWorker || !window.PushManager || !window.Notification) {
      throw new Error('此环境无法开启推送，请从 iPhone 主屏打开 HTTPS 站点');
    }
    if (!window.matchMedia('(display-mode: standalone)').matches && navigator.standalone !== true) {
      throw new Error('请添加到主屏幕后，从主屏打开');
    }
    if (typeof publicKey !== 'string' || !/^[\w-]{87}$/.test(publicKey)) {
      throw new Error('未配置有效的 VAPID 公钥');
    }
    const key = Uint8Array.from(atob(publicKey.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
    if (key[0] !== 4) throw new Error('VAPID 公钥格式错误');
    const registration = await navigator.serviceWorker.register('/wealth-push-sw.js', {scope: '/desk.html'});
    const ready = await navigator.serviceWorker.ready;
    if (ready.scope !== registration.scope || ready.active?.scriptURL !== new URL('/wealth-push-sw.js', location.origin).href) {
      throw new Error('推送组件尚未就绪，请重新打开首页');
    }
    return {
      // 直接绑定到用户点击，不要在调用前等待网络请求。
      async enable() {
        if (Notification.permission === 'denied') throw new Error('请在系统设置中允许通知');
        const subscription = await ready.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: key});
        await update({op: 'subscribe', subscription: subscription.toJSON()});
      },
      async disable() {
        const subscription = await ready.pushManager.getSubscription();
        if (subscription) {
          await update({op: 'unsubscribe', endpoint: subscription.endpoint});
          await subscription.unsubscribe();
        }
      },
    };
  }
  return {prepare};
})();
