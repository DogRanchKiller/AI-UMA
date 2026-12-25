// 研究页只读账本。金额内部按分计算，已成交部分只由账本入账。
(() => {
  'use strict';
  const D = window.desk ||= {};
  const cents = v => /^\d+(\.\d{1,2})?$/.test(String(v)) && +v <= 1e10 ? Math.round(v * 100) : null;
  const stock = s => /^\d{6}$/.test(s) ? (s.startsWith('6') ? 'sh' : 'sz') + s : s;
  const mainBoard = /^(sh60[0135]|sz00[0-3])\d{3}$/;
  const stages = ['未知','已挂单','未成交','部分成交','撤单中','已撤','全部成交','失败','正式预留','准备中'];
  D.orderStages = stages;
  // 只给表单提供可追溯的价格。持仓按余股关联版本，买单只用同日同股的条件。
  D.scoutDefaults = (book, saved, scan, now) => {
    const held = new Map(), orders = new Map(), out = {held,orders};
    if (!book?.account) return out;
    const day = book.last.date, today = new Date(now+8*3600000).toISOString().slice(0,10);
    const validDate = v => typeof v==='string' && /^\d{4}-\d\d-\d\d$/.test(v) && Number.isFinite(Date.parse(v)) && new Date(v).toISOString().startsWith(v);
    const byId = new Map(), latest = new Map();
    if (!Array.isArray(saved)) return {...out,issue:'研究记录无法读取，价格待核'};
    for (const p of saved) {
      if (!p || typeof p.id!=='string' || !p.id || byId.has(p.id) || typeof p.method!=='string' || !p.method ||
          typeof p.code!=='string' || !mainBoard.test(p.code) || !validDate(p.day) || !validDate(p.asof) || !validDate(p.due) || p.day>p.asof)
        return {...out,issue:'研究记录格式或编号冲突，价格待核'};
      byId.set(p.id,p);
      if (p.asof<=day && p.asof<=today) latest.set(p.code+p.method,p);
    }
    const active = p => p && latest.get(p.code+p.method)===p && !p.imported && p.due>day && p.due>today &&
      ['观察中','未触发','条件成立','持有中','待减仓'].includes(p.state) && (!p.at || Date.parse(p.at)<=now);
    const sameDay = new Map();
    for (const p of latest.values()) {
      if (!active(p) || p.asof!==day) continue;
      const price = Number.isFinite(p.entry) ? cents(p.entry) : null, stop = Number.isFinite(p.exit) ? cents(p.exit) : null;
      if (!price && !stop) continue;
      const terms = price && stop && stop>=price ? {issue:'研究失效价不低于计划价'} : {price,stop,source:'同日研究记录'};
      const old = sameDay.get(p.code);
      sameDay.set(p.code,old && (old.price!==price || old.stop!==stop) ? {issue:'多份研究条件不一致'} : terms);
    }
    for (const lot of book.open) {
      const {code,plan,mark} = lot, p = byId.get(plan);
      const linked = active(p) && p.code===code && p.asof<=lot.date && Number.isFinite(p.exit) && (!lot.method || lot.method===p.method);
      const stop = plan ? linked && cents(p.exit) : sameDay.get(code)?.stop;
      const old = held.get(code);
      if (!stop || (old && old.stop!==stop)) {
        held.set(code,{issue:old ? '各批次缺价或保护价不一致' : plan ? '关联研究版本或失效价待核' : sameDay.get(code)?.issue});
      } else if (!(mark>stop)) held.set(code,{issue:mark ? '估值已触及研究失效价' : '持仓估值待核'});
      else held.set(code,{stop,source:plan ? '持仓关联研究的失效价' : '同日研究的失效价'});
    }
    if (day===today) for (const [code,t] of sameDay) orders.set(code,t);
    const e = scan.eligibility;
    if (scan.mode==='seal' && !scan.invalid && !scan.changed.length && !e.reasons.length && e.accountDay===day && day===today &&
        Date.parse(e.checked)<=now && now<Date.parse(e.refresh)) {
      for (const [code,p] of Object.entries(e.plans)) {
        if (p.reasons.length || !scan.states[code]?.ready || !(now<Date.parse(p.until)) || !scan.candidates.some(c=>c.code===code) ||
            !Number.isSafeInteger(p.price) || !Number.isSafeInteger(p.stop) || !(p.price>p.stop && p.stop>0)) continue;
        const t = orders.get(code);
        if (!t) orders.set(code,{price:p.price,stop:p.stop,source:'本批有效市场计划'});
        else if ((t.price && t.price!==p.price) || (t.stop && t.stop!==p.stop)) orders.set(code,{issue:'研究与市场计划价格不一致'});
      }
    }
    return out;
  };

  D.scoutAccount = (book, input, firstDay) => {
    const reasons = [], lines = [], risk = new Map(), occupied = new Set(), held = new Map();
    const out = {reasons,lines,risk,occupied,held,free:null,used:null,limits:[],reserved:0,orders:0};
    if (!book?.account) {
      reasons.push(book ? '未读取到已入金记录' : '账本无法核算');
      return out;
    }
    const {last,history,open,account} = book;
    if (history.some(h=>h.drawdown != null && h.drawdown <= -.07 + 1e-12)) reasons.push('曾触及 7% 暂停线，暂停常规新开仓和加仓，恢复须本人确认');
    if (history[0].date < firstDay || last.drawdown == null || !(last.equity > 0)) reasons.push('净值或历史回撤待核');
    if (book.checks.some(c=>c.money || c.qty)) reasons.push('账本与对账记录不符');
    if (input.later) reasons.push('账本已有后续流水，请按最新状态复核');
    if (input.markConflict) reasons.push('持仓行情缺失或与账本收盘记录冲突');
    if (!input.confirmed) reasons.push('请核对持仓、预留和委托');
    const addRisk = (code,n) => risk.set(code,(risk.get(code) || 0) + n);
    for (const lot of open) {
      const p = held.get(lot.code) || {qty:0,today:0,mark:lot.mark,cost:0};
      p.qty += lot.qty;
      p.cost += lot.qty*lot.price + lot.fee;
      if (lot.date === last.date) p.today += lot.qty;
      held.set(lot.code,p);
    }
    let riskKnown = true, cashKnown = true;
    for (const [code,p] of held) {
      const stop = cents(input.stops[code]);
      p.pending = account.pending[code] || 0;
      p.sellable = p.qty - p.today - p.pending;
      if (p.pending) occupied.add(code);
      if (!stop || !(stop < p.mark)) {
        reasons.push(`${code} 收盘或保护价待核`);
        riskKnown = false;
        if (p.mark>0) p.scenarios = [7,10].map(pct=>{
          const price = Math.max(1,Math.round(p.cost*(100-pct)/(100*p.qty)));
          const loss = price<p.mark ? (p.mark-price)*p.qty + tradeFee(price*p.qty,true) : null;
          return {pct,price,loss};
        });
      } else {
        p.stop = stop;
        p.loss = (p.mark-stop)*p.qty + tradeFee(stop*p.qty,true);
        addRisk(code,p.loss);
      }
    }
    const filled = new Map();
    for (const [i,row] of input.orders.entries()) {
      const {stage} = row, code = stock(row.code.trim().toLowerCase());
      const qty = Number(row.qty), done = Number(row.filled), left = qty-done;
      const label = `第 ${i+1} 项`;
      if (!stages.includes(stage) || !mainBoard.test(code) ||
          !/^\d+$/.test(row.qty) || qty<=0 || qty%100 || !/^\d+$/.test(row.filled) || left<0 ||
          (['未成交','失败','正式预留','准备中','已挂单'].includes(stage) && done) ||
          (stage==='全部成交' ? left!==0 : !left) || (stage==='部分成交' && !done)) {
        reasons.push(`${label} 代码、状态或股数不符`);
        cashKnown = riskKnown = false;
        continue;
      }
      if (done) filled.set(code,(filled.get(code)||0)+done);
      if (['已撤','失败','全部成交','准备中'].includes(stage)) {
        lines.push({code,stage,done,left:0,cash:0,loss:0});
        continue;
      }
      const price = cents(row.price), stop = cents(row.stop);
      occupied.add(code);
      if (!price || !Number.isSafeInteger(price*left)) {
        reasons.push(`${label} 缺有效占用上限`);
        cashKnown = riskKnown = false;
        continue;
      }
      const cash = price*left + tradeFee(price*left);
      if (stage==='正式预留') out.reserved += cash;
      else out.orders += cash;
      const loss = stop && stop<price ? cash-stop*left+tradeFee(stop*left,true) : null;
      if (loss == null) {
        reasons.push(`${label} 风险距离待核`);
        riskKnown = false;
      } else addRisk(code,loss);
      lines.push({code,stage,done,left,cash,loss,price});
    }
    for (const [code,n] of filled) {
      if (n > (held.get(code)?.today || 0)) {
        reasons.push(`${code} 已成交数量未在当日账本核实`);
        cashKnown = riskKnown = false;
      }
    }
    out.cashKnown = cashKnown;
    if (cashKnown && input.confirmed) {
      out.free = last.cash - out.orders - out.reserved;
      if (out.free < 0) reasons.push('委托和预留超过账面现金');
    }
    if (riskKnown && input.confirmed) out.used = [...risk.values()].reduce((a,b)=>a+b,0);
    const bands = [[50,150],[150,300],[200,500]];
    const rates = input.rates.map(cents);
    if (rates.length!==3 || bands.some(([lo,hi],i)=>!(rates[i]>=lo && rates[i]<=hi))) reasons.push('三层风险预算超出已确认范围');
    else if (last.equity>0) out.limits = rates.map(bp=>Math.floor(last.equity*bp/10000));
    if (out.used != null && out.used >= out.limits[2]) reasons.push('组合风险预算已用尽');
    return out;
  };

  // T+1 使当日买入批次完整保留在 open。委托的已入账股数只作核对，不再加进成交。
  D.scoutExecution = (scan, book, account, input) => {
    if (!book?.account) return ['未读取到已入金的本人真实账本，无法核对成交。'];
    if (!input.confirmed) return ['本人尚未核实该日账本、委托和预留，成交待核。'];
    if (input.later || input.markConflict || book.checks.some(c=>c.money || c.qty))
      return ['存在后续流水、估值冲突或对账差异，请先核实账本。'];
    if (scan.mode!=='seal') return ['历史重演或程序初筛仅供回看，不认定为本人按计划成交。'];
    const {accountDay,plans,reasons} = scan.eligibility;
    if (!Object.keys(plans).length) return ['没有可核的原计划，不能按候选、持仓或委托推断成交。'];
    if (scan.invalid || scan.changed.length || reasons.length || accountDay!==book.last.date)
      return ['封存资料、计划或交易日与账本的对应关系待核，暂不匹配成交。'];

    const yuan = n => (Math.round(n)/100).toFixed(2)+' 元';
    const diff = n => n===0 ? '持平' : (n>0?'多付 ':'少付 ')+yuan(Math.abs(n));
    const result = [`${accountDay} 仅按同日同股对照本批市场计划。缺少成交时刻和共同委托编号，无法确认归属及成交时计划是否有效。一手 100 股仅供试算。`];
    const buys = book.open.filter(l=>l.date===accountDay);
    const complete = account.lines.length===input.orders.length;
    if (!complete) result.push('有委托未通过核对，剩余占用和风险合计待核。');
    const codes = new Set([...Object.keys(plans),...buys.map(l=>l.code),...account.lines.map(l=>l.code)]);
    for (const code of codes) {
      const p = plans[code], lots = buys.filter(l=>l.code===code), orders = account.lines.filter(l=>l.code===code);
      const comparable = p && !p.reasons.length && scan.states[code]?.ready;
      const parts = [!p ? '未匹配到同股计划' : !comparable ? '计划或逐股复核未通过，偏差待核' : `本批计划价 ${yuan(p.price)}，保护价 ${yuan(p.stop)}`];
      let qty = 0, gross = 0, fee = 0;
      for (const l of lots) {
        qty += l.qty;
        gross += l.price*l.qty;
        fee += l.fee;
        const ref = cents(l.ref);
        const original = ref ? `，较账本原计划价 ${yuan(ref)} ${diff((l.price-ref)*l.qty)}` : '';
        const above = comparable && l.price>p.price ? `，每股超出本批计划价 ${yuan(l.price-p.price)}` : '';
        parts.push(`第 ${l.i+1} 条买入 ${l.qty} 股 × ${yuan(l.price)}，税费 ${yuan(l.fee)}${original}${above}`);
      }
      if (qty) {
        parts.push(`${lots.length} 笔共 ${qty} 股，成交均价 ${yuan(gross/qty)}，税费合计 ${yuan(fee)}，含费支出 ${yuan(gross+fee)}`);
        if (comparable) {
          parts.push(`同股数较本批计划价${diff(gross-p.price*qty)}，价差不含税费`);
          if (qty>100) parts.push(`超出计划一手试算 ${qty-100} 股`);
          if (lots.some(l=>l.price<=p.stop)) parts.push('有买入价已触及或低于计划保护价');
        }
      } else parts.push('当日无买入成交反馈，不能推定未成交');

      const held = account.held.get(code);
      if (held) parts.push(`现持 ${held.qty} 股，其中当日买入 ${held.today} 股受 T+1 限制，待卖 ${held.pending} 股仍在仓，可卖 ${held.sellable} 股`);
      const done = orders.reduce((n,l)=>n+l.done,0);
      if (done>qty) parts.push(`委托填报已成交 ${done} 股超过账本，核对是否重复填报或漏记`);
      else if (done<qty) parts.push(`有 ${qty-done} 股买入未与填报的已成交量对应`);
      for (const l of orders) {
        if (!l.left) continue;
        const label = l.stage==='正式预留' ? '正式预留，未计入成交' : `${l.stage}，剩余买单`;
        parts.push(`${label} ${l.left} 股，含费占用 ${yuan(l.cash)}`);
      }
      const order = orders.find(l=>l.done && l.left);
      if (order) {
        const remaining = order.price*order.left;
        const totalFee = tradeFee(gross+remaining);
        if (complete && order.stage==='部分成交' && order.done===done && done===qty &&
            lots.every(l=>l.price<=order.price) && Number.isSafeInteger(gross+remaining) && fee<=totalFee) {
          const same = remaining+(totalFee-fee), gap = same-order.cash;
          const delta = gap===0 ? '与保守预留相同' : `比保守预留${gap<0?'低':'高'} ${yuan(Math.abs(gap))}`;
          parts.push(`若当日买入均属这笔委托、余单按上限全成，且券商按整单只计一次最低佣金，整单估费 ${yuan(totalFee)}，扣除已付 ${yuan(fee)}，余单含费试算 ${yuan(same)}，${delta}`);
          parts.push(`账本缺少委托编号，无法确认同单或实际差额。预算仍按余单单独计费，保守预留 ${yuan(order.cash)}，不释放现金或风险额度`);
        } else {
          parts.push('请核对委托状态、同单归属、成交量价和已付费用。暂不合并最低佣金，预算沿用余单单独计费');
        }
      }
      if (held || orders.some(l=>l.left)) {
        const risk = account.risk.get(code);
        const stop = cents(input.stops[code]);
        const known = complete && done<=qty && (!held || (stop && stop<held.mark)) && orders.every(l=>l.loss!=null);
        parts.push(known ? `持仓、余单和预留已占风险合计 ${yuan(risk)}` : '风险合计待核');
      }
      result.push(`${code}　${parts.join('。')}。`);
    }
    if (book.last.sold) result.push('当日卖出单独记账，不抵扣买入股数或匹配买入计划。');
    return result;
  };

  // 市值冲击从当时估值起算。卖单未成仍在仓，预留没有买单，余单另作全成假设。
  D.scoutStress = (account, personal) => {
    if (account.free == null || account.free < 0) return null;
    let value = 0, today = 0, pending = 0, buys = 0;
    for (const p of account.held.values()) {
      if (!(p.mark > 0)) return null;
      value += p.qty*p.mark;
      today += p.today*p.mark;
      pending += p.pending*p.mark;
    }
    for (const l of account.lines) {
      if (l.left && l.stage !== '正式预留') buys += l.left*l.price;
    }
    const lot = personal ? personal.price*100 : 0;
    if (!value && !buys && !lot) return null;
    const scenarios = [3,5,7,10].map(pct=>{
      const drop = n => Math.round(n*pct/100);
      return {pct, held:drop(value), filled:drop(value+buys), added:drop(value+buys+lot)};
    });
    return {value,today,pending,buys,lot,scenarios};
  };

  D.rankDifference = (rows, index) => {
    const other = rows[index ? index-1 : 1];
    if (!other) return '仅这一只进入观察名单';
    const row = rows[index], against = `与${other.name}相比，`;
    for (const [k,label] of [['pass_n','满足条件'],['risk_n','风险标记'],['none_n','缺资料']]) {
      if (row[k]!==other[k]) return `${against}${label} ${row[k]} 项，对方 ${other[k]} 项`;
    }
    for (const [k,label,fmt] of [['net_ratio','净额占成交额',n=>(n*100).toFixed(2)+'%'],['seal_fund','封单',n=>(n/10000).toFixed(2)+' 万元']]) {
      if ((row[k]??null)===(other[k]??null)) continue;
      const show = v=>v==null?'待核':fmt(v);
      return `${against}${label} ${show(row[k])}，对方 ${show(other[k])}`;
    }
    return '各项相同，按代码排列，无实质先后';
  };

  D.scoutMarket = (scan, now) => {
    const {plans,reasons,refresh,checked} = scan.eligibility;
    const marketReasons = [...reasons];
    if (scan.mode!=='seal' && !marketReasons.length) marketReasons.push(scan.mode==='replay'?'历史重演只供回看':'缺事前封存');
    if (Object.keys(plans).length && !(Date.parse(checked)<=now && now<Date.parse(refresh))) marketReasons.push('分钟行情过时或时间不符，请重新生成研究页');
    if (scan.invalid || scan.changed.length) marketReasons.push('原件或回执待核');
    const rows = [];
    for (const [code,p] of Object.entries(plans)) {
      const candidate = scan.candidates.find(c=>c.code===code);
      if (!candidate) continue;
      const market = [...p.reasons], end = Date.parse(p.until);
      if (!scan.states[code]?.ready) market.push('缺有效个股研究或独立复核');
      if (!(end>now)) market.push('计划已过时或期限待核');
      rows.push({...p,code,name:candidate.name,industry:candidate.industry,market,end});
    }
    rows.sort((a,b)=>a.rank-b.rank);
    const pool = marketReasons.length ? [] : rows.filter(r=>!r.market.length);
    return {marketReasons,rows,pool};
  };

  D.scoutChoices = (scan, account, input, hidden, now) => {
    const {marketReasons,rows,pool} = D.scoutMarket(scan,now), personalReasons = [...account.reasons];
    if (!input.available) personalReasons.push('操作时间待核');
    if (input.available==='busy') personalReasons.push('暂无法操作');
    if (input.hiddenUnknown) personalReasons.push('屏蔽记录待核');
    const delay = Number(input.delay);
    const delayKnown = Number.isSafeInteger(delay) && delay>=0 && input.delay!=='';
    if (!delayKnown) personalReasons.push('操作延迟待核');
    for (const p of rows) {
      const {code,end} = p, personal = [];
      const blocked = hidden.has(code) || hidden.has('行业/'+p.industry);
      const startBefore = delayKnown ? end-delay*60000 : null;
      if (blocked) personal.push('本人已屏蔽');
      if (account.occupied.has(code)) personal.push('已有委托或预留，先核实剩余安排');
      if (account.held.has(code) && !p.add) personal.push('加仓尚未单独复核');
      if (p.monitor && input.available!=='watch') personal.push('需要持续盯盘');
      if (!(delayKnown && p.minutes>=delay && now<startBefore)) personal.push('操作窗口不足或待核');
      const gross = p.price*100, exit = p.stop*100;
      const fee = Math.max(p.fee,tradeFee(gross)+tradeFee(exit,true));
      const cash = gross+fee, loss = cash-exit;
      const used = [loss,loss+(account.risk.get(code)||0),loss+account.used];
      const extra = [];
      if (account.free!=null && cash>account.free) personal.push('可用现金不足一手');
      if (account.used!=null) account.limits.forEach((cap,i)=>{
        extra.push(Math.max(0,used[i]-cap));
        if (used[i]>cap) personal.push(['单笔','单股累计','组合'][i]+'超预算');
      });
      Object.assign(p,{personal,cash,loss,extra,blocked,startBefore});
    }
    const suitable = personalReasons.length ? [] : pool.filter(r=>!r.personal.length);
    return {market:pool[0],personal:suitable[0],rows,marketReasons,personalReasons};
  };
})();
