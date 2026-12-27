"""按选股日封存的范围和行业，离线对照后三个市场交易日。"""
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from math import isfinite
from statistics import fmean, median

import numpy as np
import pandas as pd

from . import board, brief_changes, exchange_calendar, horizons, paths, patterns, sources


def _archive(day):
    folder = paths.day_dir(day)
    check = brief_changes._read(paths.DATA/'minute'/day/'check.json', day).get('stocks')
    suspended = set()
    if isinstance(check, dict):
        suspended = {code for code, r in check.items() if isinstance(r, dict)
                     and r.get('suspended') is True and not r.get('valid')}
    file = folder/'market.csv'
    if not file.is_file():
        return {}, suspended, '缺收盘档'
    summary = brief_changes._read(folder/'summary.json', day)
    if (((folder/'summary.json').exists() and not summary) or summary.get('partial_snapshot')
            or '快照只取到' in str(summary.get('source')) or (folder/'rebuild_snapshot.pending').exists()):
        return {}, suspended, '收盘摘要或完整性待核'
    frame = sources.saved_table(file, require_date=True)
    if frame is None or frame.empty or not {'close', 'volume', 'name'} <= set(frame):
        return {}, suspended, '收盘档日期、代码或字段待核'
    fields = ['preclose', 'open', 'close', 'volume']
    frame[fields] = frame.reindex(columns=fields).apply(pd.to_numeric, errors='coerce')
    frame['name'] = frame.name.fillna('')
    return {r.code: r for r in frame.itertuples()}, suspended, ''


def _series(code, base, days):
    """原价逐日独立核算。模拟还要求昨收衔接，不能把除权价差计为盈亏。"""
    if not isinstance(base, (int, float)) or not 0 < base < np.inf:
        return [dict(open=None, close=None, net=None, price='选股日收盘价待核', simulation='缺基准价')
                for _ in days]
    previous = base
    entry = None
    blocked = ''
    result = []
    for i, (_, quotes, suspended, issue) in enumerate(days, 1):
        row = quotes.get(code)
        point = dict(open=None, close=None, net=None, price='', simulation='')
        result.append(point)
        if code in suspended and (row is None or row.volume == 0):
            point['price'] = '停牌'
            point['simulation'] = '停牌无法买入' if i == 1 else blocked or '停牌无法卖出'
            if i == 1:
                blocked = '次日停牌未买入'
            continue
        if issue or row is None or not 0 < row.volume < np.inf or code in suspended:
            point['price'] = issue or ('停牌记录冲突' if code in suspended else '缺报价或无成交，停牌待核')
            blocked = blocked or f'D+{i} 行情待核'
            point['simulation'] = blocked
            previous = None
            continue

        parts = []
        opening = 0 < row.open < np.inf
        closing = 0 < row.close < np.inf
        if i == 1:
            if opening:
                point['open'] = (row.open / base - 1) * 100
                parts.append(f'开 {row.open:.2f}（{point["open"]:+.2f}%）')
            else:
                parts.append('缺开盘价')
        if closing:
            point['close'] = (row.close / base - 1) * 100
            parts.append(f'收 {row.close:.2f}（{point["close"]:+.2f}%）')
        else:
            parts.append('缺收盘价')

        if not board.tradable_name(row.name) or not 0 < row.preclose < np.inf:
            blocked = blocked or '名称或昨收待核'
        else:
            up, down = board.limit_up(row.preclose), board.limit_down(row.preclose)
            if previous and abs(previous - row.preclose) > .0001:
                parts.append('昨收不衔接，需核对除权等情况')
                blocked = blocked or '价格口径待核'
            if (closing and not down <= row.close <= up) or (opening and not down <= row.open <= up):
                blocked = blocked or '超出普通涨跌幅，待核'
            if closing and row.close in (up, down):
                parts.append('收盘涨停' if row.close == up else '收盘跌停')
            if i == 1 and row.open == up:
                blocked = '开盘涨停未买入'
            elif i == 1 and row.open == down:
                parts.append('开盘跌停')
        point['price'] = '，'.join(parts)
        previous = row.close if closing else None
        if i == 1 and not opening:
            blocked = '次日开盘待核'
        if not closing:
            blocked = blocked or f'D+{i} 收盘待核'
        if blocked:
            point['simulation'] = blocked
        elif i == 1:
            entry = Decimal(str(row.open))
            point['simulation'] = '按开盘买入，T+1 当日不可卖'
        elif row.close == down:
            point['simulation'] = '收盘跌停，未计卖出'
        else:
            # 先按十进制扣费，避免保本价因浮点尾差记成亏损。
            point['net'] = (Decimal(str(row.close)) / entry - 1 - Decimal(str(patterns.COST))) * 100
            point['simulation'] = f'扣费 {point["net"]:+.2f}%'
    return result


