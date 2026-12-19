"""专项 14。按指定收盘日重放，未收周月不参与方向判定。"""
from collections import Counter
from datetime import date, datetime, timedelta
from math import isfinite
from statistics import fmean

import numpy as np
import pandas as pd

from . import board, exchange_calendar, lens_trend, paths, trend_research, trend_trials
from .horizons import EPS
from .lab.archives import read_json

DELAYS = (0, *trend_trials.DELAYS, 30)
METHODS = ('突破次日', '等收盘越过突破日高点', '等回踩守住')


def _periods(days):
    last = date.fromisoformat(days[-1])
    nxt = exchange_calendar.next_session(last)
    ends = dict(week=bool(nxt and nxt.isocalendar()[:2] != last.isocalendar()[:2]),
                month=bool(nxt and nxt.month != last.month))
    return lens_trend._periods(days, ends)


def _background(unit, spans, days, bars):
    _, end, state, *_ = lens_trend._period_row(unit, spans, days, bars)
    text = f'{unit}线{state}（截至 {end}）'
    if end != days[-1]:
        text += f'，本{unit}暂态'
        if spans and np.isfinite(bars[0][spans[-1][1]-1]):
            change = bars[0][-1] / bars[0][spans[-1][1]-1] - 1
            text += f'{change:+.2%}'
    return state, text


def _wave(days, close, high, low, stages, levels):
    """近 20 日最近一次收盘突破锁定平台。盘中触及、收盘失守和恢复分别保留。"""
    hits = np.flatnonzero(stages[-20:] == 4)
    if not len(hits):
        stage = int(stages[-1])
        check = f'收盘突破前高 {levels[-1]:.2f} 元再核对启动'
        if stage in (2, 3):
            check = '收盘、5 日线与 20 日线的排列被打破时，当前日线方向失效'
        return lens_trend.STAGES[stage], {2: 1, 3: -1, 6: -1}.get(stage, 0), check

    i = len(days) - 20 + int(hits[-1])
    level = levels[i]
    floor = level * (1 - EPS)
    state, direction = '启动观察', 1
    events = []
    if len(hits) > 1:
        previous = len(days) - 20 + int(hits[-2])
        prior = levels[previous]
        if np.any(close[previous+1:i] < prior * (1 - EPS)):
            events.append(f'{days[previous]} 突破后曾失守 {prior:.2f} 元')
            state = '失守后再突破'
        elif np.any(low[previous+1:i] <= prior * (1 + EPS)):
            events.append(f'{days[previous]} 突破后回踩守住 {prior:.2f} 元')
            state = '回踩后再突破'
    events.append(f'{days[i]} 突破 {level:.2f} 元')
    lost = False
    recovery = None
    for j in range(i+1, len(days)):
        if close[j] < floor:
            if not lost:
                events.append(f'{days[j]} 失守')
            state, direction, lost = '原平台失守', -1, True
            recovery = None
        elif lost:
            events.append(f'{days[j]} 收回')
            state, direction, lost = '失守后收回', 0, False
            recovery = high[j]
        elif low[j] <= level * (1 + EPS):
            if state != '回踩守住':
                events.append(f'{days[j]} 回踩守住')
            state, direction = '回踩守住', 1
            recovery = high[j]
        elif recovery is not None:
            if close[j] > recovery * (1 + EPS):
                events.append(f'{days[j]} 恢复上行')
                state, direction, recovery = '恢复上行', 1, None
        elif stages[j] == 2:
            state, direction = '上行延续', 1
        elif stages[j] in (3, 6):
            state, direction = '平台上方转弱', -1
        else:
            state, direction = '平台上方整理', 0
    if lost:
        check = f'原突破已失效，收盘收回 {level:.2f} 元后重新观察'
    else:
        check = f'收盘低于 {level:.2f} 元，原突破失效'
        if recovery is not None:
            check += f'，收盘越过 {recovery:.2f} 元再核对恢复'
    return state, direction, ' → '.join(events) + '。' + check


