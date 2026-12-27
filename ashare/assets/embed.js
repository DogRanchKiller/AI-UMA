if (window.top !== window) {
  document.documentElement.classList.add('embed');
  document.addEventListener('click', e => {
    const a = e.target.closest && e.target.closest('a[href]');
    if (!a || !document.documentElement.classList.contains('embed')) return;
    if (a.dataset.v) {
      e.preventDefault();
      if (a.dataset.stock && window.frameElement) window.frameElement.dataset.stock = a.dataset.stock;
      const hash = a.getAttribute('href').split('#')[1];
      if (hash && window.frameElement && !a.dataset.stock && !hash.startsWith('v=')) {
        window.frameElement.dataset.fragment = hash;
        window.frameElement.dataset.destination = a.dataset.v;
      }
      parent.location.hash = '#v=' + encodeURIComponent(a.dataset.v) + (a.dataset.kind ? '&kind='+a.dataset.kind : '');
      return;
    }
    if (a.getAttribute('href')[0] !== '#') return;
    e.preventDefault();
    const t = document.getElementById(a.getAttribute('href').slice(1));
    if (t) t.scrollIntoView();
  });
}
