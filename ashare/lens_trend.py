"""决策页的离线价格结构研究，按研究日截断已有 K 线和分钟核对档。"""
from __future__ import annotations

import base64
import csv
import gzip
import math
from collections import Counter, defaultdict
from datetime import date

import numpy as np

from . import horizons, paths, sources


STAGES = ('待积累', '区间整理', '趋势上行', '趋势下行', '收盘突破', '回踩守住', '突破失败')
MINUTES = (5, 15, 30, 60)


def _decode(packed, n, end):
    # 对应 horizons._candles 的按字节平面压缩，先还原收盘差分，再叠加高低价差。
    encoded, turns = packed
    buf = np.frombuffer(gzip.decompress(base64.b64decode(encoded)), dtype='u1')
    p = buf[:16*n].reshape(4, 4, n).transpose(0, 2, 1).copy().view('<i4')[:, :end, 0]
    v = buf[16*n:].reshape(8, n).T.copy().view('<i8')[:end, 0] / 100
    close = p[3].cumsum()
    factor = np.full(end, np.nan)
    for i, a in reversed(turns):
        if i < end:
            factor[i:end] = a
            end = i
    valid = (close > 0) & (v > 0) & np.isfinite(factor)
    # 统一到最后一个有效日的元价。比例跨日可比，缺日仍占市场日期位置。
    if valid.any():
        scale = np.where(valid, factor / factor[np.flatnonzero(valid)[-1]] / 100, np.nan)
    else:
        scale = np.full(len(v), np.nan)
    return close * scale, (close + p[1]) * scale, (close + p[2]) * scale, np.where(valid, v, np.nan), factor


def _phases(close, high, low):
    n = len(close)
    stage = np.zeros(n, dtype='u1')
    ceiling = np.full(n, np.nan)
    if n <= 20:
        return stage, ceiling
    windows = np.lib.stride_tricks.sliding_window_view
    ceiling[20:] = windows(high[:-1], 20).max(axis=1)
    ma20 = windows(close[1:], 20).mean(axis=1)
    ma5 = windows(close[16:], 5).mean(axis=1)
    last = close[20:]
    valid = np.isfinite(ceiling[20:] + last)
    states = stage[20:]
    states[valid] = 1
    states[valid & (last > ma5 * (1+horizons.EPS)) & (ma5 > ma20 * (1+horizons.EPS))] = 2
    states[valid & (last < ma5 * (1-horizons.EPS)) & (ma5 < ma20 * (1-horizons.EPS))] = 3
    broke = close > ceiling * (1 + horizons.EPS)
    states[valid & broke[20:]] = 4
    # 昨日收盘突破时锁住当时的平台，不把昨日的新高移入回踩判定。
    reference = ceiling[19:-1]
    after = valid & broke[19:-1]
    held = last >= reference * (1 - horizons.EPS)
    states[(after & ~held) | (valid & ~broke[20:] & (high[20:] > ceiling[20:] * (1 + horizons.EPS))
                              & (last < ceiling[20:] * (1 - horizons.EPS)))] = 6
    states[after & held & (low[20:] <= reference * (1 + horizons.EPS)) & ~broke[20:]] = 5
    return stage, ceiling


def _periods(days, period_end):
    dates = [date.fromisoformat(d) for d in days]
    periods = {'日': [(i, i+1) for i in range(max(0, len(days)-4), len(days))]}
    for name, field in [('周', 'week'), ('月', 'month')]:
        keys = [d.isocalendar()[:2] if field == 'week' else (d.year, d.month) for d in dates]
        starts = [i for i in range(1, len(keys)) if keys[i] != keys[i-1]]
        # 窗口最左侧可能从周期中间开始，右侧仅在休市表确认收完后纳入。
        if period_end.get(field):
            starts.append(len(days))
        periods[name] = list(zip(starts, starts[1:]))[-4:]
    return periods


