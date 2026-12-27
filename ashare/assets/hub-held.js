
(() => {
  const positions = document.getElementById('positions'), selected = document.getElementById('selected');
  function render() {
    const picks = pickList.read({day: ADV.day});
    PICKED.clear();
    for (const code of picks.codes) if (ADV.stocks[code]?.t) PICKED.add(code);
    function boxes(codes, message) {
      if (!codes.length) return `<div class="panel blank"><h2>${esc(message)}</h2><p class="sub">在「分析所选」输入代码标记股票，或去复盘勾选股票。</p></div>`;
      return codes.map(code => {
        const x = ADV.stocks[code], valid = x && !x.d && x.c != null;
        const signals = valid ? (x.s || []).map(k => ADV_SIG[k]).filter(Boolean) : [];
        if (valid && x.nm < 0) signals.push('主力净流出');
        const changes = valid ? `收盘 ${advP(x.c)} · ${pc(x.pct,2)}` : '当日行情没取到';
        const risk = signals.join('、') || (valid ? '已核对项没有触发提醒' : '无法核对');
        return `<div class="panel holdbox"><div class="flex"><h2>${esc(x?.n || code.slice(2))}</h2><span class="stamp">${code.slice(2)}</span></div>
          <p class="row">变化　${changes}</p><p class="row">风险　${esc(risk)}${valid && x.nm == null ? ' · 资金没取到' : ''}</p>
          <button class="line" data-open="${code}">分析所选 · ${esc(x?.n || code.slice(2))}</button></div>`;
      }).join('');
    }
    positions.innerHTML = boxes(Object.keys(ADV_HOLD), ADV_ST.stored ? '还没有标记股票' : '浏览器无法保存标记');
    selected.innerHTML = boxes([...PICKED], picks.note || '还没有勾选股票');
  }
  document.addEventListener('click', e => {
    const button = e.target.closest('[data-open]');
    if (!button) return;
    advOpen();
    ADV_BOX.querySelector(`[data-adv="${button.dataset.open}"]`)?.scrollIntoView({block:'start'});
  });
  ADV_BOX.addEventListener('close', render);
  addEventListener('pageshow', render);
  render();
})();
