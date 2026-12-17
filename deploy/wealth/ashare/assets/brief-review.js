// 四榜复盘只用当批公开原档。设备事件不写回页面数据，也不从历史记录恢复实时盘口。
function briefReview(stockLink) {
  const key = 'ashare.brief.events.v1';
  let history = [], warning = '', dirty = false, lastCoverage, lastDay, rendered, closed, lastLock;
  try {
    const saved = JSON.parse(localStorage.getItem(key) || '[]');
    if (!Array.isArray(saved) || !saved.every(e => e && Number.isSafeInteger(e.at) && e.at > 0 && e.at < 8640000000000000 &&
        (!e.code || followCode(e.code)) && typeof e.name === 'string' && typeof e.what === 'string')) throw Error();
    history = saved;
  } catch { warning = '本机记录无法读取，本次只在当前页回看。'; }

  function record({at, code, name, what, type}) {
    if (!what || history.some(e => e.at === at && e.code === code && e.what === what)) return;
    history.unshift({at, code, name, what, type});
    dirty = true;
  }

  function local(day, active, live, scope) {
    if (lastDay !== day) { lastDay = day; lastCoverage = undefined; }
    if (active && scope.size && (S.quotes.at || S.quotes.error)) {
      const gap = scope.size - live.size;
      if (gap && lastCoverage !== 'gap') record({at:Date.now(),code:'',name:'',what:`逐股报价缺档或过期 ${gap}/${scope.size}，期间变化待核`});
      if (!gap && lastCoverage === 'gap') record({at:Date.now(),code:'',name:'',what:'逐股报价已恢复，断档期间待核'});
      lastCoverage = gap ? 'gap' : 'ok';
    }
    if (dirty) {
      history.sort((a,b) => b.at - a.at);
      const days = new Set();
      history = history.slice(0,600).filter(e => days.add(bj(e.at).day).size <= 2);
      if (!warning) try { localStorage.setItem(key, JSON.stringify(history)); }
      catch { warning = '本机记录未能保存，新变化只在当前页回看。'; }
      dirty = false;
    }
    const visible = history.filter(e => e.at <= Date.now());
    if (rendered === (visible[0] || null)) return;
    rendered = visible[0] || null;
    const items = visible.map(e => `<p><time>${stamp(e.at)}</time>${e.code ? esc(e.name)+' '+e.code.slice(2)+' · ' : ''}${esc(e.what)}</p>`);
    const open = $('replay-local').querySelector?.('details')?.open;
    $('replay-local').innerHTML = `<p class="note">${warning || '本设备最近两个有记录的日期，最多 600 条。'}只记开页时观察到的变化，关页期间看下方原档。</p>` +
      (items.length ? items.slice(0,3).join('') + (items.length > 3 ? `<details><summary>更早 ${items.length-3} 条设备记录</summary>${items.slice(3).join('')}</details>` : '') : '<p class="note">本机暂无记录，期间变化待核。</p>');
    if (open && items.length > 3) $('replay-local').querySelector('details').open = true;
  }

  function funds(b) {
    const f = b.funds, rows = f?.rows;
    const title = $('funds-title'), box = $('funds-list');
    if (!rows?.length) {
      title.textContent = '四榜资金　待核';
      box.innerHTML = `<p class="note">${esc(f?.issue || '缺四榜或同日资金原档')}</p>`;
      return;
    }
    const missing = rows.filter(x => x.issue), split = rows.length - missing.length;
    const opposite = rows.filter(x => x.am*x.pm < 0), other = rows.filter(x => !x.issue && x.am*x.pm >= 0);
    const amount = n => n === 0 ? '0' : (n > 0 ? '+' : '−') + (Math.abs(n) < 1e4 ? Math.abs(n).toFixed(2)+' 元' : wan(Math.abs(n)));
    title.textContent = `四榜资金　可拆 ${split}/${rows.length} · 异号 ${split ? opposite.length : '待核'}`;
    const item = r => {
      const total = r.total == null ? '全天待核' : '全天 '+amount(r.total);
      const detail = r.issue ? `分段待核 · ${esc(r.issue)}` : `上午 ${amount(r.am)} → 下午 ${amount(r.pm)}`;
      let trend = '';
      if (f.previous.length && r.prior) {
        const values = [...r.prior].reverse().concat(r.total);
        const same = values.every(n => n*r.total > 0);
        trend = values.length < 2 ? '前日缺档，连续性待核' : `${f.previous[values.length-2].slice(5)} 起：${values.map(amount).join(' → ')}` +
          (same ? ` · 连续 ${values.length} 日净${way(r.total)}` : ' · 未连续同向');
      }
      return `<div class="brief-stock">${stockLink(r.code,r.name,b.names?.[r.code])}<span>${total}</span><p>${detail}${trend ? '<br>'+trend : ''}</p></div>`;
    };
    box.innerHTML = `<p class="note">${b.day.slice(5)} ${esc(f.source)}个股净额，正为流入，负为流出。下午按同源全天减上午，不作主板合计。${esc(f.stop ? f.stop+'，连续性待核。' : '最多对照近三个交易日。')}</p>` +
      [['上午、下午方向相反',opposite],['分段待核',missing],['其余可拆',other]].map(([label,group]) => group.length ?
        `<details><summary>${label} ${group.length} 只</summary>${group.map(item).join('')}</details>` : '').join('');
  }

  function archive(b) {
    const h = b.replay, box = $('replay-close'), title = $('replay-title');
    const {lock,warning} = h ? planReview.selectLock(h) : {};
    const version = lock?.at || warning || '';
    if (closed === b && lastLock === version) return;
    closed = b;
    lastLock = version;
    if (!h || h.target !== b.day) {
      title.textContent = '事件回放　原档待核';
      box.innerHTML = '<p class="note">相邻交易日的原名单或预案缺档，无法回放。</p>';
      return;
    }
    const groups = [[],[],[]];
    let pending = 0;
    for (const [code,row] of Object.entries(h.rows)) {
      const results = [], invalid = [], stages = [['竞价','auction'],['上午','am'],['下午','pm'],['收盘','close']];
      for (const [label,p] of [['锁定',lock?.codes.includes(code) && lock.plans?.[code]],['自动',h.plans[code]]]) {
        if (!p) continue;
        for (const [text,k] of stages) {
          const [state,why] = planReview.check(p,row,row[k],k,h.mood);
          if (state === '失效') { invalid.push(`${label}预案${text}失效 · ${why}`); break; }
          if (k === 'close') results.push(`${label}预案收盘${state} · ${why}`);
        }
      }
      const count = ['am','pm'].reduce((n,k) => n + (row[k]?.pre === row.pre && !row[k]?.conflict ? row[k]?.n || 0 : 0),0);
      const lines = [...invalid,...results];
      if (!lines.length || results.some(v => v.includes('数据不足'))) pending++;
      if (!lines.length) lines.push('无可核验预案');
      const book = row.book || [], snapshots = book.filter(v => v.endsWith('采样时封板'));
      const moves = book.filter(v => !v.endsWith('采样时封板'));
      if (moves.length) lines.push(moves.join(' → '));
      if (snapshots.length) lines.push('采样时封板（不计回封）：'+snapshots.map(v => v.slice(0,5)).join('、'));
      const index = invalid.length ? 0 : book.length ? 1 : 2;
      groups[index].push(`<div class="brief-stock">${stockLink(code,row.name,b.names?.[code])}<span>采样 ${count}/242 档${count < 242 ? ' · 有缺档' : ''}</span>` +
        `<p>${lines.map(esc).join('<br>')}</p></div>`);
    }
    title.textContent = `事件回放　${b.day.slice(5)} 原预案失效 ${groups[0].length} 只` + (pending ? ` · 待核 ${pending}` : '');
    box.innerHTML = `<p class="note">${h.day.slice(5)} 四榜 → ${h.target.slice(5)} 收盘。按股计，${lock ? '含本设备事前锁定' : '只核自动预案'}。${warning ? esc(warning)+'。' : ''}仅相邻有效盘口判断开板、封板，档间未知。收盘价不能还原触发先后。</p>` +
      groups.map((items,i) => items.length ? `<details><summary>${['预案失效','其他封板记录','其余原预案'][i]} ${items.length} 只</summary>${items.join('')}</details>` : '').join('');
  }
  return {record, local, funds, archive};
}