def _conflict(month, week, direction):
    signs = {'连续走高': 1, '连续走低': -1}
    m, w = signs.get(month, 0), signs.get(week, 0)
    if m * w < 0:
        return True, '周月分歧，周级修复，月级反转待确认' if w > 0 else '周月分歧，长线上行中波段转弱'
    if '待积累' in (week, month):
        return False, '周期资料不足，跨周期结论待核'
    if direction * (w or m) < 0:
        return True, '周期分歧，逆势反弹待确认' if direction > 0 else '周期分歧，日线转弱，复核波段支撑'
    if m == w == direction and direction:
        return False, '日周月同向走高' if direction > 0 else '日周月同向走低'
    return False, '方向未完全一致，等待结构确认'


def _book(day):
    """只接收目标分钟内已到达的腾讯档。相同代码跨两个采样池只取首次有效档。"""
    book = {}
    for n in DELAYS:
        minute = (datetime.fromisoformat(day) + timedelta(hours=9, minutes=30+n)).strftime('%H:%M')
        for pool in ('slots', 'radar'):
            slot = read_json(paths.DATA/'minute'/day/pool/(minute.replace(':', '')+'.json'))
            if (not isinstance(slot, dict) or slot.get('day') != day or slot.get('minute') != minute
                    or slot.get('source') != '腾讯' or not isinstance(slot.get('rows'), dict)):
                continue
            for code, row in slot['rows'].items():
                if not isinstance(row, dict) or row.get('issues') != []:
                    continue
                try:
                    stamp = datetime.strptime(row['quote_at'], '%Y%m%d%H%M%S').replace(tzinfo=trend_trials.BJ)
                    received = datetime.fromisoformat(row['collected_at'])
                    if (received.tzinfo is None or received < stamp or stamp.strftime('%Y-%m-%d %H:%M') != day+' '+minute
                            or received.astimezone(trend_trials.BJ).replace(second=0, microsecond=0) != stamp.replace(second=0)):
                        continue
                    ask, size, pre, upper = (float(row[k]) for k in ('ask','ask_volume','preclose','limit_up'))
                    if not all(map(isfinite, (ask, size, pre, upper))) or pre <= 0 or upper != board.limit_up(pre):
                        continue
                    if ask == upper or (ask == size == 0 and row.get('price') == upper):
                        ask = None
                    elif size < 1 or not board.limit_down(pre) <= ask < upper:
                        continue
                    book.setdefault((code, n), (ask, pre, stamp.strftime('%H:%M:%S')))
                except (ValueError, TypeError, KeyError, OverflowError):
                    continue
    return book


def _exit(path, horizon):
    """对照共用同一退出日。收盘跌停后，从下一交易日开盘起顺延。"""
    for j in range(horizon-1, len(path)):
        bar = path[j]
        if bar.halt:
            continue
        if not isfinite(bar.close):
            return None
        price = bar.close if j == horizon-1 else bar.open
        if price > board.limit_down(round(bar.preclose, 2)):
            return j, price * bar.adj
    return None


def _trade(path, entry, price, sale):
    # 只比较入场后的收盘浮盈。顺延退出当天按开盘卖出，不能把当天收盘放进高点。
    end, value = sale
    cost = price * path[entry].adj
    net = value / cost - 1 - trend_trials.FEE
    peak = max((b.close*b.adj/cost - 1 - trend_trials.FEE for b in path[entry:end]
                if isfinite(b.close)), default=0.)
    return net, max(0., peak-net) if peak > 0 else 0.


def _comparison(trades):
    stats = {}
    for label, samples in trades.items():
        matched = [(a, b) for a, b in samples if a is not None and b is not None]
        values = [b for _, b in matched]
        stats[label] = dict(pairs=len(matched), traded=sum(b is not None for _, b in samples),
                            mean=fmean(b[0] for b in values) if values else None,
                            delta=fmean(b[0]-a[0] for a,b in matched) if matched else None,
                            giveback=fmean(b[1] for b in values) if values else None,
                            reversed=sum(b[1] > 0 and b[0] < 0 for b in values),
                            missed=sum(a[0] > 0 and b is None for a,b in samples if a is not None),
                            avoided=sum(a[0] < 0 and b is None for a,b in samples if a is not None))
    return stats


