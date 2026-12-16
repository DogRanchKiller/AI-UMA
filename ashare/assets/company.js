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
    const dividend = div?.stage==='实施公告' && div.pay<=at.slice(0,10) ? div.interim+div.final : null;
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
      <p class="note">${bank?'PB 使用披露的普通股每股净资产。':'滚动 PE 用当时可见股本 × 收盘价 ÷ 近四季归母净利，亏损不列。'}${div?`${div.period.slice(0,4)} 年分红处于${div.stage}阶段，全年股息率仅采用已到派息安排日的实施公告，按税前计算。`:''}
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

  // 历史摘要按披露时点去重，同日年报与一季报各自保留。现金流比率只有小样本。
  function archive(code,at) {
    const date = at.slice(0,10), afterClose = at.slice(11)>='15:00';
    const reports = new Map();
    for (const [period,published,net,roe,eps,gross,margin,revenue,cfo,debt] of db.quality?.rows[code] || []) {
      if (published+'T23:59'>at || reports.get(period)?.published>published) continue;
      reports.set(period,{period,published,net,roe,eps,gross,margin,revenue,cfo,debt});
    }
    const rows = [...reports.values()].sort(byPeriod).reverse();
    const latest = rows[0];
    const prior = latest && reports.get((Number(latest.period.slice(0,4))-1)+latest.period.slice(4));
    const cash = (db.cash?.rows[code] || []).filter(([d])=>d+'T15:00'<=at);
    const since = new Date(Date.parse(date)-365*86400000).toISOString().slice(0,10);
    const paid = cash.filter(([d])=>d>since);
    const sum = paid.length ? paid.reduce((s,r)=>s+r[1],0) : null;
    const dates = desk.bookDates || [], cents = stocks[code].rawCents || [];
    const price = afterClose ? (date===day ? stocks[code]?.close : cents[dates.indexOf(date)]/100) : null;
    const samples = [];
    // 回放旧收盘时逐日重新挑选当时可见版本，不能用最新 EPS 回填。
    const versions = (db.quality?.rows[code] || []).filter(r=>r[1]<date).sort((a,b)=>a[1].localeCompare(b[1]) || a[0].localeCompare(b[0]));
    let pos=0, active;
    const end = dates.findIndex(d=>d>=date);
    for (let i=Math.max(0,end-250);i<dates.length && dates[i]<date;i++) {
      while (pos<versions.length && versions[pos][1]<dates[i]) {
        const r = versions[pos++];
        if (!active || r[0]>=active[0]) active=r;
      }
      if (cents[i]>0 && active?.[4]>0) samples.push([dates[i],cents[i]/100/active[4]]);
    }
    const pe = price>0 && latest?.eps>0 ? price/latest.eps : null;
    const rank = pe && samples.length ? samples.filter(r=>r[1]<=pe).length*100/samples.length : null;
    return {rows,latest,prior,price,cash,sum,pe,rank,samples,yoy:change(latest?.net,prior?.net)};
  }

  const supplyRisk = /解禁|解除限售|限售股|上市流通|减持/;
  let coverageAt, coverageHtml;
  function coverage(at) {
    if (at===coverageAt) return coverageHtml;
    const codes=Object.keys(stocks), links=[];
    let multi=0, growth=0, ranked=0, paid=0, checked=0;
    for (const code of codes) {
      const a=archive(code,at);
      if (a.rows.length>=2) multi++;
      if (a.yoy!=null) growth++;
      if (a.rank!=null) ranked++;
      if (a.sum!=null) paid++;
      const news=desk.feed?.news?.[code];
      if (!news) continue;
      if (at===day+'T23:59') checked++;
      const titles=news.rows.filter(r=>r.day+'T23:59'<=at && supplyRisk.test(r.title));
      if (titles.length) links.push(`<a class="more" href="#company/${code}">${esc(stocks[code].name)} · ${titles.length} 条</a>`);
    }
    coverageAt=at;
    coverageHtml=`<details id="co-coverage"><summary>主板资料覆盖 · ${links.length?`${links.length} 家涉及限售或减持标题`:'限售与减持待核'}</summary>
      <p>研究日 ${codes.length} 家中，所选时点有多期摘要 ${db.quality?multi:'未核'} 家，净利润同比可算 ${db.quality?growth:'未核'} 家，PE 分位可算 ${desk.bookDates?.length && db.quality && at.slice(11)>='15:00'?ranked:'未核'} 家，近一年观察到除息 ${db.cash?paid:'未核'} 家。</p>
      <p>${checked?`近七日公告已查 ${checked} 家。`:'完整公告范围未核。'}仅列标题线索，含计划、进展和终止，点公司查看事件日历。</p><div class="actions">${links.join('')}</div></details>`;
    return coverageHtml;
  }

  function etfs(at) {
    const funds = desk.allocation?.funds || [];
    if (funds.length!==2) return '<p>ETF 同期行情未核。</p>';
    const other = new Map(funds[1].rows.map(([d,p])=>[d,p]));
    const pairs = funds[0].rows.filter(([d,p])=>d+'T15:00'<=at && p>0 && other.get(d)>0).slice(-61);
    if (pairs.length<2) return '<p>ETF 同期价格样本不足。</p>';
    const first=pairs[0][0], last=pairs.at(-1)[0];
    const ratios=pairs.map(([d,p])=>[p/pairs[0][1],other.get(d)/other.get(first)]);
    const labels = [...funds.map(f=>esc(f.name)),'各半持有'];
    const results = labels.map((label,i)=>{
      let peak=1, low=0, value;
      for (const pair of ratios) {
        value=i===2?(pair[0]+pair[1])/2:pair[i];
        peak=Math.max(peak,value);
        low=Math.min(low,value/peak-1);
      }
      return [label,pct((value-1)*100),pct(low*100)];
    });
    return table('ETF 同期价格对照',['ETF 配置','价格变化','最大回撤'],results)+
      `<p class="note">${first} 至 ${last}，${pairs.length} 个共同收盘。各半按期初等金额持有，不调仓。只比较价格，未计分红、费用和整手限制。${at===day+'T23:59'?'<a class="more" href="#allocation">试算定投与再平衡</a>':''}</p>`;
  }

  function calendar(s,at,code) {
    const date=at.slice(0,10), upcoming=[], history=[];
    for (const r of s.rows) {
      if (!['公告','分红'].includes(r.type)) continue;
      const title = r.title || r.period.slice(0,4)+' 年末期分红';
      history.push([r.published,`${esc(title)} · ${esc(r.stage)} · ${link(r.url,'原文')}`]);
      if (r.stage==='实施公告' && r.register) {
        for (const [k,label] of [['register','登记'],['ex','除息'],['pay','派息']]) {
          if (r[k]>=date) upcoming.push([r[k],`${esc(title)} · ${label}安排`]);
        }
      } else if (r.type==='公告' && r.period>=date && supplyRisk.test(title) && !/终止|取消|未通过/.test(r.stage)) {
        upcoming.push([r.period,`${esc(title)} · ${esc(r.stage)}，执行待核`]);
      }
    }
    const news=desk.feed?.news?.[code];
    const risks=[];
    for (const r of news?.rows || []) {
      if (r.day+'T23:59'>at || !(supplyRisk.test(r.title) || /分红|分派|业绩预告|停牌|复牌|风险警示|处罚|立案|担保/.test(r.title))) continue;
      const stage=/终止|取消|未通过/.test(r.title)?'终止或取消':/完成|届满|结果/.test(r.title)?'结果披露':
        /实施公告/.test(r.title)?'实施安排':/预披露|预案|拟|草案/.test(r.title)?'计划披露':'进度待核';
      risks.push([r.day,`${stage} · <a target="_blank" rel="noopener noreferrer" href="${esc(r.url)}">${esc(r.title)}</a>`]);
    }
    const list = items => items.map(([d,text])=>`<li><b>${d}</b><span>${text}</span></li>`).join('');
    upcoming.sort((a,b)=>a[0].localeCompare(b[0]));
    const checked = at===day+'T23:59' && news;
    const brief = upcoming.length ? `${upcoming[0][0]} 起有 ${upcoming.length} 项安排` : risks.length ? `${risks.length} 条公告线索` : '后续安排待核';
    return `<details id="co-calendar"><summary>事件日历 · ${brief}</summary>
      <ol class="co-time">${list(upcoming)}</ol><p>只列已披露的今日及后续安排，实际执行和到账待核。</p>
      <h3>解禁、减持与其他风险</h3><p class="note">${checked?`${esc(news.source)}，${esc(desk.feed.start)} 至 ${day}。`:'所选时点的完整公告清单未核。'}仅按已收录标题识别，日期为披露日，数量、执行日与完成情况须查原文。</p>
      ${risks.length?`<ol class="co-time">${list(risks.sort().reverse())}</ol>`:'<p>解禁、减持等事项未核。</p>'}
      ${history.length?`<h3>已知事项的最近披露</h3><ol class="co-time">${list(history.sort().reverse())}</ol>`:''}</details>`;
  }

  function longTerm(s,at,code) {
    const a=archive(code,at), r=a.latest;
    const ratio = v=>pct(v==null?null:v*100);
    const yi = v=>fmt(v==null?null:v/1e8);
    const years=a.rows.filter(v=>v.period.endsWith('12-31') && v.net!=null).slice(0,5);
    const profits=years.map(v=>v.net);
    const cycle=years.length>=3?`${years.at(-1).period.slice(0,4)}–${years[0].period.slice(0,4)} 年的 ${years.length} 份年报，净利润从最低 ${yi(Math.min(...profits))} 亿到最高 ${yi(Math.max(...profits))} 亿，亏损 ${profits.filter(v=>v<0).length} 期。`:'不足三份有效年报，盈利区间未核。';
    const count=a.samples.length;
    const value=count?`${a.samples[0][0]} 至 ${a.samples.at(-1)[0]} 共 ${count} 个可比收盘。`:'无可比历史收盘。';
    const end=db.cash?.end && db.cash.end<at.slice(0,10)?db.cash.end:at.slice(0,10);
    const cashNote=db.cash?`通达信权息档截至 ${end}，仅合计近 365 日观察到的税前除息，可能漏项。`:'权息档未核。';
    return `<div class="panel pad" id="co-long"><h3>长期观察 · ${esc(stocks[code].name)}<small>${r?`${quarter(r.period)} · ${r.published} 披露`:'历史财报未核'}</small></h3>
      <div class="metrics">${metric('净利润同比',pct(a.yoy))}${metric('累计 ROE',ratio(r?.roe))}${metric('滚动 PE 分位',pct(a.rank))}${metric('近一年除息（元/股）',fmt(a.sum,4))}</div>
      <p class="note">${cashNote}</p>
      ${calendar(s,at,code)}
      <details><summary>逐期财报与经营质量 · ${a.rows.length?`${a.rows.length} 期`:'未核'}</summary>
      ${r?table('历史财报摘要',['报告期','披露日','净利润（亿）','累计 ROE','毛利率','净利率','主营收入（亿）','经营现金 / 净利','负债率','滚动 EPS'],a.rows.map(v=>[quarter(v.period),v.published,yi(v.net),ratio(v.roe),ratio(v.gross),ratio(v.margin),yi(v.revenue),ratio(v.cfo),ratio(v.debt),fmt(v.eps,4)])):'<p>未取得该时点可见的历史摘要。</p>'}
      <p>来自 BaoStock 历史快照，可能含事后修订。按披露日日终可见，年内累计未年化。净利润与下方归母口径有别，现金流和负债仅有少量样本。</p></details>
      <details><summary>价值、成长、红利、周期与 ETF 对照</summary>
      <p><b>价值</b>　滚动 PE ${fmt(a.pe)} 倍。${value}分位为此前有效倍数不高于当前的比例。历史用当日收盘前已披露的正滚动 EPS 和未复权收盘，最多 250 个市场日。股本变动会影响比较，银行另查普通股 PB。</p>
      <p><b>成长</b>　净利润 ${yi(r?.net)} 亿，上年同期 ${yi(a.prior?.net)} 亿。主营收入同比 ${pct(change(r?.revenue,a.prior?.revenue))}，比较基数非正留缺。</p>
      <p><b>红利</b>　近一年已观察除息 / 收盘价 ${pct(a.price>0 && a.sum!=null?a.sum/a.price*100:null)}。除息与派息分开，预案不计入，送转可能改变每股口径。</p>
      ${a.cash.length?table('历史除息',['除息日','每股税前现金（元）'],a.cash.slice().reverse().map(([d,v])=>[d,fmt(v,5)])):''}
      <p><b>周期</b>　${cycle}盈利高点可能压低 PE，区间未必覆盖完整周期。</p>${etfs(at)}</details></div>`;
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
  let loading;
  async function render(message='') {
    if (db.packedQuality) {
      if (loading) return;
      loading = true;
      root.innerHTML = '<p role="status">正在展开多期财报…</p>';
      try {
        const bytes = Uint8Array.fromBase64 ? Uint8Array.fromBase64(db.packedQuality) :
          Uint8Array.from(atob(db.packedQuality), c => c.charCodeAt(0));
        const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
        db.quality = await new Response(stream).json();
        delete db.packedQuality;
      } catch {
        root.innerHTML = '<p role="alert">无法展开多期财报，请用支持 gzip 解压的浏览器重开本页。</p><button type="button" class="more">重试</button>';
        root.querySelector('button').onclick = () => render();
        return;
      } finally { loading = false; }
      if (root.hidden) return;
    }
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
    root.innerHTML = controls + longTerm(s,at,code) + coverage(at) + directory + (auto || '') + (s.history.length ? financials(s,firm)+timeline(s,at)+industry(s)+valuation(s,firm,at) :
      auto || db.quality?.rows[code]?.some(r=>r[1]+'T23:59'<=at) ? '<p class="note">尚无可逐期重放的完整三张表。</p>' : '<div class="panel pad"><h3>这一时点的公司资料未核</h3><p>暂无可见的三表详录，可切换到已收录公司，或在下方补充本机资料。</p></div>') +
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
