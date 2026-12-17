(() => {
  const $ = id => document.getElementById(id);
  const D = JSON.parse($('evidence').textContent);
  const {stocks, day, plans, minutes, blind} = D;
  const codes = Object.keys(stocks), latest = minutes[0];
  const num = n => Number.isFinite(n) ? n.toFixed(2) : '待核';
  const pct = n => Number.isFinite(n) ? (n > 0 ? '+' : '') + num(n) + '%' : '待核';
  const amount = n => !Number.isFinite(n) ? '待核' : (n < 0 ? '−' : '') +
    (Math.abs(n) >= 1e8 ? num(Math.abs(n)/1e8)+' 亿元' : num(Math.abs(n)/1e4)+' 万元');
  const name = c => `${stocks[c]?.name || '历史代码'} ${c.slice(2)}`;
  const now = new Date(Date.now()+8*3600000).toISOString();
  const today = now.slice(0,10), clock = now.slice(11,16);
  const due = (target, time='15:00') => target && (target < today || (target === today && clock >= time));
  function result(target, value, model=false) {
    if (Number.isFinite(value)) return `${target || '报告已核'} ${pct(value)}`;
    if (!target) return '交易日历待核';
    if (!due(target,model?'09:30':'15:00')) return `${target} 未到期`;
    return target + (model ? ' 计划期已到，缺结果或成交待核' : ' 已到期，缺档');
  }
  function add(parent, tag, text, cls='') {
    const node = document.createElement(tag);
    node.textContent = text;
    node.className = cls;
    parent.append(node);
    return node;
  }
  function fold(parent, title) {
    const box = add(parent,'details','');
    add(box,'summary',title);
    return box;
  }
  function button(parent, label, action) {
    const b = add(parent,'button',label,'link');
    b.type = 'button';
    b.onclick = action;
  }
  const modelLine = r => {
    const outcome = r.net!=null ? `${r.status||'净收益'} ${result(r.exit||r.target,r.net,true)}` :
      r.status && r.status!=='未到期' ? r.status : result(r.target,null,true);
    return `${name(r.code)} · ${r.signal} ${r.unanswered?'无人作答':r.origin||'历史回顾'} · ${r.horizon} 日：${outcome}${r.unanswered?'，仅看行情':r.verdict}`;
  };
  const eventLine = e => `${e.published} ${e.title}（${e.source}${e.complete?'':'，覆盖不全'}${e.archive?'，'+e.archive:''}）\n窗口内首次记录 ${e.seen}，该记录下一交易日涨跌：${result(e.target,e.pct)}${e.quote?' · '+e.quote:''}`;
  const planLine = (p,c) => {
    const [reason,move,held] = p.rows[c];
    const group = held ? '原有模拟持仓' : p.orders.includes(c) ? '模拟委托' : '未发建仓委托';
    return `D1 ${p.signal} 判断 · ${p.sealed} 封存（${group}）\n${reason}\n事后核对：${result(p.target,move)}${p.source?' · '+p.source:''}。这是当日涨跌，不代表可成交收益。`;
  };
  const planTitle = p => `${p.target} · ` + (p.source ? `未委托且非原持仓 ${p.skipped} 只可核，${p.positive} 只上涨，全部样本缺档 ${p.missing} 只` : result(p.target,null).slice(11));
  const auditTopic = /复核|反证|纠错|机会|收评/;
  const marketNotes = D.closeReview || [];
  const bySector = new Map();
  for (const c of codes) {
    if (!stocks[c].lists) continue;
    const label = stocks[c].industry || '行业待核';
    if (!bySector.has(label)) bySector.set(label,[]);
    bySector.get(label).push(c);
  }
  function sectorLine(label) {
    const g = D.history?.[day]?.sectors?.[label];
    const n = bySector.get(label)?.length || 0;
    if (!g) return `${label} · 四榜 ${n} 只，行业覆盖待核`;
    return `${label} · 四榜 ${n}/${g.n}，上涨 ${g.up??'—'}/${g.priced??'—'}，${D.sources.at(-1)||'来源待核'}净入 ${g.inflow??'—'}/${g.covered??'—'}`;
  }
  function marketReview(host, date) {
    const rows = marketNotes.filter(r=>!date || r.day===date);
    if (!rows.some(r=>r.day===(date||day))) add(host,'p',`${date||day} 缺 AI 收评原件。`);
    for (const r of rows) {
      if (!r.summary) { add(host,'p',`${r.day} ${r.status}`); continue; }
      const box = fold(host,`${r.day} · ${r.prospective?'事前收评 · ':''}${r.status}`);
      box.open = r.day===(date||day);
      add(box,'p',`AI 收评　${r.summary}\n反证　${r.counter}`);
      if (r.prospective) add(box,'p',`${r.target||'交易日待核'} 失效条件　${r.rule}`);
      const source = fold(box,`原始资料 · ${r.at} 北京时间`);
      add(source,'p',`${r.facts}\n原核对点　${r.verify}`);
    }
    if (date && date!==day) return;
    add(host,'p',`${day} 本机四榜 · ${bySector.size} 个行业。上涨按有报价的股票统计，净入按有资金数据的股票统计。`,'note');
    for (const [label,members] of [...bySector].sort((a,b)=>b[1].length-a[1].length)) {
      const box = fold(host,sectorLine(label));
      const bar = add(box,'div','','actions');
      for (const c of members) button(bar,`${name(c)} · ${stocks[c].lists}`,()=>ask(`${c} AI 复核`));
    }
  }
  function review() {
    $('as-at').textContent = `收盘 ${day} · ${D.quote}${D.fallback?'（已回退）':''}` +
      (latest ? `　盘中 ${latest.day} ${latest.through} · 腾讯` : '　盘中缺档');
    $('fresh').textContent = [day < today ? `最近收盘为 ${day}，无法确认此后收盘。` : '',
      latest && latest.through < '15:00' && due(latest.day) ? `${latest.day} 分钟记录仅到 ${latest.through}，此后盘中走势缺档。` : ''].join('');
    const panel = $('review');
    add(panel,'p',plans.length ? plans.map(planTitle).join('\n') : '缺事前封存，无法核对遗漏。');
    const p = plans.find(p=>p.examples.length);
    if (p) {
      const row = add(panel,'div','','actions');
      add(row,'span',`${p.target.slice(5)} 涨幅靠前的遗漏`);
      for (const c of p.examples) button(row,`${name(c)} ${pct(p.rows[c][1])}`,()=>ask(`${c} 当时为何遗漏？`));
      add(panel,'p','仅按当日涨幅回看，未扣费，也未核实开盘能否成交。','note');
    }
    const answered = blind.rows.filter(r=>!r.unanswered);
    const omitted = blind.rows.filter(r=>r.unanswered);
    const audit = fold(panel,`AI 盲评 · ${answered.length} 题有答卷，${answered.filter(r=>r.net!=null).length} 题有净收益`);
    if (blind.receipt) add(audit,'p',blind.receipt);
    add(audit,'p',`${blind.day} ${blind.summary}`);
    for (const issue of blind.issues||[]) add(audit,'p',issue);
    add(audit,'p','次日开盘起算，扣往返成本，退出可顺延 3 个交易日。旧卷仅回顾。反方和无方向不计方向一致数。','note');
    let missed;
    for (const r of [...answered,...omitted]) {
      if (r.unanswered && !missed) missed = fold(audit,`往日缺答 · ${omitted.length} 题，仅看行情`);
      const item = fold(missed||audit,modelLine(r));
      for (const v of r.views) add(item,'p',v);
    }
    const matched = D.events.filter(e=>e.pct!=null);
    const gaps = D.events.filter(e=>e.pct==null && due(e.target)).length;
    const events = fold(panel,`公告后续 · ${D.events.length} 条记录，${matched.length} 条可核，${gaps} 条到期缺档`);
    add(events,'p','最近五个收盘截面，按代码、日期、标题去重。起点是窗口内首次可核的补数日，不是公告发布时间。关联不说明因果。');
    if (!D.events.length) add(events,'p','没有可展示的公告记录，覆盖情况见来源与缺口。');
    for (const e of [...matched,...D.events.filter(e=>e.pct==null)].slice(0,6)) add(events,'p',name(e.code)+' · '+eventLine(e));
    if (D.events.length>6) add(events,'p','以上仅展示前 6 条。输入股票名称并提问「公告后续」可查该股记录。','note');
    if (latest) {
      const m = fold(panel,`盘中变化 · ${latest.day} 至 ${latest.through}`);
      for (const r of minutes) add(m,'p',`${r.day} ${r.through} ${r.replay?'重建回放':'采集记录'} · ${Object.keys(r.stocks).length} 只应采，${r.counts.changed||0} 只有变化，${r.counts.failed||0} 只曾失效，${r.counts.interrupted||0} 只中断或转待核。`);
      add(m,'a','逐条查看消息','link').href='消息中心.html';
    }
    for (const text of [`北京时点 · ${today} ${clock} 打开页面。到期按交易日日历和本机时钟判断，刷新后重读。`,
      `收盘 ${day} ${D.quote} · ${codes.length} 只沪深主板。行业${D.industryFallback?'含本机补充分类':'按当日分类'}。`,
      '资金：'+D.days.map((d,i)=>`${d.slice(5)} ${D.sources[i]||'缺档'}`).join('、'),
      'D1 为本机模拟计划，只回看原封存。分钟取腾讯归档，盘中信号不能替代收盘。',...D.notes]) add($('notes'),'p',text);
  }

  function flow(q) {
    const net = q.nets.at(-1);
    const values = q.nets.map((v,i)=>`${D.days[i].slice(5)} ${D.sources[i]||'来源待核'} ${amount(v)}`);
    const joined = q.nets.every(Number.isFinite) && D.linked.slice(1).every(Boolean) && D.sources.every(s=>s==='东财');
    const total = joined ? `${q.nets.length} 日合计 ${amount(q.nets.reduce((a,b)=>a+b,0))}，其中 ${q.nets.filter(x=>x>0).length} 日净流入。` : '仅连续且齐全的东财数据可合计。';
    const split = q.splitIssue || `上午 ${amount(q.am)}，下午 ${amount(q.pm)}`;
    return [`${day} 主力净额 ${amount(net)}。${total}${net*q.pct<0?'股价与净额方向相反。':''}`,values.join('；')+'。'+split];
  }
  function industry(host,topic,date) {
    const target = date || day, frame = D.history?.[target];
    if (!frame) {
      add(host,'p',`${target} 没有收盘档，无法给出当日行业排名。`);
      if (target===today && day<today && D.history?.[day]) {
        add(host,'p',`以下为最近收盘（${day}），仅作对照。`,'note');
        industry(host,topic,day);
      }
      return;
    }
    if (/午后|上午|下午|盘中/.test(topic)) {
      add(host,'p',`${target} ${frame.splitNote || '行业分时仅核净入家数，见发现页的行业轮动'}，不能给出分时金额排名。`);
      return;
    }
    const sectors = Object.entries(frame.sectors), out = /流出|净出/.test(topic);
    const byCount = /家数|多少家|几家/.test(topic);
    const key = byCount ? (out?'outflow':'inflow') : 'net_yuan';
    const direction = out && !byCount ? -1 : 1;
    const known = sectors.filter(([,g])=>Number.isFinite(g[key]));
    const ranked = known.filter(([,g])=>g[key]*direction>0).sort((a,b)=>direction*(b[1][key]-a[1][key]) || a[0].localeCompare(b[0]));
    add(host,'p',`${target} ${frame.source||'来源待核'}收盘 · 主板${out?'净流出':'净流入'}${byCount?'家数':'金额'}，可核 ${known.length}/${sectors.length} 个行业。`);
    if (!known.length) add(host,'p',frame.source==='新浪' && !byCount ? '新浪只核个股和行业净入家数，不能按行业金额排名。可追问「净入家数呢？」' : '覆盖不足，不能排名。');
    else if (!ranked.length) add(host,'p','可核行业中没有符合该方向的记录。');
    for (const [label,g] of ranked.slice(0,5)) add(host,'p',`${label}　${byCount?'':amount(g.net_yuan)+' · '}${out?'净出':'净入'} ${g[out?'outflow':'inflow']}/${g.covered} 家`);
    add(host,'p',`最多列前五。金额按全行业个股净额相加，家数按有值样本统计。分类补充 ${frame.fallback} 只，未归类 ${frame.unmapped} 只。`,'note');
  }
  function pullback(q,check) {
    return [`回调低吸：${check.status}。${check.failed.length?'未满足：'+check.failed.join('、')+'。':''}${check.missing.length?'待核：'+check.missing.join('、')+'。':''}${check.conflict?'两种资金方向相反。':''}`,
      `${check.evidence}，收盘 ${num(q.close)}；量为前五日均量的 ${num(q.vx)} 倍，主力净额 ${amount(q.nets.at(-1))}。`,
      `${check.rule}近 20 日 ${pct(q.r20)}，20 日线 ${num(q.ma20)}。${check.risk}。按收盘价一手含费情景：${check.space}；${check.down}。`];
  }
  const moneyTopic = /主力|流入|流出|资金|净额|净入|净出|背离/;
  const valuationTopic = /估值|市盈|市净|\bPE\b|\bPB\b/i;
  const newsTopic = /公告|消息|事件|新闻|披露|原文/;
  const dipTopic = /低吸|回踩|回调/;
  function overview(q) {
    const g = D.groups[q.industry], t = q.theme;
    return [`${day} 收盘 ${num(q.close)} 元，${pct(q.pct)}。近 5 日 ${pct(q.r5)}，近 20 日 ${pct(q.r20)}。`,
      `20 日线 ${num(q.ma20)}，此前 20 日高点 ${num(q.high20)}。${q.vx==null?'量能待核':`成交量是前五日均量的 ${num(q.vx)} 倍`}。`,
      g ? `${q.industry} ${g.n} 只，中位涨跌 ${pct(g.mid)}，该股涨幅排第 ${q.rank}。` : '行业对照待核。',
      t?.reason ? `同花顺 ${t.day} 涨停题材：${t.reason}。仅为关联线索。` : '缺可核涨停题材。'];
  }
  function risks(q) {
    const e = q.earnings, flags = [];
    const priorLow = priorLowRisk(q);
    if (priorLow) flags.push(priorLow);
    if (q.ma20!=null && q.close<q.ma20) flags.push('收盘低于 20 日线');
    if (q.vx>=1.5 && q.pct<=0) flags.push('放量未涨');
    if (q.nets.at(-1)<0) flags.push('主力净流出');
    if (q.splitIssue) flags.push('午后资金分段待核');
    if (e?.profit!=null && e.profit<=0) flags.push('披露利润非正');
    if (e?.ocf<0) flags.push('经营现金流为负');
    return [flags.length ? '需核对：'+flags.join('、')+'。' : '现有量价、资金和财报未显示上述明显冲突，缺数仍需核实。',
      e ? `${e.source} · ${e.period}，${e.published} 披露${e.stale?'（报告较旧）':''}，${e.label||'利润'} ${amount(e.profit)}，经营现金净额 ${amount(e.ocf)}。` : '缺可核财报，不能据此判断盈利。'];
  }
  function replay(c,m) {
    if (!m) return ['缺盘中档。'];
    const s = m.stocks[c], title = `${m.day} 至 ${m.through} · 腾讯${m.replay?'重建回放':'采集记录'}`;
    if (!s) return [title+'，该股未覆盖，无法核实。'];
    return [title+`。${s.at||'时点待核'} ${s.active.join('、')||'无可确认条件'}。`,s.basis,
      ...s.events.map(([at,received,label,change,basis])=>`${at} ${label} ${change}（收到 ${received||'待核'}）${basis||''}`)];
  }
  function answer(c, text, date, check, reports) {
    const q = stocks[c], out = [], extra = [];
    const applicable = r=>!date || r.target===date || (!/遗漏|漏掉|错过/.test(text) && r.signal===date);
    const past = plans.filter(p=>p.rows[c] && applicable(p));
    const money = moneyTopic.test(text);
    const cases = blind.rows.filter(r=>r.code===c && (applicable(r)||r.signal===date||r.exit===date));
    if (auditTopic.test(text)) {
      const ref = date || day, note = marketNotes.find(r=>r.day===ref && r.summary && r.prospective);
      out.push(note ? `${ref} AI 市场收评　${note.summary}\n反证　${note.counter}\n${note.target||'日历待核'} 失效条件　${note.rule}。${note.status}` : `${ref} 缺事前市场收评。`);
      if (q && ref===day) {
        out.push(`本机四榜　${q.lists||'未入榜'} · ${pct(q.pct)}\n${sectorLine(q.industry||'行业待核')}`,
          ...flow(q),risks(q)[0]);
      }
      for (const plan of past.filter(p=>p.signal===ref || p.target===ref)) extra.push(planLine(plan,c));
    }
    if (auditTopic.test(text) || /盲评|模型|AI|反方/i.test(text)) {
      if (!cases.length) out.push('没有这只股票的已匹配盲评，不能代替模型下结论。');
      for (const r of cases) {
        out.push(modelLine(r));
        for (const v of r.views) {
          if ((/反方|反证|纠错|复核/.test(text) && v.includes('（反方）')) || (/纠错|失效/.test(text) && v.includes('复核：'))) out.push(v);
          else extra.push(v);
        }
      }
      extra.push(`模型研究 ${blind.day||'缺档'} · 次日开盘起算，退出可顺延，历史导入不能证明事前独立。`);
    }
    if (!/盲评|模型|AI|反方/i.test(text) && /之前|当时|历史|遗漏|漏掉|错过|计划|判断|复盘|后来|结果|对了|看错|选上/.test(text)) {
      if (!past.length) out.push('缺对应的 D1 事前封存，不能用现在的数据还原判断。');
      for (const p of past) out.push(planLine(p,c));
    }
    if (/分钟|失效|触发|预警|提醒/.test(text) || (!money && /盘中|午后|上午|下午/.test(text))) {
      const m = date?minutes.find(m=>m.day===date):latest;
      const [summary,basis,...events] = replay(c,m);
      out.push(summary);
      const recorded = m?.stocks[c]?.events;
      if (recorded && /失效|触发|变化|预警|提醒/.test(text)) {
        const timeline=recorded.map(([at,,label,change])=>`${at} ${change||label}`);
        out.push(timeline.length ? timeline.join('\n') : '覆盖时段内未记录条件变化，缺档时段待核。');
      }
      if (basis) out.push(basis);
      extra.push(...events);
      if (/下午|午后/.test(text) && m && m.through<'13:00') out.unshift('缺午后记录，不能根据上午走势推断。');
    }
    if (newsTopic.test(text)) {
      const v = q?.coverage;
      if (v && (!date || (date>=v.start && date<=day))) out.push(`${v.source} ${v.start} 至 ${day} 查询${v.complete?'':'（覆盖不全）'}：${v.count} 条，${day} ${D.updated} 补数。`);
      else out.push('该股在所问时段的公告查询覆盖待核。');
      if (!reports.length) out.push('没有匹配的存档标题，不能认定没有公告。');
      out.push('披露时刻未知，同日仅供盘后参考。标题不能证明涨跌原因。');
      out.push(...reports.slice(0,2).map(eventLine)); extra.push(...reports.slice(2).map(eventLine));
      extra.push('公告记录取五个截面内首次可核的补数时间，不能推断消息导致涨跌。');
    }
    if (date && date!==day) {
      const frame = D.history?.[date], row = frame?.rows[c];
      if (money || /走势|股价|收盘|涨跌|价格/.test(text) || (!text && !out.length)) {
        if (!row) out.push(`${date} 缺该股收盘档。`);
        else {
          const [close,move,net] = row, am = frame.morning[c];
          out.push(`${date} ${frame.quote}收盘 ${num(close)} 元，${pct(move)}。${frame.source||'来源待核'}主力净额 ${amount(net)}。`);
          out.push(Number.isFinite(net) && Number.isFinite(am) ? `上午 ${amount(am)}，午后 ${amount(net-am)}（同源收盘减午间）。` : frame.splitNote || '该股分段未核，不能拆分。');
        }
      }
      if (dipTopic.test(text) || valuationTopic.test(text) || /风险|财报|基本面|盈利|业绩|现金流|利润/.test(text)) out.push('该日没有对应的完整分析，不能套用最新估值、财报或低吸条件。');
      return [out.length ? out : [`${date} 没有本页对应的收盘分析。可按日期问资金、盘中、判断、盲评或公告。`],extra];
    }
    if (!q) return [out.length ? out : ['这只股票不在当前收盘截面。'],extra];
    const why = /为什么|为何|为啥|怎么了|原因|分析|怎么看|怎么样|如何|涨跌|涨了|跌了|怎么涨|怎么跌/.test(text);
    const risk = /风险|财报|基本面|盈利|业绩|现金流|注意|担心|利润/.test(text);
    const trend = /走势|股价|趋势|均线|前高|突破|成交量|放量|缩量|量能|板块|同行|行业|题材|收盘|强弱|价格/.test(text);
    if (money) out.push(...flow(q));
    if (check) {
      const [status,basis,details] = pullback(q,check);
      out.push(status,basis); extra.push(details);
    }
    if (valuationTopic.test(text) || /基本面/.test(text)) {
      const v = q.valuation || {};
      const values = [['pe','市盈率'],['pb','市净率']].map(([k,label])=>label+(Number.isFinite(v[k])?` ${num(v[k])} 倍（${v[k+'Source']}）`:'待核'));
      out.push(`${day} 收盘 · ${values.join('，')}。非正倍数不能当作低估。`);
    }
    if (risk) out.push(...risks(q));
    if (trend || (why && !out.length) || !text) {
      out.push(...overview(q));
      if (!money) out.push(flow(q)[0]);
      if (!risk) out.push(risks(q)[0]);
      if (why) out.push((reports[0] ? `同期披露（${reports[0].source} ${reports[0].published}）：${reports[0].title}。` : '未匹配到同期公告。')+'这些线索不能证明涨跌原因。');
    }
    if (!out.length) out.push('本机资料无法直接回答这个问题。可问资金、走势、公告、盘中、风险或当时判断，也可带依据到 Camber 追问。');
    extra.push(`${day} ${D.quote} 收盘 · 资金 ${D.sources.at(-1)||'待核'} · ${q.industry||'行业待核'}${D.industryFallback?'（含本机分类）':''}。`,...D.notes.slice(-1));
    return [out,extra];
  }
  const names = new Map();
  for (const c of codes) {
    const n = stocks[c].name.replace(/\s/g,'');
    if (n) names.set(n, names.has(n) ? null : c);
  }
  const aliases = [...names.keys()].sort((a,b)=>b.length-a.length).map(n=>n.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'));
  const entities = new RegExp(['(?:sh|sz)?\\d{6,}',...aliases].join('|'),'gi');
  const known = new Set([...codes,...plans.flatMap(p=>Object.keys(p.rows)),...blind.rows.map(r=>r.code),...D.events.map(e=>e.code)]);
  const numbers = new Map([...known].map(c=>[c.slice(2),c]));
  let context = [], pair = [], lastDate = '', lastTopic = '';
  function suggest() {
    const bar = $('suggest');
    bar.replaceChildren();
    const example = plans.flatMap(p=>p.examples).find(c=>stocks[c]) || codes[0];
    const sample = blind.rows.find(r=>!r.unanswered && stocks[r.code]);
    const prompts = context.length ? ['AI 复核','资金呢？','盘中发生了什么？','当时怎么判断？','有什么风险？'] :
      ['AI 复核','盲评缺答','哪些行业净流入最多？',example && `${stocks[example].name}为什么${stocks[example].pct>0?'涨':'跌'}？`,'漏掉了哪些？',sample && `${stocks[sample.code].name}的盲评`];
    for (const text of prompts.filter(Boolean)) button(bar,text,()=>ask(text));
    if ($('answer').childElementCount) button(bar,'清空对话',()=>{
      context=pair=[]; lastTopic=lastDate=''; $('answer').replaceChildren();
      $('history').lastElementChild.replaceChildren(); $('history').hidden=true; $('history').open=false;
      $('question').value=''; suggest(); $('question').focus();
    });
  }
  function ask(raw) {
    raw = raw.trim();
    const host = $('answer');
    if (!raw) { $('question').focus(); return; }
    if (host.childElementCount) {
      const past = $('history').lastElementChild;
      const copy = add(past,'div','');
      for (const el of host.querySelectorAll(':scope > h3,:scope > p')) add(copy,'p',el.textContent);
      past.prepend(copy); $('history').hidden=false;
    }
    host.replaceChildren();
    add(host,'h3',raw);
    const text = raw.replace(/\s/g,'');
    let topic = text;
    const hits = [];
    const dateToken = raw.match(/(?:(\d{4})[-年/])?(\d{1,2})[-月/](\d{1,2})日?/);
    let date = dateToken ? `${dateToken[1]||today.slice(0,4)}-${dateToken[2].padStart(2,'0')}-${dateToken[3].padStart(2,'0')}` : '';
    if (/今天|今日|昨天|昨日/.test(text)) date = /昨天|昨日/.test(text) ? new Date(Date.parse(today)-86400000).toISOString().slice(0,10) : today;
    if (dateToken) topic = topic.replace(dateToken[0],'');
    topic=topic.replace(/今天|今日|昨天|昨日/g,'');
    let unknown = '';
    topic = topic.replace(entities, token=>{
      const numeric = /^(?:sh|sz)?\d{6,}$/i.test(token);
      const c = numeric ? numbers.get(token.slice(-6)) : names.get(token);
      if (!c || (numeric && token.length!==6 && token.toLowerCase()!==c)) unknown=token;
      else hits.push(c);
      return '';
    });
    const short = topic.replace(/^(?:那|换成|再看|看看|换到|改看)/,'').replace(/(?:的?(?:资金|走势|风险|公告|怎么样|如何|股价))?[呢吗？?]*$/,'');
    if (!hits.length && short.length>=2 && !/主力|资金|盘中|风险|业绩|利润|股价|板块|行业|股票|今天|昨天|趋势|什么|盲评|复盘|判断|失效|前者|后者|低吸|估值|公告|净入|净出/.test(short)) {
      const matches = [...names].filter(([n])=>n.includes(short));
      if (matches.length===1 && matches[0][1]) { hits.push(matches[0][1]); topic=topic.replace(short,''); }
      else if (matches.length) unknown=`唯一匹配（${matches.slice(0,3).map(([n])=>n).join('、')}等）`;
    }
    const explicit = [...new Set(hits)];
    if (!explicit.length && /换成|换一只|换到|再看|改看/.test(topic)) unknown='新股票';
    const first = /前者|第一只/.test(topic), second = /后者|第二只/.test(topic);
    if (explicit.length===1 && context.length && /对比|比较|相比|和它|跟它|比它|它和|它跟|谁更|哪个更/.test(topic)
        && !/换成|换一只|换到|改看/.test(topic)) {
      if (context.length!==1) unknown='唯一的比较对象';
      else if (context[0]!==explicit[0]) {
        if (/和它|跟它|比它/.test(topic)) explicit.push(context[0]);
        else explicit.unshift(context[0]);
      }
    }
    const subjects = explicit.length ? explicit : pair;
    if ((first || second) && subjects.length!==2) unknown='明确的两只对照股票';
    const follow = /^(那|换成|换到|再看|改看|前者|后者|第一只|第二只|呢|它|的|最新|最近|[?？。，])*$/u.test(topic);
    const sectorAsk = !explicit.length && /行业|板块/.test(topic) && moneyTopic.test(topic) && (!context.length || /哪些|哪几|哪个|最多|排名|居前|排行|全市场/.test(topic));
    const sectorFollow = !explicit.length && !context.length && /行业|板块/.test(lastTopic) && (follow || /净入|净出|流入|流出|家数|上午|下午|午后/.test(topic));
    const market = !explicit.length && (/哪些|哪几|全板|全市场|多少只|总体|市场收评|行业与机会/.test(topic) || !context.length);
    if (unknown || explicit.length>2) {
      context=pair=[]; lastDate=lastTopic='';
      add(host,'p',unknown ? `未找到${unknown}，请核对沪深主板名称或六位代码。` : '一次最多对照两只股票。');
    } else if (sectorAsk || sectorFollow) {
      if (sectorFollow && !sectorAsk) {
        if (!date && !/最近|最新/.test(topic)) date=lastDate;
        topic=follow ? lastTopic : '行业'+topic;
      }
      industry(host,topic,date);
      context=pair=[]; lastDate=date; lastTopic=topic;
    } else if (market) {
      if (auditTopic.test(topic) && !/盲评/.test(topic)) {
        marketReview(host,date);
        if (!date || date===day) button(host,'核对盲评回执与缺答',()=>ask('盲评缺答'));
      } else if (/盲评|模型|AI/i.test(topic)) {
        if (blind.receipt) add(host,'p',blind.receipt);
        add(host,'p',blind.summary);
        const gaps = /漏|缺答/.test(topic);
        const rows=blind.rows.filter(r=>gaps ? (!date||r.signal===date) && (r.unanswered||r.missing?.length) : !date||[r.signal,r.target,r.exit].includes(date));
        if (!rows.length) add(host,'p','没有对应的公开复核记录。当日未交卷的题目不展示。');
        for (const r of rows) {
          add(host,'p',modelLine(r)+(r.missing?.length?' · 缺答 '+r.missing.join('、'):''));
          if (!r.unanswered) button(host,'核对反证与失效条件',()=>ask(`${r.signal} ${r.code} 盲评纠错`));
        }
      } else if (/漏|判断|复盘|计划/.test(topic)) {
        const rows = plans.filter(p=>!date||date===p.target);
        if (!rows.length) add(host,'p','没有对应的事前封存。');
        for (const p of rows) {
          add(host,'p',planTitle(p));
          for (const c of p.examples) button(host,`${name(c)} ${pct(p.rows[c][1])}`,()=>ask(`${p.target} ${c} 为何遗漏？`));
        }
      } else if (/盘中|变化|失效/.test(topic)) {
        const m = date ? minutes.find(r=>r.day===date) : latest;
        add(host,'p',m ? `腾讯 ${m.day} 至 ${m.through}，${m.counts.changed||0} 只有变化，${m.counts.failed||0} 只曾失效，${m.counts.interrupted||0} 只中断或转待核。` : '未找到对应的盘中记录。');
      } else add(host,'p','请先给出一只股票的完整名称或六位代码，或问「漏掉了哪些？」');
      context=pair=[]; lastTopic=lastDate='';
    } else {
      const inherit = follow && context.length && (!explicit.length || topic);
      if (explicit.length) {
        context=explicit;
        pair=explicit.length===2 ? explicit : [];
      }
      if (first || second) context=first && second ? pair : [pair[first?0:1]];
      if (!explicit.length && !date && !/最新|最近/.test(topic)) date=lastDate;
      if (inherit) topic=lastTopic;
      if (context.length===2 && /^(和|与|跟|比较|对比|相比|哪个更强|谁更强|[?？。，])*$/u.test(topic)) topic='走势';
      lastTopic=topic; lastDate=date;
      const sources=[], packetLines=[];
      const checks = context.map(c=>stocks[c] && (!date || date===day) && dipTopic.test(topic) ? entryChecks(stocks[c],D.sources.at(-1))[0] : null);
      if (context.length===2 && checks.every(Boolean)) {
        const qualify = context.filter((_,i)=>checks[i].status==='收盘条件符合');
        const summary = qualify.length ? `${qualify.map(name).join('、')}符合收盘条件` : checks.some(r=>r.missing.length || r.conflict) ? '有缺项或资金分歧，不能确定哪只更符合' : '两只都未通过全部核对';
        add(host,'p',`${day} 回调低吸 · ${summary}。按回踩、趋势、缩量、资金和一手含费空间核对。`);
      } else if (context.length===2 && (!date || date===day) && context.every(c=>stocks[c]) && /涨幅|涨跌|走势|强弱/.test(topic)) {
        const [a,b]=context;
        const lead = ['pct','r5','r20'].map((key,i)=>{
          const diff=stocks[a][key]!=null && stocks[b][key]!=null ? stocks[a][key]-stocks[b][key] : null;
          return ['当日','近 5 日','近 20 日'][i]+(diff==null?'待核':diff===0?'持平':`${stocks[diff>0?a:b].name}领先 ${num(Math.abs(diff))} 个百分点`);
        });
        add(host,'p',`${day} 涨幅对照：${lead.join('；')}。`);
      }
      for (const [i,c] of context.entries()) {
        const reports = D.events.filter(e=>e.code===c && (!date || (/后续|后来/.test(topic) ? e.seen.startsWith(date) || e.target===date : e.published===date)));
        const [lines,extra] = answer(c,topic,date,checks[i],reports);
        add(host,'p',`${name(c)}${date?' · '+date:''}`,'subject');
        for (const line of lines) add(host,'p',line);
        if (newsTopic.test(topic)) {
          for (const e of reports.slice(0,2)) {
            if (!/^https:\/\/(static\.cninfo\.com\.cn|data\.eastmoney\.com)\//.test(e.url)) continue;
            const link=add(host,'a',`原文 · ${e.title}`,'link');
            link.href=e.url; link.target='_blank'; link.rel='noopener noreferrer';
          }
        }
        packetLines.push(name(c)+(date?' · '+date:''),...lines,...extra);
        sources.push(name(c),...extra);
      }
      const evidence = fold(host,'查看依据与来源');
      if (auditTopic.test(topic)) button(host,'全市场收评与行业机会',()=>ask(`${date||day} 全市场收评与行业机会`));
      for (const line of sources) add(evidence,'p',line);
      for (const c of context) if (stocks[c]) add(evidence,'a',`个股分析 · ${name(c)}`,'link').href='个股分析.html#'+c;
      const ai = fold(host,'带公开依据到 Camber 追问');
      add(ai,'p',`在本项目里也可以直接问 Camber：“用行情问答查 ${context.map(c=>c.slice(2)).join(' 和 ')}，哪些证据相互矛盾？”`);
      add(ai,'p','下方仅含公开行情和来源，不含输入原文、历史对话或个人资料。复制到 Camber 后补充问题，网页不会自动发送。','note');
      const packet = add(ai,'textarea','');
      packet.readOnly=true; packet.rows=6; packet.setAttribute('aria-label','可复制的公开行情');
      packet.value=['请根据以下本机公开资料分析，区分事实和推测，说明反例、失效条件和缺口。不要用后来的行情解释此前已知的判断。',
        ...packetLines].join('\n');
      button(ai,'复制公开依据',async()=>{
        try { await navigator.clipboard.writeText(packet.value); status.textContent='已复制，可粘贴到 Camber。'; }
        catch { packet.focus(); packet.select(); status.textContent='已选中，请手动复制。'; }
      });
      const status=add(ai,'span','','note');
    }
    $('question').value=''; suggest();
    if ($('ask').getBoundingClientRect().top<0) $('ask').scrollIntoView({block:'center'});
  }
  $('ask').onsubmit = e=>{e.preventDefault();ask($('question').value);};
  review(); suggest();
  const code = location.hash.slice(1);
  if (known.has(code)) ask(`${code} 怎么样？`);
})();
