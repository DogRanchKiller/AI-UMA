"""收盘快照与独立的复权日线环境研究。"""
from collections import defaultdict
from math import isfinite, prod
from statistics import mean, median, stdev

import numpy as np

from . import board, horizons, lens_trend


def _pct(value):
    return '—' if value is None else f'{value:+.2f}%'


def _state(up, above):
    if above is None:
        return None
    if up >= .6:
        return '强势扩散' if above >= .5 else '弱势反弹'
    if up <= .4:
        return '强势回落' if above >= .5 else '弱势普跌'
    return '强势分化' if above >= .5 else '弱势整理'


def _session(snapshot):
    rows = snapshot.get('rows', {})
    moves = {code: row[2] for code, row in rows.items() if row[2] is not None and isfinite(row[2])}
    if not moves:
        return None
    width = snapshot.get('width', {})
    above, n = width.get('above20'), width.get('n')
    share = above / n if n and above is not None else None
    up = sum(x > 0 for x in moves.values()) / len(moves)
    return dict(moves=moves, up=up, above=share, state=_state(up, share), change=mean(moves.values()))


def _rotation(current, previous):
    groups = defaultdict(list)
    for code in current.keys() & previous.keys():
        old, new = previous[code], current[code]
        if new[1] and old[1] == new[1] and all(x is not None and isfinite(x) for x in (old[2], new[2])):
            groups[new[1]].append((old[2], new[2]))
    scores = {}
    for name, pairs in groups.items():
        if len(pairs) >= 3:
            yesterday, today = zip(*pairs)
            scores[name] = (mean(yesterday), mean(today), len(pairs))
    rows = []
    if scores:
        ranks = [{k: 1 + sum(other[i] > v[i] for other in scores.values()) for k, v in scores.items()}
                 for i in (0, 1)]
        for name in sorted(scores, key=lambda k: (ranks[1][k], k))[:5]:
            old, new, count = scores[name]
            rows.append([name, count, _pct(old), _pct(new), ranks[0][name], ranks[1][name]])
    return dict(title='行业领涨与轮动', columns=['行业', '可比股数', '昨日均涨跌', '今日均涨跌', '昨日名次', '今日名次'],
                rows=rows, note='两个相邻交易日取同股、同业的交集，每行业至少三股。按今日等权均涨跌列前五，行业空缺时可能采用本机归类。')


def _comparison(history, state):
    rows = []
    for horizon in (1, 3):
        matched, baseline = [], []
        for i, origin in enumerate(history[:-horizon]):
            if not origin or not origin['state']:
                continue
            following = history[i + 1:i + 1 + horizon]
            if all(following):
                change = (prod(1 + session['change'] / 100 for session in following) - 1) * 100
                baseline.append(change)
                if origin['state'] == state:
                    matched.append(change)
        for label, sample in [('同类环境', matched), ('全部可比日', baseline)]:
            if label == '同类环境' and state is None:
                rows.append([f'后{horizon}日', label, '—', '—', '—', '—', '—'])
                continue
            q = np.percentile(sample, [25, 50, 75]) if sample else [None] * 3
            rows.append([f'后{horizon}日', label, len(sample), _pct(mean(sample) if sample else None), *map(_pct, q)])
    return dict(title='历史同类环境后的市场涨跌', columns=['窗口', '对照组', '起点数', '均值', '下四分位', '中位', '上四分位'],
                rows=rows, note='起点按当晚环境归类，全部可比日含同类日。后市按每日有效快照股票等权均涨跌复合，只计截至研究日已走完整个窗口的样本。三日窗口可能重叠，未计交易成本。')


