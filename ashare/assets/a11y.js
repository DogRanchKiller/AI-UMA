// 宽表格在窄屏要横向滚。滚动区默认 Tab 到不了，键盘用户既滚不动也看不到里面有什么，
// 所以只在真的溢出时给 .tbl 加上 tabindex/role/aria-label；不溢出的照旧不占 Tab 位。
(() => {
  const LABEL = '表格，可横向滚动';
  const on = el => {
    el.tabIndex = 0;
    el.setAttribute('role', 'region');
    const section = el.closest('.list,section,article');
    const title = section?.querySelector('h3,h2')?.textContent.trim().split('（')[0].slice(0, 28);
    el.setAttribute('aria-label', el.dataset.scrollLabel || (title ? title + '，' : '') + LABEL);
    el.dataset.kb = '1';
  };
  const off = el => {
    el.removeAttribute('tabindex');
    el.removeAttribute('role');
    el.removeAttribute('aria-label');
    delete el.dataset.kb;
  };
  const mark = el => {
    const over = el.clientWidth > 0 && el.scrollWidth > el.clientWidth + 1 && getComputedStyle(el).overflowX !== 'visible';
    if (over && el.dataset.kb !== '1') on(el);
    else if (!over && el.dataset.kb === '1') off(el);
  };
  let scheduled = false;
  const refresh = () => {
    if (scheduled) return;
    scheduled = true;
    requestAnimationFrame(() => {
      scheduled = false;
      document.querySelectorAll('.tbl').forEach(mark);
    });
  };
  refresh();
  document.fonts?.ready.then(refresh);
  addEventListener('resize', refresh, { passive: true });
  document.querySelector('.all-columns input')?.addEventListener('change', refresh);
  new MutationObserver(records => {
    if (records.some(r => r.type === 'attributes' || r.target.closest('.tbl') ||
        [...r.addedNodes].some(n => n.nodeType === 1 && (n.matches('.tbl') || n.querySelector('.tbl'))))) refresh();
  }).observe(document.body, {subtree: true, childList: true, attributes: true, attributeFilter: ['hidden', 'open']});
})();