def _stats(codes, points, fields):
    stats = dict(total=len(codes))
    text = []
    for field, label in fields:
        valid = [points[c][field] for c in codes if points[c][field] is not None]
        value = round(float(median(valid)), 6) if valid else None
        stats[field] = dict(n=len(valid), median_pct=value)
        move = f'{value:+.2f}%' if valid else '—'
        text.append(f'{label}{move}（{len(valid)}/{len(codes)}）')
    return stats, '、'.join(text)


def _by_strategy(universe, series):
    groups = defaultdict(set)
    peers = defaultdict(list)
    for code, stock in universe.items():
        for group in stock['groups']:
            groups[group].add(code)
        if not stock['groups'] and stock['industry']:
            peers[stock['industry']].append(code)
    results = {name: dict(total=len(codes), days=[]) for name, codes in groups.items()}
    for index in (1, 2):
        net = {c: rows[index]['net'] for c, rows in series.items() if rows[index]['net'] is not None}
        baseline = {}
        for sector, codes in peers.items():
            sample = [net[c] for c in codes if c in net]
            if sample:
                baseline[sector] = median(sample)
        for name, codes in groups.items():
            valid = codes.intersection(net)
            values = [net[c] for c in valid]
            excess = [net[c] - baseline[sector] for c in valid
                      if (sector := universe[c]['industry']) in baseline]
            worst = min(valid, key=lambda c: (net[c], c)) if valid else None
            results[name]['days'].append(dict(
                n=len(valid), losses=sum(v < 0 for v in values), pairs=len(excess),
                # 跨日亏损天数也按舍入前的净收益判断。
                net=float(median(values)) if values else None,
                excess=round(float(median(excess)), 4) if excess else None,
                worst=round(float(net[worst]), 4) if worst else None, code=worst))
    return results


def _environment(universe):
    moves = [v for row in universe.values() if type(v := row.get('pct')) in (int, float) and isfinite(v)]
    up = sum(v > 0 for v in moves)
    down = sum(v < 0 for v in moves)
    label = '涨多' if up > down else '跌多' if down > up else '平衡' if moves else '缺失'
    return dict(label=label, up=up, down=down, flat=len(moves)-up-down, n=len(moves), total=len(universe))


def _history_line(samples, index, cutoff, title):
    net, excess = [], []
    pending = unknown = exits = pairs = total = 0
    for tracking, group in samples:
        due = tracking['exit_days'][index]
        if not due:
            unknown += 1
        elif due > cutoff:
            pending += 1
        else:
            row = group['days'][index]
            total += group['total']
            exits += row['n']
            pairs += row['pairs']
            if row['net'] is not None:
                net.append(row['net'])
            if row['excess'] is not None:
                excess.append(row['excess'])
    gain = f'{fmean(net):+.2f}%' if net else '待核'
    diff = f'{fmean(excess):+.2f} 个百分点' if excess else '待核'
    losses = f'{sum(x < 0 for x in net)} 天' if net else '待核'
    missing = len(samples) - pending - unknown - len(net)
    gaps = f'未到期 {pending} 天，缺有效退出 {missing} 天'
    if unknown:
        gaps += f'，日历待核 {unknown} 天'
    coverage = f'到期样本退出 {exits}/{total} 只，同行配对 {pairs} 只' if total else '暂无已到期样本'
    warning = '，跨日样本不足' if len(net) < 2 else '，同行跨日样本不足' if len(excess) < 2 else ''
    return (f'{title} · 第{index+2}日，{len(samples)} 个选股日中有效 {len(net)} 天，模拟净收益 {gain}，'
            f'亏损 {losses}，同行超额 {diff}（{len(excess)} 天）。{gaps}，{coverage}{warning}。')


