if (window.top !== window) {
  document.documentElement.classList.add('embed');
  document.addEventListener('click', e => {
    const a = e.target.closest && e.target.closest('a[href]');
    if (!a || !document.documentElement.classList.contains('embed')) return;
    if (a.dataset.v) {
      e.preventDefault();
      if (a.dataset.stock && window.frameElement) window.frameElement.dataset.stock = a.dataset.stock;
      parent.location.hash = '#v=' + encodeURIComponent(a.dataset.v);
      return;
    }
    if (a.getAttribute('href')[0] !== '#') return;
    e.preventDefault();
    const t = document.getElementById(a.getAttribute('href').slice(1));
    if (t) t.scrollIntoView();
  });
}