def _bar_observations(days, prices):
    """先逐日生成当时可得的环境和方法分组，再单独对齐未来结果。"""
    history = []
    signals = []
    changes = np.full(len(days), np.nan)
    volatilities = np.full(len(days), np.nan)
    recent_rows = []
    for i, day in enumerate(days):
        state = None
        eligible = np.zeros(prices.shape[1], dtype=bool)
        trend = eligible.copy()
        reversal = eligible.copy()
        if i >= 20:
            window = prices[i-20:i+1]
            eligible = np.isfinite(window).all(axis=0)
        if eligible.any():
            window = window[:, eligible]
            last = window[-1]
            daily = last / window[-2] - 1
            above = last > window[-20:].mean(axis=0) * (1 + horizons.EPS)
            state = _state(np.mean(daily > horizons.EPS), above.mean())
            changes[i] = daily.mean() * 100
            trend[eligible] = above & (last > window[0] * (1 + horizons.EPS))
            reversal[eligible] = (last < window[-6] * (1 - horizons.EPS)) & (daily > horizons.EPS)
            if i >= 4:
                volatilities[i] = changes[i-4:i+1].std(ddof=1)
        signals.append((eligible, trend, reversal))
        history.append(dict(state=state, change=changes[i]) if state else None)
        if i < len(days) - 5:
            continue
        if not state:
            recent_rows.append([day, '待核', 0, '—', '—', '—', '—', '—', '—'])
            continue
        highs = last > window[:-1].max(axis=0) * (1 + horizons.EPS)
        lows = last < window[:-1].min(axis=0) * (1 - horizons.EPS)
        direction = '—'
        if np.isfinite(changes[i-4:i+1]).all():
            move = (np.prod(1 + changes[i-4:i+1] / 100) - 1) * 100
            direction = ('上行' if move >= 1 else '下行' if move <= -1 else '横盘') + ' ' + _pct(move)
        volatility = '—'
        if np.isfinite(volatilities[i]):
            volatility = f'{volatilities[i]:.2f}%（历史不足）'
            prior = volatilities[max(0, i-60):i]
            if len(prior) == 60 and np.isfinite(prior).all():
                lo, hi = np.percentile(prior, [10, 90])
                band = '极高' if volatilities[i] > hi else '极低' if volatilities[i] < lo else '常态'
                volatility = f'{volatilities[i]:.2f}%（{band}）'
        recent_rows.append([day, state, int(eligible.sum()), _pct(changes[i]),
                            f'{(daily >= .05 - horizons.EPS).sum()} / {(daily <= -.05 + horizons.EPS).sum()}',
                            f'{highs.sum()} / {lows.sum()}', f'{above.mean():.1%}', direction, volatility])
    return history, signals, recent_rows


def _method_comparison(history, signals, prices, current_state):
    rows = []
    for h in (1, 3):
        groups = defaultdict(list)
        for i, origin in enumerate(history[:-h]):
            if not origin:
                continue
            eligible, trend, reversal = signals[i]
            matured = eligible & np.isfinite(prices[i+1:i+h+1]).all(axis=0)
            if not matured.any():
                continue
            outcome = (prices[i+h, matured] / prices[i, matured] - 1) * 100
            base = outcome.mean()
            for name, mask in [('趋势延续', trend), ('短跌转涨', reversal)]:
                selected = outcome[mask[matured]]
                if selected.size:
                    groups[origin['state'], name].append((selected.mean(), base, selected.size))
        for state in sorted({x['state'] for x in history if x}, key=lambda s: (s != current_state, s)):
            for name in ('趋势延续', '短跌转涨'):
                pairs = groups[state, name]
                row = [state, name, f'后{h}日', len(pairs)]
                if pairs:
                    own, base, count = np.array(pairs).T
                    row += [int(count.sum()), _pct(own.mean()), _pct(base.mean()), f'{(own-base).mean():+.2f}']
                else:
                    row += [0, '—', '—', '—']
                rows.append(row)
    return dict(title='日线重建 · 各环境下的方法观察', columns=['起点环境', '盘后分组', '窗口', '配对日', '有效股次', '组均涨跌', '同日基准', '差值（百分点）'],
                rows=rows, note='趋势延续取20日涨且站上20日线，短跌转涨取5日跌且当日涨。起点收盘分组，观察随后收盘涨跌。基准取同起点全部合格且窗口完整的股票，仅配对当日有组内观测的日期，先等权股票再等权日期。停牌、缺价剔除可能影响结果。窗口可能重叠，含隔夜跳空，未计成交限制及费用。')


def _bar_tables(data, desk):
    all_days = data.get('candleDays', [])
    days = [d for d in all_days if d <= desk['day']]
    candles = data.get('candles', {})
    if not days or not candles:
        return [], ['长序列待核，缺少本机已打包的复权日线。']
    # 跨日重放时，不能把只在研究日之后的快照才出现的股票加回样本。
    codes = set(desk.get('stocks', {}))
    for d, m in data['market'].items():
        if d <= desk['day']:
            codes.update(m.get('rows', {}))
    codes = sorted(c for c in codes if c in candles and board.is_main(c))
    if not codes:
        return [], ['长序列待核，研究日及此前快照中没有可匹配的主板日线。']
    prices = np.empty((len(days), len(codes)))
    for j, code in enumerate(codes):
        prices[:, j] = lens_trend._decode(candles[code], len(all_days), len(days))[0]
    history, signals, recent = _bar_observations(days, prices)
    state = history[-1]['state'] if history[-1] and days[-1] == desk['day'] else None
    comparison = _comparison(history, state)
    comparison.update(title='日线重建 · 同类环境后的市场涨跌', note='按研究日日线环境匹配。各后续日使用当天连续21根收盘完整股票的等权涨跌，复合成窗口。仅纳入研究日已成熟的窗口，全部可比日含同类日。')
    tape = dict(title='日线重建 · 最近五日环境', columns=['日期', '盘后环境', '连续样本', '等权涨跌', '涨／跌至少5%（只）', '20日新高／新低（只）', '站上20日线', '5日方向', '5日波动'],
                rows=recent, note='每日取连续21根有效复权收盘价。新高新低与此前20日收盘比。方向按等权日涨跌复合，五日涨跌达±1%归上行或下行。五日波动用日涨跌样本标准差，高于／低于此前60个波动值的90／10分位归极高／极低。')
    available = [d for d, item in zip(days, history) if item]
    span = f'{available[0]} 至 {available[-1]}' if available else '尚无完整窗口'
    coverage = (f'日线重建覆盖 {len(codes)} 个主板代码，{len(available)} 个可分类交易日（{span}）。代码来自截至研究日的近期快照，'
                '历史退市或未入近期快照的股票可能缺席，旧日ST身份无法逐日核实，有存续样本偏差。快照统计与日线重建各有自己的样本和分母。')
    return [tape, comparison, _method_comparison(history, signals, prices, state)], [coverage]