def environment_history(days):
    """每个版本使用自身和此前每日同模式首版。只消费跟踪结果，不重读行情。"""
    modes = {'seal': '事前封存', 'replay': '历史重演', 'preview': '未封存初筛'}
    prior = defaultdict(list)
    excluded = Counter()
    for day, item in sorted(days.items()):
        first = {}
        for scan in [item['scout'], *item.get('older', [])]:
            mode = scan['mode']
            tracking = scan.get('tracking', {})
            env = tracking.get('environment')
            notes, groups = [], {}
            history = scan['history'] = dict(summary=f'{modes[mode]}，选股日涨跌分布缺失，无法跨日比较。',
                                             groups=groups, notes=notes)
            if scan.get('changed'):
                history['summary'] = f'{modes[mode]}，原档已变更，本版本不可比，已排除出跨日统计。'
                if env and env['n']:
                    excluded[mode, scan.get('program'), env['label']] += 1
                continue
            if not env or not env['n']:
                if env:
                    notes.append(f'涨跌幅可核 0/{env["total"]} 只，缺失不计平盘。')
                continue
            key = mode, scan.get('program'), env['label']
            first.setdefault(mode, (key, tracking))
            records = [*prior[key], tracking]
            history['summary'] = (f'{modes[mode]} · {env["label"]}。选股日上涨 {env["up"]} 只，下跌 {env["down"]} 只，'
                                  f'平盘 {env["flat"]} 只，涨跌幅可核 {env["n"]}/{env["total"]} 只。'
                                  f'截至 {day} 同环境共 {len(records)} 个选股日。')
            if excluded[key]:
                history['summary'] += f'原档已变更，另排除同环境 {excluded[key]} 个版本。'
            if mode == 'seal':
                notes.append('截至选股日只计当日收盘及此前已到期的退出。缺少行情入档时间，无法证明补录结果当时可见。')
            else:
                notes.append(f'{modes[mode]}仅供事后回看，无法证明选股当时可见，独立于事前封存。')
            notes.extend([f'事后回看使用截至 {tracking["as_of"]} 的退出结果。按选股日全体可核样本比较涨跌家数，相等为平衡。',
                          '此前每天只取同模式最早可核版本，当天只取当前版本，限同程序、同环境、同类别。',
                          '按选股日等权平均日内模拟净收益中位数，负值日记亏损。同行超额先逐股减同业未入选组中位数，再取当日中位数。',
                          '未到期和无有效退出不补零。有效不足两天无法跨日比较，多日结果也不证明策略有效。'])
            for name in tracking['strategies']:
                samples = [(r, r['strategies'][name]) for r in records if name in r['strategies']]
                lines = groups[name] = []
                for index in (0, 1):
                    if mode == 'seal':
                        lines.append(_history_line(samples, index, day, '截至选股日'))
                    lines.append(_history_line(samples, index, tracking['as_of'], '事后回看'))
            if not groups:
                notes.append('本日无可对照的策略类别。')
        for key, tracking in first.values():
            prior[key].append(tracking)


