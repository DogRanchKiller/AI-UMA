// 价格条件按各时点独立核验。盘中只使用当时报价，日终情绪不回填早盘。
const planReview = (() => {
  const escape = x => String(x ?? '').replace(/[&<>"']/g, c => '&#'+c.charCodeAt(0)+';');
  const money = x => Number.isFinite(x) ? x.toFixed(2) : '—';
  const triggers = {dip:'回落至', ma5:'站上参考线', board:'触及涨停', open:'开盘价'};
  const stops = {gap:'低开超 3%', one_word:'全天一字涨停', prevlow:'跌破前低'};
  const moods = {down:'允许偏弱', flat:'至少一般', up:'偏强'};
  const levels = {'偏弱':0, '一般':1, '偏强':2};
  let lastContent;
  const missing = text => ['数据不足', text];
  const describe = p => [triggers[p.trigger] || '未填触发',p.price?money(p.price)+' 元':'',moods[p.mood],p.giveup?stops[p.giveup]+'放弃':''].filter(Boolean).join(' · ');
  function check(p, row, q, stage, mood) {
    if (!q) return missing('缺档或报价无效');
    if (stage === 'midday') return missing(`午间涨幅 ${q.pct.toFixed(2)}%，未存精确价`);
    const auction = stage === 'auction', close = stage === 'close';
    const price = close ? q.close : q.price, pre = row.pre, limit = row.up;
    if (!(price > 0 && pre > 0) || q.conflict) return missing('报价或昨收待核');
    if (auction ? Math.abs((price/pre-1)*100-q.pct) > .011 : (q.preclose ?? q.pre) !== pre)
      return missing('昨收基准不符');
    const sample = stage === 'am' || stage === 'pm';
    const op = auction ? price : sample ? row.auction?.price : q.open;
    const low = auction ? price : q.low, high = auction ? price : q.high;
    const prefix = `${money(price)} 元 · `;
    if (!(low > 0 && low <= price && price <= high && high <= limit)) return missing('高低价或涨停价待核');
    if (p.giveup === 'prevlow' && !(row.prevLow > 0)) return missing('缺前低');
    if (p.giveup === 'prevlow' && low < row.prevLow)
      return ['失效',prefix+`跌破前低 ${money(row.prevLow)}`+(auction?'':'，不推断成交先后')];
    if (p.giveup === 'one_word' && low === limit)
      return close ? ['失效',prefix+'全天一字涨停'] : missing(prefix+'是否全天一字待收盘确认');
    if (p.giveup === 'gap' || p.trigger === 'open') {
      if (!(op > 0) || (sample && Math.abs((op/pre-1)*100-row.auction.pct) > .011)) return missing('开盘基准待核');
      if (p.giveup === 'gap' && Math.round(op*100)*100 < Math.round(pre*100)*97) return ['失效',prefix+'低开超 3%'];
    }
    if (!Object.hasOwn(triggers,p.trigger) || (['dip','ma5'].includes(p.trigger) && !(p.price > 0))) return missing('触发条件未填全');
    if (p.trigger === 'board' && p.price && p.price !== limit) return missing('预案价与涨停价不符');
    const hit = {open:true, dip:low <= p.price, ma5:high >= p.price, board:high === limit}[p.trigger];
    if (sample && !hit) return missing(prefix+'采样未见触发，档间未知');
    const touched = {open:'开盘 '+money(op), dip:'已到观察价', ma5:'触及参考线', board:'触及涨停'};
    let text = prefix + (hit ? touched[p.trigger] : '未到观察价');
    if (p.mood && close) {
      if (!Object.hasOwn(levels,mood)) return missing(text+'，收盘情绪待核');
      if (levels[mood] < {down:0,flat:1,up:2}[p.mood]) return ['分歧',text+'，收盘情绪'+mood+'未达标'];
      text += '，收盘情绪'+mood+'达标';
    } else if (p.mood) text += '，情绪待收盘';
    return [hit?'理由仍在':'分歧',text];
  }
  function selectLock(b) {
    let saved;
    try { saved = JSON.parse(localStorage.getItem('ashare-picks:'+b.day)); }
    catch { return {warning:'无法读取浏览器锁定记录'}; }
    const start = Date.parse(b.day+'T15:00:00+08:00'), end = Date.parse(b.target+'T09:15:00+08:00');
    const locks = Array.isArray(saved?.locks) ? saved.locks : [];
    const lock = locks.filter(x => x && Array.isArray(x.codes) && Date.parse(x.at)>=start && Date.parse(x.at)<end && Date.parse(x.at)<=Date.now())
      .sort((a,b) => Date.parse(a.at)-Date.parse(b.at)).at(-1);
    if (!lock) return {warning:locks.length?'仅有补记或时间待核':''};
    if (lock.id !== b.id) return {warning:'锁定版本不同，个人版待核'};
    return {lock};
  }
  function render(b, stage, quotes={}) {
    const {day, target, rows, auto, mood} = b;
    if (b.issue) return `<p>${escape(day)} · 数据不足 · ${escape(b.issue)}</p>`;
    const {lock,warning} = stage === 'history' ? b : selectLock(b);
    const picked = new Set(lock?.codes), items = [], counts = new Map();
    for (const [code,row] of Object.entries(rows)) {
      const own = picked.has(code), compare = own && lock.comparison;
      const versions = [['我的',own && lock.plans?.[code],lock?.note],
        [compare?'锁定自动':'当晚自动',(compare||auto).plans?.[code],(compare||auto).reasons?.[code]]];
      if (compare?.primary === 'auto') versions.reverse();
      for (const [label,p,reason] of versions) {
        if (!p) continue;
        const steps = stage === 'history' ? [['竞价','auction'],['上午','am'],['午间','midday'],['下午','pm'],['收盘','close']] :
          [['竞价','auction'],...(['下午','午休','收盘集合竞价','已收盘'].includes(stage)?[['午间','midday']]:[]),
           ...(['上午','下午'].includes(stage)?[['盘中','live']]:[])];
        let final;
        const lines = steps.map(([title,key]) => {
          const q = key === 'live' ? quotes[code] : key === 'auction' ? row.auction || quotes[code]?.auction : row[key];
          let [state,text] = check(p,row,q,key,mood);
          if (final === '失效' && state !== '失效') {
            state = '失效';
            text = '此前已触及放弃条件；'+(q ? '本档 '+(key==='midday'?q.pct.toFixed(2)+'%':money(q.price ?? q.close)+' 元') : '本档缺失');
          }
          final = state;
          const stamp = q?.n ? ` ${q.first}–${q.at} · ${q.n}/121 档，低 ${money(q.low)}（${q.lowAt}），高 ${money(q.high)}（${q.highAt}）` : q?.at ? ' '+q.at : '';
          return `<p><b>${title}${escape(stamp)}</b>　${state} · ${escape(text)}</p>`;
        });
        const cond = describe(p);
        const when = label === '当晚自动' ? `${day} 复盘原版` : `${lock.at.slice(0,16).replace('T',' ')} 锁定`;
        counts.set(final,(counts.get(final)||0)+1);
        items.push({own, html:`<details data-review="${escape(code+label)}"><summary><b>${escape(row.name || code)} · ${label}</b>　${final}</summary>
          <p>${escape(when)} · ${escape(code.slice(2))}</p><p>${escape(cond)}</p>${reason?`<p>${escape(reason)}</p>`:''}${lines.join('')}</details>`});
      }
    }
    const status = [...counts].map(([k,n])=>k+' '+n).join(' · ') || '没有可核验的原计划';
    const mine = items.filter(x=>x.own), rest = items.filter(x=>!x.own);
    const list = xs => xs.map(x=>x.html).join('');
    const summary = `${target.slice(5)} ${stage==='history'?'收盘':stage} · ${status}`;
    return `<details data-review="${day}"><summary>${escape(summary)}</summary>
      <p>${day} → ${target} · ${escape(warning || (lock?`锁定 ${picked.size} 只`:'未读到事前锁定'))}。按预案计数，触价不代表成交。</p>
      ${list(mine)}${rest.length?`<details data-review="others"><summary>${mine.length?'其余':''}自动预案 · ${rest.length} 条</summary>${list(rest)}</details>`:''}</details>`;
  }
  function live(el,b,day,quotes,session) {
    el.hidden = false;
    const link = '<a href="历史.html#mine">历史核验</a>';
    const waiting = b.issue || (day < b.target || (day === b.target && session === '开盘前') ? `${b.target} 待竞价` :
      day !== b.target || session === '已收盘' ? `${b.target} 已结束，见收盘复盘` : session==='收盘集合竞价'?'收盘集合竞价，待收盘核验':'');
    const content = `<p><b>计划核验</b>　${escape(waiting)}　${link}</p>`+(waiting?'':render(b,session,quotes));
    if (lastContent === content) return;
    lastContent = content;
    const opened = [...el.querySelectorAll('details[open]')].map(d=>d.dataset.review);
    const focus = el.contains(document.activeElement) ? document.activeElement.parentElement.dataset.review : null;
    el.innerHTML = content;
    for (const d of el.querySelectorAll('details')) {
      d.open = opened.includes(d.dataset.review);
      if (focus === d.dataset.review) d.firstElementChild.focus({preventScroll:true});
    }
  }
  function showHistory(batches) {
    const root = document.getElementById('plan-history');
    const code = location.hash.match(/^#mine\/(s[hz]\d{6})$/)?.[1];
    const selected = code ? batches.filter(b=>b.rows?.[code]).map(b=>({...b,rows:{[code]:b.rows[code]}})) : batches;
    const heading = code ? `<h3>${code.slice(2)} · 原预案核验</h3><p><a href="决策.html#overview/${code}">返回本股记录</a>　<a href="#mine">全部预案</a></p>` : '<h3>计划核验</h3>';
    root.innerHTML = heading + '<p>最近十个复盘日内有原版且已到收盘的计划。分时仅核采样，情绪只核收盘。<a href="决策.html#journal">核对 D1 模拟成交</a></p>' +
      selected.map(b=>render(b,'history')).join('');
    if (code) {
      if (!selected.length) root.insertAdjacentHTML('beforeend','<p>未见本股可核的四榜原档，不能据此判断是否曾关注或成交。</p>');
      for (const el of root.querySelectorAll('details')) el.open = true;
      requestAnimationFrame(()=>{
        const fold = root.closest('details.fold');
        if (fold) fold.open = true;
        root.scrollIntoView({block:'start'});
      });
    }
  }
  function history(batches) {
    showHistory(batches);
    window.addEventListener('hashchange', e => {
      if (e.oldURL.includes('#mine/') || location.hash.startsWith('#mine/')) showHistory(batches);
    });
  }
  return {live,history,check,selectLock,describe};
})();
