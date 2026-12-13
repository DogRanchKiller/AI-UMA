"""用逐笔流水和收盘持仓独立还原每日盈亏，所有金额按分对账。"""
from collections import Counter, defaultdict
from functools import lru_cache
from math import isfinite

from .. import paper
from . import archives


def peer_returns(ctx, days, codes):
    panel = ctx['panel']
    sources = archives.industries(ctx['out'] / 'sources', days) if 'out' in ctx else {}
    starts = panel.date.searchsorted(days)
    stops = panel.date.searchsorted(days, side='right')
    slices = {day: slice(start, stop) for day, start, stop in zip(days, starts, stops)}

    @lru_cache(maxsize=None)
    def groups(day):
        source = sources.get(day, {})
        industry = source.get('证监会季表', source.get('BaoStock历史行业'))
        if industry is None:
            return {}
        batch = panel.iloc[slices[day]]
        sector = batch.code.map(industry)
        returns = batch.r1.groupby(sector, sort=False)
        n = returns.transform('count') - 1
        mean = (returns.transform('sum') - batch.r1) / n.where(n >= 5)
        return {c: float(r) for c, r in zip(batch.code, mean) if c in codes and isfinite(r)}

    return groups


def reconcile(days, closes, ledger, quote, peers, capital):
    fills, credits = defaultdict(list), defaultdict(Counter)
    for code, p in ledger:
        for day, action, n, price, fee in p.fills:
            fills[day].append((code, n if action in ('建仓', '加仓') else -n, price, fee))
        for day, amount in p.credits:
            credits[day][code] += amount

    previous, cash, equity, cost = {}, capital, capital, 0
    totals, daily = Counter(), []
    for day, (balance, nav, paid, held) in zip(days, closes, strict=True):
        row = Counter(dict.fromkeys(('industry', 'selection', 'sizing', 'execution', 'unassigned', 'adjustment',
                                     'fees', 'commission', 'transfer', 'stamp', 'stock_days', 'covered'), 0))
        quantity = Counter({c: h[0] for c, h in previous.items()})
        cash += sum(credits[day].values())
        for code, n, price, fee in fills[day]:
            quantity[code] += n
            cash -= n * price + fee
            amount = paper._d(abs(n) * price) / 100
            commission = max(paper._d(paper.FEES['min_commission']), amount * paper._d(paper.FEES['commission']))
            row['commission'] += int(100 * paper._money(commission))
            row['transfer'] += int(100 * paper._money(amount * paper._d(paper.FEES['transfer'])))
            if n < 0:
                row['stamp'] += int(100 * paper._money(amount * paper._d(paper.FEES['stamp_sell'])))
            row['fees'] += fee
            # 以当日除权参考价为界，买入高开为负，卖出高开为正。
            row['execution'] += n * (quote((day, code))[1] - price)
        for code in previous.keys() | held.keys():
            old, mark, _ = previous.get(code, (0, 0, 0))
            n, close, fixed = held.get(code, (0, 0, 0))
            bar = quote((day, code))
            pre = bar[1] if bar else mark
            row['adjustment'] += old * (pre - mark) + credits[day][code]
            if not n:
                continue
            row['stock_days'] += 1
            if not bar or not bar[2]:
                row['unassigned'] += n * (close - pre)
                continue
            change = close - pre
            row['sizing'] += (n - fixed) * change
            peer = peers(day).get(code)
            if peer is None:
                row['unassigned'] += fixed * change
                continue
            row['covered'] += 1
            industry = round(fixed * pre * peer / 100)
            row['industry'] += industry
            row['selection'] += fixed * change - industry
        gross = sum(row[k] for k in ('industry', 'selection', 'sizing', 'execution', 'unassigned', 'adjustment'))
        row.update(gross=gross, net=gross - row['fees'], fills=len(fills[day]))
        if (cash != balance or quantity != Counter({c: h[0] for c, h in held.items()})
                or row['net'] != nav - equity or row['fees'] != paid - cost
                or row['fees'] != row['commission'] + row['transfer'] + row['stamp']):
            raise ValueError(f'{day} 逐日归因与现金、持股、权益或费用不符')
        totals.update(row)
        if not row['covered']:
            row['industry'] = row['selection'] = None
        daily.append(dict(day=day, cash=cash, equity=nav, **row))
        previous, equity, cost = held, nav, paid
    if not totals['covered']:
        totals['industry'] = totals['selection'] = None
    return dict(totals=dict(totals), daily=daily)


def report(attribution, cases):
    lines = ['### 逐日盈亏归因（元）',
             f"每组 {len(attribution['fixed']['daily']):,} 个市场日，逐日核对现金、股数、费用和权益，差额均为零。"
             '下表覆盖全部成交和未平仓，前六项相加再减费用得到净额。',
             '| 方案 | 行业 | 选股 | 仓位 | 开盘执行 | 跨档与折现 | 未拆分 | 费用 | 净额 | 同行可核/持仓股日 |',
             '|---|' + '---:|' * 9]
    for case, name in cases.items():
        t = attribution[case]['totals']
        amounts = [t[k] for k in ('industry', 'selection', 'sizing', 'execution', 'adjustment', 'unassigned', 'fees', 'net')]
        cells = ['—' if v is None else f'{v/100:.2f}' for v in amounts]
        lines.append(f"| {name} | " + ' | '.join(cells) + f" | {t['covered']}/{t['stock_days']} |")
    lines.extend([
        '按同笔首仓当时可用资金和 25% 预算的整手股数作参照。行业按参考股数乘昨收参考价和当日同行平均涨幅计算。'
        '选股为参考股数的当日涨跌额减行业，仓位为实际收盘股数与参考股数之差带来的涨跌额。仅作事后拆分，不能据此判断选股能力。',
        '同行取当日样本，剔除自身后至少 5 只，优先用已发布的证监会季表，其次用 BaoStock 历史行业。'
        '同行不足时参考股数的盈亏、缺收盘价时沿用旧价的盈亏均列入未拆分。',
        '开盘执行按实际成交相对昨收参考价的差额计算，卖高为正、买高为负。跨档与折现计入昨收参考价与前次估值之差及除权折现。'
        '未成交不估算机会成本，未计滑点。',
        '### 成交成本（元）',
        '| 方案 | 成交笔数 | 毛额 | 佣金 | 过户费 | 印花税 | 合计费用 |', '|---|' + '---:|' * 6])
    for case, name in cases.items():
        t = attribution[case]['totals']
        lines.append(f"| {name} | {t['fills']} | {t['gross']/100:.2f} | {t['commission']/100:.2f} "
                     f"| {t['transfer']/100:.2f} | {t['stamp']/100:.2f} | {t['fees']/100:.2f} |")
    lines.append('本机 `latest.json` 中 `stages.5.attribution` 按方案保存逐日明细 `daily` 和合计 `totals`，金额单位为分。')
    return lines