def track(day: str, universe: dict, today: date, missed=(), *, archive=None, receipts=None) -> dict:
    """stocks 仅展开候选。groups 按组、D+n 存样本数和百分数中位数。"""
    result = dict(summary=[], stocks={}, notes=[], groups={})
    try:
        current = date.fromisoformat(day)
    except (TypeError, ValueError):
        current = None
    if not current or str(current) != day or current > today or not exchange_calendar.is_session(current):
        result['summary'].append('选股日或交易日历待核，无法跟踪。')
        return result
    result.update(environment=_environment(universe), as_of=str(today), exit_days=[])
    if not universe:
        result['summary'].append('缺选股日样本，无法跟踪。')
        return result

    candidates = {c for c, item in universe.items() if item['groups']}
    groups = {'全部候选': candidates,
              '原四榜': {c for c, r in universe.items() if r['origin'] not in ('四榜外', '四榜归属待核')},
              '四榜外候选': {c for c in candidates if universe[c]['origin'] == '四榜外'},
              '未入选': universe.keys() - candidates,
              '明确错过': candidates.intersection(missed)}
    unknown = {c for c in candidates if universe[c]['origin'] == '四榜归属待核'}
    if unknown:
        groups['四榜归属待核'] = unknown
    stocks = result['stocks'] = {c: [] for c in universe if c in candidates}
    notes = result['notes']
    notes.extend(['价格相对选股日收盘价，未复权。各组按代码去重，显示中位数（有效/组内只数）。同行差值相对选股日同业中位数，剔除自身。',
                  f'模拟按次日开盘买入，开盘涨停不买。T+1 当日不可卖，D+2、D+3 分别按收盘退出，合计扣费 {patterns.COST:.1%}。收盘跌停、停牌或缺数不计该次退出，不顺延。',
                  '仅凭日线不可核实盘口、滑点和延迟成交。分钟档另列试算。缺报价不推定停牌，错过只计明确记录。'])
    days = []
    for i in range(1, 4):
        current = exchange_calendar.next_session(current) if current else None
        if i > 1:
            result['exit_days'].append(str(current) if current else None)
        label = f'D+{i}' + (f' {current}' if current else '')
        if not current or current > today:
            reason = '交易日历待核' if not current else '未到期'
            days.append((label, {}, set(), reason))
        else:
            days.append((label, *_archive(str(current))))

    if archive is not None:
        from . import scout_delay
        result['delay'] = scout_delay.compare(archive, receipts, days, today)
    series = {c: _series(c, r['close'], days) for c, r in universe.items()}
    result['strategies'] = _by_strategy(universe, series)
    # 单独跟踪主动研究提名，原四榜及原程序候选的对照组沿用当时口径。
    research = defaultdict(set)
    for code, stock in universe.items():
        if not stock.get('research_themes'):
            continue
        research['全部提名'].add(code)
        if stock['origin'] == '四榜外':
            research['四榜外提名'].add(code)
        if code in missed:
            research['明确错过'].add(code)
        for theme in stock['research_themes']:
            research[theme].add(code)
    if research:
        research['未提名'] = universe.keys() - research['全部提名']
        result['research'] = {name:{} for name in research}
    sectors = np.array([r['industry'] for r in universe.values()])
    sizes = Counter(sectors)
    lines = {name: [] for name in groups}
    for i, (label, _, _, issue) in enumerate(days):
        key = f'D+{i+1}'
        points = {c: data[i] for c, data in series.items()}
        values = np.array([p['close'] for p in points.values()], dtype=float)
        diff, counts = horizons._relative(values, sectors)
        for j, (code, point) in enumerate(points.items()):
            if code not in stocks:
                continue
            if issue and point['price'] != '停牌':
                stocks[code].append(f'{label} {issue}')
                continue
            detail = point['price']
            if isfinite(diff[j]):
                detail += f'，较同行 {diff[j]:+.2f} 个百分点（{counts[j]}/{sizes[sectors[j]]-1}）'
            elif point['close'] is not None:
                detail += '，同行样本不足' if sectors[j] else '，行业待核'
            stocks[code].append(f'{label} {detail}。模拟：{point["simulation"]}')
        if issue:
            result['summary'].append(f'{label} {issue}')
        fields = [('open', '开'), ('close', '收')] if not i else [('close', '收'), ('net', '模拟净')]
        for name, codes in research.items():
            result['research'][name][key] = _stats(codes, points, fields)[0]
        for name, codes in groups.items():
            stats, text = _stats(codes, points, fields)
            result['groups'].setdefault(name, {})[key] = stats
            if not issue and codes:
                lines[name].append(f'{key} {text}')
    for name, parts in lines.items():
        if parts:
            result['summary'].append(f'{name} ' + '；'.join(parts))
        elif not groups[name]:
            result['summary'].append(f'{name}暂无记录' if name == '明确错过' else f'{name}无可核样本')
    return result
