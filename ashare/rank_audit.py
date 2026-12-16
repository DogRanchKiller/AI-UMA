"""季度价格位置与持仓缓冲离线对照。运行 python -m ashare.rank_audit。"""
from __future__ import annotations

import argparse
import hashlib
import json
from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import paths
from .lab import history


ROOT = paths.DATA / 'research' / 'long-audit'
OUT = ROOT / 'ranks'
FEE = .0015
METHODS = ('同池等权', '低位20%', '前30', '缓冲45', '低波30', '动量30')


@dataclass
class Market:
    dates: list[str]
    codes: pd.Index
    opening: np.ndarray
    close: np.ndarray
    up: np.ndarray
    down: np.ndarray
    st: np.ndarray
    signals: dict[int, np.ndarray]
    factors: dict | None = None
    retire: dict | None = None
    signal_prices: dict | None = None


def positions(frame, rows):
    """输入按股票、日期排序，只保留指定截面。滚动窗口按实际成交记录计算。"""
    c = frame.close * frame.adj
    starts = frame.groupby('code', sort=False).cumcount().to_numpy()
    lo = c.rolling(250).min().to_numpy()[rows]
    hi = c.rolling(250).max().to_numpy()[rows]
    amount = frame.amount.rolling(60).mean().to_numpy()[rows]
    ok = (starts[rows] >= 249) & (hi > lo) & (amount >= 50_000_000)
    return np.divide(c.to_numpy()[rows] - lo, hi - lo, where=ok,
                     out=np.full(len(rows), np.nan))


