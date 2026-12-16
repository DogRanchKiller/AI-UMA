"""收盘后的正反案例对照。起点截面和后续路径分别计算。"""
from __future__ import annotations

import base64
import csv
import gzip
from collections import defaultdict
from math import isfinite, log
from statistics import median

import numpy as np

from . import board, evidence, paths
from .lab import archives


WINDOWS = {1: 7, 3: 10, 5: 12, 20: 20, 60: 30}
KINDS = ('大涨', '持续走强', '突破成功', '突破失败', '严重回撤', '四榜漏选')
MISSING = '缺资料'


def _history(data, cutoff):
    """展开 horizons 的日线，与发现页使用相同的字节平面、收盘差分和复权变点。"""
    if not data.get('candles'):
        days = data['dates']
        n = sum(d <= cutoff for d in days)
        series = {}
        for code, values in data['price'].items():
            price = np.asarray(values[:n], dtype=float)
            price[~np.isfinite(price) | (price <= 0)] = np.nan
            series[code] = (price, None)
        return days[:n], series
    days = data['candleDays']
    n = sum(d <= cutoff for d in days)
    series = {}
    for code, (encoded, turns) in data['candles'].items():
        if not board.is_main(code):
            continue
        planes = np.frombuffer(gzip.decompress(base64.b64decode(encoded)), 'u1').reshape(24, len(days))
        cents = planes[12:16, :n].T.copy().view('<i4').ravel().cumsum()
        scale = np.full(n, np.nan)
        for k, (i, factor) in enumerate(turns):
            if i >= n:
                break
            end = turns[k + 1][0] if k + 1 < len(turns) else n
            scale[i:end] = factor
        price = cents * scale / 100
        volume = planes[16:, :n].T.copy().view('<i8').ravel() / 100
        price[(cents <= 0) | (volume <= 0)] = np.nan
        # 成交量跨除权变点不直接比较。
        ratio = np.full(n, np.nan)
        if n >= 6:
            vols = np.lib.stride_tricks.sliding_window_view(volume, 6)
            factors = np.lib.stride_tricks.sliding_window_view(scale, 6)
            valid = (vols.min(axis=1) > 0) & np.isfinite(factors).all(axis=1) & (factors.max(axis=1) == factors.min(axis=1))
            np.divide(vols[:, -1], vols[:, :-1].mean(axis=1), out=ratio[5:], where=valid)
        series[code] = (price, ratio)
    return days[:n], series


def _starting_universe(day, market):
    rows = market.get('rows', {})
    if rows:
        return {c: r[0] for c, r in rows.items() if board.is_main(c) and board.tradable_name(r[0])}, '全市场快照'
    names = {}
    for file in (paths.DATA / 'themes' / f'{day}.csv', paths.DATA / 'daily' / day / 'picks.csv'):
        try:
            with file.open(encoding='utf-8-sig', newline='') as stream:
                for row in csv.DictReader(stream):
                    code, name = row.get('code', ''), row.get('name', '')
                    if board.is_main(code) and board.tradable_name(name):
                        names[code] = name
        except (OSError, UnicodeError, csv.Error):
            continue
    return names, '仅当日涨停档或四榜'


def _starts(i, days, data, series, sectors):
    day = days[i]
    market = data['market'].get(day, {})
    names, scope = _starting_universe(day, market)
    rows = market.get('rows', {})
    result = {}
    for code, name in names.items():
        if code not in series:
            continue
        price, ratio = series[code]
        if i >= len(price) or not np.isfinite(price[i]):
            continue
        row = rows.get(code)
        industry = sectors.get(code)
        # 发现页可能用最新 info.csv 回填行业，只有整张快照未回填时才认这一列。
        if not industry and row and market.get('fallback') == 0 and row[1]:
            industry = row[1]
        momentum = None
        if i >= 5 and np.isfinite(price[i-5:i+1]).all():
            momentum = (price[i] / price[i-5] - 1) * 100
        level = None
        prior = price[max(0, i-20):i]
        if len(prior) == 20 and np.isfinite(prior).all():
            level = prior.max()
        vol = ratio[i] if ratio is not None and np.isfinite(ratio[i]) else None
        net = row[5] if row and market.get('flow') else None
        label = market.get('lists', {}).get(code) or ('榜外' if market.get('complete') else '名单待核')
        result[code] = dict(name=name, industry=industry, momentum=momentum, vol=vol, price=price[i],
                            level=level, net=net, source=market.get('flow'), label=label)
    return result, scope


