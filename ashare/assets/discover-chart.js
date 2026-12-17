// 当日用交易所昨收口径，周月取最近已收完的两个期末之间的复权涨跌。
function cycleSummary(q) {
  const values = [q.pct, q.week, q.month];
  if (values.every(v => v > 0)) return '日周月同涨';
  if (values.every(v => v < 0)) return '日周月同跌';
  const label = values.some(v => !Number.isFinite(v)) ? '周期待核' :
    values.some(v => v > 0) && values.some(v => v < 0) ? '方向分歧' : '含持平周期';
  return values.map((v,i) => '日周月'[i] + (v == null ? '待核' : v > 0 ? '涨' : v < 0 ? '跌' : '平')).join('、') + ' · ' + label;
}

function cycleDates(closed, end) {
  return ['week','month'].map((key,i) => {
    const unit = '周月'[i], date = closed[key];
    return `${end[key] ? '' : `本${unit}未完成，`}${unit}线${date ? '截至 ' + date.slice(5) : '待核'}`;
  }).join(' · ');
}

// 仅线上分栏带校验码。由外层复用已校验的分组，网址不含股票代码。
async function stockDetail(group, tags, host, retry) {
  const name = `detail-${group}`;
  try {
    const pages = await parent.getPages(name, tags[group]);
    return JSON.parse(pages[name]);
  } catch (e) {
    if (!host.isConnected) return;
    host.textContent = e.message === 'old' ? '行情已更新，请刷新页面。' : '暂时无法加载详情和 K 线。';
    const button = document.createElement('button');
    button.className = 'more';
    button.textContent = '再试一次';
    button.onclick = retry;
    host.append(button);
  }
}

// 只展开选中股票，研究日之后的开高低收和因子都不进入图形。
async function discoverBars(R, code, day) {
  const [encoded, turns] = R.candles[code], days = R.candleDays, n = days.length;
  const bytes = Uint8Array.fromBase64 ? Uint8Array.fromBase64(encoded) : Uint8Array.from(atob(encoded), c => c.charCodeAt(0));
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
  const data = new Uint8Array(await new Response(stream).arrayBuffer());
  if (data.length !== n * 24) throw Error('缺日线');
  const end = days.indexOf(day), scale = turns.filter(([i]) => i <= end).at(-1)?.[1];
  const int = (j, i) => data[j*n+i] | data[(j+1)*n+i] << 8 | data[(j+2)*n+i] << 16 | data[(j+3)*n+i] << 24;
  const result = [];
  let close = 0, a, t = 0;
  for (let i = 0; i <= end; i++) {
    if (turns[t]?.[0] === i) a = turns[t++][1];
    close += int(12, i);
    const price = v => (close + v) * a / scale / 100;
    const volume = ((int(16, i) >>> 0) + int(20, i) * 4294967296) / 100;
    result.push({day: days[i], gap: !close, open: price(int(0,i)), high: price(int(4,i)),
      low: price(int(8,i)), close: price(0), volume});
  }
  result.at(-1).periodEnd = R.market[day].periodEnd;
  return result;
}

function discoverPeriods(bars, period) {
  if (period === 'day') return bars.slice(-60);
  const groups = [], week = period === 'week';
  for (const b of bars) {
    const date = new Date(b.day + 'T00:00:00Z'), weekday = date.getUTCDay();
    const key = week ? Math.floor((date.getTime() / 86400000 + 3) / 7) : b.day.slice(0, 7);
    let g = groups.at(-1);
    if (!g || g.key !== key) {
      if (g) g.unfinished = false;
      g = {...b, key, volume:0, partial: !groups.length};
      groups.push(g);
    }
    g.day = b.day;
    g.high = Math.max(g.high, b.high);
    g.low = Math.min(g.low, b.low);
    g.close = b.close;
    g.volume += b.volume;
    g.gap ||= b.gap;
    date.setUTCDate(date.getUTCDate() + 1);
    g.unfinished = b.periodEnd ? !b.periodEnd[period] : week ? weekday !== 5 : date.getUTCDate() !== 1;
  }
  // 图窗左端可能从周中或月中开始，不能当成一根完整 K 线。
  return groups.slice(week ? -52 : -13);
}

