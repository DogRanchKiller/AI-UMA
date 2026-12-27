"""同一批历史信号分开回放原始策略和个人账户。运行 python -m ashare.evo_risk_study。"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_governance, evo_history, evo_trials, patterns

ROOT = Path('data/research')
OUT = ROOT / 'risk-1226'
CAPITAL = 20_000.
POLICIES = ('原暂停', '分级', '波动率', '安全垫', '综合')
CONTROLS = ('原始信号', '无风控账户', '原预算不停')


def research_result(stats, minimum):
    """原始信号只评估历史收益证据，账户回撤在应用仓位规则后另评。"""
    if stats['unresolved']:
        return '有未结算'
    if stats['n'] < minimum:
        return '样本不足'
    if stats['net'] <= 0 or stats['stress'] <= 0:
        return '扣费或压力收益未过线'
    if stats['trimmed'] is None or stats['trimmed'] <= 0:
        return '去顶未过线'
    if stats['base'] is None or stats['market'] is None:
        return '对照缺失'
    if stats['net'] <= max(stats['base'], stats['market']):
        return '未胜两组对照'
    return '可研究仓位适配'


def research_table():
    """只读历史原件，另列未应用个人仓位规则的收益与回撤。"""
    versions = json.loads((ROOT / 'evo-history/results.json').read_bytes())['strategies']
    gates = evo_governance.criteria()
    rows = []
    for version, result in versions.items():
        for part, label in [('history', '前段'), ('holdout', '后段')]:
            stats = result[part]
            rows.append({'版本': version, '策略': result['name'], '分段': label, '期数': stats['n'],
                         '净收益%': stats['net'], '最大回撤%': stats['drawdown'],
                         '收益证据': research_result(stats, gates[part + '_n']), '原历史判断': stats['gate']})
    return pd.DataFrame(rows)


@dataclass(frozen=True)
class Leg:
    code: str
    limit: float
    capacity: float
    buy: float
    path: tuple[float, ...] | None
    lows: tuple[float, ...]
    reason: str


@dataclass(frozen=True)
class Batch:
    day: int
    legs: tuple[Leg, ...]
    volatility: float


def trade(prices, low, amount, i, code):
    j = prices.index[code]
    limit = patterns._limit(prices.close[i, j], 1.10)
    cap = .01 * amount[i, j]
    start = i + 1
    buy = prices.open[start, j]
    if prices.halt[start, j] or prices.st[start, j] or buy >= prices.lu[start, j]:
        reason = '停牌' if prices.halt[start, j] else '转ST' if prices.st[start, j] else '开盘涨停'
        return Leg(code, limit, cap, 0., (), (), reason)
    result = evo_trials._path(prices.quotes(code, start, len(prices.days)), code, 1)
    if result is None:
        return Leg(code, limit, cap, buy, None, (), '未结算')
    path = tuple(result[0])
    lows = []
    for k, value in enumerate(path):
        t = start + k
        # 顺延后在开盘退出，不能再把卖出后的最低价算入持仓。
        sold_open = k > 1 and k == len(path) - 1
        lows.append(value if prices.halt[t, j] or sold_open else value * low[t, j] / prices.close[t, j])
    return Leg(code, limit, cap, buy, path, tuple(lows), '顺延' if len(path) > 2 else '收盘卖')


def prepare(prices, low, amount, returns, signals):
    ids = {day: i for i, day in enumerate(prices.days)}
    batches = []
    for day, group in signals.loc[signals.group == 'A'].groupby('date'):
        i = ids[day]
        if i + 2 >= len(prices.days):
            continue
        codes = sorted(group.code, key=lambda c: hashlib.sha256((c + day).encode()).digest())[:4]
        js = [prices.index[c] for c in codes]
        if not prices.market[i, js].all() or len(set(js)) != len(js):
            raise ValueError(f'原始名单异常 {day} {codes}')
        sample = returns[max(0, i-19):i+1, js].mean(axis=1)
        vol = sample.std(ddof=1) * math.sqrt(252) if len(sample) == 20 else math.nan
        batches.append(Batch(i, tuple(trade(prices, low, amount, i, c) for c in codes), vol))
    return batches


def schedule(batches, start, end):
    """所有政策共用理论占用日历，不能因跳过某一笔提前使用下一信号。"""
    result = []
    through = start - 1
    for b in batches:
        if b.day <= through or b.day + 2 >= end:
            continue
        result.append(b)
        if any(x.path is None for x in b.legs):
            break
        through = b.day + max(1, *(len(x.path) for x in b.legs))
    return result


def costs(amount, rate, day):
    extra = .0005 * (day < '2023-08-28') + .00002 * (day < '2022-04-29')
    return (rate + extra) * amount + 2 * max(0., 5 - amount * .00025) if amount else 0.


def budgets(policy, equity, peak, vol, m):
    allocation = equity / max(2, m)
    if policy in ('原始信号', '无风控账户'):
        return allocation, math.inf
    draw = 1 - equity / peak
    risk = equity * min(.015, .03, .05 / m)
    if policy in ('分级', '综合'):
        risk *= .5 if draw >= .05 - 1e-12 else 2/3 if draw >= .03 - 1e-12 else 1.
    if policy in ('波动率', '综合'):
        if not math.isfinite(vol):
            return 0., risk
        if vol > 0:
            allocation = min(allocation, equity * .10 / vol / m)
    if policy in ('安全垫', '综合'):
        allocation = min(allocation, 4 * max(0., equity - .90 * peak) / m)
    return allocation, risk


def size(leg, budget, risk, rate, day):
    # 上限价在信号日确定，不能用次日成交金额或开盘价反推委托数量。
    unit = 100 * leg.limit
    lots = math.floor(min(budget, leg.capacity, risk / .07) / unit + 1e-9)
    while lots:
        gross = lots * unit
        fee = costs(gross, rate, day)
        if gross + fee <= budget + 1e-8 and .07 * gross + fee <= risk + 1e-8:
            break
        lots -= 1
    return lots * 100


def replay(days, batches, start, end, policy, rate, key, orders=None, daily=None, *, lock=True):
    raw = policy == '原始信号'
    n = end - start
    # 按批次记逐日增量，空仓期间的现金由累计值自然延续。
    change = np.zeros(n)
    low_gap = np.zeros(n)
    held = np.zeros(n)
    cash_flow = np.zeros(n)
    invested = np.zeros(n)
    equity = peak = CAPITAL
    paused = missing = ''
    active = filled = skipped = possible = pending = delayed = 0
    fees = 0.
    profits, batch_returns = [], []
    for b in batches:
        if paused and lock:
            break
        i = b.day
        if any(x.path is None for x in b.legs):
            missing = days[i]
            break
        buy_day = days[i + 1]
        budget, risk = budgets(policy, equity, peak, b.volatility, len(b.legs))
        offset = i + 1 - start
        length = min(n - offset, max(1, *(len(x.path) for x in b.legs)))
        values = np.zeros(length)
        base = equity
        count = 0
        planned = 0.
        for x in b.legs:
            shares = budget / x.buy if raw and x.buy else 0
            why = x.reason
            if not raw:
                shares = size(x, budget, risk, rate, buy_day) if risk >= .005 * equity else 0
            if not x.path or (not raw and x.buy > x.limit + .001):
                shares = 0
                if x.path:
                    why = '超委托限价'
            else:
                possible += 1
                if not shares:
                    why = '波动缺数' if not budget and not math.isfinite(b.volatility) else '预算或容量不足一手'
                    skipped += why == '预算或容量不足一手'
            amount = shares * x.buy
            fee = rate * amount if raw else costs(amount, rate, buy_day)
            profit = 0.
            if shares:
                planned += .07 * amount + fee
                assert .07 * amount + fee <= risk + 1e-8
                # 原始等权满配，费用从持仓估值中扣除。整手账户买入日预扣费用。
                cash_flow[offset] -= amount if raw else amount + fee
                if len(x.path) <= length:
                    cash_flow[offset + len(x.path) - 1] += amount * x.path[-1] - (fee if raw else 0.)
                count += 1
                fees += fee
                delayed += len(x.path) > 2 and length > 1
                pending += len(x.path) > length
                for k in range(length):
                    t = min(k, len(x.path) - 1)
                    profit = amount * (x.path[t] - 1) - fee
                    values[k] += profit
                    if k < len(x.path):
                        low_gap[offset + k] += amount * (x.path[t] - x.lows[t])
                        invested[offset + k] += amount / base
                    if k + 1 < len(x.path):
                        held[offset + k] += amount * x.path[t] - (fee if raw else 0.)
                profits.append(profit)
            if orders is not None:
                sold = days[i+len(x.path)] if shares and len(x.path) <= length else ''
                orders.append(dict(**key, signal=days[i], date=buy_day, code=x.code, equity=base,
                                   peak=peak, vol=b.volatility, limit=x.limit, capacity=x.capacity,
                                   budget=budget, risk_cap=risk if math.isfinite(risk) else None,
                                   shares=shares, buy=x.buy, amount=amount, fee=fee, pnl=profit, sold=sold,
                                   risk=.07*amount+fee, shock=.10*amount+fee,
                                   reason='期末持有' if shares and not sold else why))
        if math.isfinite(risk):
            assert planned <= .05 * base + 1e-8
        filled += count
        active += count > 0
        change[offset:offset+length] = np.diff(values, prepend=0.)
        if count:
            batch_returns.append(values[-1] / base)
        for k, pnl in enumerate(values):
            equity = base + pnl
            peak = max(peak, equity)
            if policy in POLICIES and not paused and equity <= .93 * peak + 1e-8:
                paused = days[i + 1 + k]
    nav = CAPITAL + change.cumsum()
    peaks = np.maximum.accumulate(np.maximum(nav, CAPITAL))
    dd = 1 - nav / peaks
    prior = np.r_[CAPITAL, peaks[:-1]]
    cash = CAPITAL + cash_flow.cumsum()
    assert abs(nav[-1] - equity) < 1e-6 and (cash >= -1e-6).all()
    assert np.max(np.abs(nav - held - cash)) < 1e-6
    if daily is not None:
        for k, day in enumerate(days[start:end]):
            if missing and day > missing:
                break
            daily.append(dict(**key, date=day, equity=nav[k], cash=cash[k], held=held[k],
                              drawdown=dd[k], low=nav[k]-low_gap[k], exposure=invested[k],
                              paused=bool(paused and day >= paused)))
    after = 0.
    if paused:
        tail = nav[days.index(paused) - start:]
        after = tail[0] - tail.min()
    drop = min(math.ceil(.05 * active), sum(r > 0 for r in batch_returns))
    trimmed = math.prod(1 + r for r in sorted(batch_returns)[:active-drop]) - 1
    used = days.index(missing) - start + 1 if missing else n
    return dict(**key, opportunities=len(batches), active=active, trades=filled, skipped=skipped,
                possible=possible, delayed=delayed, open_end=pending, missing=missing, pause=paused,
                extra_loss=after, equity=equity, net=equity/CAPITAL-1, mdd=dd.max(),
                low_dd=max(0., (1 - (nav-low_gap)/prior).max()), fee=fees, exposure=invested[:used].mean(),
                trimmed=trimmed, without2=(equity-sum(sorted((v for v in profits if v > 0), reverse=True)[:2]))/CAPITAL-1)


def load_market():
    folder = ROOT / 'evo-history'
    frame = pd.read_parquet(folder / 'bars.parquet', columns=[
        'date', 'code', 'open', 'low', 'close', 'preclose', 'lu', 'ld', 'amount', 'isST', 'n', *patterns.PATTERNS])
    prices = evo_history.Prices(frame, pd.read_parquet(folder / 'suspended.parquet'))
    sessions = ROOT / 'm3b-1225/round2-1226/calendar/sessions.json'
    legacy = json.loads(sessions.read_bytes())
    assert [d for d in prices.days if d <= legacy[-1]] == legacy
    assert prices.days == sorted(pd.read_parquet(folder / 'daily_bs.parquet', columns=['date']).date.unique())
    ids = {day: i for i, day in enumerate(prices.days)}
    rows = frame.date.map(ids).to_numpy(), frame.code.map(prices.index).to_numpy()
    low = np.full_like(prices.close, np.nan)
    amount = np.full_like(prices.close, np.nan)
    low[rows], amount[rows] = frame.low, frame.amount
    returns = prices.close / prices.preclose - 1
    returns[prices.halt] = 0.
    return prices, low, amount, returns


def check_paths(days, sources):
    records = []
    for topic, batches in sources.items():
        for b in batches:
            for x in b.legs:
                status = '未结算' if x.path is None else '已结算' if x.path else '留现'
                # 本次档案唯一缺口发生在计划买入日，不得把窗外缺口倒推到窗内。
                if x.path is None and math.isfinite(x.buy):
                    raise ValueError(f'持有期间缺档，须按日处理 {topic} {days[b.day]} {x.code}')
                records.append(dict(topic=topic, date=days[b.day], code=x.code,
                                    buy_date=days[b.day+1] if x.path else None, buy=x.buy if x.path else None,
                                    sell_date=days[b.day+len(x.path)] if x.path else None,
                                    gross=x.path[-1] if x.path else None, status=status))
    keys = ['topic', 'date', 'code']
    actual = pd.DataFrame(records).set_index(keys).sort_index()
    expected = pd.read_csv(OUT / 'check/reference.csv').set_index(keys).sort_index()
    pd.testing.assert_frame_equal(actual, expected, atol=1e-12, rtol=0.)
    actual.to_csv(OUT / '成交路径.csv')
    print('历史路径逐条相符', actual.status.value_counts().to_dict())


def compare(days, batches, start, end, topic, part, orders=None, daily=None):
    selected = schedule(batches, start, end)
    for rate in (.003, .007):
        rows = {}
        for policy in CONTROLS + POLICIES + ('现金',):
            key = dict(topic=topic, part=part, start=days[start], end=days[end-1], rate=rate, policy=policy)
            row = replay(days, [] if policy == '现金' else selected, start, end, policy, rate, key, orders, daily)
            rows[policy] = row
            if policy in POLICIES:
                if row['pause']:
                    continued = rows['原预算不停'] if policy == '原暂停' else replay(
                        days, selected, start, end, policy, rate, key, lock=False)
                    row['missed'] = continued['equity'] - row['equity'] if not continued['missing'] else None
                else:
                    row['missed'] = 0.
        free = rows['无风控账户']
        valid = bool(selected) and not any(r['missing'] for r in rows.values())
        for row in rows.values():
            row['paired'] = valid
            if valid and row['policy'] in POLICIES:
                row['fixed'] = free['net'] * row['exposure'] / free['exposure'] if free['exposure'] else 0.
                row['raw'] = rows['原始信号']['net']
                row['base_dd'] = rows['原暂停']['mdd']
            yield row


def summarize(windows):
    valid = windows[windows.paired & windows.policy.isin(POLICIES)]
    result = []
    for sample in (valid, valid.assign(topic='汇总')):
        for (topic, rate, policy), g in sample.groupby(['topic', 'rate', 'policy'], sort=False):
            up = g[g.raw > 0]
            worst = g.loc[g.net.idxmin()]
            result.append(dict(topic=topic, rate=rate, policy=policy, n=len(g), net=g.net.median(),
                               profit=(g.net > 0).sum(), mdd=g.mdd.median(), over=(g.mdd > .10+1e-12).sum(),
                               paused=g.pause.ne('').sum(), worst=worst.net, worst_start=worst.start,
                               worst_dd=g.mdd.max(), intraday=(g.low_dd > .10+1e-12).sum(),
                               extra=g.extra_loss.max(), trades=g.trades.sum(), exposure=g.exposure.mean(),
                               skipped=g.skipped.sum()/g.possible.sum(), fees=g.fee.median(),
                               improved=(g.mdd < g.base_dd-1e-12).sum(), beat_fixed=(g.net > g.fixed+1e-12).sum(),
                               up_n=len(up), up_net=up.net.median(), up_raw=up.raw.median(), up_wins=(up.net > 0).sum()))
    return pd.DataFrame(result)


def run():
    inputs = json.loads((OUT / 'inputs.json').read_bytes())['files']
    market = load_market()
    days = market[0].days
    sources = {}
    for topic in ('S04', 'S10', 'S11', 'S16'):
        path = next(p for p in inputs if p.endswith(f'/{topic}/calc/candidates.csv'))
        sources[topic] = prepare(*market, pd.read_csv(path))
    check_paths(days, sources)
    del market
    main, windows, orders, daily = [], [], [], []
    first, split, stop = days.index('2018-01-02'), days.index('2023-12-21'), days.index('2026-12-18') + 1
    for topic, batches in sources.items():
        for part, a, b in [('前段', first, split), ('后段', split, stop), ('全期', first, stop)]:
            main.extend(compare(days, batches, a, b, topic, part, orders, daily))
            if part != '全期':
                for i in range(a, b-119, 60):
                    windows.extend(compare(days, batches, i, i+120, topic, part))
    windows = pd.DataFrame(windows)
    summary = summarize(windows)
    research_table().to_csv(OUT / '原始策略研究.csv', index=False, encoding='utf-8-sig')
    for name, data in [('主路径', main), ('窗口', windows), ('汇总', summary), ('逐笔', orders), ('逐日', daily)]:
        pd.DataFrame(data).to_csv(OUT / (name + '.csv'), index=False, encoding='utf-8-sig')
    for path, digest in inputs.items():
        with open(path, 'rb') as f:
            assert hashlib.file_digest(f, 'sha256').hexdigest() == digest, path
    print('原件复核相符', len(inputs), '主路径', len(main), '窗口行', len(windows))
    print(summary[summary.topic == '汇总'].round(4).to_string(index=False))


if __name__ == '__main__':
    run()
