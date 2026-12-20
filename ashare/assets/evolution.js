(() => {
  const root = document.querySelector('.evolution');
  const data = root.querySelector('#evo-data');
  if (!data) return;
  const facts = JSON.parse(data.textContent);
  const tabs = root.querySelectorAll('#dates button');
  const pages = root.querySelectorAll(':scope > #journal, :scope > section');
  tabs.forEach((tab, index) => tab.addEventListener('click', () => {
    tabs.forEach((button, i) => button.setAttribute('aria-pressed', String(i === index)));
    pages.forEach((page, i) => { page.hidden = i !== index; });
  }));
  root.querySelectorAll('select').forEach(select => select.addEventListener('change', () => {
    const page = select.parentElement;
    page.querySelectorAll('details').forEach(row => { row.hidden = !!select.value && row.dataset.kind !== select.value; });
    page.querySelector('[role=status]').hidden = !!page.querySelector('details:not([hidden])');
  }));
  const form = root.querySelector('#evo-ask');
  const input = form.querySelector('input');
  form.addEventListener('submit', event => {
    event.preventDefault();
    const q = input.value.trim().toLowerCase();
    const match = facts.find(([keys]) => keys.some(key => q.includes(key.toLowerCase())));
    const lines = match ? match[1] : facts.filter(([, text]) => q && text.toLowerCase().includes(q)).map(pair => pair[1]).join('\n').slice(0, 1200);
    root.querySelector('#evo-answer').textContent = lines || '没有匹配的本机证据。';
  });
  root.querySelectorAll('#evo-keys button').forEach(button => button.addEventListener('click', () => {
    input.value = button.textContent;
    form.requestSubmit();
  }));
})();