def _outcomes(starts, series, i, n):
    outcomes = {}
    for code, start in starts.items():
        prices = series[code][0][i:i+n+1]
        if len(prices) != n+1 or not np.isfinite(prices).all():
            continue
        gain = (prices[-1] / prices[0] - 1) * 100
        draw = (prices / np.maximum.accumulate(prices) - 1).min() * 100
        big = gain >= WINDOWS[n] - 1e-8
        up_days = np.count_nonzero(prices[1:] > prices[:-1] * (1 + 1e-10))
        level = start['level']
        broke = level is not None and prices[0] > level * (1+1e-8)
        flags = (big, n >= 3 and big and up_days >= n * .6 and prices[1:].min() >= prices[0],
                 broke and prices[-1] > prices[0] and prices[1:].min() >= level,
                 broke and prices[-1] < level, draw <= -10 + 1e-8, big and start['label'] == '榜外')
        outcomes[code] = (gain, draw, flags)
    return outcomes


def _pair(code, starts, outcomes):
    ref = starts[code]
    if not ref['industry'] or ref['momentum'] is None:
        return None
    matches = []
    for other, (gain, _, _) in outcomes.items():
        peer = starts[other]
        if other == code or gain > 1e-8 or peer['industry'] != ref['industry'] or peer['momentum'] is None:
            continue
        distance = abs(peer['momentum'] - ref['momentum'])
        if distance > 5:
            continue
        if ref['vol'] is not None:
            if peer['vol'] is None or not .5 <= peer['vol'] / ref['vol'] <= 2:
                continue
            distance += abs(log(peer['vol'] / ref['vol']))
        matches.append((distance, other))
    return min(matches)[1] if matches else None


def _pct(value):
    return MISSING if value is None else f'{value:+.2f}%'