def _review(events, market, days, details):
    """仅从历史当日主板档取突破。先锁定事件，再看五日内首次越过突破日高点及失守。"""
    outcomes = []
    delays = []
    missed = failed = unknown = 0
    books = {}
    methods = {name: [] for name in METHODS}
    delayed = {n: [] for n in DELAYS}
    matched_delays = {n: [] for n in trend_trials.DELAYS}
    coverage = {n: Counter() for n in DELAYS}
    full = {n: [] for n in DELAYS}
    triggered = Counter()
    blocked = Counter()
    by_day = Counter()
    for i, code, level, week_up in events:
        day = days[i+1]
        if day not in books:
            books[day] = _book(day)
        by_day[day] += 1
        bars = market.reindex(pd.MultiIndex.from_product([days[i:], [code]])).itertuples(index=False)
        start = next(bars)
        path = list(bars)
        first = path[0]
        short_sale = _exit(path, 2) if isfinite(first.open) else None
        open_trade = None
        if short_sale and first.open < board.limit_up(round(first.preclose, 2)):
            open_trade = _trade(path, 0, first.open, short_sale)
        quotes, records, settled = {}, [], {}
        for n in DELAYS:
            item = books[day].get((code, n))
            if not item or not isfinite(first.open) or abs(item[1]-first.preclose) > .005:
                continue
            ask, _, stamp = item
            if ask is None:
                coverage[n]['blocked'] += 1
                if short_sale:
                    delayed[n].append((open_trade, None))
                records.append(f'{stamp} 涨停排队待核')
                continue
            quotes[n] = ask
            coverage[n]['valid'] += 1
            note = f'{stamp} 卖一 {ask:.2f}'
            if short_sale:
                trade = _trade(path, 0, ask, short_sale)
                settled[n] = trade
                delayed[n].append((open_trade, trade))
                note += f'，至 {days[i+1+short_sale[0]]} 净收益 {trade[0]:+.2%}'
            else:
                note += '，退出待核'
            records.append(note)
        if records:
            details.setdefault(code, []).append(f'{day} 延迟模拟，' + '，'.join(records) + '。')
        if open_trade and all(n in settled for n in matched_delays):
            for n in matched_delays:
                matched_delays[n].append((open_trade, settled[n]))
        if len(path) < 5:
            continue
        result = trend_trials._outcome(dict(close=start.close, adj=start.adj, platform=level), path, {})
        if 5 not in result['price']:
            unknown += 1
            continue
        confirmed = False
        entries = {METHODS[0]: 0}
        for age, bar in enumerate(path[:5], 1):
            if bar.close * bar.adj < level * start.adj * (1 - EPS):
                failed += 1
                break
            if age <= 3 and bar.low * bar.adj <= level * start.adj * (1 + EPS):
                entries.setdefault(METHODS[2], age)
            if not confirmed and bar.close * bar.adj > start.high * start.adj * (1 + EPS):
                confirmed = True
                delays.append(age)
                if age <= 3:
                    entries[METHODS[1]] = age
        sale = _exit(path, 5)
        baseline = None
        for name in METHODS:
            trade = None
            if name in entries:
                triggered[name] += 1
                j = entries[name]
                if path[j].open >= board.limit_up(round(path[j].preclose, 2)):
                    blocked[name] += 1
                elif sale:
                    trade = _trade(path, j, path[j].open, sale)
            if sale:
                if name == METHODS[0]:
                    baseline = trade
                methods[name].append((baseline, trade))
        if sale:
            for n, ask in quotes.items():
                full[n].append(_trade(path, 0, ask, sale)[0])
        if not confirmed and result.get('net', 0) > 0:
            missed += 1
        outcomes.append((week_up, result))
    stats = dict(known=len(outcomes), missing=unknown, failed=failed, missed=missed,
                 confirmed=len(delays), mean_days=fmean(delays) if delays else None)
    for name, group in [('日线突破', outcomes), ('周线走高', [(w, r) for w, r in outcomes if w])]:
        net = [r['net'] for _, r in group if 'net' in r]
        stats[name] = dict(count=len(net), mean=fmean(net) if net else None)
    stats['methods'] = _comparison(methods)
    for label, group in methods.items():
        m = stats['methods'][label]
        m.update(triggered=triggered[label], blocked=blocked[label], settled=len(group),
                 cash_mean=fmean(b[0] if b else 0. for _, b in group) if group else None)
    stats['delay'] = {}
    stats['common'] = {str(n): item for n, item in _comparison(matched_delays).items()}
    stats['by_day'] = dict(sorted(by_day.items()))
    for n, comparison in _comparison(delayed).items():
        stats['delay'][str(n)] = dict(count=len(full[n]), mean=fmean(full[n]) if full[n] else None,
                                      eligible=len(events), valid=coverage[n]['valid'], blocked=coverage[n]['blocked'],
                                      coverage=coverage[n]['valid']/len(events) if events else None,
                                      short=comparison)
    return stats


