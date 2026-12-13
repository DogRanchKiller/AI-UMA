"""独立的两万元组合对照。收盘定单，下一市场日开盘撮合，金额用分。"""
from dataclasses import dataclass, field
from math import isfinite

import numpy as np
import pandas as pd

from .. import board
from ..decision_auto import fees
from . import contributions, losses


CAPITAL = 2_000_000
CASES = {
    'fixed': '固定仓', 'dynamic': '仅动态首仓', 'scale': '仅加减仓',
    'exit': '仅变退出', 'combined': '三项合用', 'drawdown': '回撤降仓',
}


@dataclass
class Holding:
    shares: int
    start: int
    entry: int
    peak: int
    mark: int
    last: int
    adj: float
    added: bool = False
    reduced: bool = False
    exiting: bool = False
    budget: int = 0
    fixed_qty: int = 0
    fills: list = field(default_factory=list)
    credits: list = field(default_factory=list)
    stale: int = 0
    unverified: int = 0
    trigger: str = ''
    trigger_day: str = ''


def _signals(panel, days):
    # 每天只取一个，未成交也不按次日行情递补。
    hits = panel.loc[(panel.close > panel.high20) & (panel.close > panel.ma20)
                     & (panel.vx >= 1.5), ['date', 'code', 'vx', 'close']]
    ranked = hits[hits.date.isin(days)].sort_values(['date', 'vx', 'code'], ascending=[True, False, True])
    breadth = panel.r1.gt(0).groupby(panel.date, sort=False).mean()
    picks, runners = {}, {}
    for d, code, _, close in ranked.groupby('date', sort=False).head(2).itertuples(index=False, name=None):
        if d not in picks:
            picks[d] = code, round(close * 100), 30 if breadth[d] >= .5 else 15
        else:
            runners[d] = code, round(close * 100)
    return picks, runners


def _quotes(bars, days, codes):
    if bars.empty or not codes:
        return {}.get
    # 只存行号，按实际持仓和对照需要读取价格。末行、末列接收不在研究范围的 -1。
    codes = sorted(codes)
    index = np.full((len(days) + 1, len(codes) + 1), -1, dtype=np.int32)
    index[pd.Index(days).get_indexer(bars.date), pd.Index(codes).get_indexer(bars.code)] = np.arange(
        len(bars), dtype=np.int32)
    dates = {d: i for i, d in enumerate(days)}
    stocks = {c: i for i, c in enumerate(codes)}
    columns = [bars[k].to_numpy(copy=False) for k in ('open', 'preclose', 'close', 'volume', 'adj')]

    def get(key):
        day, code = key
        row = index[dates[day], stocks[code]]
        if row < 0:
            return None
        op, pre, close, volume, adj = (float(col[row]) for col in columns)
        if not all(isfinite(x) and x > 0 for x in (op, pre, volume)):
            return None
        mark = round(close * 100) if isfinite(close) and close > 0 else None
        return round(op * 100), round(pre * 100), mark, adj if isfinite(adj) else 0.

    return get


def _buy_order(close, budget):
    limit = round(board.limit_up(close / 100) * 100)
    n = max(0, budget) // (100 * limit) * 100
    while n:
        reserved = n * limit + fees(n * limit)
        if reserved <= budget:
            return n, limit, reserved
        n -= 100
    return 0, limit, 0


