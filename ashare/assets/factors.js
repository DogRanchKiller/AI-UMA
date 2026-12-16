(() => {
  const $ = id => document.getElementById(id);
  const data = JSON.parse($('factor-data').textContent);
  const lib = data.library, factor = $('factor'), group = $('group');
  const pick = name => document.querySelector(`input[name="${name}"]:checked`).value;
  const fmt = n => n.toLocaleString('zh-CN');
  const text = s => String(s).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
  const pct = x => x == null ? '—' : `${(x * 100).toFixed(1)}%`;
  const sign = x => x > 0 ? 'up' : x < 0 ? 'down' : '';
  function value(x, unit = '%') {
    if (x == null) return '—';
    const n = Number((x * 100).toFixed(2));
    return `<span class="${sign(n)}">${n > 0 ? '+' : ''}${n.toFixed(2)}${unit}</span>`;
  }
  const note = s => `<p class="note">${s}</p>`;
  function table(columns, rows, cls = '') {
    return `<div class="tbl"><table class="${cls}"><thead><tr>${columns.map(c => `<th scope="col">${c}</th>`).join('')}</tr></thead><tbody>` +
      rows.map(([name, ...rest]) => `<tr><th scope="row">${name}</th>${rest.map(c => `<td>${c}</td>`).join('')}</tr>`).join('') + '</tbody></table></div>';
  }
  function choices() {
    const prior = group.value, lists = lib[factor.value].lists;
    group.replaceChildren(new Option(lists.length === 4 ? '四张名单' : lists.map(k => data.lists[k]).join('、'), 'all'));
    if (lists.length > 1) for (const k of lists) group.add(new Option(data.lists[k], k));
    group.disabled = lists.length === 1;
    if (lists.length > 1 && lists.includes(prior)) group.value = prior;
  }
  for (const combo of [false, true]) {
    const opt = document.createElement('optgroup');
    opt.label = combo ? '因子组合' : '单项条件';
    for (const [key, item] of Object.entries(lib)) {
      if (!!item.parts === combo) opt.append(new Option(item.name, key));
    }
    factor.append(opt);
  }
  function overview(sample, key, record, result, labels) {
    const item = lib[key], pair = result?.pair;
    const sources = Object.entries(record?.sources || {}).map(([k, n]) => `${text(k)} ${n} 天`).join('、');
    let reason = '';
    if (sample === 'forward' && item.auction) reason = '次日竞价是事后观测，不参加盘后前向验证。';
    else if (sample === 'forward' && !record) reason = `已登记，等待 ${data.through} 之后的新复盘。`;
    else if (!record?.known) reason = sample === 'history' ? '日线重建缺少这项数据。' : '当前样本没有可核对的记录。';
    else if (!record.hit || !record.base) reason = '两组中至少一组没有样本，暂时无法对照。';
    else if (!result?.hit.n || !result.base.n) reason = '尚未到期或缺行情，两组还没有齐全的结果。';
    else if (!pair?.days) reason = '两组都有结果，但没有同一天、同一张名单的配对。';
    const total = record?.total || 0;
    const cover = total ? `有数 ${fmt(record.known)} / ${fmt(total)} 股次 · ${record.covered} 天${sources ? `（${sources}）` : ''}` : '';
    const context = item.parts ? item.text + '。缺任一项都不入组。' : item.text;
    let scores = '';
    if (reason) scores = `<p class="fac-empty">${reason}</p>`;
    else {
      const tile = (title, x, subtitle, unit) => `<div>${title}<strong>${value(x, unit)}</strong><small>${subtitle}</small></div>`;
      scores = '<div class="fac-scores">' + tile('同日收益差', pair.diff, '个百分点', '') +
        tile(labels[0], pair.hit, '配对均值') + tile(labels[1], pair.base, '配对均值') + '</div>' +
        `<span class="fac-alert">${pair.days} 个可比日${pair.days < data.minDays ? '，样本少，暂不判断有效性' : ' · 按天等权'}</span>`;
    }
    $('reading').innerHTML = scores;
    $('fac-detail').open = false;
    const info = note(text(context)) + (cover ? note(cover) : '');
    if (!result) {
      $('distribution').innerHTML = info;
      return;
    }
    const row = (title, r) => [title, fmt(r.n), pct(r.win), value(r.mean), value(r.median), value(r.worst)];
    const missing = record.hit + record.base - result.hit.n - result.base.n;
    const excluded = record.known - record.hit - record.base;
    const opposite = pair?.days && pair.diff * (result.hit.mean - result.base.mean) < 0;
    const detail = opposite ? '两种平均方向相反。上方仅比较同日同名单、按天等权；下表也含未配对的股次，每只等权。' : '';
    $('distribution').innerHTML = info + (detail ? note(detail) : '') + table(['按股次', '已知', '胜率', '平均', '中位', '最差'],
      [row(labels[0], result.hit), row(labels[1], result.base)]) +
      note(`含留现金 ${fmt(result.cash)} 股次，另有 ${fmt(missing)} 股次待结算或缺行情。${excluded ? `同向或零值 ${fmt(excluded)} 股次未入组。` : ''}`);
  }
  function chart(dates, values) {
    const size = Math.max(...values.map(v => Math.abs(v)), .0001);
    const width = 600 / dates.length;
    const bars = values.map((v, i) => {
      if (v == null) return '';
      const height = Math.max(Math.abs(v) / size * 64, 1);
      const title = `${dates[i]}　${(v * 100).toFixed(2)} 个百分点`;
      const w = Math.min(width * .68, 24);
      return `<rect x="${(i + .5) * width - w / 2}" y="${v > 0 ? 70 - height : 70}" width="${w}" height="${height}" rx="1.5" class="${sign(v) || 'tick'}"><title>${title}</title></rect>`;
    });
    return `<figure class="fac-chart"><svg viewBox="0 0 600 140" preserveAspectRatio="none" role="img" aria-label="最近 ${dates.length} 个交易日的同日收益差，零线上方为正，下方为负。"><path class="axis" d="M0 70H600"/>${bars.join('')}</svg>` +
      `<figcaption><span>${dates[0].slice(5)}</span><span>每日差值 · ±${(size * 100).toFixed(2)} 个百分点</span><span>${dates.at(-1).slice(5)}</span></figcaption></figure>`;
  }
  function monitor(sample, result, labels) {
    const headers = ['区间', '可比日', labels[0], labels[1], '差值'];
    const line = (name, r) => [name, r ? r.days : '未满', value(r?.hit), value(r?.base), value(r?.diff, '')];
    $('trend-label').textContent = result?.state || '暂无可比样本';
    const missing = note('还没有同日、同名单的配对结果。');
    if (!result?.pair.days) {
      $('trend-body').innerHTML = $('moods').innerHTML = missing;
      return;
    }
    const daily = result.line.map((v, i) => [sample.dates[i], v]).filter(([, v]) => v != null);
    const trace = daily.length ? chart(sample.dates, result.line) +
      `<details><summary>每日明细 · ${daily.length} 个可比日</summary>${table(['日期', '差值（百分点）'], daily.reverse().map(([d, v]) => [d, value(v, '')]))}</details>` : '';
    const rows = [20, 60, 120].map(n => line(`近 ${n} 日`, result.windows[n]));
    if (result.windows.prior) rows.splice(1, 0, line('此前 40 日', result.windows.prior));
    $('trend-body').innerHTML = trace + table(headers, rows) + note('差值单位为百分点。空白日没有配对结果，窗口按市场交易日计算。');
    $('moods').innerHTML = table(['情绪', ...headers.slice(1)], Object.entries(result.moods).map(([m, r]) => line(m, r))) +
      note('情绪取决于昨日涨停股今天的平均涨幅和炸板率。差值单位为百分点。');
  }
  function catalog(sample, horizon, combo) {
    const rows = [];
    for (const [k, item] of Object.entries(lib)) {
      if (!!item.parts !== combo) continue;
      const r = sample.series[k]?.all, pair = r?.[horizon]?.pair;
      const groups = item.lists.length === 4 ? '四张名单' : item.lists.map(l => data.lists[l]).join('、');
      const detail = `<details><summary>${groups} · 定义</summary><p>${text(item.text)}</p><p>${text(item.source)}</p></details>`;
      rows.push([`<button type="button" class="fac-link" data-k="${k}">${text(item.name)}</button>${detail}`,
        r ? `${fmt(r.known)}<small>共 ${fmt(r.total)}</small>` : '—', pair?.days ?? '—', value(pair?.diff, '')]);
    }
    const id = combo ? 'sets' : 'singles';
    $(id).innerHTML = table(['条件', '有数股次', '可比日', '差值'], rows, 'fac-catalog') + note('按各项适用的全部名单统计，差值单位为百分点。');
    $(id).querySelector(`[data-k="${factor.value}"]`)?.closest('tr').classList.add('fac-active');
  }
  function match(horizon) {
    const m = data.match, stats = m?.[horizon];
    let html = '';
    if (!m) html = note('本次无法核对人机记录。');
    else {
      html = note(`${text(m.rule)} · 同版已揭晓 ${m.revealed} 晚 · 本周期可比 ${stats.count} 晚${m.revised ? ` · 版本或资料不符 ${m.revised} 晚` : ''}`);
      if (!stats.count) html += note(m.revealed ? '双方收益齐全后再计算差异。' : `尚无可归因的记录。${m.waiting ? `待揭晓 ${m.waiting} 晚。` : ''}`);
      else {
        html += `<p>我 ${value(stats.mine.mean)}　机器 ${value(stats.machine.mean)}　相差 ${value(stats.diff, '')} 个百分点</p>`;
        const categories = {both: '共同选中', mine: '仅我选中', machine: '仅机器选中'};
        html += table(['归属', '股次', '胜率', '平均', '贡献'], Object.entries(categories).map(([k, label]) => {
          const g = stats.groups[k];
          return [label, g?.n ?? 0, pct(g?.win), value(g?.mean), value(g?.contribution, '')];
        }));
        const rates = s => s.n ? `${s.hit} / ${s.n}` : '—';
        const rows = Object.entries(stats.factors).filter(([, r]) => r.mine.n || r.machine.n).map(([k, r]) =>
          [text(lib[k].name), rates(r.mine), rates(r.machine), value(r.contribution, '')]);
        html += table(['条件', '我', '机器', '贡献'], rows) + note('我、机器列为符合股次 / 有数股次。贡献按每晚各自持有权重之差乘收益，再按晚平均，单位为百分点。共同选中的权重也可能不同。条件会重叠，贡献不能相加，也不能解释选股动机。');
      }
    }
    if (!document.documentElement.classList.contains('embed')) html += '<a href="历史.html#duel">查看双方逐晚对账</a>';
    $('match').innerHTML = html;
  }
  function render() {
    const mode = pick('sample'), h = pick('horizon'), s = data[mode], k = factor.value;
    const period = h === 'day1' ? '次日浮盈 · 未扣费' : `第 ${h.slice(1)} 天 · 已扣 0.3%`;
    const span = s.days ? `${s.start} 至 ${s.end} · ${s.days} 天 · ${fmt(s.n)} 股次` : '暂未积累样本';
    const suffix = mode === 'forward' ? ` · 已登记 ${s.locked} 晚` : mode === 'history' ? ' · 历史观察' : '';
    $('scope').textContent = `${span} · ${period}` + suffix;
    const r = s.series[k]?.[group.value], result = r?.[h];
    const labels = k === 'reverse' ? ['下午回流', '下午转出'] : ['符合', '对照'];
    overview(mode, k, r, result, labels);
    monitor(s, result, labels);
    catalog(s, h, false);
    catalog(s, h, true);
    match(h);
  }
  document.querySelector('.fac').addEventListener('change', e => {
    if (e.target.name === 'sample' && pick('sample') === 'history' && !data.history.series[factor.value]?.all.known) {
      factor.value = 'early';
      choices();
    }
    if (e.target === factor) choices();
    render();
  });
  document.querySelector('.fac').addEventListener('click', e => {
    const button = e.target.closest('button[data-k]');
    if (!button) return;
    factor.value = button.dataset.k;
    choices();
    group.value = 'all';
    render();
    factor.focus({preventScroll: true});
    $('compare').scrollIntoView({block: 'start'});
  });
  choices();
  render();
})();