def _period_row(name, spans, days, bars):
    close, high, low, vol, factor = bars
    end_day = days[spans[-1][1]-1] if spans else '—'
    if len(spans) < 4 or not np.isfinite(close[spans[0][0]:spans[-1][1]]).all():
        return [name, end_day, '待积累', '—', '—', '—']
    start, end = spans[-1]
    ends = close[[b-1 for _, b in spans]]
    direction = '连续走高' if (np.diff(ends[-3:]) > 0).all() else (
        '连续走低' if (np.diff(ends[-3:]) < 0).all() else '交错或持平')
    amplitude = (high[start:end].max() - low[start:end].min()) / ends[-2]
    a = factor[spans[0][0]:end]
    ratio = '—'
    if not (np.abs(a[1:] / a[:-1] - 1) > .20 + 1e-12).any():
        before = vol[spans[0][0]:start].mean()
        ratio = f'{vol[start:end].mean()/before:.2f} 倍'
    return [name, end_day, direction, f'{ends[-1]/ends[0]-1:+.2%}', f'{amplitude:.2%}', ratio]


def _history(days, stages, close, starts):
    history = []
    for i in starts[-6:]:
        history.append([days[i], STAGES[stages[i-1]] if i else STAGES[0], STAGES[stages[i]]])
    tables = [dict(title='最近阶段切换', columns=['日期', '此前', '当日'], rows=history,
                   note='连续 20 个交易日的平台可核后逐日判定。缺日会中断阶段。')]
    stage = stages[-1]
    samples = []
    for i in starts[:-1]:
        if not stage or stages[i] != stage or not i or not stages[i-1] or i+3 >= len(days):
            continue
        if samples and i <= samples[-1][0]+3:
            continue
        path = close[i:i+4]
        if np.isfinite(path).all():
            drawdown = (path / np.maximum.accumulate(path) - 1).min()
            samples.append((i, path[1]/path[0]-1, path[3]/path[0]-1, drawdown))
    rows = []
    if samples:
        values = np.array(samples)[:, 1:]
        rows.append([len(samples), *(f'{x:+.2%}' for x in np.median(values, axis=0)), f'{values[:,2].min():+.2%}'])
    tables.append(dict(title='本股同阶段的历史表现', columns=['次数', '次日中位涨跌', '三日中位涨跌', '三日回撤中位数', '最深回撤'],
                       rows=rows, note=('' if rows else '待积累。') + '按进入同一阶段的首日收盘起算，要求此前阶段可核、后三个市场交易日收盘齐全，只取不重叠窗口。回撤按窗口内收盘峰谷计算，未计成交限制和费用。'))
    return tables


def _minute_rows(day, codes):
    path = paths.DATA / 'minute' / day / 'detail.csv'
    if not path.is_file():
        return {}
    points = defaultdict(dict)
    with path.open(encoding='utf-8-sig', newline='') as f:
        for row in csv.DictReader(f):
            code = row.get('code')
            if code not in codes or row.get('day') != day or row.get('issues'):
                continue
            try:
                h, m = map(int, row['minute'].split(':'))
                t = h*60 + m
                price = float(row['price'])
                delta = float(row['delta_volume']) if not row['interval_issue'] else None
            except (KeyError, TypeError, ValueError):
                continue
            if math.isfinite(price) and price > 0 and (delta is None or math.isfinite(delta) and delta >= 0):
                points[code][t] = price, delta
    result = {}
    for code, quotes in points.items():
        rows = []
        for width in MINUTES:
            count = 0
            last = None
            for session in (570, 780):
                for end in range(session+width, session+121, width):
                    begin = end-width
                    if begin not in quotes or any(t not in quotes or quotes[t][1] is None for t in range(begin+1, end+1)):
                        continue
                    count += 1
                    prices = [quotes[t][0] for t in range(begin, end+1)]
                    volume = sum(quotes[t][1] for t in range(begin+1, end+1))
                    label = f'{begin//60:02d}:{begin%60:02d}–{end//60:02d}:{end%60:02d}'
                    last = [label, f'{prices[-1]/prices[0]-1:+.2%}', f'{(max(prices)-min(prices))/prices[0]:.2%}', f'{volume:,.0f}']
            rows.append([f'{width} 分钟', count, *(last or ['待积累', '—', '—', '—'])])
        if any(r[1] for r in rows):
            result[code] = rows
    return result