def load_market(extended=False, *, month_shift=0):
    b, dates, stats, breaks = history.load(paths.DATA, through='2026-12-11')
    if extended:
        from .entry_audit import extend_history
        b = extend_history(b, ROOT / 'identity')
    if breaks:
        raise ValueError(f'复权接续失败，无法跨段估值 {breaks}')
    codes = pd.Index(sorted(b.code.unique()))
    calendar = pd.Index(dates)
    di, ci = calendar.get_indexer(b.date), codes.get_indexer(b.code)
    shape = len(dates), len(codes)
    st = np.full(shape, -1, dtype=np.int8)
    root = ROOT / 'identity'
    archive = root / 'identity.csv.gz'
    with archive.open('rb') as src:
        stats['identity_sha256'] = hashlib.file_digest(src, 'sha256').hexdigest()
    for chunk in pd.read_csv(archive, chunksize=250_000):
        t, k = calendar.get_indexer(chunk.date), codes.get_indexer(chunk.code)
        ok = (t >= 0) & (k >= 0) & chunk.st.isin([0, 1]).to_numpy()
        st[t[ok], k[ok]] = chunk.st.to_numpy()[ok]
    meta = pd.read_csv(root / 'meta.csv')
    meta.index = meta.code.str.replace('.', '', regex=False)
    ready = pd.to_datetime(meta.ipoDate.reindex(codes)) + pd.DateOffset(years=3)
    retire = {}
    for i, day in enumerate(meta.outDate.reindex(codes)):
        if isinstance(day, str) and dates[0] <= day <= dates[-1]:
            retire.setdefault(calendar.searchsorted(day), []).append(i)
    stats.update(start=dates[0], end=dates[-1], days=len(dates), rows=len(b), stocks=len(codes),
                 unknown=int((st[di, ci] < 0).sum()), st=int((st[di, ci] == 1).sum()),
                 missing_ipo=int(ready.isna().sum()),
                 missing_retired=int((meta.outDate.between(dates[0], dates[-1]) & ~meta.index.isin(codes)).sum()))
    quarters = (pd.to_datetime(calendar).to_period('M') - month_shift).asfreq('Q')
    ends = np.flatnonzero(quarters[1:] != quarters[:-1])
    rows = np.flatnonzero(np.isin(di, ends))
    score = positions(b, rows)
    signals = {}
    signal_prices = {}
    factors = {'低波30': {}, '动量30': {}}
    adjusted = b.close * b.adj
    # 两个窗口均短于同池准入要求的 250 条记录，取值不会跨越股票边界。
    risk = adjusted.pct_change(fill_method=None).rolling(60).std().to_numpy()[rows]
    momentum = (1 - adjusted.shift(20) / adjusted.shift(249)).to_numpy()[rows]
    for day in ends:
        mask = di[rows] == day
        values = np.full(len(codes), np.nan)
        values[ci[rows[mask]]] = score[mask]
        values[~ready.le(pd.Timestamp(dates[day])).to_numpy()] = np.nan
        if np.isfinite(values).any():
            signals[int(day)] = values
            quotes = np.full(len(codes), np.nan)
            quotes[ci[rows[mask]]] = b.close.to_numpy()[rows[mask]]
            signal_prices[int(day)] = quotes
            for name, factor in [('低波30', risk), ('动量30', momentum)]:
                ranked = np.full(len(codes), np.nan)
                ranked[ci[rows[mask]]] = factor[mask]
                ranked[~np.isfinite(values)] = np.nan
                factors[name][int(day)] = ranked
    if not signals:
        raise ValueError('没有够 250 日的季末截面')

    opening, close = np.zeros(shape), np.zeros(shape)
    opening[di, ci] = b.open * b.adj
    close[di, ci] = b.close * b.adj
    # 不复权的分价按四舍五入算涨跌停，缺交易或参考价时两侧都不成交。
    up, down = np.ones(shape, bool), np.ones(shape, bool)
    pre = np.rint(b.preclose.to_numpy() * 100)
    price = np.rint(b.open.to_numpy() * 100)
    narrow = (st[di, ci] == 1) & (di < calendar.searchsorted('2026-07-06'))
    pct = np.where(narrow, 5, 10)
    up[di, ci] = ~(pre > 0) | (price >= (pre * (100 + pct) + 50) // 100)
    down[di, ci] = ~(pre > 0) | (price <= (pre * (100 - pct) + 50) // 100)
    return Market(dates, codes, opening, close, up, down, st, signals, factors, retire, signal_prices), stats


def select(score, identity, held, method, explore):
    eligible = np.isfinite(score) & ((identity != 1) if explore else (identity == 0))
    ids = np.flatnonzero(eligible)
    if method == '同池等权':
        return ids
    if method == '低位20%':
        return ids[score[ids] <= .20]
    # 输入列已按代码排好，稳定排序保证同分时按代码升序。
    ranked = ids[np.argsort(score[ids], kind='stable')]
    if method != '缓冲45':
        return ranked[:30]
    keep = ranked[:45][held[ranked[:45]]][:30]
    return np.r_[keep, ranked[~np.isin(ranked, keep)][:30 - len(keep)]]


def simulate(m, method, explore, fee, *, recovery=0., survivors=False):
    shares = np.zeros(len(m.codes))
    last = m.close[min(m.signals)].copy()
    pending = np.zeros_like(shares)
    cash = 1.
    nav = 1.
    daily, plans = [], []
    omitted = [i for codes in (m.retire or {}).values() for i in codes] if survivors else []
    for day in range(min(m.signals) + 1, len(m.dates)):
        retired = (m.retire or {}).get(day, [])
        loss = shares[retired] @ last[retired]
        cash += loss * recovery
        shares[retired] = pending[retired] = 0.
        op = np.where(m.opening[day] > 0, m.opening[day], last)
        target = np.array([], dtype=int)
        rebalance = day - 1 in m.signals
        if rebalance:
            score = (m.factors or {}).get(method, m.signals)[day-1]
            identity = m.st[day - 1]
            if omitted:
                identity = identity.copy()
                identity[omitted] = 1
            target = select(score, identity, shares > 0, method, explore)
            plans.append(dict(signal=m.dates[day - 1], trade=m.dates[day], count=len(target),
                              unknown=int((identity[target] < 0).sum()),
                              excluded_st=int(((identity == 1) & np.isfinite(score)).sum()),
                              codes=' '.join(m.codes[target])))
            if m.signal_prices and len(target):
                lot = np.rint(m.signal_prices[day - 1][target] * 100)
                plans[-1].update(one_lot_total=lot.sum(), over_budget=int((lot > 20000 / len(target)).sum()))
            # 开盘按总资产等权。未成交卖单保留股数，新季目标覆盖上季余单。
            desired = np.zeros_like(shares)
            if len(target):
                budget = (cash + shares @ op) / len(target)
                desired[target] = budget / op[target]
            pending = np.maximum(shares - desired, 0.)
        # 盘后确认新增 ST，次日开盘排队退出。
        danger = m.st[day - 1] == 1
        pending[danger] = shares[danger]
        sold = np.where(m.down[day], 0., pending)
        sales = sold @ op
        pending -= sold
        shares -= sold
        cash += sales * (1 - fee)
        buys = blocked = 0
        if rebalance:
            need = np.maximum(desired - shares, 0.)
            denied = m.up[day] | (m.st[day] == 1)
            blocked = int(((need > 0) & denied).sum())
            need[denied] = 0.
            cost = need @ op
            if cost > 0:
                fraction = min(1., max(cash, 0.) / (cost * (1 + fee)))
                shares += need * fraction
                buys = cost * fraction
                cash -= buys * (1 + fee)
        last = np.where(m.close[day] > 0, m.close[day], last)
        value = cash + shares @ last
        daily.append(dict(date=m.dates[day], nav=value, retired_loss=loss*(1-recovery)/nav, turnover=(sales + buys) / nav,
                          fees=(sales + buys) * fee / nav, blocked_buys=blocked,
                          pending_sells=int((pending > 0).sum()), held=int((shares > 0).sum()),
                          stale=int(((shares > 0) & (m.close[day] == 0)).sum()), cash=cash))
        nav = value
    return pd.DataFrame(daily), pd.DataFrame(plans)


def summarize(daily, base):
    years = daily.date.str[:4]
    groups = {'全期': daily, '至2022': daily[years <= '2022'], '2023起': daily[years >= '2023']}
    groups.update(dict(tuple(daily.groupby(years))))
    rows = []
    for label, g in groups.items():
        if g.empty:
            continue
        i = g.index[0]
        initial = daily.nav.iloc[i-1] if i else 1.
        pre = daily.gross.iloc[i-1] if i else 1.
        curve = np.r_[initial, g.nav]
        net = curve[-1] / initial - 1
        gross = g.gross.iloc[-1] / pre - 1
        start = daily.date.iloc[i-1] if i else base
        span = (pd.Timestamp(g.date.iloc[-1]) - pd.Timestamp(start)).days
        rows.append(dict(period=label, first=g.date.iloc[0], last=g.date.iloc[-1], days=len(g),
                         gross=gross, net=net, drag=gross-net,
                         cagr=(1 + net)**(365.25 / span) - 1,
                         drawdown=(curve / np.maximum.accumulate(curve) - 1).min(),
                         turnover=g.turnover.sum(), fees=g.fees.sum(), avg_held=g.held.mean(),
                         blocked=g.blocked_buys.sum(), delayed_days=g.pending_sells.sum(),
                         stale_days=g.stale.sum(), final_pending=g.pending_sells.iloc[-1]))
    return pd.DataFrame(rows)


def report(results, stats, plans, curves):
    primary = results[results.scope == '已核非ST']
    full = primary[primary.period == '全期']
    lines = ['# 季度价格位置与排名缓冲实测', '',
             f"{stats['start']} 至 {stats['end']}，共 {stats['stocks']:,} 只主板股、{stats['rows']:,} 条有效日线。"
             f"首个信号 {stats['first_signal']}，从 {full.iloc[0]['first']} 开始计收益，共 {stats['quarters']} 次调仓。首末年不完整。", '',
             '| 已核非 ST | 零费用累计 | 扣费累计 | 年化 | 对同池年化差 | 最大回撤 | 双边成交倍数 | 费用率合计 | 买入受阻笔数 | 卖出顺延股日 |',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for r in full.itertuples():
        lines.append(f'| {r.method} | {r.gross:.2%} | {r.net:.2%} | {r.cagr:.2%} | {100*r.excess_cagr:+.2f} 个百分点 '
                     f'| {r.drawdown:.2%} | {r.turnover:.2f} | {r.fees:.2%} | {r.blocked} | {r.delayed_days} |')
    lines.extend(['', '## 逐年扣费收益', '', '| 年份 | ' + ' | '.join(METHODS) + ' |', '|---|' + '---:|'*len(METHODS)])
    for year, group in primary[primary.period.str.isdigit()].groupby('period'):
        returns = group.set_index('method').net.reindex(METHODS)
        lines.append(f'| {year} | ' + ' | '.join(f'{v:.2%}' for v in returns) + ' |')
    lines.extend(['', '## 分段和费用压力', '', '表中为各段年化，双倍成本按单边 0.30% 重新成交。', '',
                  '|策略|至 2022|2023 起|双费全期|双费相对同池（百分点）|摘牌归零天数|', '|---|---:|---:|---:|---:|---:|'])
    for method in METHODS:
        part = primary[primary.method.eq(method)].set_index('period')
        written_off = curves.loc[curves.method.eq(method) & curves.scope.eq('已核非ST'), 'retired_loss'].gt(0).sum()
        lines.append(f"|{method}|{part.loc['至2022','cagr']:.2%}|{part.loc['2023起','cagr']:.2%}|"
                     f"{part.loc['全期','stress']:.2%}|{part.loc['全期','stress_excess']*100:+.2f}|{written_off}|")
    if stats['extended']:
        lines.extend(['', '## 退市样本对年化的影响', '',
                      '仅存续股一列用事后名单剔除后来摘牌的公司，只为衡量样本偏差。另两列均纳入退市股。末价回收假定摘牌日按末次报价全额变现，实际清算金额及时间未知。', '',
                      '|策略|仅存续股|摘牌零回收|摘牌末价回收|', '|---|---:|---:|---:|'])
        for r in full.itertuples():
            lines.append(f'|{r.method}|{r.survivors:.2%}|{r.cagr:.2%}|{r.recovered:.2%}|')
    unknown = plans[(plans.scope == '含未知探索') & (plans.method == '同池等权')].unknown.sum()
    top = curves[(curves.scope == '已核非ST') & (curves.method == '前30')]
    peak = top.loc[top.blocked_buys.idxmax()]
    low = plans[(plans.scope == '已核非ST') & (plans.method == '低波30')]
    lines.extend(['', '## 两万元能否配齐低波30', '',
                  f'按信号日未复权收盘价，每只各买 100 股，{len(low)} 期中有 {low.one_lot_total.gt(20000).sum()} 期超过两万元，'
                  f'所需本金中位数 {low.one_lot_total.median():,.0f} 元。按两万元等权，平均每期有 {low.over_budget.mean():.1f} 只连一手也买不到。'
                  '逐期数据见 plans.csv 的 one_lot_total 和 over_budget。未计费用和次日开盘变化，仅估算资金门槛。'])
    lines.extend(['', '## 计算口径与交易限制', '',
                  '- 追加两项探索。低波30 取最近 60 个成交日复权日收益波动最小的 30 只。动量30 取第 249 个成交日前至第 20 个成交日前复权涨幅最大的 30 只。均用同池，代码破同分。若到摘牌仍有仓位，按零回收做保守估值，损失列在 daily.csv 的 retired_loss。',
                  '- 按上市日满三年、最近 60 个成交日均额至少 5000 万筛选。用含季末当天的 250 个有效复权收盘价，计算（当前价−最低价）÷（最高价−最低价）。不足 250 日或无价差剔除。低位取位置 ≤20%，前 30 独立按全池位置升序、同分按代码选取。缓冲优先保留仍在前 45 的实际持仓，再补足 30。未加入原项目的财报及分红条件。',
                  f"- 逐日身份来自 identity/identity.csv.gz，上市日来自 meta.csv。有效行情中 {stats['st']:,} 条 ST、{stats['unknown']:,} 条身份未知。主组只选信号日确认非 ST，探索组允许未知，探索同池共纳入未知 {unknown} 股次。两组均排除明确 ST，交易日已知 ST 不新买，持仓确认 ST 后次日尝试退出。缺 {stats['missing_retired']} 只区间内退市股行情，存在幸存者偏差。",
                  '- 季末收盘后选股，下一交易日开盘按市值等权调整，先卖后买。按原始开盘价和昨收判涨跌停。缺报价、缺昨收或涨停不买，未买到留现金，余款不足按比例缩减。跌停或缺报价卖出顺延，新季目标覆盖余单。停牌按末次收盘估值。实际持仓可能不足或超过 30 只。期末按收盘估值，未强制平仓。',
                  f'- 前 30 组单日买入受阻最多的是 {peak.date}，共 {peak.blocked_buys} 笔，当日收盘持仓 {peak.held} 只。',
                  '- 零费用与单边 0.15% 分开运行。成交倍数和费用率分别按当日买卖合计及费用除以前日净值，逐日相加。费用对复利的影响见 returns.csv 的 drag。净值按日收盘计算，年化按日历跨度复利。分段与逐年沿用上期仓位。',
                  '- 允许碎股，按开盘价计算目标与成交，忽略最低佣金、整手、冲击和排队，缺行情视同停牌，复权价近似分红再投资。数千只等权仅为研究基准。历史结果不能替代前向验证。', '',
                  f"用 Python 3.12 运行 `python -m ashare.rank_audit{' --extended' if stats['extended'] else ''}`。returns.csv 含逐年及分段收益，daily.csv 为收盘净值、现金及成交受阻记录，plans.csv 为目标名单，coverage.json 为行情与身份覆盖。"])
    return '\n'.join(lines) + '\n'


def main(extended=False):
    m, stats = load_market(extended)
    stats['extended'] = extended
    stats.update(first_signal=m.dates[min(m.signals)], quarters=len(m.signals), fee=FEE)
    summaries, curves, plans = [], [], []
    for explore in (False, True):
        for method in METHODS:
            tags = dict(scope='含未知探索' if explore else '已核非ST', method=method)
            daily, targets = simulate(m, method, explore, FEE)
            daily['gross'] = simulate(m, method, explore, 0.)[0].nav
            curves.append(daily.assign(**tags))
            plans.append(targets.assign(**tags))
            stress = simulate(m, method, explore, FEE*2)[0]
            stress['gross'] = daily.gross
            rates = summarize(stress, stats['first_signal']).cagr
            result = summarize(daily, stats['first_signal']).assign(stress=rates, **tags)
            if extended and not explore:
                for label, opts in [('survivors', dict(survivors=True)), ('recovered', dict(recovery=1.))]:
                    alternate = simulate(m, method, explore, FEE, **opts)[0]
                    alternate['gross'] = daily.gross
                    result[label] = summarize(alternate, stats['first_signal']).cagr
            summaries.append(result)
    results = pd.concat(summaries, ignore_index=True)
    benchmark = results[results.method == METHODS[0]][['scope', 'period', 'net', 'cagr', 'stress']]
    results = results.merge(benchmark, on=['scope', 'period'], suffixes=('', '_base'), validate='m:1')
    results['excess'] = results.net - results.net_base
    results['excess_cagr'] = results.cagr - results.cagr_base
    results['stress_excess'] = results.stress - results.stress_base
    OUT.mkdir(parents=True, exist_ok=True)
    for name, frame in [('returns', results), ('daily', pd.concat(curves)), ('plans', pd.concat(plans))]:
        frame.to_csv(OUT / f'{name}.csv', index=False, encoding='utf-8-sig', float_format='%.12g')
    (OUT / 'coverage.json').write_text(json.dumps(stats, indent=2), encoding='utf-8')
    (OUT / 'summary.md').write_text(report(results, stats, pd.concat(plans), pd.concat(curves)), encoding='utf-8')
    print(stats)
    print(results[results.period == '全期'][['scope', 'method', 'net', 'cagr', 'excess_cagr',
                                           'drawdown', 'turnover', 'fees', 'blocked', 'delayed_days']].to_string(index=False))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--extended', action='store_true')
    extended = parser.parse_args().extended
    if extended:
        OUT = OUT / 'extended'
    main(extended)