def _simulate(days, signals, quote, case, *, blocked=(), closes=None):
    dynamic = case in ('dynamic', 'combined')
    scale = case in ('scale', 'combined')
    trail = case in ('exit', 'combined')
    cash = equity = high = CAPITAL
    drawdown = exposure = 0.
    held = {}
    ledger = []
    buys, sells = {}, {}
    cost = turnover = 0
    counts = dict(entries=0, adds=0, trims=0, exits=0, blocked_buys=0, delayed_sells=0,
                  missing_buys=0, missing_sells=0, stale_marks=0, adjustments=0,
                  unverified_gaps=0, budget_skips=0, cash_days=0, reduced_days=0, reduced_skips=0)
    for i, day in enumerate(days):
        # 仅连续报价可以直接比昨收。跨缺档时不能把漏掉的涨跌当成分红。
        for code, p in held.items():
            bar = quote((day, code))
            if not bar:
                continue
            _, pre, _, adj = bar
            if p.last == i - 1:
                ratio = p.mark / pre
            elif adj > 0 and p.adj > 0:
                ratio = adj / p.adj
            else:
                counts['unverified_gaps'] += 1
                p.unverified += 1
                continue
            if abs(ratio - 1) >= .0001:
                # 将权益变化按除权参考价折现，保留整数股；不是实际派息到账记录。
                credit = round(p.shares * pre * (ratio - 1))
                cash += credit
                p.credits.append((day, credit))
                p.entry, p.peak = round(p.entry / ratio), round(p.peak / ratio)
                p.mark = round(p.mark / ratio)
                p.adj = adj
                counts['adjustments'] += 1

        # 卖单只来自隔夜持股，买单不使用同场卖出的回款。
        for code, n in sells.items():
            bar = quote((day, code))
            if not bar:
                counts['missing_sells'] += 1
                continue
            op, pre, _, _ = bar
            if op <= round(board.limit_down(pre / 100) * 100):
                counts['delayed_sells'] += 1
                continue
            amount = op * n
            fee = fees(amount, sell=True)
            cash += amount - fee
            cost += fee
            turnover += amount
            p = held[code]
            p.shares -= n
            p.fills.append((day, '减仓' if p.shares else '清仓', n, op, fee))
            if p.shares:
                p.reduced = True
                counts['trims'] += 1
            else:
                del held[code]
                counts['exits'] += 1
        for code, (n, ceiling, budget, fixed_qty) in buys.items():
            if (day, code) in blocked:
                counts['blocked_buys'] += 1
                continue
            bar = quote((day, code))
            if not bar:
                counts['missing_buys'] += 1
                continue
            op, pre, _, adj = bar
            if op >= round(board.limit_up(pre / 100) * 100) or op > ceiling:
                counts['blocked_buys'] += 1
                continue
            amount = op * n
            fee = fees(amount)
            if amount + fee > cash:
                counts['budget_skips'] += 1
                continue
            cash -= amount + fee
            cost += fee
            turnover += amount
            if code in held:
                held[code].shares += n
                held[code].added = True
                counts['adds'] += 1
            else:
                held[code] = Holding(n, i, op, op, op, -1, adj, budget=budget, fixed_qty=fixed_qty)
                ledger.append((code, held[code]))
                counts['entries'] += 1
            held[code].fills.append((day, '加仓' if held[code].added else '建仓', n, op, fee))

        value = 0
        for code, p in held.items():
            bar = quote((day, code))
            if bar and bar[2]:
                p.mark, p.adj = bar[2:]
                p.last = i
                p.peak = max(p.peak, p.mark)
            else:
                counts['stale_marks'] += 1
                p.stale += 1
            value += p.mark * p.shares
        equity = cash + value
        if closes is not None:
            closes.append((cash, equity, cost, {c: (p.shares, p.mark, p.fixed_qty) for c, p in held.items()}))
        high = max(high, equity)
        drawdown = max(drawdown, (high - equity) / high)
        exposure += value / equity
        counts['cash_days'] += int(not held)

        # 收盘后才读信号。全退未成持续顺延；减仓未成按新收盘重新判断。
        buys, sells = {}, {}
        available = cash
        for code, p in held.items():
            age = i - p.start + 1
            due = age >= 3 and (not trail or age >= 6 or p.mark <= p.entry)
            stop = 100 * p.mark <= 93 * p.entry or (trail and 100 * p.mark <= 95 * p.peak)
            if p.exiting or due or stop:
                if not p.exiting:
                    p.trigger_day = day
                    p.trigger = ('首买回落7%' if 100 * p.mark <= 93 * p.entry else
                                 '峰值回撤5%' if stop else '持有期退出')
                p.exiting = True
                sells[code] = p.shares
            elif scale and p.last == i and not p.reduced:
                if 100 * p.mark <= 97 * p.peak:
                    if p.shares >= 200:
                        sells[code] = p.shares // 200 * 100
                elif not p.added and 100 * p.mark >= 103 * p.entry:
                    n, ceiling, reserved = _buy_order(p.mark, min(available, equity // 10))
                    if n:
                        buys[code] = n, ceiling, 0, 0
                        available -= reserved
                    else:
                        counts['budget_skips'] += 1
        if day in signals:
            code, close, weight = signals[day]
            if code not in held:
                # 只用当日收盘前已形成的净值峰值，缩减下一笔首仓，不假定旧仓可以卖出。
                reduced = case == 'drawdown' and equity * 100 <= high * 95
                fixed_budget = min(available, equity // 4)
                budget = min(available, equity // 8) if reduced else (
                    min(available, equity * weight // 100) if dynamic else fixed_budget)
                n, ceiling, _ = _buy_order(close, budget)
                fixed_qty = _buy_order(close, fixed_budget)[0] if dynamic or reduced else n
                if reduced:
                    counts['reduced_days'] += 1
                    counts['reduced_skips'] += int(not n and fixed_qty > 0)
                if n:
                    buys[code] = n, ceiling, budget, fixed_qty
                else:
                    counts['budget_skips'] += 1

    metrics = dict(net_pct=round((equity - CAPITAL) * 100 / CAPITAL, 4),
                   max_drawdown_pct=round(drawdown * 100, 4), equity=equity / 100,
                   avg_exposure_pct=round(exposure * 100 / len(days), 2), cash=cash / 100,
                   fills=sum(counts[k] for k in ('entries', 'adds', 'trims', 'exits')),
                   turnover=turnover / 100, fees=cost / 100, open_positions=len(held),
                   pending_exits=sum(p.exiting for p in held.values()), **counts)
    return metrics, ledger


def run(ctx: dict) -> dict:
    title = '两万元仓位与退出对照'
    panel = ctx['panel']
    days = [d for d in ctx['calendar'] if d <= ctx['day']]
    available = set(panel.date.unique()) if not panel.empty else set()
    start = next((d for d in days if d in available), None)
    if start is None:
        return dict(title=title, summary='没有可用的技术截面，无法对照。', lines=[], metrics={}, losses={})
    days = [d for d in days if d >= start]
    signals, runners = _signals(panel, days)
    codes = {v[0] for pool in (signals, runners) for v in pool.values()}
    quote = _quotes(ctx['bars'], days, codes)
    results, reviews, attribution = {}, {}, {}
    peers = contributions.peer_returns(ctx, days, {s[0] for s in signals.values()})
    for case in CASES:
        closes = []
        m, ledger = _simulate(days, signals, quote, case, closes=closes)
        attribution[case] = contributions.reconcile(days, closes, ledger, quote, peers, CAPITAL)
        results[case] = m
        reviews[case] = losses.review(ledger, days, runners, quote, _buy_order, m, CAPITAL)
    base = results['fixed']
    lines = [f'{days[0]} 至 {days[-1]}，{len(days)} 个市场日，{len(signals)} 日有候选。'
             '收盘突破此前20日最高且高于MA20、量比≥1.5，取量比最高一只，同值按代码升序。各组独立2万元。',
             '| 方案 | 净收益率 | 较固定（百分点） | 最大回撤 | 日均仓位 | 建/加/减/清（笔） | 成交额（元） | 费用（元） | 期末持仓数 |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for case, name in CASES.items():
        m = results[case]
        m['delta_pp'] = round(m['net_pct'] - base['net_pct'], 4)
        lines.append(f"| {name} | {m['net_pct']:+.2f}% | {m['delta_pp']:+.2f} | {m['max_drawdown_pct']:.2f}% "
                     f"| {m['avg_exposure_pct']:.1f}% | {m['entries']}/{m['adds']}/{m['trims']}/{m['exits']} "
                     f"| {m['turnover']:.2f} | {m['fees']:.2f} | {m['open_positions']} |")
    reduced = results['drawdown']
    lines.extend([
        '回撤降仓仅作离线对照。收盘净值自历史峰值（含初始本金）回撤达到 5%，次日首仓预算从 25% 降至 12.5%，'
        '低于 5% 恢复。原有持仓按固定仓规则退出。'
        f"有新标的时调低预算 {reduced['reduced_days']} 日，其中 {reduced['reduced_skips']} 日从够一手变为不足一手。"
        f"收盘空仓 {reduced['cash_days']} 日，固定仓 {base['cash_days']} 日。全程空仓按现金无息、收益和回撤均为零对照。",
        '固定首仓预算25%，截面上涨家数占比≥一半时动态用30%，否则15%。首买价上方≥3%加10%预算，'
        '从首买价与历次收盘最高值回落≥3%减半（向下取整手），各至多成交一次，减后不加。',
        '均按收盘较首买价跌≥7%或持满3个市场日退出；变退出组另设回撤5%退出，第3日起仍盈利则续持，最多6日。'
        '收盘定量，次日开盘成交，T+1；按信号收盘涨停价预留整手及费用，加仓优先，不预支卖款。',
        '开盘涨停不买、跌停不卖，缺档不成交；买单当日失效，全退顺延，减仓重判。佣金万2.5最低5元、双边过户费万0.1、卖出印花税万5，未计滑点。'
        '按每日收盘净值计收益和回撤，期末未强平；缺档沿用旧价，除权按参考价折现估算，跨缺档无因子时未核。',
        '各组按表序：买受限 / 卖跌停 / 买缺档 / 卖缺档（笔次）、持仓缺价 / 除权折算 / 跨档未核（股日）：'
        + '；'.join(f"{CASES[k]} {m['blocked_buys']}/{m['delayed_sells']}/{m['missing_buys']}/{m['missing_sells']}、"
                   f"{m['stale_marks']}/{m['adjustments']}/{m['unverified_gaps']}"
                   for k, m in results.items()) + '。',
    ])
    combined = results['combined']
    if base['entries'] and combined['entries']:
        summary = (f"三项合用净收益率{combined['net_pct']:+.2f}%，较固定仓{combined['delta_pp']:+.2f}个百分点，"
                   f"最大回撤{combined['max_drawdown_pct']:.2f}%（固定仓{base['max_drawdown_pct']:.2f}%），仅为历史探索。")
    else:
        summary = '固定仓或合用组无建仓成交，无法判断仓位效果。'
    lines.extend(contributions.report(attribution, CASES))
    lines.extend(losses.report(reviews, CASES))
    return dict(title=title, summary=summary, lines=lines, losses=reviews, attribution=attribution,
                metrics=dict(start=days[0], end=days[-1], days=len(days), signal_days=len(signals),
                             initial=CAPITAL / 100, **results))