def build(data, desk) -> dict:
    days, series = _history(data, desk['day'])
    # 先定每个期限最近五个已到期的收盘窗口，再看其中哪些股票上涨或下跌。
    windows = {n: list(range(max(0, len(days)-n-5), max(0, len(days)-n))) for n in WINDOWS}
    origins = sorted({i for indices in windows.values() for i in indices})
    sector_days = archives.industries(paths.DATA / 'research' / 'model-lab' / 'sources', [days[i] for i in origins])
    origins_data = {}
    for i in origins:
        sectors = {}
        for groups in sector_days.get(days[i], {}).values():
            sectors.update({c: f'证监会行业 {v}' for c, v in groups.items()})
        origins_data[i] = _starts(i, days, data, series, sectors)

    distribution, examples, details = [], [], defaultdict(list)
    pair_count = total = 0
    for n, indices in windows.items():
        counts = [0] * len(KINDS)
        candidates = [[] for _ in KINDS]
        observed = {}
        gains = []
        scope_counts = defaultdict(int)
        complete_lists = known_break = 0
        for i in indices:
            starts, scope = origins_data[i]
            outcomes = _outcomes(starts, series, i, n)
            observed[i] = outcomes
            scope_counts[scope] += len(outcomes)
            for code, (gain, draw, flags) in outcomes.items():
                gains.append(gain)
                complete_lists += bool(data['market'].get(days[i], {}).get('complete'))
                level = starts[code]['level']
                known_break += int(level is not None and series[code][0][i] > level * (1+1e-8))
                for k, hit in enumerate(flags):
                    if hit:
                        counts[k] += 1
                        rank = -draw if k == 4 else -gain if k == 3 else gain
                        candidates[k].append((-rank, -i, code))
        distribution.append([f'{n} 日', len(gains), scope_counts['全市场快照'], scope_counts['仅当日涨停档或四榜'],
                             _pct(median(gains)) if gains else '—', known_break, complete_lists, *counts[:-1],
                             counts[-1] if complete_lists else '待核'])
        total += len(gains)
        for k, group in enumerate(candidates):
            seen = set()
            for _, minus_i, code in sorted(group):
                if code in seen:
                    continue
                i = -minus_i
                starts, scope = origins_data[i]
                outcomes = observed[i]
                peer = _pair(code, starts, outcomes)
                gain, draw, _ = outcomes[code]
                start_day, end_day = days[i], days[i+n]
                examples.append([KINDS[k], n, start_day, end_day, code, starts[code]['name'], _pct(gain), _pct(draw),
                                 peer or '无匹配', _pct(outcomes[peer][0]) if peer else '—'])
                pair_count += int(peer is not None)
                for current, role in [(code, KINDS[k])] + ([(peer, '未涨对照')] if peer else []):
                    s = starts[current]
                    result_gain, result_draw, _ = outcomes[current]
                    details[current].append((start_day, end_day, n, role, s, scope, result_gain, result_draw,
                                             peer if current == code else code))
                seen.add(code)
                if len(seen) == 2:
                    break

    # 无同源收盘净额时，仅为展示的样本取起点当日已落档的日终资金。
    missing_flows = defaultdict(set)
    for code, cases in details.items():
        for start_day, _, _, _, s, *_ in cases:
            if s['net'] is None:
                missing_flows[start_day].add(code)
    ft = {day: evidence._ft(day, '1530', codes)[0] for day, codes in missing_flows.items()}
    by_code = {}
    for code, cases in details.items():
        rows = []
        for start_day, end_day, n, role, s, scope, gain, draw, other in cases:
            net, source = s['net'], s['source']
            if net is None:
                net, source = ft.get(start_day, {}).get(code), 'FTShare 日终'
            flow = MISSING if net is None or not isfinite(net) else f'{source} {net / 10000:+,.1f} 万元'
            above = (s['price'] / s['level'] - 1) * 100 if s['level'] is not None else None
            rows.append([role, start_day, end_day, n, s['industry'] or MISSING, _pct(s['momentum']), _pct(above),
                         f"{s['vol']:.2f} 倍" if s['vol'] is not None else MISSING, flow, s['label'], scope,
                         _pct(gain), _pct(draw), other or '无匹配'])
        by_code[code] = dict(title=f'{cases[-1][4]["name"]} · 正反复盘', summary='按起点查当时证据，按终点查后来走势。',
                             metrics=[['展示记录', str(len(rows))]], tables=[dict(title='起点证据与后续结果',
                             columns=['角色', '起点', '终点', '交易日', '起点行业', '起点近5日涨跌', '起点比前20日收盘高点', '起点量/前5日均量',
                                      '起点收盘资金', '起点四榜', '起点范围', '期末涨跌', '最大回撤', '配对代码'],
                             rows=rows, note='量与前五日均量比较，遇缺日或除权变点留缺。')], notes=[])
    return dict(title=f'{total:,} 个已到期股次，{pair_count} 条案例有未涨对照' if total else '尚无可核的到期案例',
                summary='每个期限查看最近五个已到期窗口。逐股比较起点到终点的复权收盘，缺一天就跳过该股该窗口。',
                metrics=[['复盘截至', desk['day']], ['完成窗口股次', f'{total:,}'], ['展示案例', str(len(examples))],
                         ['配到未涨同业', str(pair_count)]],
                tables=[dict(title='按持有期查看分布', columns=['期限', '有效股次', '快照股次', '仅涨停档或四榜股次',
                             '涨跌中位数', '起点突破股次', '四榜完整股次', *KINDS], rows=distribution,
                             note='同股可跨窗口重复，同一股次可属于多类。日线范围限发现页收录代码。早期仅有当日涨停档和四榜的具名样本，按当时名称剔除 ST，分布不能代表全市场。'),
                        dict(title='正反案例与未涨同业', columns=['类型', '交易日', '起点收盘', '终点收盘', '案例代码', '起点名称',
                             '期末涨跌', '最大回撤', '对照代码', '对照涨跌'], rows=examples,
                             note='每类每期限展示最明显的两只不同股票。点代码查看起点证据。同等结果优先较近的窗口。')],
                notes=['1、3、5、20、60 日大涨门槛依次为 7%、10%、12%、20%、30%。持续走强要求至少 3 日、达到大涨门槛、六成以上交易日收涨且收盘全程守住起点。',
                       '突破要求起点收盘超过此前连续 20 日收盘最高价。其后一直守住旧高且期末高于起点算成功，期末低于旧高算失败。其余情况未归类。',
                       '严重回撤指窗口内从此前最高收盘到其后收盘跌幅至少 10%，计入起点。四榜漏选只统计起点完整四榜之外的大涨股。',
                       '在同一起点和期限内找期末持平或下跌的同业，要求起点近 5 日涨幅差不超过 5 个百分点。有起点量比时要求对照量比为其 0.5–2 倍，按涨幅差加量比对数差取最近一只。缺可核行业或无匹配会明示。',
                       '行业取起点之前一年内的历史分类或起点未回填的快照。缺资金留缺。案例与反例按后续表现选取，只解释已发生的价差，未计费用、滑点和成交限制。'],
                byCode=by_code)
