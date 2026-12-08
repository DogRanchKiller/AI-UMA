
(() => {
  const nav = document.querySelector('nav.site'), box = nav && nav.querySelector('.side-toc');
  if (!box) return;
  const btn = nav.querySelector('.toc-btn');
  const items = [...box.querySelectorAll('a[href^="#"]')].map(a => ({a, el: document.getElementById(a.getAttribute('href').slice(1))}));
  let shown = [];
  function spy() {
    const root = document.documentElement, line = Math.min(innerHeight * 0.3, 160);
    let cur = shown[0];
    for (const it of shown) if (it.el.getBoundingClientRect().top <= line) cur = it;
    if (shown.length && root.scrollHeight > innerHeight + 4 && innerHeight + scrollY >= root.scrollHeight - 4) cur = shown[shown.length - 1];
    for (const it of shown) {
      if (it === cur) it.a.setAttribute('aria-current', 'location'); else it.a.removeAttribute('aria-current');
    }
  }
  // 只在真变了时才改 hidden：改了会再触发下面的 MutationObserver
  const hide = (el, on) => { if (el.hidden !== on) el.hidden = on; };
  function sync() {
    shown = items.filter(it => {
      const ok = !!it.el && !it.el.closest('[hidden]');
      hide(it.a, !ok);
      return ok;
    });
    hide(box, !shown.length);
    hide(btn, !shown.length);
    spy();
  }
  let raf = 0;
  const later = () => { if (!raf) raf = requestAnimationFrame(() => { raf = 0; spy(); }); };
  addEventListener('scroll', later, {passive: true});
  addEventListener('resize', later);
  new MutationObserver(recs => { if (recs.some(r => !nav.contains(r.target))) sync(); })
    .observe(document.body, {subtree: true, attributes: true, attributeFilter: ['hidden']});
  const open = on => { nav.classList.toggle('open', on); btn.setAttribute('aria-expanded', String(on)); };
  btn.addEventListener('click', () => open(!nav.classList.contains('open')));
  box.addEventListener('click', e => { if (e.target.closest('a')) open(false); });
  document.addEventListener('click', e => { if (!nav.contains(e.target)) open(false); });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && nav.classList.contains('open')) { open(false); btn.focus(); }
  });
  sync();
})();