function discoverPlot(host, bars, period, day) {
  const series = discoverPeriods(bars, period), valid = series.filter(p => !p.gap);
  if (!valid.length) {
    host.innerHTML = '<p class="note">本期缺日线，无法合成完整的开高低收。</p>';
    return;
  }
  const hi = Math.max(...valid.map(p => p.high)), lo = Math.min(...valid.map(p => p.low));
  const vmax = Math.max(...valid.map(p => p.volume)), width = 560 / series.length;
  const x = i => (i + .5) * width, y = p => hi === lo ? 88 : 12 + (hi - p) / (hi - lo) * 152;
  const status = b => [b.gap && '缺日', b.partial && '起点不全', b.unfinished && '未完成'].filter(Boolean).join(' · ');
  const caption = b => `${b.day}${status(b) ? ' · ' + status(b) : ''}` + (b.gap ? '' :
    ` · 开 ${b.open.toFixed(2)}　高 ${b.high.toFixed(2)}　低 ${b.low.toFixed(2)}　收 ${b.close.toFixed(2)} · ${(b.volume / 1e4).toFixed(2)} 万手`);
  const marks = series.map((b, i) => {
    if (b.gap) return `<path class="gap" d="M${x(i)} 12V222"><title>${caption(b)}</title></path>`;
    const color = b.close > b.open ? 'up' : b.close < b.open ? 'down' : 'flat';
    const w = Math.min(22, width * .65), h = Math.max(1.8, Math.abs(y(b.close) - y(b.open)));
    const v = 42 * b.volume / vmax;
    return `<g class="${color}"><title>${caption(b)}</title><line x1="${x(i)}" y1="${y(b.high)}" x2="${x(i)}" y2="${y(b.low)}"/>
      <rect x="${x(i)-w/2}" y="${Math.min(y(b.open),y(b.close))}" width="${w}" height="${h}"/>
      <rect x="${x(i)-w/2}" y="${222-v}" width="${w}" height="${v}" opacity=".65"/></g>`;
  });
  const done = valid.filter(b => !b.unfinished && !b.partial).slice(-3);
  const label = {day:'日',week:'周',month:'月'}[period];
  const summary = done.length ? `最近 ${done.length} 根已完成${label}线收盘：${done.map(b => b.close.toFixed(2)).join('、')}` : '暂无完整周期';
  const gaps = series.filter(p => p.gap).length;
  host.innerHTML = `<p class="note">${summary}${gaps ? ` · ${gaps} 期缺日留空` : ''}${series.at(-1).unfinished ? ` · 本${label}未完成` : ''}</p>
    <svg viewBox="0 0 646 256" class="price-line" role="img" aria-label="截至 ${day}，${label}线价格区间 ${lo.toFixed(2)} 到 ${hi.toFixed(2)} 元，下图为成交量">
    <path d="M0 12H560 M0 164H560 M0 223H560"/>${marks.join('')}<path class="cursor" d="M${x(series.length-1)} 6V223"/>
    <text x="568" y="20">${hi.toFixed(2)}</text><text x="568" y="168">${lo.toFixed(2)}</text>
    <text x="0" y="248">${series[0].day}</text><text x="560" y="248" text-anchor="end">${day}</text></svg>
    <input type="range" min="0" max="${series.length-1}" value="${series.length-1}" aria-label="查看每根${label}线">
    <output>${caption(series.at(-1))}</output>`;
  const slider = host.querySelector('input'), svg = host.querySelector('svg');
  slider.oninput = () => {
    const i = Number(slider.value), text = caption(series[i]);
    host.querySelector('output').textContent = text;
    slider.setAttribute('aria-valuetext', text);
    svg.querySelector('.cursor').setAttribute('d', `M${x(i)} 6V223`);
  };
  slider.setAttribute('aria-valuetext', caption(series.at(-1)));
  svg.onclick = e => {
    const box = svg.getBoundingClientRect();
    slider.value = Math.floor((e.clientX - box.left) / box.width * 646 / width);
    slider.oninput();
  };
}