def _smooth(values, n, alpha):
    """用首 n 项算术平均初始化，后续递推。输入为连续有效的序列。"""
    out = np.empty(len(values)-n+1)
    out[0] = values[:n].mean()
    for i, value in enumerate(values[n:], 1):
        out[i] = out[i-1] + alpha * (value-out[i-1])
    return out


def _indicators(bars, market_return, vwap, overhead):
    close, high, low, volume, factor = bars
    missing = np.flatnonzero(~np.isfinite(close))
    start = missing[-1]+1 if len(missing) else 0
    c, h, l, v, a = (arr[start:] for arr in bars)
    n = len(c)
    delta = np.diff(c)
    values = {}
    if n >= 34:
        dif = _smooth(c, 12, 2/13)[14:] - _smooth(c, 26, 2/27)
        dea = _smooth(dif, 9, 2/10)[-1]
        values['MACD'] = f'DIF {dif[-1]:+.3f}，DEA {dea:+.3f}，柱 {2*(dif[-1]-dea):+.3f}'
    if n >= 15:
        up = _smooth(np.maximum(delta, 0), 14, 1/14)[-1]
        down = _smooth(np.maximum(-delta, 0), 14, 1/14)[-1]
        if up+down > 0:
            values['RSI'] = f'{100*up/(up+down):.2f}'
        tr = np.maximum(h[1:], c[:-1])-np.minimum(l[1:], c[:-1])
        atr = _smooth(tr, 14, 1/14)
        values['ATR'] = f'{atr[-1]:.3f} 元（{atr[-1]/c[-1]:.2%}）'
        if n >= 28:
            rise, fall = np.diff(h), -np.diff(l)
            plus = _smooth(np.where((rise>fall) & (rise>0), rise, 0), 14, 1/14)
            minus = _smooth(np.where((fall>rise) & (fall>0), fall, 0), 14, 1/14)
            dx = np.divide(100*abs(plus-minus), plus+minus, out=np.zeros_like(plus), where=plus+minus>0)
            if atr[-1] > 0:
                values['ADX'] = f'{_smooth(dx, 14, 1/14)[-1]:.2f}（+DI {100*plus[-1]/atr[-1]:.1f}，−DI {100*minus[-1]/atr[-1]:.1f}）'
    if n >= 9:
        windows = np.lib.stride_tricks.sliding_window_view
        top, bottom = windows(h, 9).max(axis=1), windows(l, 9).min(axis=1)
        k = d = 50.
        for last, ceiling, floor in zip(c[8:], top, bottom):
            rsv = 100*(last-floor)/(ceiling-floor) if ceiling>floor else 50.
            k = (2*k+rsv)/3
            d = (2*d+k)/3
        values['KDJ'] = f'K {k:.2f}，D {d:.2f}，J {3*k-2*d:.2f}'
    if n >= 20:
        mid, width = c[-20:].mean(), 2*c[-20:].std()
        values['BOLL'] = f'下 {mid-width:.2f}，中 {mid:.2f}，上 {mid+width:.2f} 元'
    if n >= 21:
        net = np.sign(delta[-20:]) @ v[-20:]
        if not (np.abs(a[-20:]/a[-21:-1]-1) > .20+1e-12).any():
            values['OBV'] = f'{net/1e4:+,.2f} 万手'
        if market_return is not None and np.isfinite(market_return):
            spread = 100*(c[-1]/c[-21]-1) - market_return
            values['RS'] = f'{spread:+.2f} 个百分点'
    if n >= 2:
        if l[-1] > h[-2]*(1+horizons.EPS):
            values['跳空'] = f'向上 {h[-2]:.2f}–{l[-1]:.2f} 元'
        elif h[-1] < l[-2]*(1-horizons.EPS):
            values['跳空'] = f'向下 {h[-1]:.2f}–{l[-2]:.2f} 元'
        else:
            values['跳空'] = '两日区间重叠或相接'
    if n >= 10:
        old_h, new_h = h[-10:-5].max(), h[-5:].max()
        old_l, new_l = l[-10:-5].min(), l[-5:].min()
        values['前后高低点'] = f'高 {old_h:.2f} → {new_h:.2f}，低 {old_l:.2f} → {new_l:.2f} 元'
    if vwap and n and np.isclose(vwap[1], c[-1], atol=.005, rtol=0) and l[-1]-.005 <= vwap[0] <= h[-1]+.005:
        values['VWAP'] = f'{vwap[0]:.3f} 元，收盘偏离 {c[-1]/vwap[0]-1:+.2%}'
    if overhead:
        wall = overhead['wall']
        level = f'{wall:.2f} 元' if wall is not None else '未见集中区'
        values['成交分布近似'] = f"近 {overhead['days']} 日，上方量占 {overhead['above']:.1f}%，最近上方集中区 {level}"
    explanations = {
        'MACD':'12、26 日指数均线之差为 DIF，9 日信号线为 DEA。正柱表示 DIF 高于 DEA。',
        'RSI':'14 日 Wilder 平滑涨跌。高于 50 表示平滑涨幅大于跌幅。',
        'KDJ':'近 9 日价格区间中的收盘位置，K、D 按三期平滑，J 放大两线之差。初值和零振幅位置取 50。',
        'BOLL':'20 日收盘均值及上下两倍总体标准差，轨道宽度反映近期离散程度。',
        'ATR':'14 日 Wilder 平滑真实波幅，含隔夜跳空。括号内按当日收盘归一化。',
        'ADX':'14 日 Wilder 趋向强度。两条方向线中较高的一方表示占优方向。',
        'OBV':'近 20 日能量潮净变化，上涨日加成交量、下跌日减量、平盘记零。量纲跳变留空。',
        'RS':'本股 20 日涨跌幅减同日有效主板样本涨跌幅中位数，正值表示跑赢中位数。',
        '跳空':'连续两日的复权高低价区间完全分离时，给出截至当日收盘仍存在的价差。',
        '前后高低点':'比较相邻两个 5 日窗口的最高及最低价，可分别核对高点、低点是否抬高。',
        'VWAP':'同日快照成交额除以成交股数，核对日期、量额、收盘和高低范围，缺项留空。',
        '成交分布近似':'按历史收盘归集成交量，沿用决策台上方分价估算。重复换手也会计入。'}
    return dict(title='日线指标与价格结构', columns=['项目', '数值', '如何看'],
                rows=[[k, values.get(k, '—'), text] for k, text in explanations.items()],
                note='价格折算到研究日。缺交易日后重新预热指标。指数均线和平滑值从窗口内首段均值起算。')


