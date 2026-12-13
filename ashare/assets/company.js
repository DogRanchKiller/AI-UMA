(() => {
  'use strict';
  const root = document.getElementById('company');
  const desk = window.desk;
  const {esc, day, stocks, company: db} = desk;
  const {flow, balance, ratios} = db;
  const units = {'元':1, '千元':1000, '万元':10000, '百万元':1e6, '亿元':1e8};
  const kinds = ['一般企业', '周期制造', '银行'];
  const stages = ['预案', '修订', '批准', '实施公告', '终止'];
  const dateOK = s => typeof s === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(s) &&
    Number.isFinite(Date.parse(s)) && new Date(s).toISOString().slice(0,10) === s;
  const sourceOK = s => typeof s === 'string' && /^https:\/\/(?:static\.cninfo\.com\.cn|(?:www\.)?(?:sse\.com\.cn|szse\.cn|stats\.gov\.cn|pbc\.gov\.cn|nfra\.gov\.cn)|disc\.static\.szse\.cn)\/[\w./%-]+$/i.test(s);
  const visibleAt = r => r.published + 'T' + (r.time || '23:59');
  const identity = r => JSON.stringify([r.type,r.period,r.title]);
  const order = (a,b) => visibleAt(a).localeCompare(visibleAt(b)) || a.version - b.version;
  const byPeriod = (a,b) => a.period.localeCompare(b.period);
  const object = v => v && typeof v === 'object' && !Array.isArray(v);
  const text = v => typeof v === 'string' && v.trim() && v.length <= 1500;
  const numeric = v => Number.isFinite(v) && Math.abs(v) <= Number.MAX_SAFE_INTEGER;
  const countShares = n => Number.isSafeInteger(n) && n > 0;
  const fmt = (x, n=2) => Number.isFinite(x) ? x.toLocaleString('zh-CN', {minimumFractionDigits:n, maximumFractionDigits:n}) : '未核';
  const pct = n => Number.isFinite(n) ? fmt(n) + '%' : '未核';
  const change = (a,b) => Number.isFinite(a) && b > 0 ? (a/b-1)*100 : null;
  const quarter = p => p.slice(0,4) + ' ' + ({'03':'一季','06':'半年','09':'前三季','12':'全年'}[p.slice(5,7)] || p.slice(5));
  const short = p => p.slice(0,4) + ' Q' + Number(p.slice(5,7))/3;
  const link = (url,label) => sourceOK(url) ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>` : '来源未核';
  const source = r => `${r.published} ${r.time || '日终'} · v${r.version} · ${link(r.url,r.ref)}${r.extra ? ' · '+link(r.extra,'补充原文') : ''}${r.local ? ' · 本机录入，未独立核实' : ''}`;
  const metric = (name,value) => `<div><span>${name}</span><b>${value}</b></div>`;
  const table = (name,cols,rows) => `<div class="tbl" tabindex="0" role="region" aria-label="${esc(name)}"><table><thead><tr>${cols.map((v,i)=>
    `<th scope="col"${i?'':' class="name"'}>${v}</th>`).join('')}</tr></thead><tbody>${rows.map(([label,...values])=>
    `<tr><th scope="row" class="name">${label}</th>${values.map(v=>`<td>${v}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;

  // 本机追加完整版本，禁止用同版本覆盖。财报按报告期，行业及公告再按标题分组。
  function validate(input,code,base) {
    if (!object(input) || input.code !== code || !kinds.includes(input.kind) || typeof input.unit!=='string' || !Object.hasOwn(units,input.unit) ||
        !Array.isArray(input.records) || !input.records.length) throw Error('请检查当前代码、企业类型、金额单位及 records 数组。');
    if (base && (base.kind !== input.kind || base.unit !== input.unit)) throw Error('同一公司的类型和原始金额单位必须一致。');
    const combined = [...(base?.records || [])];
    const latest = new Map();
    for (const r of combined.slice().sort(order)) latest.set(identity(r), r);
    input.records.forEach((r,i) => {
      function check(ok,msg) { if (!ok) throw Error(`第 ${i+1} 条：${msg}`); }
      check(object(r) && ['财报','分红','公告','行业'].includes(r.type), '类型应为财报、分红、公告或行业。');
      check(dateOK(r.period) && dateOK(r.published) && (r.type === '公告' || r.period <= r.published), '报告期和发布日期应为真实的 YYYY-MM-DD，报告期不能晚于披露日。');
      check(r.time === undefined || typeof r.time === 'string' && /^(?:[01]\d|2[0-3]):[0-5]\d$/.test(r.time), 'time 应为北京时间 HH:mm，未知请删去。');
      check(sourceOK(r.url) && (r.extra === undefined || sourceOK(r.extra)) && text(r.ref), '需要国内原始披露 HTTPS 链接和页码或表名。');
      if (r.url.startsWith('https://static.cninfo.com.cn/finalpage/')) check(r.url.split('/')[4] === r.published, '巨潮原文路径日期与发布日期不一致。');
      check(['公告','行业'].includes(r.type) ? text(r.title) : r.title === undefined, '只有公告和行业需填写稳定的 title。');
      const last = latest.get(identity(r));
      check(Number.isSafeInteger(r.version) && r.version > (last?.version || 0) && (!last || visibleAt(r) >= visibleAt(last)), '版本须递增，发布时间不能早于已有版本。');
      check((r.type === '行业' && r.note === undefined || text(r.note)) && (r.operation === undefined || text(r.operation)), '请填写原文要点 note，经营解读 operation 可选。');
      const keys = ['type','period','published','time','version','url','extra','ref','note'];
      if (r.type === '财报') {
        keys.push('data','prior','quarter','metrics','operation');
        check(/-(03-31|06-30|09-30|12-31)$/.test(r.period) && object(r.data) && Object.keys(r.data).length, '财报需填写季末日期和 data。');
        for (const key of ['data','prior','quarter']) {
          if (r[key] === undefined) continue;
          check(object(r[key]) && Object.entries(r[key]).every(([k,v]) => numeric(v) && (Object.hasOwn(flow,k) ||
            key === 'data' && (Object.hasOwn(balance,k) || Object.hasOwn(ratios,k)))), `${key} 字段或数字有误，未知值请删去，比较期及单季只填流量项。`);
        }
        check(r.data.shares === undefined || countShares(r.data.shares), '股本应为正整数，单位股。');
        check(!(r.data.capex < 0 || r.data.assets <= 0 || r.data.liabilities < 0), '购建付现、负债不能为负，总资产应为正。');
      } else if (r.type === '行业') keys.push('title','metrics');
      else {
        keys.push('stage','shares','effective');
        if (r.type === '公告') {
          keys.push('title');
          check(text(r.stage), '请填写公告阶段。');
        } else {
          keys.push('interim','final','register','ex','pay');
          check(r.period.endsWith('-12-31') && stages.includes(r.stage), '分红按归属年度末归档，阶段见模板。');
          check([r.interim,r.final].every(v => v === undefined || numeric(v) && v >= 0) &&
            (r.stage === '终止' || numeric(r.final)), '末期股息必填，中期未知请删去；每股金额不能为负。');
          const dates = [r.register,r.ex,r.pay];
          check(r.stage === '实施公告' ? dates.every(dateOK) && r.register <= r.ex && r.register <= r.pay : dates.every(v=>v===undefined), '只有实施公告需填写登记、除息、派息日期，登记日应在前。');
        }
        if (r.shares !== undefined || r.effective !== undefined) check(countShares(r.shares) && dateOK(r.effective), '股本变更需填写股数及生效日。');
      }
      if (r.type === '行业' || r.metrics !== undefined) check(object(r.metrics) && Object.keys(r.metrics).length &&
        Object.entries(r.metrics).every(([k,v]) => text(k) && numeric(v)), 'metrics 应填写指标名（含单位）与数值。');
      check(Object.keys(r).every(k=>keys.includes(k)), '存在模板外字段，请核对拼写。');
      combined.push({...r,local:true});
      latest.set(identity(r),r);
    });
    return {...input,records:combined};
  }

  function snapshot(firm,at) {
    const history = (firm?.records || []).filter(r=>visibleAt(r)<=at).sort(order);
    const current = new Map(history.map(r=>[identity(r),r]));
    const rows = [...current.values()].sort(byPeriod);
    const reports = rows.filter(r=>r.type==='财报');
    const latest = reports.at(-1);
    const dividends = rows.filter(r=>r.type==='分红');
    // 股本变更要同时满足已披露且已生效。分红后续阶段不应抹掉此前已发生的注销。
    const capital = history.filter(r=>r.shares && r.effective<=at.slice(0,10) && (!latest || r.effective>latest.period))
      .sort((a,b)=>a.effective.localeCompare(b.effective)).at(-1);
    const shares = capital?.shares ?? latest?.data.shares;
    const scale = units[firm?.unit];
    const annual = reports.find(r=>r.period === (Number(latest.period.slice(0,4))-1)+'-12-31');
    const ttm = {};
    if (latest) for (const k of Object.keys(flow)) {
      const value = latest.data[k];
      if (value == null) continue;
      if (latest.period.endsWith('-12-31')) ttm[k] = value;
      else if (annual?.data[k] != null && latest.prior?.[k] != null) ttm[k] = annual.data[k]+value-latest.prior[k];
    }
    const bank = firm?.kind === '银行';
    const eps = !bank && shares ? ttm.profit*scale/shares : null;
    const bv = latest?.data.bvps ?? (!bank && shares ? latest?.data.equity*scale/shares : null);
    return {history,rows,reports,latest,dividends,capital,shares,scale,annual,ttm,bank,eps,bv};
  }

  function single(reports,r,k) {
    const q = Number(r.period.slice(5,7))/3;
    if (q===1) return r.data[k];
    if (r.quarter?.[k] != null) return r.quarter[k];
    const prev = reports.find(x=>x.period===r.period.slice(0,5)+['','','03-31','06-30','09-30'][q]);
    return r.data[k] != null && prev?.data[k] != null ? r.data[k]-prev.data[k] : null;
  }

  function financials(s,firm) {
    const {reports,latest,ttm,scale,bank,shares,capital,annual} = s;
    if (!latest) return '<p>财报、股本和滚动估值未核。</p>';
    const d = latest.data;
    const yi = v => v == null ? '未核' : fmt(v*scale/1e8);
    const sorted = reports.slice().reverse();
    const labels = sorted.map(r=>quarter(r.period));
    const lines = (fields,format) => Object.keys(fields).filter(k=>reports.some(r=>r.data[k]!=null))
      .map(k=>[fields[k],...(fields===flow?[yi(ttm[k])]:[]),...sorted.map(r=>format(r.data[k],k))]);
    const singles = ['revenue','profit','core','ocf'].map(k=>[flow[k],...sorted.map(r=>yi(single(reports,r,k)))]);
    const ratiosRows = lines(ratios,(v,k)=>fmt(v,k==='shares'?0:k==='eps'?4:2));
    const banking = ['nim','bad','npl','watch','late','credit','cover','cet','bvps','roe'];
    const analysis = bank ? table('银行经营与资产质量',['集团口径',...labels],banking.map(k=>[ratios[k] || '不良余额（亿元）',
      ...sorted.map(r=>k==='bad'?yi(r.data[k]):fmt(r.data[k]))])) +
      '<p class="note">存贷款不含应计利息。ROE 和信用成本按年化口径；普通股每股净资产扣除优先股和永续债。银行经营现金流受存贷款影响，不计算工业企业的自由现金流。</p>' :
      table('经营质量',['合并口径',...labels],[
        ['毛利率',...sorted.map(({data:v})=>pct(v.revenue>0?(1-v.cost/v.revenue)*100:null))],
        ['归母减扣非（亿）',...sorted.map(({data:v})=>yi(v.profit-v.core))],
        ['经营现金流 / 合并净利',...sorted.map(({data:v})=>pct(v.net>0?v.ocf/v.net*100:null))],
        ['经营净流量减购建付现（亿）',...sorted.map(({data:v})=>yi(v.ocf-v.capex))],
        ['资产负债率',...sorted.map(({data:v})=>pct(v.assets>0?v.liabilities/v.assets*100:null))],
        ['短借及一年内到期（亿）',...sorted.map(({data:v})=>yi(v.short+v.due))]
      ]) + '<p class="note">销售收现可能含税。经营净流量减购建付现只作初筛，未区分扩产与维持投入，也未扣除少数股东权益。缺项不当零。</p>';
    const notes = sorted.map(r=>{
      const v = r.data, p = r.prior || {};
      const impact = (v.depositIn-p.depositIn)-(v.depositOut-p.depositOut);
      const cash = Number.isFinite(impact) ? ` 存款流入变化减去同业存放支出变化，合计影响 ${yi(impact)} 亿元；经营净流量实际变动 ${yi(v.ocf-p.ocf)} 亿元。` : '';
      return `<div class="co-line"><b>${quarter(r.period)}</b><p>${esc(r.note)}${cash}</p><p class="note">${source(r)} · 原表金额：${firm.unit}</p></div>`;
    }).join('');
    return `<div class="panel pad"><h3>${quarter(latest.period)} · ${firm.kind}<small>${source(latest)}</small></h3>
      <p>${esc(latest.note)}</p>
      <div class="metrics">${['revenue','profit','core','ocf'].map(k=>metric(`${flow[k]}（亿元）`,yi(d[k])+
        `<small>同比 ${pct(change(d[k],latest.prior?.[k]))}</small>`)).join('')}</div>
      <p>${short(latest.period)} 单季归母 ${yi(single(reports,latest,'profit'))} 亿 · 近四季归母 ${yi(ttm.profit)} 亿 · 可见股本 ${fmt(shares,0)} 股</p>
      ${capital ? `<p class="note">股本变更 ${capital.effective} 生效 · ${source(capital)}</p>` : ''}</div>
      <h3>${bank?'息差、信用和资本':'盈利质量与偿债'}</h3>${analysis}
      <details><summary>逐期解读与附注出处 · ${reports.length} 期</summary>${notes}</details>
      <details><summary>三张表、单季还原和滚动四季（TTM）</summary>
      <p>合并报表节选，金额为亿元。上年同期取本期披露的可比数；同期非正时不报百分比增幅。</p>
      <h3>单季（亿元）</h3>${table('单季',['项目',...sorted.map(r=>short(r.period))],singles)}
      <p>优先取披露的单季值，否则用本年累计减上季累计；缺上季不拆分。股本和资产负债取当期末，不相减。</p>
      <h3>利润及现金流（亿元）</h3>${table('利润及现金流',['累计','近四季',...labels],lines(flow,yi))}
      <p>近四季：${latest.period.endsWith('-12-31')?'全年数':`${annual?quarter(annual.period):'上年全年未核'} ＋ ${quarter(latest.period)} − 上年同期`}。缺任一项不估算。</p>
      <h3>资产负债表（亿元）</h3>${table('资产负债',['期末',...labels],lines(balance,yi))}
      <h3>股本和每股口径</h3>${table('股本和回报',['项目',...labels],ratiosRows)}
      <p>每股收益采用披露的基本 EPS，按加权股数计算；不把累计 EPS 相减。期末股数含不同上市地普通股，回购专户可能不参与分配。</p></details>`;
  }

  function timeline(s,at) {
    const rows = s.history.filter(r=>r.type!=='行业').reverse();
    const event = r => r.type==='财报' ? quarter(r.period)+'财报' : r.type==='分红' ? `${r.period.slice(0,4)} 年末期分红 · ${r.stage}` : `${esc(r.title)} · ${esc(r.stage)}`;
    const items = rows.map(r=>{
      const dates = r.pay ? `<p>登记 ${r.register} · 除息 ${r.ex} · 派息 ${r.pay}（${at.slice(0,10)<r.pay?'尚未到期':'个人到账未核'}）</p>` : '';
      return `<li><b>${event(r)}</b>${r.final!=null?' · 每股 '+r.final+' 元':''}<p class="note">${source(r)}</p>
        ${r.type==='财报'?'':`<p>${esc(r.note)}</p>`}${dates}${r.type==='公告'?`<p>事项日期 ${r.period}</p>`:''}</li>`;
    }).join('');
    const div = s.dividends.at(-1);
    const latest = rows.find(r=>r.type==='公告');
    return `<h3>公告与股东回报 <small>按公开时间倒序</small></h3>
      ${latest?`<p>${event(latest)} · ${esc(latest.note)}</p>`:''}
      <p>${div ? `${div.period.slice(0,4)} 年末期分红 · ${div.stage}。${div.stage==='终止'?'':`每股含税 ${div.final} 元，中期 ${div.interim??'未核'} 元，全年合计 ${Number.isFinite(div.final+div.interim)?Number((div.final+div.interim).toFixed(8)):'未核'} 元。`}`:'分红未核'}</p>
      <details><summary>查看披露时间线与历次修订（${items?rows.length:'未核'}）</summary>${items?`<ol class="co-time">${items}</ol>`:''}
      <p>同一年度只采用当时可见的最后版本。中期和末期各计一次，实施公告列示的是安排，未核账户入账和持有期税费。</p></details>
      <p class="note">仅列已收录文件。未列的业绩修正、解禁、停复牌、处罚、风险警示和后续执行均未核。</p>`;
  }

  function industry(s) {
    const groups = new Map();
    for (const r of s.rows) {
      if (!r.metrics) continue;
      const name = r.type==='财报' ? '公司经营' : r.title;
      if (!groups.has(name)) groups.set(name,[]);
      groups.get(name).push(r);
    }
    const views = [...groups].map(([name,series])=>{
      const sorted = series.slice().reverse();
      const keys = [...new Set(sorted.flatMap(r=>Object.keys(r.metrics)))];
      return `<h3>${esc(name)}</h3>${table(name,['指标',...sorted.map(r=>r.period)],keys.map(k=>[esc(k),...sorted.map(r=>fmt(r.metrics[k]))]))}
        <details><summary>数据出处 · ${series.length} 期</summary>${sorted.map(r=>`<p>${r.period} · ${source(r)} ${esc(r.note||'')}</p>`).join('')}</details>`;
    });
    const remarks = s.reports.filter(r=>r.operation).reverse();
    return `<h3>行业与经营</h3><p>${esc(remarks[0]?.operation || '经营解读未核。')}</p>
      <details><summary>跟踪经营与外部指标</summary>${views.join('') || '<p>外部指标未核。</p>'}
      ${remarks.slice(1).map(r=>`<p>${quarter(r.period)} · ${esc(r.operation)}</p>`).join('')}
      <p>收入按年初累计，余额取期末。累计期间长短不同，不能按相邻列直接算增速。${s.bank?'同行是单家集团样本，业务结构和风险分类可能不同。':'地区、产品与渠道是同一收入的不同拆法，不相加。'}外部指标与当期订单、盈利的传递时差未核。</p></details>`;
  }

  function priceAt(code,at) {
    if (at.slice(11) < '15:00') return null;
    const date = at.slice(0,10);
    return date===day ? stocks[code]?.close : db.prices[code]?.[date];
  }

  function multiplesHistory(firm,at,bank,price,base) {
    const past = Object.entries(db.prices[desk.code] || {}).filter(([date])=>date<at.slice(0,10)).sort().slice(-120);
    const samples = [];
    for (const [date,close] of past) {
      const view = snapshot(firm,date+'T15:00');
      const denominator = bank ? view.bv : view.eps;
      if (denominator>0) samples.push({date,value:close/denominator});
    }
    if (!samples.length) return '<p class="note">历史可比倍数未核。</p>';
    const sorted = samples.map(r=>r.value).sort((a,b)=>a-b);
    const n = sorted.length;
    const median = (sorted[Math.floor(n/2)]+sorted[Math.floor((n-1)/2)])/2;
    const rank = price>0 && base>0 ? pct(100*sorted.filter(v=>v<=price/base).length/n) : '未核';
    return `<details><summary>历史${bank?'市净率':'滚动市盈率'} · 中位数 ${fmt(median)} 倍，当前分位 ${rank}</summary>
      <p>${samples[0].date} 至 ${samples.at(-1).date}，此前 ${past.length} 个有价日中可比 ${n} 日。逐日按 15:00 可见披露和当日未复权收盘重算，排除分母非正或资料不足的日期。</p>
      <p>分位是历史倍数不高于当前的比例，最多回看 120 个有价日。区间较短，不代表完整周期或合理价格。</p></details>`;
  }

  function valuation(s,firm,at) {
    const {eps,bv,bank,shares,scale,ttm} = s;
    const price = priceAt(desk.code,at);
    const div = s.dividends.at(-1);
    const dividend = div && div.stage!=='终止' ? div.interim+div.final : null;
    const currency = x => x>0 ? fmt(x) : '未核';
    const ratio = x => x>0 && price>0 ? fmt(price/x)+' 倍' : '未核';
    const input = (label,key,value,min,max,step='any') => `<label>${label}<input name="${key}" type="number" min="${min}" max="${max}" step="${step}" required value="${value}" inputmode="${min<0?'text':'decimal'}"></label>`;
    const base = bank ? bv : eps;
    const multiple = bank?'PB':'PE';
    const unit = bank?'普通股每股净资产':'每股盈利';
    const multipleValue = bank?1:16;
    const alt = ttm.core*scale/shares;
    const cheap = firm.kind==='周期制造';
    return `<h3>价格隐含了多高的增长？</h3>
      <div class="metrics">${metric('当日不复权收盘（元）',currency(price))}${metric('市净率 PB',ratio(bv))}
      ${bank?metric('普通股每股净资产（元）',currency(bv)):metric('滚动市盈率 PE',ratio(eps))+metric('扣非滚动 PE',ratio(alt))}
      ${metric('历史全年股息率',Number.isFinite(dividend)&&price>0?pct(dividend/price*100):'未核')}</div>
      <p class="note">${bank?'PB 使用披露的普通股每股净资产。':'滚动 PE 用当时可见股本 × 收盘价 ÷ 近四季归母净利，亏损不列。'}${div?`股息按 ${div.period.slice(0,4)} 年${div.stage}含税计算。`:''}
      ${price>0?'历史价取本机未复权日线，研究当日取主板快照。':'无该日有效收盘价，可填写假设价格。'}${esc(db.error)}</p>
      ${multiplesHistory(firm,at,bank,price,base)}
      <div class="panel pad co-calc"><h3>情景试算 · ${multiple} 法</h3>
      <p>${bank?'净资产增长需考虑留存利润、分红和资本补充；用可持续 ROE 与资本成本核对退出 PB。':cheap?'周期高点的低 PE 可能失真。建议用跨周期正常化每股盈利替换滚动值，结合开工、产能和维持投入复核。':'用销量、产品结构、毛利率和再投资需求检查每股盈利假设。'}</p>
      <div class="fields" id="co-inputs">
      ${input('假设价格（元）','price',price>0?price:'',0.000001,1e7)}
      ${input(unit+'（元）','base',base>0?Number(base.toFixed(6)):'',0.000001,1e7)}
      ${input('持有年数','years',3,1,30,1)}${input('每年增长（%）','growth',bank?5:10,-99,200)}
      ${input('期末 '+multiple+'（倍）','multiple',multipleValue,0.01,1000)}${input('要求年回报（%）','rate',10,0,100)}
      ${input('预留安全边际（%）','margin',20,0,99)}</div>
      <div id="co-output" aria-live="polite"></div>
      <p class="note">${base>0?`默认基数为${bank?'最新披露普通股每股净资产':'近四季归母 ÷ 可见股数'}。`:'基数缺失或非正，无法直接估值。'}修改仅用于假设。不计分红、税费、增发与交易冲击，不预测目标价。同业可比估值未核。</p>
      <details><summary>计算口径</summary><p>期末价＝每股基数 × (1＋增长率)ⁿ × 期末倍数。折现值＝期末价 ÷ (1＋要求回报)ⁿ；预留后价格＝折现值 × (1－预留比例)。实际边际＝1－假设价格 ÷ 折现值，负数表示溢价。反推增长不含额外预留。</p></details></div>`;
  }

  function calculate() {
    const fields = [...root.querySelectorAll('#co-inputs input')];
    const output = root.querySelector('#co-output');
    if (!output) return;
    const invalid = fields.find(el=>!el.validity.valid || !Number.isFinite(el.valueAsNumber));
    if (invalid) {
      output.textContent = `无法估值：请填写${invalid.parentElement.textContent}，范围 ${invalid.min} 到 ${invalid.max}${invalid.step==='1'?'，仅限整数':''}。`;
      return;
    }
    const {price,base,years,growth,multiple,rate,margin} = Object.fromEntries(fields.map(el=>[el.name,el.valueAsNumber]));
    const discount = (1+rate/100)**years;
    const required = price*discount/multiple;
    const implied = ((required/base)**(1/years)-1)*100;
    const end = base*(1+growth/100)**years;
    const present = end*multiple/discount;
    const scenarios = [['增长与倍数双降',-5,.75],['只降倍数',0,.75],['输入值',0,1],['只升倍数',0,1.25],['增长与倍数双升',5,1.25]].map(([label,shift,factor])=>{
      const g = Math.max(-99,growth+shift), m = multiple*factor;
      const terminal = base*(1+g/100)**years*m;
      return [label,pct(g),fmt(m,3),fmt(terminal),pct(((terminal/price)**(1/years)-1)*100),fmt(terminal/discount),fmt(terminal/discount*(1-margin/100))];
    });
    output.innerHTML = `<p>要达到年回报 ${pct(rate)}，期末每股基数需达 <b>${fmt(required,3)} 元</b>，相当于每年增长 <b>${pct(implied)}</b>。</p>
      <div class="metrics">${metric('输入情景折现（元）',fmt(present))}${metric('价格安全边际',pct((1-price/present)*100))}${metric('预留后价格（元）',fmt(present*(1-margin/100)))}</div>
      ${table('增长及倍数敏感性',['情景','年增长','期末倍数','期末价','年化回报','折现值','预留后'],scenarios)}
      <p class="note">倍数变动幅度为 25%，双降、双升另将增速下调、上调 5 个百分点（最低 −99%）。金额单位为元。</p>`;
  }

  const storageKey = code => 'company.v1.' + code;
  function importPanel(local,base,warning) {
    const fields = {...flow,...balance,...ratios};
    return `<details id="co-edit"${warning?' open':''}><summary>补充本机资料 · 已录 ${local?.records.length || 0} 条</summary>
      <p>选择股票后生成模板，在下框粘贴 JSON。按原始金额单位填累计数，缺项删去。原文需为巨潮静态披露、沪深交易所、统计局、央行或金融监管总局的 HTTPS 直链。只校验格式和版本，内容需自行核对。</p>
      <div class="fields"><label>模板类型<select id="co-type">${['财报','公告','行业','分红'].map(t=>`<option>${t}</option>`).join('')}</select></label>
      <label>公司类型<select id="co-kind"${base||local?' disabled':''}>${kinds.map(k=>`<option${(base||local)?.kind===k?' selected':''}>${k}</option>`).join('')}</select></label>
      <label>金额单位<select id="co-unit"${base||local?' disabled':''}>${Object.keys(units).map(k=>`<option${(base||local)?.unit===k?' selected':''}>${k}</option>`).join('')}</select></label></div>
      <div class="actions"><button class="more" type="button" id="co-template">填写模板</button><button class="more" type="button" id="co-copy"${local?'':' disabled'}>查看已录 JSON</button></div>
      <label>当前股票 ${esc(desk.code)} 的追加资料<textarea id="co-json" rows="9" spellcheck="false" placeholder="在此粘贴 JSON，或点击填写模板"></textarea></label>
      <div class="actions"><button class="more pri" type="button" id="co-save">校验并追加</button></div><p role="status" id="co-result">${esc(warning)}</p>
      <p>数据保存在此浏览器。追加时只放新记录；更正同一类型、报告期和标题时递增 version，按新披露日期填完整版本。未知时刻删掉 time，按日终可见。公告事项可在未来生效，股本变动另填 shares（股）与 effective。资料截至研究日，之后发布的暂不展示。</p>
      <details><summary>字段字典与分红阶段</summary>
      <p>period 为报告期末、统计截止日或公告事项日期。published 为原文发布日期，time 为北京时间。data 为本期累计和期末数，prior 为上年同期可比流量，quarter 为单季流量，metrics 为自定义名称带单位的经营指标。财报的每股数据填元，比率填百分数。银行 ROE 与信用成本填年化值。</p>
      <p>分红按年度末归档，interim 填已知中期，final 只填末期，均为元/股（含税）。stage：${stages.join('、')}。实施公告须另填 register、ex、pay（登记、除息、派息日）。</p>
      ${table('财报字段',['键','含义'],Object.entries(fields))}</details></details>`;
  }

  function editor(code,local,base) {
    const $ = id => root.querySelector('#co-'+id);
    const area = $('json');
    const status = $('result');
    $('template').onclick = () => {
      const type = $('type').value;
      const record = {type,period:'YYYY-MM-DD',published:'YYYY-MM-DD',version:1,url:'https://static.cninfo.com.cn/finalpage/YYYY-MM-DD/编号.PDF',ref:'',note:''};
      if (type==='财报') Object.assign(record,{data:{revenue:null,profit:null,core:null,net:null,ocf:null,assets:null,liabilities:null,equity:null,shares:null},prior:{revenue:null,profit:null,core:null,ocf:null},operation:''});
      if (type==='公告') Object.assign(record,{title:'',stage:''});
      if (type==='行业') Object.assign(record,{title:'',metrics:{'指标（单位）':null}});
      if (type==='分红') Object.assign(record,{stage:'预案',interim:null,final:null});
      area.value = JSON.stringify({code,kind:$('kind').value,unit:$('unit').value,records:[record]},null,2);
      status.textContent = '请替换示例，未核字段连同 null 一起删去。';
      area.focus();
    };
    $('copy').onclick = () => { area.value = JSON.stringify(local,null,2); area.select(); };
    $('save').onclick = () => {
      try {
        const incoming = JSON.parse(area.value);
        const existing = local ? validate(local,code,base) : base;
        validate(incoming,code,existing);
        const merged = {code,kind:incoming.kind,unit:incoming.unit,records:[...(local?.records||[]),...incoming.records]};
        if (!desk.save(storageKey(code),merged)) throw Error('未保存，请复制上面的资料留存。');
        render(`已追加 ${incoming.records.length} 条，按选定时间显示。`);
      } catch (err) { status.textContent = err instanceof SyntaxError || err instanceof TypeError ? '请检查 JSON 对象、records 数组、逗号和双引号。' : err.message; }
    };
  }

  let at = day+(desk.feed?.updated ? 'T23:59' : 'T15:00');
  let renderedCode;
  function render(message='') {
    const {code} = desk;
    renderedCode = code;
    const base = db.companies[code];
    const local = desk.read(storageKey(code),null);
    let firm = base;
    let warning = '';
    if (local) {
      try { firm = validate(local,code,base); }
      catch (err) { warning = '已保存的资料未载入：'+err.message; }
    }
    const s = snapshot(firm,at);
    const names = Object.entries(db.companies);
    const controls = `<h2>公司与估值 <small>资料截至 ${at.replace('T',' ')}（北京时间）</small></h2>
      ${names.length?`<div class="actions">${names.map(([c,f])=>`<button class="more${c===code?' pri':''}" type="button" data-company="${c}" aria-pressed="${c===code}"${stocks[c]?'':' disabled'}>${esc(f.name)}</button>`).join('')}</div>`:''}
      <div class="fields"><label>查看日期<input id="co-day" type="date" max="${day}" value="${at.slice(0,10)}"></label>
      <label>信息截止时间<select id="co-time">${[['09:15','盘前 09:15'],['15:00','收盘 15:00'],['23:59','日终 23:59']].map(([v,k])=>`<option value="${v}"${at.slice(11)===v?' selected':''}>${k}</option>`).join('')}</select></label></div>
      <p class="note">公开时刻未核的材料从披露日日终算起。${at.slice(0,10)!==day || at.slice(11)<'15:00'?'上方股票抬头仍是研究日行情，以下按选定时点重算。':''}</p>
      <p id="co-status" role="status">${esc(message)}</p>`;
    const auto = at === day+'T23:59' ? desk.dailyCompany?.(code) : '';
    const covered = Object.keys(desk.feed?.reports || {}).filter(c => stocks[c]);
    const directory = covered.length && at === day+'T23:59' ? `<details><summary>已核财报 · ${covered.length} 家</summary>
      <div class="actions">${covered.map(c=>`<a class="more" href="#company/${c}">${esc(stocks[c].name)}</a>`).join('')}</div></details>` : '';
    root.innerHTML = controls + directory + (auto || '') + (s.history.length ? financials(s,firm)+timeline(s,at)+industry(s)+valuation(s,firm,at) :
      auto ? '<p class="note">尚无可逐期重放的完整三张表。</p>' : '<div class="panel pad"><h3>这一时点的公司资料未核</h3><p>暂无可见的财报、公告或行业材料，无法估值。可切换到已收录公司，或在下方补充本机资料。</p></div>') +
      importPanel(warning?null:local,base,warning);
    for (const button of root.querySelectorAll('[data-company]')) button.onclick = () => desk.go('company',button.dataset.company);
    const dateField = root.querySelector('#co-day');
    const clock = root.querySelector('#co-time');
    dateField.onchange = clock.onchange = e => {
      if (!dateOK(dateField.value) || dateField.value>day) {
        dateField.value = at.slice(0,10);
        root.querySelector('#co-status').textContent = '日期不能空白或晚于 '+day;
        return;
      }
      at = dateField.value+'T'+clock.value;
      render();
      root.querySelector('#'+e.target.id).focus({preventScroll:true});
    };
    if (s.history.length) {
      root.querySelector('#co-inputs').oninput = calculate;
      calculate();
    }
    editor(code,warning?null:local,base);
    if (warning) root.querySelector('#co-save').disabled = true;
  }
  document.addEventListener('desk:stock',()=>{ if (!root.hidden) render(); });
  document.addEventListener('desk:view',e=>{ if (e.detail==='company' && renderedCode!==desk.code) render(); });
  if (!root.hidden) render();
})();