def _evidence(review):
    lines = []
    common = review['common']
    if common['5']['pairs']:
        lines.append(f"开盘及 5、10、15 分钟均可模拟的同一批 {common['5']['pairs']} 股次，T+1 净收益较开盘分别为 "
                     + '、'.join(f"{v['delta']*100:+.2f}" for v in common.values()) + ' 个百分点。')
    for label, m in review['methods'].items():
        if not m['settled']:
            continue
        text = (f"{label}，触发 {m['triggered']}，涨停受阻 {m['blocked']}，共同到期 {m['settled']} 中模拟成交 {m['traded']}，"
                f"含留现平均 {m['cash_mean']:+.2%}，错失盈利 {m['missed']}，避开亏损 {m['avoided']}。")
        if m['pairs']:
            text += (f"与突破次日开盘均能入场 {m['pairs']} 股次，净收益差 {m['delta']*100:+.2f} 个百分点，"
                     f"平均回吐 {m['giveback']*100:.2f} 个百分点，盈转亏 {m['reversed']}。")
        lines.append(text)
    for n, d in review['delay'].items():
        if not d['eligible']:
            continue
        paired = d['short']
        text = (f"开盘后 {n} 分钟，卖一有效 {d['valid']}/{d['eligible']}（{d['coverage']:.1%}），"
                f"涨停排队待核 {d['blocked']}，缺档或未通过校验 {d['eligible']-d['valid']-d['blocked']}。"
                f"T+1 可结算 {paired['traded']}，与开盘配对 {paired['pairs']}。")
        if d['blocked']:
            text += f"按涨停留现模拟，错过盈利 {paired['missed']}，避开亏损 {paired['avoided']}。"
        if paired['pairs']:
            text += (f"配对净收益 {paired['mean']:+.2%}，较开盘 {paired['delta']*100:+.2f} 个百分点，"
                     f"平均回吐 {paired['giveback']*100:.2f} 个百分点，盈转亏 {paired['reversed']}。")
        text += f"五日到期 {d['count']} 股次，净收益 {d['mean']:+.2%}。" if d['count'] else '五日收益待核。'
        lines.append(text)
    return lines


