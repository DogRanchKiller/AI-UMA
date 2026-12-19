// 同一股票按方法各记一条时间线；更新追加，保留当时看到的行情和当时写下的理由。
(() => {
  const {methods, esc, read, save, stocks, day} = window.desk;
  const root = document.getElementById('plans');
  const $ = id => document.getElementById(id);
  const fields = {
    state:'当前判断', due:'下次复核', benchmark:'比较对象', reason:'原始理由', counter:'反证与失效条件',
    trigger:'首次投入条件', add:'加仓需要的新证据', trim:'减仓条件', leave:'清仓与未成交处理',
    entry:'计划价格（元）', exit:'失效价格（元）', risk:'最大损失（元）', low:'估值下界（元）', high:'估值上界（元）',
    variable:'宏观或行业变量', transmission:'传导方向和滞后', release:'数据公开日', observed:'本次读数与单位',
    source:'资料来源与版本', change:'本次改变了什么', result:'执行、偏差与结果'
  };
  const numbers = ['entry','exit','risk','low','high'];
  const states = ['观察中','未触发','待核资料','条件成立','持有中','待减仓','已失效','已结束'];
  const guides = [
    ['日', '看首封、回封与隔日承接，区分成交和排队。记录哪种走弱会推翻接力理由。', '同日同类涨停股'],
    ['周', '看周线结构、前高回踩与相对同行强弱。写清哪一级低点失守后，趋势假设不再成立。', '同行与主板中位数'],
    ['日', '先核实偏离由短期冲击还是经营变化造成。写下回归目标、等待期限和跌出区间的处理。', '同行同期回报'],
    ['事件', '记录公告首次公开时间、预期差、兑现节点及取消条件。把预案、批准、执行分开。', '事件前价格与行业'],
    ['季', '跟踪销量、价格、费用率与现金回收。增长能否覆盖当前价格隐含的预期？', '同行增速与宽基全收益'],
    ['季', '记录正常化盈利、净资产和估值区间。说明估值下调时，原先的安全边际还剩多少。', '可比公司与宽基全收益'],
    ['季', '分开记录分红预案和到账，核对自由现金流覆盖与负债约束，避免把特别分红外推。', '红利全收益指数'],
    ['月', '核对成分集中度、折溢价与跟踪误差，按相同入金比较。指数配置页可单独比较再平衡方法。', '同入金的被动持有']
  ];
  const today = () => new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai'}).format(new Date());
  function nextCheck(interval) {
    const date = new Date(today() + 'T00:00:00Z');
    if (interval === '季' || interval === '月') {
      const d = date.getUTCDate();
      date.setUTCDate(1);
      date.setUTCMonth(date.getUTCMonth() + (interval === '季' ? 3 : 1));
      date.setUTCDate(Math.min(d, new Date(Date.UTC(date.getUTCFullYear(), date.getUTCMonth()+1, 0)).getUTCDate()));
    } else date.setUTCDate(date.getUTCDate() + (interval === '日' ? 1 : 7));
    return date.toISOString().slice(0,10);
  }
  function validDate(value) {
    return /^\d{4}-\d\d-\d\d$/.test(value) && Number.isFinite(Date.parse(value)) && new Date(value).toISOString().slice(0,10) === value;
  }
  function valid(p) {
    return p && typeof p.id === 'string' && p.id && followCode(p.code) && methods.includes(p.method) && states.includes(p.state)
      && validDate(p.day) && validDate(p.asof) && validDate(p.due) && (!p.release || validDate(p.release))
      && p.asof <= today() && p.day <= p.asof && (!p.release || p.release <= p.asof)
      && typeof p.reason === 'string' && p.reason.trim() && typeof p.counter === 'string' && p.counter.trim()
      && Object.keys(fields).every(k => numbers.includes(k) ? p[k] == null || Number.isFinite(p[k]) && p[k] >= 0 : p[k] == null || typeof p[k] === 'string')
      && (p.low == null || p.high == null || p.low <= p.high) && (p.close == null || Number.isFinite(p.close) && p.close > 0);
  }
  const saved = read('plans', []);
  const damaged = !Array.isArray(saved) || !saved.every(valid);
  let plans = damaged ? [] : saved;
  let method = methods[1], code = '', dirty = false;
  const drafts = new Map();
  const matching = () => plans.filter(p => p.code === code && p.method === method);
  const current = () => [...new Map(plans.map(p => [p.code+p.method,p])).values()];
  const open = p => !['已失效','已结束'].includes(p.state);
  const due = () => current().filter(p => open(p) && p.due <= today()).sort((a,b) => a.due.localeCompare(b.due));
  desk.dueCount = () => due().length;
  const title = p => `${stocks[p.code]?.name || p.code.slice(2)} · ${p.method}`;
  const select = (items, value) => items.map(item => `<option${value === item ? ' selected' : ''}>${esc(item)}</option>`).join('');
  const historyLine = (p, previous) => {
    const diffs = Object.keys(fields).filter(k => p[k] !== previous?.[k] && (p[k] != null && p[k] !== '' || previous?.[k]));
    return `<details><summary>${esc(p.asof)} · ${esc(p.state)} · ${esc(p.change || (previous ? '更新' : '首次记录'))}</summary>
      <p>当时行情 ${esc(p.day)} · 收盘 ${p.close?.toFixed(2) || '—'} 元${p.imported ? ' · 外部导入' : ''}</p>
      <dl>${diffs.map(k => `<dt>${fields[k]}</dt><dd>${previous ? `${esc(previous[k] ?? '—')} → ` : ''}${esc(p[k] || (p[k] === 0 ? '0' : '—'))}</dd>`).join('')}</dl></details>`;
  };
  function reminder() {
    const el = $('plan-review');
    if (!el) return;
    const list = current().filter(p => p.code === desk.code);
    el.innerHTML = (due().length ? `<button class="link" data-open="plans">有 ${due().length} 条研究记录到了复核日</button>` : '') +
      list.map(p => `<p>${esc(p.method)} · ${esc(p.state)} · ${esc(p.due)} 复核</p>`).join('');
  }
  function remember() {
    if (dirty && $('plan-form')) drafts.set(code+method, Object.fromEntries(new FormData($('plan-form'))));
  }
  function render(message = '') {
    const versions = matching(), latest = versions.at(-1);
    const [period, help, benchmark] = guides[methods.indexOf(method)];
    const [key, draft] = [code+method, drafts.get(code+method)];
    dirty = !!draft;
    const defaults = {...latest, change:'', result:'', ...draft};
    const fresh = !latest && !draft && stocks[code];
    if (fresh) {
      const q = stocks[code], flow = desk.flows?.[code]?.net, report = desk.feed?.reports?.[code];
      const news = desk.feed?.news?.[code]?.rows || [];
      const changes = [`${day} 收盘 ${q.close} 元`,q.r20!=null && `近 20 日 ${q.r20.toFixed(2)}%`,
        Number.isFinite(flow) && `主力净额 ${(flow/1e4).toFixed(1)} 万元`,q.industry && `行业 ${q.industry}`];
      const risks = [q.close<q.ma20 && '收盘低于 20 日线',flow<0 && '资金净流出',!report && '财报待补',
        !desk.feed?.news?.[code] && '公告待补',news[0]?.title && `核实公告「${news[0].title}」`];
      defaults.reason = changes.filter(Boolean).join('，')+'。';
      defaults.counter = [...risks.filter(Boolean),help].join('。');
      if (desk.world) {
        defaults.variable = '海外收盘与沪深 300';
        defaults.observed = desk.world.rows.map(r=>r.title).join('，');
        defaults.source = desk.world.sources[0];
        defaults.transmission = desk.world.summary;
      }
    }
    const date = defaults.due || nextCheck(period);
    const text = (k, hint = '', needed = false) => `<label>${fields[k]}${needed ? ' · 必填' : ''}<textarea name="${k}" maxlength="1200" rows="2" placeholder="${esc(hint)}" ${needed ? 'required' : ''}>${esc(defaults[k])}</textarea></label>`;
    const input = (k, type='text', value=defaults[k]) => `<label>${fields[k]}<input name="${k}" type="${type}" value="${esc(value)}" ${type === 'number' ? 'step="any" min="0" inputmode="decimal"' : 'maxlength="200"'} ${k === 'due' ? 'required' : ''}></label>`;
    const byMethod = new Map(current().filter(p => p.code === code).map(p => [p.method, p]));
    const ordered = current().sort((a,b) => Number(open(b)) - Number(open(a)) || a.due.localeCompare(b.due));
    const row = p => `<div class="plan-line"><b>${esc(title(p))}</b><span>${esc(p.state)} · ${esc(p.due)}</span>${stocks[p.code] ? `<button class="link" data-plan="${esc(p.id)}">查看记录</button>` : '行情待核'}</div>`;
    root.innerHTML = `<h2>研究记录 <small>按方法分别跟踪 · ${due().length} 条到期</small></h2>
      ${damaged ? '<p class="warn">已有研究记录格式无法识别，已暂停写入。可导出原始内容核对。</p>' : ''}
      ${due().length ? `<details open><summary>到期复核</summary>${due().map(row).join('')}</details>` : ''}
      <div class="plan-methods" role="group" aria-label="研究方法">${methods.map(m => `<button class="more" aria-pressed="${m === method}" data-method="${m}">${m}${byMethod.has(m) ? ' · '+esc(byMethod.get(m).state) : ''}</button>`).join('')}</div>
      <div class="plan-guide"><b>${period === '事件' ? '关键事件复核' : '按'+period+'复核'}</b>　${help}</div>
      ${fresh ? '<p class="note">已根据收盘、资金、披露和海外行情生成草稿，供复核。保存后保留当时的读数。</p>' : ''}
      <form id="plan-form">
        <div class="fields"><label>当前判断<select name="state">${select(states, defaults.state)}</select></label>${input('due','date',date)}${input('benchmark','text',defaults.benchmark ?? benchmark)}</div>
        <div class="fields">${text('reason','为什么关注，支持证据是什么？',true)}${text('counter','出现什么事实后原判断不再成立？',true)}</div>
        <details${latest?.entry != null || draft ? ' open' : ''}><summary>投入、加减仓和退出条件</summary>
          <div class="fields">${input('entry','number')}${input('exit','number')}${input('risk','number')}</div>
          <div class="fields">${text('trigger')}${text('add')}${text('trim')}${text('leave')}</div>
        </details>
        <details${defaults.variable ? ' open' : ''}><summary>估值、经营与宏观变量</summary>
          <div class="fields">${input('low','number')}${input('high','number')}${input('variable')}${input('observed')}${input('release','date')}${input('source')}</div>
          <div class="fields">${text('transmission','如价格、利率或信用变化如何影响利润，预计滞后多久？')}</div>
          <p>只记录已公开的读数。修订数据另存一版，保留上次看见的值。估值区间按每股计算。</p></details>
        ${latest ? `<div class="fields">${text('change','新证据、失效或复核结论',true)}${text('result','成交、偏差、当前结论或空选原因')}</div>` : ''}
        <p class="note">以本机北京时间记录版本，行情日 ${day}。复核日按日历提醒，可自行修改；不会代替交易日判断。</p>
        <div class="actions"><button class="more pri" ${damaged ? 'disabled' : ''}>${latest ? '保存新版本' : '保存研究记录'}</button>
          <button type="button" class="more" id="plan-risk">试算仓位</button><button type="button" class="more" id="plan-next">按${period === '事件' ? '一周' : period}顺延复核日</button></div>
      </form><p role="status" class="plan-note" id="plan-note">${esc(message || (draft ? '已恢复本页未保存的草稿。' : ''))}</p>
      <h3>当前方法的历史 <small>${versions.length} 个版本</small></h3>
      ${versions.length ? versions.map((p,i) => historyLine(p,versions[i-1])).reverse().join('') : '<p class="note">还没有记录。保存后可追溯每次判断变化。</p>'}
      <details><summary>全部股票的研究记录 · ${ordered.length} 条</summary>${ordered.map(row).join('')}</details>
      <div class="actions"><button class="more" id="plan-export">导出研究记录</button><label>合并导入 JSON <input type="file" accept=".json" id="plan-import" ${damaged ? 'disabled' : ''}></label></div>`;
    const form = $('plan-form');
    form.oninput = () => { dirty = true; };
    $('plan-risk').onclick = () => desk.go('risk');
    $('plan-next').onclick = () => { form.elements.due.value = nextCheck(period); dirty = true; };
    form.onsubmit = e => {
      e.preventDefault();
      const values = Object.fromEntries(new FormData(form));
      for (const k of Object.keys(values)) values[k] = numbers.includes(k) ? values[k] === '' ? null : Number(values[k]) : values[k].trim();
      const plan = {...values, id:crypto.randomUUID(), code, method, asof:today(), day, close:stocks[code].close, at:new Date().toISOString()};
      const error = msg => { $('plan-note').textContent = msg; };
      if (!values.reason || !values.counter || latest && !values.change) return error('请填写理由、反证和本次更新的依据。');
      if (values.low != null && values.high != null && values.low > values.high) return error('估值下界不能高于上界。');
      if (values.observed && (!values.release || !values.source || !values.variable)) return error('记录读数时请同时填写变量、公开日和来源。');
      if (!valid(plan)) return error('请核对日期和价格，公开日及行情日不能晚于记录日。');
      const next = [...plans, plan];
      if (!save('plans', next)) return error('记录没有保存。请检查浏览器存储。');
      plans = next;
      drafts.delete(key);
      render(`已保存${method}第 ${versions.length + 1} 版 · ${plan.due} 复核。`);
      reminder();
    };
    $('plan-export').onclick = () => {
      const url = URL.createObjectURL(new Blob([JSON.stringify(damaged ? saved : plans, null, 2)], {type:'application/json'}));
      const a = document.createElement('a');
      a.download = `研究记录-${today()}.json`; a.href = url; a.click(); URL.revokeObjectURL(url);
    };
    $('plan-import').onchange = async e => {
      const file = e.target.files[0];
      if (!file) return;
      try {
        const rows = JSON.parse(await file.text());
        if (!Array.isArray(rows) || !rows.every(valid)) throw new Error();
        const ids = new Set(plans.map(p => p.id));
        const extra = rows.filter(p => !ids.has(p.id) && ids.add(p.id)).map(p => ({...p,imported:true}));
        const next = [...plans, ...extra].sort((a,b) => a.asof.localeCompare(b.asof) || String(a.at).localeCompare(String(b.at)));
        if (!save('plans', next)) return;
        remember(); plans = next; render(`已合并 ${extra.length} 个新版本，已有版本保留。`); reminder();
      } catch { $('plan-note').textContent = '导入失败，请选择本页导出的有效记录。已有记录已保留。'; }
    };
  }
  root.addEventListener('click', e => {
    const btn = e.target.closest('[data-method],[data-plan]');
    if (!btn) return;
    remember();
    const p = plans.find(x => x.id === btn.dataset.plan);
    method = p?.method || btn.dataset.method;
    if (p && p.code !== code) { dirty = false; desk.go('plans', p.code); }
    else render();
  });
  document.addEventListener('desk:stock', () => {
    remember(); code = desk.code; render(); reminder();
  });
  document.addEventListener('desk:view', e => { if (e.detail === 'overview') reminder(); });
})();