def _vwaps(day, focus):
    folder = paths.day_dir(day)
    frame = sources.saved_table(folder/'market.csv', require_date=True)
    fields = {'amount', 'volume', 'low', 'high', 'close'}
    if frame is None or not fields.issubset(frame.columns):
        return {}
    frame = frame[frame.code.isin(focus)].set_index('code')
    mid = sources.saved_table(folder/'midday.csv', require_date=True)
    if mid is not None:
        mid = mid.set_index('code').reindex(frame.index)
        invalid = sources.invalid_amounts(frame, mid)
    else:
        invalid = {}
    result = {}
    for row in frame.itertuples():
        try:
            amount, volume, low, high, close = map(float, (row.amount, row.volume, row.low, row.high, row.close))
            if mid is not None and 'volume' in mid and volume < float(mid.at[row.Index, 'volume']):
                continue
        except (ValueError, TypeError):
            continue
        if row.Index in invalid or not all(math.isfinite(x) and x > 0 for x in (amount, volume, low, high, close)):
            continue
        avg = amount/volume/100
        if low <= close <= high and low-.005 <= avg <= high+.005:
            result[row.Index] = (avg, close)
    return result


def _matched_study(days, stages, closes, memberships):
    # 每个信号日用当日留档的研究范围，阶段及动量均只取到该日，结局另算。
    cells = defaultdict(list)
    missing = unpaired = neutral = 0
    eligible = [i for i in memberships if 5 <= i < len(days)-1]
    used = set()
    for i in eligible:
        indices = memberships[i]
        prices = closes[indices, i-5:i+2]
        stage = stages[indices, i]
        valid = np.isfinite(prices).all(axis=1) & (stage != 0)
        missing += int((~valid).sum())
        p = prices[valid]
        momentum = p[:,5]/p[:,0]-1
        outcome = p[:,-1]/p[:,5]-1
        neutral += int((np.abs(momentum) <= horizons.EPS).sum())
        for s in range(1, len(STAGES)):
            same = stage[valid] == s
            positive = outcome[same & (momentum > horizons.EPS)]
            negative = outcome[same & (momentum < -horizons.EPS)]
            if len(positive) and len(negative):
                cells[s].append((len(positive), len(negative), positive.mean(), negative.mean()))
                used.add(i)
            else:
                unpaired += len(positive)+len(negative)
    rows = []
    for s, values in sorted(cells.items()):
        totals = np.array(values)
        pos, neg = totals[:,2:].mean(axis=0)
        rows.append([STAGES[s], len(values), int(totals[:,0].sum()), int(totals[:,1].sum()),
                     f'{pos:+.2%}', f'{neg:+.2%}', f'{100*(pos-neg):+.2f}'])
    span = f'{days[min(eligible)]} 至 {days[max(eligible)]}' if eligible else '待积累'
    return dict(title='同日同阶段内，五日动量是否增加区分度',
                columns=['基础阶段', '配对日', '正组股次', '负组股次', '正组次日', '负组次日', '正减负（百分点）'], rows=rows,
                note=f'信号日 {span}，取当日已归档的主板股票。{len(eligible)} 个有快照且次日已到的日期中，{len(used)} 日可配对。'
                     f'阶段、连续价或次日收盘缺失 {missing} 股次，平盘 {neutral} 股次，单边无法配对 {unpaired} 股次。'
                     '按同日同阶段把前五日涨跌分正负组，分别均算信号收盘至次日收盘涨跌，再对配对日期等权。仅作样本内描述，未扣成本。')