def _pending_book(result, day):
    """没有今天收盘时，只核前一交易日突破股的真实盘口，不推算收益。"""
    book = _book(day)
    if not book:
        return
    markets = trend_research._markets(paths.DATA, day, result['gaps'])
    if not markets:
        return
    prev = max(markets)
    if exchange_calendar.next_session(date.fromisoformat(prev)) != date.fromisoformat(day):
        return
    end = date.fromisoformat(prev)
    days = [str(d) for d in (end-timedelta(days=i) for i in range(60, -1, -1))
            if exchange_calendar.is_session(d)][-21:]
    if len(days) != 21:
        return
    try:
        grid = trend_research._grid(paths.DATA, days, sorted(markets[prev]))
    except (OSError, ValueError, KeyError, AttributeError, EOFError):
        result['gaps'].append('前一日突破证据不足，盘口覆盖待核。')
        return
    codes = []
    for code, values in grid.items():
        close, high, low, _, adj = values.T
        if not np.isclose(close[-1], markets[prev][code]['close'], atol=.0001, rtol=0):
            continue
        if lens_trend._phases(close*adj, high*adj, low*adj)[0][-1] == 4:
            codes.append(code)
    if not codes:
        return
    coverage = []
    for n in DELAYS:
        valid = sum((code,n) in book and book[code,n][0] is not None for code in codes)
        coverage.append(f'{n} 分钟 {valid}/{len(codes)}（{valid/len(codes):.1%}）')
    result['summary'] += f' {prev} 突破股在 {day} 开盘后有效卖一覆盖，' + '、'.join(coverage) + '。'
    result['sources'].extend([f'data/daily/{prev}/market.csv 和 data/bars.csv.gz', f'data/minute/{day}/slots、radar'])
    result['gaps'].append('仅核实早盘报价，缺档或涨停排队未计有效卖一。无正式日线，成交与收益待核。')