def build(data, desk):
    day = desk['day']
    dates = [d for d in data['dates'] if d <= day]
    market = data['market']
    history = [_session(market.get(d, {})) for d in dates]
    current = history[-1] if dates and dates[-1] == day else None
    bar_tables, bar_notes = _bar_tables(data, desk)
    if not current:
        return dict(title='市场环境待核', summary=f'{day} 缺少有效收盘快照。', metrics=[], tables=bar_tables, notes=bar_notes)
    state = current['state']
    moves = current['moves']
    run = 0
    for item in reversed(history):
        if not state or not item or item['state'] != state:
            break
        run += 1
    above = current['above']
    title = state or '均线宽度待核'
    metrics = [['可核连续日', f'{run} 个交易日' if state else '—'], ['有效报价', f'{len(moves)} 只'],
               ['上涨占比', f"{current['up']:.1%}"], ['站上20日线', f'{above:.1%}' if above is not None else '—'],
               ['等权均涨跌', _pct(current['change'])], ['个股涨跌中位', _pct(median(moves.values()))]]
    recent = history[-5:]
    vol = stdev(x['change'] for x in recent) if len(recent) == 5 and all(recent) else None
    metrics.append(['近5日市场日波动', f'{vol:.2f}%' if vol is not None else '—'])
    returns = np.array(list(moves.values()))
    counts = [int((returns <= -3).sum()), int(((returns > -3) & (returns < 0)).sum()), int((returns == 0).sum()),
              int(((returns > 0) & (returns < 3)).sum()), int((returns >= 3).sum())]
    distribution = dict(title='收盘涨跌分布', columns=['涨跌区间', '股数', '占比'],
                        rows=[[label, n, f'{n / len(moves):.1%}'] for label, n in zip(
                            ['跌至少3%', '跌不足3%', '平盘', '涨不足3%', '涨至少3%'], counts)], note='分母为当日涨跌有效的主板非ST股票。')
    previous = dates[-2] if len(dates) >= 2 else None
    changes = data.get('changes', {})
    grouped = defaultdict(list)
    for code, move in moves.items():
        today = changes.get(day, {}).get(code)
        prior = changes.get(previous, {}).get(code)
        if today and today[6] is not None and isfinite(today[6]) and today[6] > 0:
            grouped['放量' if today[6] >= 1 else '缩量'].append(move)
        if prior and prior[7] is not None and isfinite(prior[7]):
            grouped['前期上涨' if prior[7] > 0 else '前期平跌'].append(move)
    style = dict(title='量价与强弱风格', columns=['分组', '有效股数', '当日均涨跌'],
                 rows=[[label, len(grouped[label]), _pct(mean(grouped[label]) if grouped[label] else None)]
                       for label in ('放量', '缩量', '前期上涨', '前期平跌')],
                 note='当日成交量与此前5日均量比较，达到均量归放量。风格按上一交易日已知的20日涨跌分组。两种划分独立，缺数不入组。量比与20日涨跌采用日线视图精度。')
    rotation = _rotation(market[day]['rows'], market.get(previous, {}).get('rows', {}))
    tables = [distribution, style, rotation, _comparison(history, state)]
    observed = sum(item is not None for item in history)
    return dict(title=title, summary=f'{day} 上涨股票占 {current["up"]:.1%}，个股涨跌中位数为 {_pct(median(moves.values()))}。'
                f'本次有 {observed} 天收盘快照可供研究。', metrics=metrics, tables=tables + bar_tables,
                notes=['上涨占比达到60%为普涨，不超过40%为普跌。连续61日有有效价格的股票中，至少半数站上20日均线归强势背景。',
                       '连续日仅计可核快照，缺日即中断。波动为连续5日市场等权涨跌的样本标准差。短窗口同类日的分布仅供研究。', *bar_notes])