def build(data, desk):
    day, stocks = desk['day'], desk['stocks']
    calendar = data.get('candleDays', [])
    days = calendar[:calendar.index(day)+1] if day in calendar else []
    market = data.get('market', {})
    today = market.get(day, {})
    periods = _periods(days, today.get('periodEnd', {}))
    minutes = _minute_rows(day, stocks)
    focus = set(desk.get('candidates', [])) | set(desk.get('extra', [])) | set(desk.get('top', [])) | minutes.keys()
    vwaps = _vwaps(day, focus)
    market_return = next((w['mid'] for w in today.get('width', {}).get('windows', []) if w['days'] == 20), None)
    codes = list(dict.fromkeys([*stocks, *(code for d in days for code in market.get(d, {}).get('rows', {}))]))
    indices = {code: j for j, code in enumerate(codes)}
    memberships = {i: [indices[c] for c in market[d]['rows']] for i, d in enumerate(days) if market.get(d, {}).get('rows')}
    all_stages = np.zeros((len(codes), len(days)), dtype='u1')
    all_closes = np.full(all_stages.shape, np.nan)
    counts, by_code = Counter(), {}
    for j, code in enumerate(codes):
        packed = data.get('candles', {}).get(code)
        if not days or not packed:
            if code in stocks:
                counts[STAGES[0]] += 1
                by_code[code] = dict(title='日线待积累', summary='缺研究日量价历史。', metrics=[], tables=[], notes=[])
            continue
        bars = _decode(packed, len(calendar), len(days))
        close, high, low, _, _ = bars
        stages, ceiling = _phases(close, high, low)
        all_closes[j], all_stages[j] = close, stages
        if code not in stocks:
            continue
        current = int(stages[-1])
        starts = np.flatnonzero(np.r_[True, stages[1:] != stages[:-1]])
        period_rows = [_period_row(name, spans, days, bars) for name, spans in periods.items()]
        title = STAGES[current]
        summary = '，'.join(f'{r[0]}线{r[2]}' for r in period_rows)
        if current:
            summary += f'。本阶段自 {days[starts[-1]]}，已观察 {len(days)-starts[-1]} 个交易日'
        detail = dict(title=title, summary=summary+'。', metrics=[], tables=[], notes=[])
        by_code[code] = detail
        counts[title] += 1
        if current:
            reference = ceiling[-1]
            prior_break = len(days) > 21 and close[-2] > ceiling[-2] * (1+horizons.EPS)
            if current == 5 or (current == 6 and prior_break and close[-1] < ceiling[-2]*(1-horizons.EPS)):
                reference = ceiling[-2]
            detail['metrics'] = [['比较平台上沿', f'{reference:.2f} 元']]
            condition = {1:'收盘突破前 20 日最高价，或收盘、5 日均线和 20 日均线形成同向排列时重新归类。',
                         2:'收盘、5 日均线、20 日均线不再依次由高到低时，上行排列失效。',
                         3:'收盘、5 日均线、20 日均线不再依次由低到高时，下行排列失效。',
                         4:f'后续收盘跌回本次上沿 {reference:.2f} 元以下，突破失效。',
                         5:f'后续收盘跌破回踩平台 {reference:.2f} 元，守住条件失效。',
                         6:f'收盘重新站上本次上沿 {reference:.2f} 元，重新核对突破。'}
            detail['notes'].append(condition[current])
        if code not in focus:
            changes = ' → '.join(f'{days[i]} {STAGES[stages[i]]}' for i in starts[-3:] if stages[i] or i)
            if changes:
                detail['notes'].append('近期阶段：'+changes+'。')
            continue
        detail['tables'] = [dict(title='已完成的量价周期', columns=['周期', '截至', '近三收盘', '三期动量', '本期振幅', '日均量比'],
                                 rows=period_rows, note='动量比较三期前收盘，振幅为本期高低差除以上期收盘。量比比较此前三期的日均量，跨显著因子跳变留空。')]
        detail['tables'].extend(_history(days, stages, close, starts))
        overhead = data.get('desk', {})
        wall = overhead.get('overhead', {}).get(code) if overhead.get('day') == day else None
        detail['tables'].append(_indicators(bars, market_return, vwaps.get(code), wall))
        if code not in minutes:
            detail['notes'].append('盘中 5、15、30、60 分钟连续快照待积累。')
    # 分钟原档独立于复权日线；缺日线的股票仍应展示已经计入汇总的区间。
    for code, rows in minutes.items():
        by_code[code]['tables'].append(dict(title='当日盘中快照', columns=['区间', '完整区间数', '最近区间', '首尾涨跌', '快照振幅', '增量（手）'],
                                            rows=rows, note='各时段从首档对齐，仅用区间内逐分钟连续有效的报价和增量。快照振幅只反映采到的价格。'))
    measured = len(stocks) - counts[STAGES[0]]
    return dict(title=f'{measured:,} 只可核日线阶段', summary=f'{day} 收盘，{counts[STAGES[4]]} 只突破前 20 日高点，{counts[STAGES[5]]} 只回踩守住，{counts[STAGES[6]]} 只突破失败。',
                metrics=[['股票数', f'{len(stocks):,}'], ['日线阶段待积累', str(counts[STAGES[0]])],
                         ['有完整盘中区间', f'{len(minutes)} 只' if minutes else '待积累']],
                tables=[dict(title='日线阶段分布', columns=['阶段', '只数'], rows=[[s, counts[s]] for s in STAGES],
                             note='收盘突破比较此前 20 日最高价。昨日突破后触及原平台并守住记回踩，收盘跌回平台下或当日冲过前高后收低记失败。其余按收盘、5 日和 20 日均线排列。'),
                        _matched_study(days, all_stages, all_closes, memberships)],
                notes=['日周月仅取已完成周期。搜索个股可查最近阶段切换和失效条件。重点股另列日线指标与同阶段历史对照。',
                       '历史表现只描述本股以往阶段，样本随可用行情窗口滚动，不参与名单排序。'], byCode=by_code)
