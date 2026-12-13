(() => {
  'use strict';
  const root = document.getElementById('study');
  const d = window.desk;
  if (!root || !d) return;
  const {esc, methods, day, stocks, dates = [], study = {}} = d;
  const rules = [
    '当日收盘涨停，前一市场日未涨停。只检验首板次日接力。',
    '复权收盘严格超过此前 60 个市场日最高收盘，不含当天。',
    '昨收低于当时的 20 日均价减两倍总体标准差，今天收涨、重回下轨且仍低于均价。均价和下轨各含当日。'
  ];
  const inputs = [
    '次日开价、能否成交、同梯队延续和放弃条件',
    '突破位、回踩结果、相对行业的强弱和失效位',
    '原区间、回归目标、止跌证据和改变均值的新消息',
    '公告原文、首次公开时间、事前预期和里程碑兑现情况',
    '当时已披露的财报、收入与利润率、现金转化和每股增长',
    '可见报表、正常化盈利、负债和保守估值变化',
    '实际派现、除息与到账、现金覆盖、同口径含息基准',
    '相同出入金、目标与实际权重、再平衡费和全收益基准'
  ];
  const outcomes = ['符合', '不符', '未触发', '无法核定'];
  const pct = (n, unit = '%') => Number.isFinite(n)
    ? `<span class="${n > 0 ? 'up' : n < 0 ? 'down' : ''}">${n > 0 ? '+' : ''}${n.toFixed(2)}${unit}</span>` : '—';
  const table = (heads, rows) => `<div class="tbl"><table><thead><tr>${heads.map(h => `<th scope="col">${h}</th>`).join('')}</tr></thead><tbody>${rows.map(cols => `<tr>${cols.map(v => `<td>${v}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
  const options = values => values.map(v => `<option>${esc(v)}</option>`).join('');
  const valid = s => typeof s === 'string' && /^\d{4}-\d\d-\d\d$/.test(s)
    && Number.isFinite(Date.parse(s)) && new Date(s).toISOString().slice(0, 10) === s;
  const today = () => new Intl.DateTimeFormat('sv-SE', {timeZone:'Asia/Shanghai'}).format(new Date());

  function history() {
    const s = study;
    if (!s?.methods?.length || !valid(s.end) || s.end > day) return '<p class="note">此截止日没有可用的历史研究缓存。可在本机运行 python -m ashare.method_study 后重新生成页面。</p>';
    const rows = s.methods.map(({total: t}, i) => [methods[i], pct(t.gap, ''), pct(t.net), pct(t.base), t.days, t.done]);
    const detail = s.methods.map(({choices, total: t, folds}, i) => `<details><summary>${methods[i]} · 逐年结果与成交</summary>
      <p class="note">${rules[i]} 备选持有 ${choices.join(' 或 ')} 个市场日。</p>
      ${table(['检验年', '持有日', '差值（点）', '方法', '对照', '可比日', `往年差值（${choices.join(' / ')} 日）`, '末段留出股次'],
        folds.map(f => [f.year, f.hold, pct(f.gap, ''), pct(f.net), pct(f.base), f.days, f.train.map(v => pct(v, '')).join(' / '), f.excluded]))}
      ${t.days ? `<p class="note">可比信号 ${t.start} 至 ${t.last}。${t.n} 股次中，未买入 ${t.blocked}，已结算 ${t.done}（含顺延 ${t.delayed}），待卖或缺数 ${t.pending}。同期对照结算 ${t.base_done} / ${t.base_n} 股次。</p>
      <p class="note">结算笔中盈利 ${t.win.toFixed(1)}%，最差一批平均 ${pct(t.worst)}。去掉差值最好的 5% 日期后差 ${pct(t.trimmed, ' 点')}；从首个可比日起隔开最长交易窗口，剩 ${t.independent} 批，差 ${pct(t.spaced, ' 点')}。</p>` : '<p class="note">没有已结算配对。</p>'}</details>`).join('');
    const old = s.checkup;
    return `<div class="panel pad"><h3>逐年样本外对照 <small>${s.first_test} 年至 ${s.end}</small></h3>
      <p class="lead">${s.methods.every(m => m.total.gap < 0) ? '三条规则扣费后都落后同日对照。' : '差值为方法减同日对照。'}只检验下面三种具体做法，各自期限不同。</p>
      ${table(['方法', '差值（点）', '方法净收益', '同日对照', '可比日', '结算股次'], rows)}
      <p class="note">每个信号日先对已结算的股票等权，再对日期等权。差值单位为百分点。持有期有重叠，不能把股次当独立试验或把均值当账户收益。</p>
      ${detail}
      <details><summary>怎样防止用未来选规则</summary>
        <p class="note">本机日线 ${s.start} 至 ${s.end}。以 ${s.first_test} 年前为初始训练期，每年只用往年已结算样本，选日均差较高的期限，持平选短；不看当年结果。每年末按最长持有期再加进场 1 日和顺延 ${s.wait} 日统一留空，末年截至缓存日。</p>
        <p class="note">以本地全市场有日线的日期为交易日，要求连续 61 日有效，复权价跨源按接缝昨收对齐。收盘识别，次日开盘停牌、缺数、已知 ST 或涨停不买；买入至少隔一个市场日才按预定开盘卖，停牌、缺数或跌停最多顺延 ${s.wait} 日，仍卖不出留为待卖，不计收益。涨跌停用未复权昨收按 10% 估，往返统一扣 ${s.cost}%，不模拟排队、冲击或资金限制。</p>
        <p class="note">对照是同日同窗口主板全体，含入选股，同进出规则。仅用对应日期存档排除已知 ST；历史身份不全、缺退市股、缺价剔除和未配平行业规模都可能影响结果。历史已看过，逐年留出只隔离期限选择，未校正多次试验；仍需新记录验证。</p>
      </details>
      ${old?.rows?.length && old.end <= day ? `<details><summary>原体检 · 另一套退出规则</summary>
        <p class="note">${old.start} 至 ${old.end}，次日开盘、买入次日起 −7% 止损、涨停续持，否则按收盘卖，最多 10 日，扣 0.3%。同日随机抽样对照，按日期等权。收盘和止损可能无法成交；这是全期回看。</p>
        ${table(['名单', '可比日', '名单均值', '随机均值'], old.rows.map(r => [esc(r.title), r.days, pct(r.net), pct(r.base)]))}</details>` : ''}</div>`;
  }

  // 只对齐原日期，不能拿最近的收盘补停牌，也不能把登记前的涨跌当事前结果。
  function move(p) {
    if (methods.indexOf(p.method) >= 3 || p.imported || p.asof !== p.day || p.due > day) return null;
    const a = dates.indexOf(p.day), b = dates.indexOf(p.due), series = stocks[p.code]?.series;
    if (!Array.isArray(series) || series.length !== dates.length || a < 0 || b <= a
        || ![series[a], series[b]].every(x => Number.isFinite(x) && x > 0)) return null;
    return (series[b] / series[a] - 1) * 100;
  }

  const list = key => {
    const rows = d.read(key, []);
    return Array.isArray(rows) ? rows.filter(r => r && typeof r === 'object') : [];
  };
  const checksKey = 'studyChecks', plansKey = 'studyPlans';
  let selected = '', visible = [];
  function collect() {
    const checks = list(checksKey), now = today();
    const plans = [...list('plans'), ...list(plansKey)];
    let hidden = 0;
    visible = [];
    for (const p of plans) {
      if (!methods.includes(p.method) || !p.id || !valid(p.asof) || !valid(p.day)
          || p.day > p.asof || p.day > day || p.asof > now
          || (p.release && (!valid(p.release) || p.release > p.asof))) {
        hidden++;
        continue;
      }
      const missing = !valid(p.due) || !String(p.reason || '').trim() || !p.code;
      const late = !missing && (p.asof >= p.due || !!p.imported);
      const queued = p.asof > day;
      const ready = !queued && !missing && p.due <= day && p.due <= now;
      const check = ready && checks.findLast(c => c.id === p.id && c.method === p.method && c.code === p.code
        && c.due === p.due && valid(c.saved) && c.saved >= p.due && c.saved <= now
        && valid(c.seen) && c.seen <= p.due && outcomes.includes(c.outcome) && c.evidence);
      const state = queued ? '已登记 · 待行情更新' : missing ? '缺理由、标的或复核日' : !ready ? '未到期'
        : check && check.saved > day ? '已核对 · 待行情更新' : check ? check.outcome : '到期缺核对资料';
      visible.push({p, late, ready, check, state, queued});
    }
    visible.sort((a, b) => Number(b.ready && !b.check) - Number(a.ready && !a.check)
      || String(a.p.due).localeCompare(String(b.p.due)));
    return hidden;
  }

  function record({p, late, ready, check, state}, i) {
    const k = methods.indexOf(p.method);
    const price = ready && !late && k < 3 ? check ? check.move : move(p) : null;
    return `<details><summary>${esc(p.code || '缺标的')} · ${esc(p.method)} · ${esc(p.due || '缺复核日')} · ${p.imported ? '外部导入 · ' : late ? '事后补录 · ' : ''}${state}</summary>
      <p>${esc(p.reason || '未写理由')}</p>
      <p class="note">行情 ${p.day} · 保存 ${p.asof}${p.asof !== p.day ? '（跨日登记）' : ''} · 版本 ${esc(p.id)}</p>
      ${p.benchmark || p.counter ? `<p class="note">比较对象：${esc(p.benchmark || '—')} · 反证：${esc(p.counter || '—')}</p>` : ''}
      ${[p.entry,p.exit,p.risk].some(v => v != null) ? `<p class="note">计划价：${esc(p.entry ?? '—')} · 失效价：${esc(p.exit ?? '—')} · 最大损失（元）：${esc(p.risk ?? '—')}</p>` : ''}
      <p class="note">应核对：${inputs[k]}。</p>
      ${ready && !late && k < 3 ? `<p class="note">登记至到期的复权收盘变化：${pct(price)}。${price == null ? '跨日登记、超出近期窗口、非交易日或缺价，不补算。' : '仅描述价格，未计成本与成交限制。'}</p>` : ''}
      ${check ? `<p class="note">${check.saved} 核对 · 依据截至 ${check.seen} · ${esc(check.evidence)}</p>` : ready ? `
      <form data-review="${i}"><div class="fields"><label>资料公开日（最晚复核日）<input type="date" name="seen" max="${p.due}" required></label>
        <label>原理由是否兑现<select name="outcome" required><option value="">请选择</option>${options(outcomes)}</select></label>
        <label>出处、实际结果和反证<input name="evidence" required maxlength="1000"></label></div>
        <div class="actions"><button class="more pri" type="submit">保存核对</button></div><p role="status" class="note"></p></form>` : ''}</details>`;
  }

  function render(message = '') {
    const hidden = collect();
    const groups = methods.map(m => {
      const all = visible.filter(r => r.p.method === m && !r.queued), pre = all.filter(r => !r.late);
      const count = key => pre.filter(r => r.state === key).length;
      return [m, pre.filter(r => r.ready && (!r.check || r.check.saved > day)).length, count('未到期'), ...outcomes.map(count),
        all.length - pre.length, pre.filter(r => !r.ready && r.state !== '未到期').length];
    });
    root.innerHTML = `<h2>方法验证 <small>截至 ${esc(day)}</small></h2>
      ${history()}<div class="panel pad"><h3>我的前向核对 <small>按理由版本计数</small></h3>
      <p class="lead">到期后用当时已公开的事实核对原判断。手填结论不代表真实盈亏。复核日当天或之后登记的算事后补录；外部导入无法核实登记时间。两者都不计入前向结果。</p>
      <p class="note" role="status">${esc(message)}${hidden ? ` ${hidden} 条登记晚于页面截止日或日期、版本不完整，暂不展示。` : ''}</p>
      <details><summary>手动登记一条假设</summary>
        <form id="study-add"><div class="fields"><label>方法<select name="method">${options(methods)}</select></label>
          <label>标的或组合名称<input name="code" required maxlength="60" placeholder="如 sh600519"></label>
          <label>复核日<input type="date" name="due" required></label>
          <label>预期、比较对象和失效条件<input name="reason" required maxlength="1000"></label></div>
          <p class="note">按本机 ${today()} 保存，所见行情 ${esc(day)}。复核日须晚于保存日才计入前向核对。记录只保存在此浏览器。</p>
          <div class="actions"><button class="more pri" type="submit">保存假设</button></div><p class="note" role="status"></p></form></details>
      ${table(['方法', '到期待核', '未到期', ...outcomes, '补录或导入', '缺输入'], groups)}
      <p class="note">事件、企业、分红和配置需人工补充时点资料。只采用复核日及以前公开的证据。下方可看最新记录，晚于 ${day} 保存的计划和核对暂不计入上表。</p>
      <div class="actions"><button class="more" type="button" id="study-plans">查看或导入研究记录</button><button class="more" type="button" id="study-export">导出核对存档</button></div>
      <div class="fields"><label>查看记录<select id="study-method"><option value="">全部方法</option>${options(methods)}</select></label></div>
      <div id="study-list"></div></div>`;
    root.querySelector('#study-method').value = selected;
    showList();
  }
  function showList() {
    root.querySelector('#study-list').innerHTML = visible.map((r, i) => !selected || r.p.method === selected ? record(r, i) : '').join('')
      || '<p class="empty">暂无记录。可从理由记录带入，或在上方登记假设。</p>';
  }
  root.addEventListener('click', e => {
    if (e.target.id === 'study-plans') return d.go('plans');
    if (e.target.id !== 'study-export') return;
    const rows = visible.map(({p, check}) => ({plan:p, check:check || null}));
    const url = URL.createObjectURL(new Blob([JSON.stringify(rows, null, 2)], {type:'application/json'}));
    const a = document.createElement('a');
    a.href = url; a.download = `方法核对-${day}.json`; a.click(); URL.revokeObjectURL(url);
  });
  root.addEventListener('change', e => {
    if (e.target.id === 'study-method') {
      selected = e.target.value;
      showList();
    }
  });
  root.addEventListener('submit', e => {
    e.preventDefault();
    const form = e.target, data = new FormData(form), now = today();
    const field = key => String(data.get(key) || '').trim();
    const error = msg => { form.querySelector('[role="status"]').textContent = msg; };
    let key, row;
    if (form.id === 'study-add') {
      if (!field('code') || !field('reason') || !valid(field('due')) || !methods.includes(field('method')) || now < day)
        return error('请填写完整，并核对本机日期。');
      key = plansKey;
      row = {id: `study-${Date.now()}`, method: field('method'), code: field('code'), reason: field('reason'),
        due: field('due'), day, asof: now};
    } else {
      const r = visible[Number(form.dataset.review)];
      if (!r?.ready || r.check || r.p.due > now || !valid(field('seen')) || field('seen') > r.p.due
          || !field('evidence') || !outcomes.includes(field('outcome'))) return error('请核对资料日期、结论和依据。');
      const p = r.p;
      key = checksKey;
      if (list(key).some(c => c.id === p.id)) return error('此版本已核对，页面截止日更新后可查看。');
      row = {id: p.id, code: p.code, method: p.method, due: p.due, saved: now, seen: field('seen'),
        outcome: field('outcome'), evidence: field('evidence'), move: move(p)};
    }
    if (!d.save(key, [...list(key), row])) return error('浏览器未能保存，请检查存储权限和剩余空间。');
    selected = row.method;
    render(now > day ? `已保存，可在下方查看。行情更新到 ${now} 后计入统计。` : '已保存。');
  });
  document.addEventListener('desk:view', e => { if (e.detail === 'study') render(); });
  if (!root.hidden) render();
})();
