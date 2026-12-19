
(() => {
  const nav = document.querySelector('nav.site'), box = nav && nav.querySelector('.side-toc');
  const views = nav?.querySelector('.views');
  if (!views) return;
  const extra = document.createElement('details');
  extra.className = 'more-views';
  extra.innerHTML = '<summary>更多</summary><div class="tool-list"></div>';
  const tools = extra.lastElementChild;
  const names = {盘中:'简报', 历史:'历史', 个股分析:'个股分析', 行情问答:'行情问答', 盘中跟踪:'盘中跟踪', 消息中心:'消息中心', 自动运行:'自动运行',
    明日:'明日候选', 决策:'投资决策', 模拟:'模拟账户', 体检:'名单体检', 规则:'规则实验', 因子:'因子研究'};
  const wide = matchMedia('(min-width:800px)');
  const home = views.querySelector('a[data-v="盘中"]');
  if (home) views.prepend(home);
  const folders = new Map();
  for (const [title, pages] of [['跟踪与回看', ['消息中心','盘中跟踪','历史','行情问答']],
                                ['深入研究', ['明日','决策','因子','规则']],
                                ['检验与运行', ['模拟','体检','自动运行']]]) {
    const section = document.createElement('div');
    section.className = 'tool-group';
    section.setAttribute('role', 'group');
    section.setAttribute('aria-label', title);
    tools.append(section);
    for (const page of pages) folders.set(page, section);
  }
  function group() {
    for (const link of views.querySelectorAll('a[data-v]')) {
      const name = names[link.dataset.v];
      if (!name) continue;
      if (link.textContent !== name) link.textContent = name;
      const folder = folders.get(link.dataset.v);
      if (folder && link.parentElement !== folder) folder.append(link);
    }
    extra.hidden = !tools.querySelector(document.documentElement.classList.contains('embed') ? 'a:not(.local)' : 'a');
    extra.classList.toggle('current', !!tools.querySelector('[aria-current=page]'));
  }
  views.append(extra);
  const layout = () => {
    group();
    extra.open = wide.matches && extra.classList.contains('current');
  };
  layout();
  wide.addEventListener('change', layout);
  // 线上路由会补齐旧存档缺少的链接，并在外层切换当前页。
  new MutationObserver(group).observe(views, {childList:true, subtree:true, attributes:true, attributeFilter:['aria-current']});
  document.addEventListener('click', e => {
    if (!wide.matches && (!extra.contains(e.target) || e.target.closest('a'))) extra.open = false;
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && extra.open && !wide.matches) {
      extra.open = false;
      extra.firstElementChild.focus();
    }
  });
  extra.addEventListener('focusout', e => {
    if (e.relatedTarget && !extra.contains(e.relatedTarget) && !wide.matches) extra.open = false;
  });
  const page = views.querySelector('[aria-current=page]')?.dataset.v;
  const main = document.querySelector('main');
  if (main) {
    const skip = document.createElement('button');
    skip.className = 'skip-content';
    skip.textContent = '跳到正文';
    skip.onclick = () => {
      const content = [main, document.getElementById('twilight'), document.getElementById('view')]
        .find(el => el && !el.hidden && el.getClientRects().length);
      if (!content) return;
      content.tabIndex = -1;
      content.focus();
    };
    nav.before(skip);
  }
  // 手机上滚过标题后，顶栏仍能辨认当前栏目，尤其是从「更多」打开的页面。
  const brand = nav.querySelector('.brand'), phone = matchMedia('(max-width:640px)');
  if (brand && page) {
    const label = () => {
      const current = views.querySelector('[aria-current=page]')?.dataset.v || page;
      const name = current === '复盘' ? '完整复盘' : names[current] || current;
      brand.textContent = nav.querySelector('.tw-nav-home') ? name : phone.matches ? `UMA · ${name}` : 'UMA';
    };
    label();
    phone.addEventListener('change', label);
    new MutationObserver(label).observe(views, {subtree:true, attributes:true, attributeFilter:['aria-current']});
  }
  if (page === '复盘') {
    const sectors = main.querySelector('#mood .focus-industries');
    const tools = main.querySelector('#mood .close-tools');
    if (sectors && tools) {
      const details = document.createElement('details');
      details.className = 'market-extras';
      details.innerHTML = '<summary>行业与市场详情</summary>';
      sectors.before(details);
      details.append(sectors, tools);
    }
  }
  if (!box) return;
  const secondary = {
    复盘: 'ladder fate relay hot trend rules track notes',
    盘中: 'now flow pools list links notes',
    明日: 'audit env why track ledger notes',
    历史: 'duel mine links status',
    因子: 'market library combos attribution method',
    模拟: 'rank both trades orders rules'
  };
  function fold(heading, nodes) {
    const details = document.createElement('details'), summary = document.createElement('summary');
    details.className = 'fold';
    heading.before(details);
    summary.append(heading);
    details.append(summary, ...nodes);
  }
  for (const key of secondary[page]?.split(' ') || []) {
    for (const id of page === '模拟' ? ['p-'+key, 'a2-'+key] : [key]) {
      const section = document.getElementById(id), heading = section?.querySelector(':scope > h2');
      if (heading) fold(heading, [...section.children].filter(child => child !== heading));
    }
  }
  const doc = document.querySelector('article.doc');
  if (doc) {
    for (const heading of doc.querySelectorAll(':scope > h2')) {
      if (page === '体检' && heading.id === 's1') continue;
      const nodes = [];
      for (let el = heading.nextElementSibling; el && el.tagName !== 'H2'; el = el.nextElementSibling) nodes.push(el);
      fold(heading, nodes);
    }
    const checks = doc.querySelector('.audit-checks');
    if (checks) {
      const rows = [...checks.querySelectorAll('tbody tr')];
      const pending = rows.filter(row => row.cells[1].textContent === '待核');
      const heading = checks.closest('details').querySelector('summary h2');
      const count = document.createElement('small');
      count.textContent = `已核 ${rows.length - pending.length} / ${rows.length}`;
      heading.append(count);
      if (pending.length) {
        const filter = document.createElement('button');
        filter.className = 'more';
        filter.textContent = `只看待核 ${pending.length} 项`;
        filter.setAttribute('aria-pressed', 'false');
        filter.onclick = () => {
          const on = filter.getAttribute('aria-pressed') !== 'true';
          filter.setAttribute('aria-pressed', String(on));
          for (const row of rows) row.hidden = on && !pending.includes(row);
          checks.closest('details').open = true;
          checks.closest('details').scrollIntoView({block:'start'});
          filter.focus({preventScroll:true});
        };
        checks.before(filter);
        const jump = document.createElement('button');
        jump.className = 'more';
        jump.textContent = '查看待核明细';
        jump.onclick = () => {
          filter.setAttribute('aria-pressed','false');
          filter.click();
        };
        doc.querySelector('p').after(jump);
      }
    }
  }
  // 页内链接、浏览器前进后退、线上 srcdoc 都要先展开目标，再定位。
  function reveal(hash) {
    const target = document.getElementById(hash.slice(1));
    if (!target) return;
    const details = target.closest('details.fold') || target.querySelector(':scope > details.fold');
    if (details) details.open = true;
  }
  document.addEventListener('click', e => {
    const a = e.target.closest('a[href^="#"]');
    if (a) reveal(a.getAttribute('href'));
  }, true);
  addEventListener('hashchange', () => reveal(location.hash));
  reveal(location.hash);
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
  document.addEventListener('click', e => { if (!nav.contains(e.target) || views.contains(e.target)) open(false); });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && nav.classList.contains('open')) { open(false); btn.focus(); }
  });
  sync();
})();
