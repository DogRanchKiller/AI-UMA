// 两页用同一组盘后计算值；只有最后的文字与数字格式在浏览器里生成。
function dailyChange(values) {
  if (!values) return {title: '日线缺失或与快照不符', brief: '日线待核实', lines: []};
  const [, , , , low, priorLow, volume, r20, high20, low20, order, side, before, priorSide, broke] = values;
  const px = n => n == null ? '—' : n.toFixed(2);
  const position = side == null ? '5 日线数据不足' : side === 0 ? '收在 5 日线' : side > 0 ?
    (priorSide != null && priorSide <= 0 ? '收盘站上 5 日线' : '收在 5 日线上方') :
    (priorSide != null && priorSide >= 0 ? '收盘跌破 5 日线' : '收在 5 日线下方');
  const direction = !order ? '20 日历史不足' : before && order !== before ? `均线由${before}转为${order}` : `均线${order}`;
  const brief = [before && order && order !== before ? `转为${order}` : '',
    side != null && priorSide != null && side !== priorSide ? position : '', broke ? '跌破前低' : ''].filter(Boolean).join(' · ');
  const lines = [
    [5, 10, 20, 60].map((n, i) => `MA${n} ${px(values[i])}`).join('　'),
    [low != null ? `最低 ${px(low)}` : '最低价缺数', priorLow != null ? `前低 ${px(priorLow)}` : '前低缺数',
     broke && '跌破前低', volume != null ? `成交量为前 5 日均量的 ${px(volume)} 倍` : '前 5 日量不可比'].filter(Boolean).join(' · '),
    [r20 != null && `近 20 日 ${r20 > 0 ? '+' : ''}${r20.toFixed(2)}%`,
     high20 != null && low20 != null && `此前 20 日区间 ${px(low20)} 至 ${px(high20)}`].filter(Boolean).join(' · ')
  ].filter(Boolean);
  return {title: `${direction} · ${position}`, brief: brief || (!order || !before ? '历史不足，排列不可比' : `${order} · ${position}`), lines};
}

function changeDetail(values, esc) {
  const {title, lines} = dailyChange(values);
  return `<div class="day-change"><strong>${esc(title)}</strong>${lines.map(t => `<div>${esc(t)}</div>`).join('')}</div>`;
}

function trackedRows(held, watch, quote, esc) {
  const codes = [...new Set([...held, ...watch])];
  if (!codes.length) return '';
  const links = codes.map(code => {
    const {name, pct, values, decimals = 2} = quote(code);
    const tags = [held.includes(code) && '持仓', watch.includes(code) && '关注'].filter(Boolean).join(' · ');
    const change = pct == null ? '缺当日行情' : dailyChange(values).brief;
    const move = pct == null ? '—' : `${pct > 0 ? '+' : ''}${pct.toFixed(decimals)}%`;
    return `<button type="button" data-tracked="${code}"><span><b>${esc(name || code.slice(2))}</b> ${tags}</span>` +
      `<span class="${pct > 0 ? 'up' : pct < 0 ? 'down' : ''}">${move}</span><span>${esc(change)}</span></button>`;
  });
  return `<div class="daily-track">${links.join('')}</div>`;
}

// 关注与持仓独立。修改关注时始终读最新对象，不能把另一页保存的样本覆盖回去。
const FOLLOW_KEY = 'ashare.discover.v1';
const ADV_KEY = 'ashare-holdings';
const followCode = c => typeof c === 'string' && /^(sh60[0135]|sz00[0-3])\d{3}$/.test(c);
function followCodes(store) {
  return Array.isArray(store?.watch) ? [...new Set(store.watch.filter(followCode))] : [];
}
function toggleFollow(codes, code) {
  const remove = codes.includes(code);
  const update = list => remove ? list.filter(c => c !== code) : [...new Set([...list, code])];
  try {
    const store = JSON.parse(localStorage.getItem(FOLLOW_KEY) || '{}');
    if (store && typeof store === 'object' && !Array.isArray(store)) {
      store.watch = update(followCodes(store));
      localStorage.setItem(FOLLOW_KEY, JSON.stringify(store));
      return {codes: store.watch, saved: true};
    }
  } catch { /* 存储受限时保留本页的跟踪，并由页面标明尚未保存。 */ }
  return {codes: update(codes), saved: false};
}
