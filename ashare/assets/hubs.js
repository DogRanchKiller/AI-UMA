(() => {
  const tabs = document.querySelectorAll('[data-panel]');
  const kind = document.getElementById('kind'), query = document.getElementById('query');
  const rows = [...document.querySelectorAll('#list details')];
  const embedded = window.frameElement;
  const url = embedded ? parent.location : location;
  const params = new URLSearchParams(url.hash.slice(1));
  const store = embedded ? parent.history : history;
  const saved = store.state?.hub?.title === document.title ? store.state.hub : null;
  function select(id) {
    for (const button of tabs) {
      const active = id === button.dataset.panel;
      button.setAttribute('aria-pressed', String(active));
      document.getElementById(button.dataset.panel).hidden = !active;
    }
  }
  function filter() {
    const q = query.value.trim().toLowerCase();
    let count = 0;
    for (const row of document.getElementById('list').children) {
      row.hidden = !row.dataset.search.toLowerCase().includes(q);
      if (!row.hidden) count++;
    }
    const label = kind.value ? '原榜顺序' : '原榜顺序 · 同股合并来源';
    let text = `${count} 只 · ${label}`;
    if (!count && q) text = '没有符合条件的股票，试试其他名称或榜单。';
    else if (!count && kind.selectedOptions[0].text.endsWith('—')) text = '该榜数据没取到。';
    else if (!count && !kind.value && [...kind.options].some(o => o.text.endsWith('—'))) text = '四榜数据不全。';
    document.getElementById('result').textContent = text;
  }
  for (const button of tabs) button.onclick = () => select(button.dataset.panel);
  if (kind) {
    kind.value = saved?.kind ?? params.get('kind') ?? '';
    if (kind.selectedIndex < 0) kind.value = '';
    query.value = saved?.query || '';
    query.oninput = filter;
    kind.onchange = () => {
      const order = kind.selectedOptions[0].dataset.order;
      document.getElementById('list').replaceChildren(...(order ? JSON.parse(order).map(i => rows[i]) : rows));
      filter();
    };
    kind.onchange();
  }
  if (saved) {
    if (saved.panel) select(saved.panel);
    for (const i of saved.open) document.querySelectorAll('details')[i]?.setAttribute('open','');
    requestAnimationFrame(() => scrollTo(0, saved.y));
  }
  document.addEventListener('click', e => {
    if (!e.target.closest('a[href]')) return;
    const hub = {title:document.title, y:scrollY, panel:document.querySelector('[data-panel][aria-pressed=true]')?.dataset.panel,
      open:[...document.querySelectorAll('details')].flatMap((el,i)=>el.open?[i]:[]), kind:kind?.value, query:query?.value};
    store.replaceState({...store.state, hub}, '');
  }, true);
})();
