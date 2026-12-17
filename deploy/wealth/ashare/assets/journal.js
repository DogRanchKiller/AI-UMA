(() => {
  'use strict';
  const D = window.desk, root = document.getElementById('journal'), esc = D.esc;
  const {key, types, trade, fund, income, stock, dated, fail, cents, yuan, normalize, replay} = journalCore(D);
  const ratio = v => v == null ? '—' : (v * 100).toFixed(2) + '%';
  const delta = v => v == null ? '—' : `<span class="${v > 0 ? 'up' : v < 0 ? 'down' : ''}">${v > 0 ? '+' : ''}${yuan(v)}</span>`;
  const name = code => esc([D.stocks[code]?.name, code].filter(Boolean).join(' '));

  const table = (titles, data) => `<div class="tbl"><table><thead><tr>${titles.map(h => `<th scope="col">${h}</th>`).join('')}</tr></thead>
    <tbody>${data.map(items => `<tr>${items.map(v => `<td>${v}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  const metrics = pairs => `<div class="metrics">${pairs.map(([k, v]) => `<div><span>${k}</span><b>${v}</b></div>`).join('')}</div>`;
  const details = (title, content, open = false) => `<details${open ? ' open' : ''}><summary>${title}</summary>${content}</details>`;
  const note = text => `<p class="note">${text}</p>`;
  const button = (label, action, value = '', primary = false) => `<button type="button" class="more${primary ? ' pri' : ''}" data-journal="${action}" value="${value}">${label}</button>`;
  const select = (label, field, values, chosen) => `<label>${label}<select name="${field}">${values.map(([v, text]) =>
    `<option value="${esc(v)}"${v === chosen ? ' selected' : ''}>${esc(text)}</option>`).join('')}</select></label>`;
  const input = (label, field, value = '', attrs = '') => `<label>${label}<input name="${field}" value="${esc(value)}" ${attrs}></label>`;
  const sample = [
    {date:'2026-12-09', type:'入金', amount:20000},
    {date:'2026-12-09', type:'买入', code:'sh600009', price:20.30, qty:200, fee:5.04, ref:20, method:'波段趋势', plan:'假设 A'},
    {date:'2026-12-09', type:'收盘', code:'sh600009', price:20.5},
    {date:'2026-12-10', type:'卖出', code:'sh600009', price:22, qty:100, fee:6.12, ref:22},
    {date:'2026-12-10', type:'收盘', code:'sh600009', price:21},
    {date:'2026-12-11', type:'卖出', code:'sh600009', price:19, qty:100, fee:5.97, ref:19.2},
    {date:'2026-12-09', type:'基准', index:'假设全收益', level:100},
    {date:'2026-12-11', type:'基准', index:'假设全收益', level:101}
  ];

  function behavior(book, rows, example) {
    const exits = new Map(), manual = new Map(), months = new Map();
    const dates = example ? book.history.map(h=>h.date) : dated;
    const quotes = example ? {} : D.stocks;
    for (const r of rows) if (r.type==='收盘') manual.set(r.code+r.date,cents(r.price));
    let span=0, shares=0, failed=0, streak=0, maxStreak=0, recovery=0, below=0;
    const batches=[], sectors=new Map(), habits=new Map();
    const held=new Map(), flags=new Map();
    for (const [i,r] of rows.map((r,i)=>[i,r]).filter(([,r])=>trade(r.type)).sort((a,b)=>a[1].date.localeCompare(b[1].date))) {
      const before=held.get(r.code)||0;
      if (r.type==='买入') {
        const at=D.dates.indexOf(r.date), series=quotes[r.code]?.series;
        const path=at>=20 && series?.slice(at-20,at);
        const known=path && path.length===20 && path.every(p=>p>0);
        flags.set(i,[before?'加仓':'新建仓',known?(path.at(-1)>=Math.max(...path)?'买前收盘处于 20 日高点':'买前未处于 20 日高点'):'买前位置待核']);
      }
      held.set(r.code,before+(r.type==='买入'?r.qty:-r.qty));
    }
    // 一笔卖出可能匹配多笔买入。胜率按卖单，持有时间按卖出股数加权。
    for (const s of book.sales) {
      const buy=rows[s.buy], sell=rows[s.sell], code=buy.code, q=quotes[code];
      exits.set(s.sell,(exits.get(s.sell)||0)+s.profit);
      const i=dates.indexOf(buy.date), j=dates.indexOf(sell.date);
      const days=i>=0 && j>i ? j-i : null;
      if (days) { span+=days*s.qty; shares+=s.qty; }
      const prices=[];
      if (days) for (let t=i;t<j;t++) prices.push(manual.get(code+dates[t]) ?? q?.rawCents?.[t]);
      const complete=prices.length && prices.every(p=>p>0);
      const move=p=>ratio(p/cents(buy.price)-1);
      const sector=q?.industry||'行业未核';
      for (const [group,label] of [[sectors,sector],...flags.get(s.buy).map(label=>[habits,label])]) {
        const part=group.get(label)||{buys:new Set(),gain:0,fees:0,capital:0};
        part.buys.add(s.buy);
        part.gain+=s.profit;
        part.fees+=s.buyFee+s.sellFee;
        part.capital+=cents(buy.price)*s.qty+s.buyFee;
        group.set(label,part);
      }
      const after=n=>{
        if (j<0 || j+n>=dates.length) return '—';
        const start=D.dates.indexOf(sell.date);
        const path=start>=0 && q?.series?.slice(start,start+n+1);
        return path?.length===n+1 && path.every(p=>p>0) ? ratio(path[n]/path[0]-1) : '—';
      };
      if (!complete) failed++;
      batches.push([name(code),buy.date,sell.date,days??'—',delta(s.profit),complete?move(prices[0]):'—',
        complete?move(Math.max(...prices)):'—',complete?move(Math.min(...prices)):'—',after(1),after(5)]);
    }
    const closed=[...exits.values()], wins=closed.filter(x=>x>0), losses=closed.filter(x=>x<0);
    const avg=xs=>xs.reduce((a,b)=>a+b,0)/xs.length;
    for (const v of closed) {
      streak=v<0?streak+1:0;
      maxStreak=Math.max(streak,maxStreak);
    }
    let previous=1;
    for (const h of book.history) {
      const k=h.date.slice(0,7);
      if (!months.has(k)) months.set(k,{start:previous,bought:0,sold:0,fees:0});
      const m=months.get(k);
      m.bought+=h.bought; m.sold+=h.sold; m.fees+=h.paid; m.end=h.nav;
      previous=h.nav;
      if (h.drawdown==null) continue;
      if (h.drawdown<0) below++;
      else { recovery=Math.max(recovery,below); below=0; }
    }
    const years=new Map();
    for (const [k,m] of months) {
      const key=k.slice(0,4);
      if (!years.has(key)) years.set(key,{start:m.start,bought:0,sold:0,fees:0});
      const y=years.get(key);
      y.bought+=m.bought; y.sold+=m.sold; y.fees+=m.fees; y.end=m.end;
    }
    const periods=groups=>[...groups].reverse().map(([k,m])=>[k,ratio(m.start>0 && m.end!=null?m.end/m.start-1:null),yuan(m.bought),yuan(m.sold),yuan(m.fees)]);
    const compare=groups=>[...groups].map(([label,v])=>[esc(label),v.buys.size,delta(v.gain),yuan(v.fees),ratio(v.gain/v.capital)]);
    return `<h3>交易习惯 <small>${closed.length} 笔卖出</small></h3>` +
      (closed.length ? metrics([['含费胜率',ratio(wins.length/closed.length)],['平均盈利 / 平均亏损',wins.length&&losses.length?(avg(wins)/-avg(losses)).toFixed(2):'—'],
        ['持有交易日',shares?(span/shares).toFixed(1):'—'],['最长连续亏损',maxStreak+' 笔']]) +
        note(`按卖单扣除分摊买卖费，盈利 ${wins.length} 笔、亏损 ${losses.length} 笔、持平 ${closed.length-wins.length-losses.length} 笔。持有期按日期可核的 ${shares} 股加权，买入日不计。`) +
        details('建仓、加仓与行业损益', table(['买入特征','买入批次','净赚','已计税费','净赚 / 买入成本'],compare(habits))+
          table(['当前行业','买入批次','净赚','已计税费','净赚 / 买入成本'],compare(sectors)) +
          note('仅统计已卖出的股数，按对应买单归类。买入时仍持有同股记为加仓。位置比较此前 20 个交易日的复权收盘。各维度重叠，不含红利和补税，非账户收益率。')) +
        details('买入后、持有中与卖出后', table(['股票','买入','卖出','持有日','批次净赚','首日','最高','最低','卖后 1 日','卖后 5 日'],batches.reverse()) +
          note(`逐批对照。首日至卖出前一天用未复权收盘相对买入价，未扣费，除权会影响幅度。${failed} 批缺完整收盘。卖出后按卖出日收盘至后续收盘的连续复权涨跌，未到期或缺价留空。`)) : note('有卖出成交后再统计胜负和持有期。')) +
      details('月度与年度表现',table(['期间','时间加权收益','买入额','卖出额','税费'],[...periods(years),...periods(months)]) +
        note(`按账本覆盖区间，首尾可能不足整月或整年。${book.worst==null?'日结有缺口，回撤恢复期待核。':`已恢复的回撤最长连续 ${recovery} 个日结低于峰值，当前连续 ${below} 个日结未恢复。`}`));
  }

  function attribution(book, rows) {
    const parts = book.contributions;
    function group(title, identify) {
      const groups = new Map();
      for (const p of parts) {
        const id = identify(p.source);
        if (!groups.has(id)) groups.set(id, {qty:0, profit:0, floating:0, fees:0, dividend:0});
        const g = groups.get(id);
        g.qty += p.qty || 0;
        g.profit += p.profit || 0;
        g.fees += p.fees || 0;
        g.dividend += p.dividend || 0;
        if (p.floating === null) g.floating = null;
        else if (g.floating != null) g.floating += p.floating || 0;
      }
      return table([title, '含费损益', '已平仓', '浮动', '净红利', '已计交易费', '余股'], [...groups].map(([id, g]) =>
        [esc(id), delta(g.floating == null ? null : g.profit + g.floating + g.dividend), delta(g.profit), delta(g.floating), delta(g.dividend), yuan(g.fees), g.qty]));
    }
    let slip = 0, count = 0;
    const fills = [];
    rows.forEach((r, i) => {
      if (!trade(r.type)) return;
      const amount = r.ref == null ? null : (cents(r.price) - cents(r.ref)) * r.qty * (r.type === '买入' ? 1 : -1);
      if (amount != null) { slip += amount; count++; }
      fills.push([i + 1, r.date, r.code, r.type, r.qty, yuan(cents(r.price)), r.ref == null ? '未填' : yuan(cents(r.ref)), yuan(amount), esc(r.note)]);
    });
    const matched = book.sales.map(s => {
      const b = rows[s.buy], r = rows[s.sell];
      const planned = b.ref && r.ref ? (cents(r.ref) - cents(b.ref)) * s.qty - s.buyFee - s.sellFee : null;
      return [b.code, `#${s.buy+1} → #${s.sell+1}`, esc(b.plan || '未关联'), s.qty, yuan(s.buyFee), yuan(s.sellFee), delta(s.profit), delta(planned),
        delta(planned == null ? null : s.profit - planned)];
    });
    return `<h3>收益从哪里来</h3>${group('按方法', r => r.method || '未分类')}
      ${details('按股票和计划核对', group('按股票', r => r.code) + group('股票 · 计划', r => `${r.code} · ${r.plan || '未关联'}`) +
        note('三种分组分别合计，不能相加。平仓沿用买入批次；红利和补税按所填方法、计划归类。'))}
      ${details(`成交滑点 · 可比 ${count}/${fills.length} 笔`,
        note(`可比部分多付或少收 ${count ? yuan(slip) + ' 元' : '—'}（正数吃亏，负数改善）。按实际股数，费用不变；已反映在成交价中，不再扣一次。`) +
        table(['编号','日期','代码','方向','股数','实际价','计划价','滑点成本','原因'], fills) +
        (matched.length ? '<h3>逐批平仓</h3>' + table(['代码','买 → 卖','计划','股数','买费','卖费','实际净赚','同股数按计划价','实际减计划'], matched) : note('尚无平仓批次。')))}
      ${details('与同额出入金的基准比较', note(`${esc(book.index || '未填全收益基准')} · ${book.gap || '点位齐全'}。按出入金当日点位折算份额，期末按同一基准估值，不计基准交易费。`) +
        metrics([['基准期末',yuan(book.benchmark)], ['基准损益',delta(book.benchmark == null ? null : book.benchmark - book.net)],
          ['账户减基准',delta(book.benchmark == null || book.last?.equity == null ? null : book.last.equity - book.benchmark)]]) +
        note('请在“基准”逐日填同一全收益指数的出入金日和期末点位。差额包含仓位和时点差异，不能单独解释为选股能力。'))}`;
  }

  function lifecycle(book, rows) {
    const saved = D.read('plans', []), plans = new Map((Array.isArray(saved) ? saved : []).filter(p => p?.id).map(p => [p.id,p]));
    const {date, equity, cash} = book.last, open = new Map(book.open.map(l => [l.i,l]));
    const positions = [], current = [], closed = [];
    let hits = 0, checked = 0;
    for (const cycle of book.cycles) {
      const {code, qty, events} = cycle, drivers = new Set(), q = D.stocks[code];
      let locked = 0, px = null, cost = 0, warnings = 0;
      const back = q ? `<div class="actions"><a class="more" href="#overview/${code}">回看${name(code)}的计划与跟踪</a></div>` : '';
      const log = back + events.map(({i,before,after}) => {
        const r = rows[i], lot = open.get(i);
        const action = !before ? '建仓' : !after ? '清仓' : after > before ? '加仓' : '减仓';
        const line = `<p><b>${r.date} ${action}</b>　${before} → ${after} 股 · ${yuan(cents(r.price))} 元${r.note ? ' · '+esc(r.note) : ''}</p>`;
        if (r.type === '卖出') return line;
        const p = plans.get(r.plan), plan = p?.code === code && p.asof <= r.date ? p : null;
        const exit = Number.isFinite(plan?.exit) && plan.exit > 0 ? plan.exit : null;
        let status = '';
        if (lot) {
          drivers.add(String(plan?.variable || '').trim());
          if (lot.date === date) locked += lot.qty;
          cost += lot.price * lot.qty + lot.fee;
          px = lot.mark;
          if (exit && px != null) {
            checked++;
            const hit = px / 100 <= exit;
            if (hit) { hits++; warnings++; }
            status = hit ? '收盘触及失效价' : '收盘高于失效价';
          } else status = exit ? '收盘待核' : '未设失效价';
        }
        const terms = plan ? [['原始理由',plan.reason],['反证',plan.counter],['加仓',plan.add],['减仓',plan.trim],['退出',plan.leave],
          ['失效价',exit && `${exit} 元`]].filter(([,v])=>v).map(([k,v])=>`${k}：${esc(v)}`).join('；') : '';
        return line + note(`#${i+1} ${lot ? `余 ${lot.qty} 股 · ${status}` : '本批已卖完'} · ` +
          (plan ? `${esc(plan.asof)} 研究版${plan.asof === r.date ? '（同日先后未核）' : ''} · ${terms}` :
            r.plan ? `关联版本 ${esc(r.plan)} 待核` : '未关联研究记录，退出条件待核'));
      }).join('');
      if (!qty) {
        closed.push(details(`${name(code)} · ${cycle.date} 至 ${rows[events.at(-1).i].date}`,log));
        continue;
      }
      const frozen = book.pending.get(code) || 0, value = px == null ? null : px * qty;
      const today = events.find(e => rows[e.i].date === date);
      positions.push({code, qty, locked, frozen, px, value, sector:q?.industry && q.industry !== '—' ? q.industry : '',
        theme:drivers.size === 1 ? [...drivers][0] : ''});
      const share = equity > 0 ? ratio(value / equity) : '权重待核';
      const title = `${name(code)} · ${today ? today.before+' → ' : ''}${qty} 股 · ${share}${warnings ? ` · ${warnings} 批触及失效价` : ''}`;
      current.push(details(title, note(`收盘 ${yuan(px)} 元 · 含费均价 ${yuan(cost/qty)} 元 · T+1 锁定 ${locked} 股 · 待卖 ${frozen} 股 · 可再报卖 ${qty-locked-frozen} 股`) + log));
    }
    const previous = book.history.at(-2), weight = equity > 0 ? (equity - cash) / equity : null;
    const prior = previous?.equity > 0 && previous.date === dated.at(-2) && dated.at(-1) === date ? (previous.equity - previous.cash) / previous.equity : null;
    const change = prior != null && weight != null ? (weight-prior)*100 : null;
    const shift = change == null ? '上日对比待核' : `较上日 ${change > 0 ? '+' : ''}${change.toFixed(2)} 个百分点`;
    const history = closed.length ? details(`已清仓记录 · ${closed.length} 轮`,closed.reverse().join('')) : '';
    if (!positions.length) return `<h3>当前空仓</h3>${note(shift)}${history}`;
    const risk = D.ledgerRisk(positions,equity);
    const summary = `持仓 ${positions.length} 只 · 占总资产 ${ratio(weight)} · ${shift}`;
    const check = checked ? `${hits} 批收盘触及失效价（可核 ${checked}/${open.size} 批）` : `失效价待核 · ${open.size} 批`;
    const warnings = `${esc(risk.summary)} · ${check}`;
    return `<h3>${summary}</h3><p>${warnings}</p>` + details('行业、共振与压力情景',risk.html) +
      details('持仓变化与退出条件', current.join('') + note('按成交顺序从建仓跟到清仓，重新买入另起一轮。失效价只比较余股与本日未复权收盘（≤），不推断盘中触发或成交。可再报卖仅扣今日新增与待卖，未核停牌、封板和券商限制。')) + history;
  }

  function overview(book, rows) {
    if (!book.account) return '<p>还没有资金记录。先填第一笔入金，再照交割单依次记成交。</p>' + note('没有实际成交时，不能判断你的交易收益。');
    const x = book.last, gaps = book.history.filter(h => h.missing.length);
    const failed = book.checks.filter(c => c.money || c.qty);
    const total = x.equity == null ? null : x.equity - book.net;
    const float = total == null ? null : total - book.realized - book.dividends + book.tax;
    const today = book.open.map(l => [name(l.code), `#${l.i + 1} · ${l.date}`, l.qty, l.date < x.date ? l.qty : 0,
      yuan(l.price), yuan(l.fee), yuan(l.mark), delta(l.floating), esc(l.method || '未分类'), esc(l.plan || '未关联')]);
    const pending = [...book.pending].filter(([, n]) => n).map(([code, n]) => `${code} ${n} 股`).join('、');
    return metrics([['总资产 · 元', yuan(x.equity)], ['现金', yuan(x.cash)], ['累计损益', delta(total)], ['当前回撤',ratio(x.drawdown)]]) +
      (gaps.length ? note(`缺收盘价 ${gaps.length} 天：${gaps[0].date} ${gaps[0].missing.join('、')} 等。请补原始收盘价；缺价日不估值，后续净值、回撤待核。`) : '') +
      (failed.length ? note(`有 ${failed.length} 条券商对账不符，请展开日结核查缺失或错记的流水。`) :
        note(book.checks.length ? `已填的 ${book.checks.length} 条现金和个股余额相符。` : '尚未与券商核对。用“对账”填日末现金和个股股数，可查差额。')) +
      (rows === sample ? '' : lifecycle(book,rows)) +
      (today.length ? details('持仓批次',table(['股票','买入日','余股','T+1 可卖','买价','余买费','收盘','浮动损益','方法','计划'],today) +
        note('按先买先卖，今日新增不可卖。实际成交可分笔、有零股；可卖未扣冻结或停牌。' + (pending ? `待卖：${pending}，未成交不释放仓位。` : ''))) : '') +
      details('日结与现金核对', metrics([['净入金', yuan(book.net)], ['已平仓净赚', delta(book.realized)], ['持仓浮动', delta(float)],
        ['交易税费已计', yuan(book.fees)], ['红利', yuan(book.dividends)], ['红利税', yuan(book.tax)], ['时间加权收益',ratio(x.nav == null ? null : x.nav - 1)], ['最大回撤',ratio(book.worst)]]) +
        (book.checks.length ? table(['日期','股票','现金差','股数差'],book.checks.map(c => [rows[c.i].date, rows[c.i].code, delta(c.money), c.qty])) + note('差额 = 账本 − 券商日末余额。') : '') +
        table(['日期','现金','持仓 × 股数 @ 原价','总资产','净值','回撤','期初现金','入金','出金','买额','卖额','交易税费','净红利'],
          book.history.slice().reverse().map(h => [h.date, yuan(h.cash), h.held.join('<br>') || '空仓', yuan(h.equity), h.nav?.toFixed(5) ?? '—', ratio(h.drawdown),
            ...[h.opening,h.added,h.taken,h.bought,h.sold,h.paid,h.payout].map(yuan)])) +
        note(`逐日核对期初现金＋入金−出金−买额＋卖额−交易税费＋净红利，以及逐股余额。按日初入金、日末出金连乘净值，从净值高点算回撤。本机未复权日线自 ${dated[0]} 起，手填收盘优先。仅覆盖本页交易日和有记录的日期，漏日可能低估回撤。`), failed.length > 0) +
      (book.contributions.length ? behavior(book, rows, rows===sample) + attribution(book, rows) : note('还没有实际成交，无法评价方法。'));
  }

  let rows, book, undo, editing = -1, demo = false, loadError = '';
  const $ = id => root.querySelector('#journal-' + id);
  const calculate = list => replay(list, D.day, dated, D.stocks);
  const original = D.read(key, []);
  try {
    rows = normalize(original);
    book = calculate(rows);
  } catch (error) { loadError = error.message; rows = []; }
  D.ledgerError = !!loadError;
  D.account = () => book?.account ? {...book.account, marks:{...book.account.marks}, pending:{...book.account.pending}, positions:book.account.positions.map(p => ({...p}))} : null;
  D.tradeHistory = code => book ? book.cycles.filter(c => c.code === code).flatMap(c => c.events.map(({i,after}) => {
    const r = rows[i];
    return `${r.date} ${r.type} ${r.qty} 股 × ${yuan(cents(r.price))} 元 · 税费 ${yuan(cents(r.fee))} 元 · 余 ${after} 股`;
  })) : [];
  function message(text) {
    $('message').textContent = text;
    $('message').scrollIntoView({block:'nearest'});
  }
  function commit(list, text, reverting = false, importing = false) {
    const next = normalize(list), result = calculate(next);
    if (importing && !window.confirm(loadError ? `用 ${next.length} 条流水替换无法重放的账本？请确认已导出原始数据。` : `用 ${next.length} 条流水替换本机 ${rows.length} 条记录？`)) return;
    if (!D.save(key, next)) fail('未保存，原账本仍保留。请检查存储和其他窗口的更新，刷新后再试。');
    undo = reverting || loadError ? null : rows;
    loadError = '';
    D.ledgerError = false;
    rows = next;
    book = result;
    document.dispatchEvent?.(new CustomEvent('desk:ledger'));
    editing = -1;
    render();
    message(text);
  }
  function editor(r) {
    const t = r.type, fields = [];
    const num = (label, field, attrs = 'required') => input(label, field, r[field], `inputmode="${field === 'qty' ? 'numeric' : 'decimal'}" ${attrs}`);
    if (stock(t)) fields.push(input('主板代码', 'code', r.code ?? D.code, 'required placeholder="600009"'));
    if (trade(t) || t === '对账' || t === '待卖') fields.push(num(t === '对账' ? '券商日末持股' : t === '待卖' ? '待卖余股 · 0 取消' : '成交股数', 'qty'));
    if (trade(t) || t === '收盘') fields.push(num(t === '收盘' ? '未复权收盘价' : '成交单价', 'price'));
    if (trade(t)) fields.push(num('实际交易税费合计 · 元', 'fee'), num('计划单价 · 可选', 'ref', ''));
    if (fund(t) || income(t) || t === '对账') fields.push(num(t === '对账' ? '券商日末现金 · 元' : '发生金额 · 元', 'amount'));
    if (t === '基准') fields.push(input('全收益基准名称','index',r.index ?? book.index,'required'), num('当日点位','level'));
    if (t === '买入' || income(t) || t === '未成交') {
      const options = new Set([...D.methods, r.method].filter(Boolean));
      fields.push(select('投资方法','method',[['','未分类'], ...[...options].map(v => [v,v])],r.method),
        input('计划编号 · 可选','plan',r.plan));
      const plans = D.read('plans', []);
      const links = Array.isArray(plans) ? plans.flatMap((p, i) => p?.code && p.id && p.asof <= D.day
        ? [[String(i), `${p.code} · ${p.method} · ${p.asof} ${p.reason || p.id}`]] : []) : [];
      if (links.length) fields.push(select('从已有计划填入','linked', [['','手填'], ...links],''));
    }
    const tips = trade(t) ? '分笔照填实际成交，交易税费含佣金、过户费和印花税；确实免收填 0。计划价请用成交前的预案。' :
      income(t) ? '税前红利和补扣红利税分开记，金额均填正数。只记税后到账时不要重复扣税。' :
      t === '待卖' ? '填这只股票当前合计待卖股数，后续成交自动冲减。' :
      t === '未成交' ? '只留原因，不改现金和持仓。' : t === '收盘' ? '手填价优先于相同交易日的未复权收盘，其他日期不沿用。' :
      t === '对账' ? '同日全部流水处理后再比，不修改账本。' : '';
    $('editor').innerHTML = `<div class="fields">${select('类型','type',types.map(v => [v,v]),t)}
      ${input('实际日期','date',r.date,`type="date" max="${D.day}" required`)}${fields.join('')}
      ${input('原因或凭据 · 可选','note',r.note)}</div>${tips ? note(tips) : ''}
      <div class="actions"><button class="more pri" type="submit">${editing < 0 ? '记入本机账本' : `保存第 ${editing + 1} 条`}</button>
      ${editing < 0 ? '' : button('取消修改','cancel')}${undo ? button('撤销上次更改','undo') : ''}</div>`;
  }
  function download() {
    const a = document.createElement('a');
    const content = loadError && typeof original === 'string' ? original : JSON.stringify(loadError ? original : rows, null, 2);
    a.href = URL.createObjectURL(new Blob([content], {type:'application/json'}));
    a.download = `本机账本-${D.day}.json`;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }
  function render() {
    if (demo) {
      root.innerHTML = `<h2>假设示例 · 仅演算</h2><div class="actions">${button('返回本机账本','demo','',true)}</div>
        ${note('假设 2 万本金，按 20.30 元买 200 股，分两次卖完。数据仅在示例中显示。')}
        ${overview(replay(sample, '2026-12-11', [], {}), sample)}`;
      return;
    }
    root.innerHTML = `${D.simAttribution?.() || ''}<h2>我的账本 <small>截至 ${D.day}</small></h2>${note('仅存当前浏览器，不上传、不下单。换设备或清理前请导出备份。')}
      <div id="journal-message" role="status" class="note">${esc(loadError)}</div>`;
    if (loadError) root.insertAdjacentHTML('beforeend', note('本地记录未能重放。请先导出原始数据，核对页面日期和记录，再恢复备份。') + button('导出原始数据','export'));
    const ledger = rows.map((r, i) => [i + 1,r.date,r.type,r.code || '—',r.qty ?? '—',r.price ?? r.level ?? '—',
      r.amount ?? '—',r.fee ?? '—',yuan(book.balances[i]),esc(r.index || r.method || ''),esc(r.plan),esc(r.note),
      button('修改','edit',i) + ' ' + button('撤回','remove',i)]).reverse();
    const freeze = [...new Map((book?.open || []).filter(l => l.mark && !rows.some(r => r.type === '收盘' && r.date === D.day && r.code === l.code))
      .map(l => [l.code, {type:'收盘', code:l.code, date:D.day, price:l.mark / 100, note:'当日页面收盘'}])).values()];
    if (!loadError) root.insertAdjacentHTML('beforeend', `<div id="journal-summary">${overview(book, rows)}</div>
      <h3>记录流水</h3><form id="journal-editor" class="panel pad" method="dialog" autocomplete="off"></form>
      <div class="actions">${freeze.length ? button(`保存 ${freeze.length} 只今日收盘价`,'freeze') : ''}${button('查看假设示例','demo')}
        ${rows.length ? button('导出 JSON','export') : ''}</div>
      ${rows.length ? details(`全部记录 · ${rows.length} 条`, note('同日按编号从小到大重放。修改或撤回后，所有后续记录重新核算。') +
        table(['编号','日期','类型','股票','股数','单价 / 点位','金额','税费','当笔后现金','方法 / 基准','计划','备注','操作'],ledger),true) : ''}`);
    root.insertAdjacentHTML('beforeend', `${details('导入交割数据或恢复备份',note('选择 UTF-8 JSON 文件或粘贴数组，按日期、同日按数组顺序重放。整本替换，先导出旧账；金额填元。') +
        '<div class="fields"><label>本机 JSON 文件<input type="file" id="journal-file" accept=".json,application/json"></label>' +
        '<label>流水数组<textarea id="journal-json" rows="4" placeholder="粘贴 JSON"></textarea></label></div>' +
        `<div class="actions">${button('校验并导入','import')}</div>` + note('必填 date（YYYY-MM-DD）、type。入金/出金填 amount；买入/卖出填 code、qty、price、fee，计划价 ref 可选；红利/红利税填 code、amount；收盘填 code、price；基准填 index、level。可用 method、plan、note 补方法、计划编号和备注。'))}
      ${note('只记普通主板实际流水，历史交易日历以本页覆盖为限。送转、配股等股数变动未自动处理，余额不符时请先核实。')}`);
    if (!loadError) bindEditor();
    $('file').onchange = async e => {
      const file = e.target.files[0];
      if (!file) return;
      try { $('json').value = await file.text(); } catch { message('文件读取失败，请检查文件或粘贴 JSON。'); }
    };
    root.onclick = e => {
      const target = e.target.closest('[data-journal]');
      if (!target) return;
      const i = +target.value, action = target.dataset.journal;
      try {
        if (action === 'freeze') commit(rows.concat(freeze), '已保存今日收盘价。');
        if (action === 'demo') { demo = !demo; editing = -1; render(); root.scrollIntoView({block:'start',behavior:'instant'}); }
        if (action === 'undo') commit(undo, '已撤销上次更改。', true);
        if (action === 'edit' || action === 'cancel') {
          editing = action === 'edit' ? i : -1;
          editor(rows[editing] || {date:D.day, type:book.account ? '买入' : '入金'});
          $('editor').elements.type.focus();
        }
        if (action === 'remove' && window.confirm(`撤回第 ${i + 1} 条 ${rows[i].date} ${rows[i].type}？`))
          commit(rows.filter((_, j) => i !== j), '已撤回，后续记录已重算。');
        if (action === 'import') {
          const data = JSON.parse($('json').value.trim());
          if (!Array.isArray(data) || !data.length) fail('需要包含流水的 JSON 数组。');
          commit(data,'已导入并重算。',false,true);
        }
        if (action === 'export') download();
      } catch (error) { message(error instanceof SyntaxError ? 'JSON 格式有误，原记录保留。' : error.message); }
    };
  }
  function bindEditor() {
    editor({type:book.account ? '买入' : '入金',date:D.day});
    const form = $('editor');
    form.onchange = e => {
      if (e.target.name === 'type') {
        const {date, type, code, note} = Object.fromEntries(new FormData(form));
        editor({date,type,code,note});
        form.elements.type.focus();
      } else if (e.target.name === 'linked' && e.target.value) {
        const p = D.read('plans', [])[+e.target.value];
        if (!p) return;
        const f = form.elements;
        f.code.value = p.code;
        f.method.value = p.method;
        f.plan.value = p.id;
        if (f.ref) f.ref.value = Number.isFinite(p.entry) && p.entry > 0 ? p.entry : '';
      }
    };
    form.onsubmit = e => {
      e.preventDefault();
      const next = rows.slice(), row = Object.fromEntries(new FormData(form));
      next[editing < 0 ? rows.length : editing] = row;
      try { commit(next, '已记入本机账本。'); } catch (error) { message(error.message); }
    };
  }
  document.addEventListener('desk:stock', () => {
    if (!demo && editing < 0 && $('editor')?.elements.code) editor({type:$('editor').elements.type.value, date:D.day, code:D.code});
  });
  document.addEventListener('desk:view', e => {
    if (e.detail === 'journal' && !demo && !loadError && $('editor')) {
      if (book.cycles.length) $('summary').innerHTML = overview(book, rows);
      if (editing < 0) editor(Object.fromEntries(new FormData($('editor'))));
    }
  });
  render();
})();