def build(day: str) -> dict:
    last = date.fromisoformat(day)
    now = datetime.now(trend_trials.BJ)
    gaps = []
    result = dict(summary=f'{day} 收盘待核，暂不判断趋势。', rows=[], gaps=gaps,
                  sources=[f'data/daily/{day}/market.csv'])
    if last > now.date() or (last == now.date() and now.hour < 15) or not exchange_calendar.is_session(last):
        gaps.append('未到正式收盘或交易日待核，日周月仅为暂态。')
        return result
    if not (paths.DATA/'daily'/day/'market.csv').is_file():
        gaps.append('缺当日正式收盘档，盘中日线为暂态，不沿用旧收盘。')
        _pending_book(result, day)
        return result
    markets = trend_research._markets(paths.DATA, day, gaps)
    if not markets.get(day):
        gaps.append('当日主板收盘档不完整或缺少有效个股。')
        return result
    earlier = date.fromisoformat(min(markets)) - timedelta(days=1)
    markets.update(trend_research._markets(paths.DATA, str(earlier), gaps))
    days = [str(d) for d in (last - timedelta(days=i) for i in range(195, -1, -1))
            if exchange_calendar.is_session(d)]
    result['sources'].append('data/bars.csv.gz（日线及复权因子）')
    try:
        market = trend_trials._market(paths.DATA, days)
    except (OSError, ValueError, KeyError, AttributeError, EOFError):
        gaps.append('日线档损坏或字段不全。')
        return result
    if market.empty or len(days) < 21:
        gaps.append('缺有效日线或不足 21 个交易日。')
        return result
    dates = {days.index(d): q for d, q in markets.items() if d in days}
    periods = {i: _periods(days[:i+1]) for i in dates}
    periods_now = periods[len(days)-1]
    codes = sorted(set().union(*dates.values()))
    fields = ['close', 'high', 'low', 'volume', 'adj']
    index = pd.MultiIndex.from_product([days, codes])
    grid = market[fields].reindex(index).to_numpy().reshape(len(days), len(codes), len(fields))
    counts, events = Counter(), []
    for k, code in enumerate(codes):
        raw, high, low, volume, adj = grid[:, k].T
        close, high, low = raw * adj, high * adj, low * adj
        stages, levels = lens_trend._phases(close, high, low)
        for i, quotes in dates.items():
            if i+1 >= len(days) or stages[i] != 4 or code not in quotes:
                continue
            if not np.isclose(raw[i], quotes[code]['close'], atol=.0001, rtol=0):
                continue
            week = lens_trend._period_row('周', periods[i]['周'], days, (close, high, low, volume, adj))[2]
            events.append((i, code, levels[i] / adj[i], week == '连续走高'))
        if code not in markets[day]:
            continue
        quote = markets[day][code]
        row = dict(code=code, title=f"{quote['name']} {code[2:]}", detail='日线待核，近 21 日有缺档、停牌或收盘价不符。')
        result['rows'].append(row)
        if not stages[-1] or not np.isclose(raw[-1], quote['close'], atol=.0001, rtol=0):
            counts['待核'] += 1
            continue
        bars = (close, high, low, volume, adj)
        month, mt = _background('月', periods_now['月'], days, bars)
        week, wt = _background('周', periods_now['周'], days, bars)
        wave, sign, check = _wave(days, close/adj[-1], high/adj[-1], low/adj[-1], stages, levels/adj[-1])
        conflict, why = _conflict(month, week, sign)
        counts['分歧'] += int(conflict)
        counts['周期待核'] += int('待积累' in (month, week))
        counts[wave] += 1
        phase = lens_trend.STAGES[stages[-1]]
        if wave != phase:
            phase += f'，{wave}'
        row['detail'] = (f'{day} 收盘 {raw[-1]:.2f} 元，日线{phase}。'
                         f'{mt}。{wt}。{why}。{check}。')
    known = len(markets[day]) - counts['待核']
    result['summary'] = (f'{day} 历史回放，主板 {len(markets[day])} 只，日线可核 {known} 只，'
                         f"周期分歧 {counts['分歧']} 只，回踩守住 {counts['回踩守住']} 只，恢复上行 {counts['恢复上行']} 只。")
    if counts['待核'] or counts['周期待核']:
        gaps.append(f"日线待核 {counts['待核']} 只，另有 {counts['周期待核']} 只完整周月资料不足。")
    result['counts'] = dict(counts)
    details = {}
    review = result['review'] = _review(events, market, days, details)
    for row in result['rows']:
        row['detail'] += ''.join(details.get(row['code'], ()))
    result['sources'].extend([f'近 {len(dates)} 批主板收盘档，{days[min(dates)]} 至 {day}',
                              'data/minute/日期/slots、radar 取 09:30、09:35、09:40、09:45、10:00 同分钟卖一，缺档不补价。',
                              '个人延迟从开盘算，分母为已有次交易日的全部突破股次。T+1 按入场后下一交易日收盘退出，跌停顺延。',
                              '确认对照在突破后前三日内、首次失守前观察。确认后下一开盘入场，统一第五日收盘退出，未触发或涨停留现。模拟往返扣费 0.3%。',
                              '错失和避开按未入场时基准盈亏计次。回吐按最高正收盘浮盈与退出净收益之差计，无浮盈记零。'])
    result['sources'].extend(_evidence(review))
    gaps.append('历史重算，未计入前向验证。跟踪近 20 日最近突破，样本可能重叠。')
    if review['known']:
        result['summary'] += (f" 历史突破 {review['known']} 股次，五日内收盘越过突破日高点 {review['confirmed']} 次，"
                              f"失守原平台 {review['failed']} 次，失守前未确认且开盘模拟盈利 {review['missed']} 次。")
        if review['mean_days'] is not None:
            result['summary'] += f"平均确认耗时 {review['mean_days']:.1f} 个交易日。"
        result['sources'].append('第五日收盘跌停时顺延至可卖开盘。周线走高仅作对照。')
        for label in ('日线突破', '周线走高'):
            group = review[label]
            if group['count']:
                result['summary'] += f"{label} {group['count']} 股次模拟平均净收益 {group['mean']:+.2%}。"
        if review['日线突破']['count'] < review['known']:
            gaps.append('部分样本退出尚未确认，未计入净收益。')
    else:
        gaps.append('暂无满五日且连续可核的历史突破样本。')
    if review['missing']:
        gaps.append(f"另有 {review['missing']} 股次后续五日不完整，未计入统计。")
    if review['by_day']:
        result['summary'] += ' 开盘后 5、10、15 分钟有效卖一覆盖分别为 ' + '、'.join(
            f"{review['delay'][str(n)]['coverage']:.1%}" for n in trend_trials.DELAYS) + '。'
        if not review['common']['5']['pairs']:
            gaps.append('暂无开盘和 5、10、15 分钟均可模拟且已到期的共同样本。')
    if any(v['count'] < v['eligible'] for v in review['delay'].values()):
        gaps.append('延迟报价或退出记录不全，缺档不计收益，卖一采样不保证成交。各时点配对样本可能不同。')
    return result
