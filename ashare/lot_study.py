"""复用补档版季度名单，离线复算两万元整手账户。python -m ashare.lot_study"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from math import floor

import numpy as np
import pandas as pd

from . import entry_audit, long_audit, paths, rank_audit
from .lab import archives, history


ROOT = rank_audit.OUT / 'extended'
OUT = paths.DATA / 'research' / 'factor-study' / 'lots'
END = '2026-12-11'
CAPITAL = 20_000.
STOCKS = ('低波30整手', '低波前5', '低波分行业5')
FUNDS = {'沪深300ETF': 'sh510300', '上证红利ETF': 'sh510880'}
BASES = ('同池等权', '低波30')


@dataclass(frozen=True)
class Quote:
    open: float
    close: float
    preclose: float
    st: int = 0
    dividend: float = 0.
    pay: str = ''


def load_stocks(codes, start):
    root = rank_audit.ROOT / 'identity'
    bars, calendar, _, breaks = history.load(paths.DATA, through=END)
    if breaks or calendar[-1] != END:
        raise ValueError('复权接续或行情截止日不符')
    bars = entry_audit.extend_history(bars, root)
    bars = bars.loc[bars.code.isin(codes) & bars.date.ge(start),
                    ['date', 'code', 'open', 'close', 'preclose']]
    identity = pd.concat(chunk[chunk.code.isin(codes)] for chunk in
                         pd.read_csv(root / 'identity.csv.gz', chunksize=250_000))
    bars = bars.merge(identity, on=['date', 'code'], how='left', validate='1:1')
    bars['st'] = bars.st.fillna(-1).astype(int)
    quotes = defaultdict(dict)
    for r in bars.itertuples():
        quotes[r.date][r.code] = Quote(r.open, r.close, r.preclose, r.st)
    dates = [d for d in calendar if d >= start]
    retired = defaultdict(list)
    trading_days = pd.Index(dates)
    for r in pd.read_csv(root / 'meta.csv').dropna(subset=['outDate']).itertuples():
        code = r.code.replace('.', '')
        if code in codes and start <= r.outDate <= END:
            retired[dates[trading_days.searchsorted(r.outDate)]].append(code)
    return dates, quotes, retired


def load_funds(dates, quotes):
    _, opening, close, payouts, _, _ = long_audit.load()
    for i, code in enumerate(long_audit.FUNDS):
        for j, day in enumerate(dates):
            t = pd.Timestamp(day)
            pay, amount = next(((str(p.date()), a) for k, p, a in payouts.get(t, []) if k == i), ('', 0.))
            prev = close.at[pd.Timestamp(dates[j-1]), code] if j else 0.
            quotes[day][code] = Quote(opening.at[t, code], close.at[t, code], prev-amount, 0, amount, pay)


def plans(low=None):
    if low is None:
        frame = pd.read_csv(ROOT / 'plans.csv')
        low = frame[(frame.scope == '已核非ST') & (frame.method == '低波30')]
    sectors = archives.industries(paths.DATA / 'research' / 'model-lab' / 'sources', low.signal.tolist())
    schedules = {name: {} for name in (*STOCKS, *FUNDS)}
    rows = []
    for r in low.itertuples():
        groups = sectors[r.signal]
        origin = '证监会季表' if '证监会季表' in groups else 'BaoStock历史行业'
        codes = r.codes.split()
        sector = groups[origin].reindex(codes)
        if len(set(codes)) != 30 or sector.isna().any() or r.signal in schedules[STOCKS[0]]:
            raise ValueError(f'{r.signal} 低波计划或历史行业不完整')
        diverse = sector.drop_duplicates().index[:5].tolist()
        if len(diverse) != 5:
            raise ValueError(f'{r.signal} 不足五个行业')
        for method, selected in zip(STOCKS, [codes, codes[:5], diverse]):
            schedules[method][r.signal] = selected
            for c in selected:
                rows.append(dict(signal=r.signal, trade=r.trade, method=method, code=c,
                                 rank=codes.index(c)+1, industry=sector[c], source=origin))
        for method, code in FUNDS.items():
            schedules[method][r.signal] = [code]
    return schedules, pd.DataFrame(rows), sectors


def charges(day, amount, sell, etf, stress):
    commission = max(5., amount * (.0003 if etf else .00025))
    transfer = 0. if etf else amount * (.00002 if day < '2022-04-29' else .00001)
    stamp = amount * (.001 if day < '2023-08-28' else .0005) if sell and not etf else 0.
    return tuple(round(stress * x, 2) for x in (commission, transfer, stamp, amount * .0005))


def blocked(q, day, sell, etf):
    if q is None or not q.open > 0 or not q.preclose > 0:
        return '停牌或缺价'
    if not sell and q.st != 0:
        return 'ST或身份未知'
    scale = 1000 if etf else 100
    pct = 5 if q.st == 1 and day < '2026-07-06' else 10
    limit = (round(q.preclose * scale) * (100-pct if sell else 100+pct) + 50) // 100
    price = round(q.open * scale)
    if sell and price <= limit:
        return '跌停'
    if not sell and price >= limit:
        return '涨停'
    return ''


def replay(dates, quotes, retired, schedule, *, etf=False, stress=1, sectors=None, slots=None):
    cash = nav = CAPITAL
    qty, last, pending = {}, {}, {}
    due = defaultdict(float)
    ledger, daily = [], []
    for prev, day in zip(dates, dates[1:]):
        today, yesterday = quotes[day], quotes[prev]
        buys, sells, fees, loss, proxy = 0., 0., 0., 0., 0.
        denied = too_small = short = 0
        for c in retired.get(day, []):
            if c in qty:
                written = qty.pop(c) * last[c]
                loss += written
                pending.pop(c, None)
                ledger.append(dict(date=day, code=c, event='摘牌归零', loss=written, cash=cash))
        # 先认前收持仓的权益。股票除权差额收盘才入账，ETF 等实际发放日。
        for c, n in qty.items():
            q = today.get(c)
            if q and q.pay:
                due[q.pay] += n * q.dividend
            elif not etf and q and q.preclose > 0:
                dividend = round(n * (last[c] - q.preclose), 2)
                if dividend:
                    proxy += dividend
                    ledger.append(dict(date=day, code=c, event='除权差额待入账', shares=n,
                                       dividend=dividend, cash=cash))
        credit = due.pop(day, 0.)
        cash += credit
        if credit:
            ledger.append(dict(date=day, code=schedule[dates[0]][0], event='ETF派息', dividend=credit, cash=cash))
        orders = {}
        if prev in schedule:
            targets = schedule[prev]
            if sectors:
                source = sectors[prev]
                industry = source.get('证监会季表', source.get('BaoStock历史行业'))
            budget = nav / (slots or len(targets))
            desired = {c: floor(budget / (100*yesterday[c].close) + 1e-10)*100 for c in targets}
            pending = {c: n-desired.get(c, 0) for c, n in qty.items() if n > desired.get(c, 0)}
            orders = {c: n-qty.get(c, 0) for c, n in desired.items() if n > qty.get(c, 0)}
            for c, n in desired.items():
                if not n:
                    too_small += 1
                    ledger.append(dict(date=day, code=c, event='不足一手', budget=budget,
                                       reference=yesterday[c].close, cash=cash))
        for c, n in qty.items():
            if c in yesterday and yesterday[c].st == 1:
                pending[c] = n
                orders.pop(c, None)
        for sell, requests in [(True, pending.copy()), (False, orders)]:
            for c, requested in requests.items():
                q = today.get(c)
                reason = blocked(q, day, sell, etf)
                n = 0 if reason else requested
                if reason and not sell:
                    denied += 1
                while n:
                    amount = round(n * q.open, 2)
                    costs = charges(day, amount, sell, etf, stress)
                    if sell or amount + sum(costs) <= cash + 1e-8:
                        break
                    n -= 100
                    reason = '现金不足'
                if reason == '现金不足':
                    short += 1
                if not n:
                    amount, costs = 0., (0.,)*4
                elif sell:
                    qty[c] -= n
                    if not qty[c]:
                        del qty[c]
                    del pending[c]
                    sells += amount
                else:
                    qty[c] = qty.get(c, 0) + n
                    buys += amount
                fees += sum(costs)
                cash = round(cash + (amount if sell else -amount) - sum(costs), 2)
                ledger.append(dict(date=day, code=c, event='卖' if sell else '买', requested=requested,
                                   shares=n, price=q.open if q else None, amount=amount, commission=costs[0],
                                   transfer=costs[1], stamp=costs[2], slippage=costs[3], reason=reason,
                                   holding=qty.get(c, 0), cash=cash))
        cash = round(cash + proxy, 2)
        if cash < 0:
            raise ValueError(f'{day} 现金透支')
        if proxy:
            ledger.append(dict(date=day, event='除权差额合计到账', cash=cash))
        exposure = Counter()
        for c, n in qty.items():
            if c in today:
                last[c] = today[c].close
            exposure[industry.get(c, '未知') if sectors else c] += n * last[c]
        assets = sum(exposure.values())
        turnover = (buys + sells) / nav
        nav = cash + assets + sum(due.values())
        daily.append(dict(date=day, nav=nav/CAPITAL, equity=nav, cash=cash, assets=assets,
                          due=sum(due.values()), dividend=proxy+credit, retired_loss=loss, held=len(qty),
                          stale=len(qty.keys()-today.keys()), pending_sells=len(pending), blocked_buys=denied,
                          too_small=too_small, short=short, fees=fees, buys=buys, sells=sells, turnover=turnover,
                          cash_ratio=cash/nav, industry_max=max(exposure.values(), default=0.)/nav if sectors else None,
                          bank=exposure['66']/nav if sectors else None))
    return pd.DataFrame(daily), pd.DataFrame(ledger)


def results(daily, start):
    rows = []
    for (method, stress), g in daily.groupby(['method', 'stress'], sort=False):
        g = g.reset_index(drop=True)
        # 沿用上轮的分段、首日回撤和日历年化，费用直接列元，不做零费反推。
        parts = rank_audit.summarize(g.assign(gross=g.nav), start).drop(columns=['gross', 'drag'])
        for part in parts.to_dict('records'):
            days = g[g.date.between(part['first'], part['last'])]
            rows.append(dict(method=method, stress=stress, **part, end_value=days.equity.iloc[-1],
                             cash_ratio=days.cash_ratio.mean(), bank=days.bank.mean(),
                             industry_max=days.industry_max.mean(), too_small=days.too_small.sum(),
                             short=days.short.sum(), loss=days.retired_loss.sum(), dividend=days.dividend.sum(),
                             buys=days.buys.sum(), sells=days.sells.sum()))
    previous = pd.read_csv(ROOT / 'returns.csv')
    previous = previous[(previous.scope == '已核非ST') & previous.method.isin(BASES)]
    df = pd.DataFrame(rows)
    for method, key in zip(BASES, ['pool', 'original']):
        ref = previous[previous.method == method].set_index('period')
        for col in ('first', 'last', 'days'):
            if not df.period.map(ref[col]).eq(df[col]).all():
                raise ValueError(f'{method} 对照日期不一致')
        df[key] = np.where(df.stress == 1, df.period.map(ref.cagr), df.period.map(ref.stress))
        df['excess_'+key] = df.cagr - df[key]
    for method, code in FUNDS.items():
        ref = df[df.method == method][['period', 'stress', 'net', 'cagr', 'end_value']]
        df = df.merge(ref, on=['period', 'stress'], suffixes=('', '_ref'), validate='m:1')
        df['excess_'+code] = df.cagr - df.pop('cagr_ref')
        df['gap_'+code] = df.net - df.pop('net_ref')
        df['opportunity_'+code] = df.pop('end_value_ref') - df.end_value
    return df


def report(df, targets, ledger):
    regular = df[df.stress == 1]
    full = regular[regular.period == '全期'].set_index('method')
    double = df[(df.stress == 2) & (df.period == '全期')].set_index('method')
    first, last = full.loc[STOCKS[0]], full.loc['上证红利ETF']
    original = first.original
    diverse = regular[regular.method == STOCKS[2]].set_index('period')
    dividend = regular[regular.method == '上证红利ETF'].set_index('period')
    best = diverse.loc[diverse.index.str.isdigit(), 'net'].idxmax()
    omit = full.net.add(1) / regular[regular.period == best].set_index('method').net.add(1) - 1
    deals = ledger[(ledger.method == STOCKS[2]) & (ledger.stress == 1)
                   & ledger.date.str.startswith(best) & ledger.amount.gt(0)]
    pairs = []
    for _, group in deals.groupby('code'):
        if len(group) == 2 and group.event.tolist() == ['买', '卖'] and group.holding.iloc[-1] == 0:
            buy, sell = group.itertuples()
            if buy.shares == sell.shares:
                fees = group[['commission', 'stamp', 'transfer', 'slippage']].sum().sum()
                pairs.append((sell.amount - buy.amount - fees, buy, sell))
    profit, buy, sell = max(pairs, key=lambda pair: pair[0])
    lines = ['# 两万元能否照搬季度低波30', '',
             f'{first["first"]} 至 {END}，{first.days} 个交易日，{targets.signal.nunique()} 次调仓。'
             f'原低波30允许碎股，年化 {original:.2%}。改用整手和逐笔费用后，年化 {first.cagr:.2%}，'
             f'日均持有 {first.avg_held:.1f} 只，现金占 {first.cash_ratio:.1%}。'
             f'同日起投的上证红利 ETF 年化 {last.cagr:.2%}。', '',
             f'**分行业 5 只全期年化 {diverse.loc["全期", "cagr"]:.2%}，优势集中在前段。** '
             f'2023 年起年化 {diverse.loc["2023起", "cagr"]:.2%}，低于上证红利 ETF 的 {dividend.loc["2023起", "cagr"]:.2%}。'
             f'表现最好的 {best} 年分行业组合涨 {diverse.loc[best, "net"]:.2%}，其中 {buy.code} 在 {buy.date} 买入 {buy.shares:.0f} 股、{sell.date} 卖出，'
             f'扣费价差 {profit:,.2f} 元。事后剔除 {best} 年，两边其余年份收益连乘后，'
             f'分行业累计 {omit[STOCKS[2]]:.2%}，上证红利 ETF 累计 {omit["上证红利ETF"]:.2%}。'
             '这是对单年影响的检查，沿用各年原仓位，没有重新选股。', '',
             '## 同期两万元账户', '',
             '|方法|期末元|累计|年化|最大回撤|双费年化|双费最大回撤|相对同池年化差（百分点）|',
             '|---|---:|---:|---:|---:|---:|---:|---:|']
    for name, r in full.iterrows():
        s = double.loc[name]
        lines.append(f'|{name}|{r.end_value:,.2f}|{r.net:.2%}|{r.cagr:.2%}|{r.drawdown:.2%}|{s.cagr:.2%}|'
                     f'{s.drawdown:.2%}|{100*r.excess_pool:+.2f}|')
    lines.extend(['', '## 分段和机会成本', '',
                  '前后两段沿用原有仓位和现金。机会成本按 ETF 期末资产减对应股票账户期末资产，正数表示少赚，负数表示领先。', '',
                  '|方法|至 2022 年化|2023 起年化|至 2022 回撤|2023 起回撤|对沪深300 ETF 少赚元|对上证红利 ETF 少赚元|',
                  '|---|---:|---:|---:|---:|---:|---:|'])
    for name, r in full.iterrows():
        parts = regular[regular.method == name].set_index('period')
        a, b = parts.loc['至2022'], parts.loc['2023起']
        diff = f'{r.opportunity_sh510300:+,.0f}|{r.opportunity_sh510880:+,.0f}' if name in STOCKS else '—|—'
        lines.append(f'|{name}|{a.cagr:.2%}|{b.cagr:.2%}|{a.drawdown:.2%}|{b.drawdown:.2%}|{diff}|')
    ref = pd.read_csv(ROOT / 'returns.csv')
    lines.extend(['', '固定研究对照来自同日补档组，允许碎股，单边 0.15%，双费 0.30%。', '',
                  '|研究对照|全期年化|至 2022 年化|2023 起年化|最大回撤|双费年化|', '|---|---:|---:|---:|---:|---:|'])
    for name in BASES:
        p = ref[(ref.scope == '已核非ST') & (ref.method == name)].set_index('period')
        r = p.loc['全期']
        lines.append(f"|{name}|{r.cagr:.2%}|{p.loc['至2022','cagr']:.2%}|{p.loc['2023起','cagr']:.2%}|"
                     f' {r.drawdown:.2%}|{r.stress:.2%}|')
    lines.extend(['', '## 资金使用和行业集中', '',
                  '持仓数和权重均为逐日收盘均值。行业权重按总资产算，最大行业取每日最高占比再平均。66 为货币金融服务，作为银行集中度近似。', '',
                  '|方法|持仓数|现金|行业66|最大行业|不足一手股次|买入受阻股次|现金缩单股次|顺延股日|摘牌损失元|',
                  '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|'])
    for name in STOCKS:
        r = full.loc[name]
        lines.append(f'|{name}|{r.avg_held:.1f}|{r.cash_ratio:.1%}|{r.bank:.1%}|{r.industry_max:.1%}|{r.too_small}|'
                     f'{r.blocked}|{r.short}|{r.delayed_days}|{r.loss:,.0f}|')
    lines.extend(['', '|方法|买入元|卖出元|实成交笔|佣金元|过户费元|印花税元|滑点元|总费用元|除权代理或派息元|',
                  '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|'])
    for name, r in full.iterrows():
        deals = ledger[(ledger.stress == 1) & (ledger.method == name) & (ledger.amount > 0)]
        lines.append(f'|{name}|{r.buys:,.0f}|{r.sells:,.0f}|{len(deals)}|{deals.commission.sum():,.2f}|'
                     f'{deals.transfer.sum():,.2f}|{deals.stamp.sum():,.2f}|{deals.slippage.sum():,.2f}|{r.fees:,.2f}|{r.dividend:,.2f}|')
    lines.extend(['', '## 逐年净收益', '', '|年份|' + '|'.join(full.index) + '|', '|---|' + '---:|'*len(full)])
    for year, group in regular[regular.period.str.isdigit()].groupby('period'):
        lines.append(f'|{year}|' + '|'.join(f'{v:.2%}' for v in group.set_index('method').net.reindex(full.index)) + '|')
    lines.extend(['', '## 如何复算和解读', '',
                  '- 只用 `rank_audit --extended` 已核非 ST 的季度计划。主板上市满三年、250 个有效成交日且有价差、近 60 日均额至少 5000 万，按 60 日复权收益标准差从小到大取 30 只。用原补档，含后来退市股。',
                  '- 只比较整手原名单、原排名前 5、原排名逐个取不同行业的前 5。五只对应每份初始 4000 元，未搜索持股数或行业上限。历史行业优先证监会季表，其次 BaoStock，截面早于信号日且相距不超过一年。每季用当时分类，持仓漂移或顺延可使行业权重超过 20%。',
                  '- 季末收盘总资产等分，按当日原始收盘价向下取整到 100 股。次日开盘按原始报价先卖后买，按排名依次用剩余现金买入，余额不足则逐手缩单，余款不计息，未成交买单不追。与原碎股结果的差距同时含定仓时点、仓位、成本和权益处理差异。',
                  '- 缺价、缺昨收双向不成交，涨停不买，跌停卖单顺延到能卖或新季覆盖。主板按 10%，2026-07-06 前 ST 按 5%，按分四舍五入。ST 或身份未知不新买，前一交易日确认 ST 后排队退出。停牌持仓按末价，摘牌日归零。身份档不能识别全部退市整理期与特殊无涨跌幅日。',
                  '- 股票佣金万 2.5，ETF 万 3，每笔最低 5 元。股票双边过户费 2022-04-29 前万 0.2、其后万 0.1，卖出印花税 2023-08-28 前千 1、其后千 0.5。滑点各单边万 5，作为现金成本。双费把各项含最低佣金翻倍后重新成交。开盘同价卖款即买、能按报价成交属于简化假设，未模拟盘口队列和市场冲击。',
                  '- 股票用前次原始收盘减当日除权昨收乘隔夜股数，收盘作现金差额入账。昨收包含复权因子反推和分位取整，无法区分现金分红、送转及配股，未核到账日与红利税。股数维持整手，送转后可能低估实际持股、高估现金。ETF 使用 `long_audit` 的 510300、510880 实价与分红，除息先记应收，发放日才可用，同期同季度整手再投。',
                  '- 分年首末年不完整，日历年化，最大回撤含段前收盘，期末按市值未强平。此次沿用已看过结果的历史样本，行业风格和少数个股会影响表现，不能据此认定未来有稳定超额。', '',
                  'Python 3.12 运行 `python -m ashare.lot_study`。'
                  '[季度目标](plans.csv) · [逐笔成交和未成交原因](trades.csv) · [每日资金](daily.csv) · [分段汇总](returns.csv)。'
                  'stress 为 1 或 2 倍费用。收益、权重与回撤用小数，金额为元。opportunity 为截至各段末从同一起点累计的机会成本，gap 为段内收益率差。'])
    return '\n'.join(lines) + '\n'


def main():
    schedules, targets, sectors = plans()
    start = targets.signal.min()
    dates, quotes, retired = load_stocks(set(targets.code), start)
    following = dict(zip(dates, dates[1:]))
    if not targets.signal.map(following).eq(targets.trade).all():
        raise ValueError('计划交易日不符')
    load_funds(dates, quotes)
    daily, trades = [], []
    for method, schedule in schedules.items():
        for stress in (1, 2):
            d, t = replay(dates, quotes, retired, schedule, etf=method in FUNDS, stress=stress,
                          sectors=sectors if method in STOCKS else None)
            daily.append(d.assign(method=method, stress=stress))
            trades.append(t.assign(method=method, stress=stress))
    daily = pd.concat(daily, ignore_index=True)
    trades = pd.concat(trades, ignore_index=True)
    summary = results(daily, start)
    text = report(summary, targets, trades)
    OUT.mkdir(parents=True, exist_ok=True)
    for name, frame in [('plans', targets), ('daily', daily), ('trades', trades), ('returns', summary)]:
        frame.to_csv(OUT / f'{name}.csv', index=False, encoding='utf-8-sig', float_format='%.12g')
    (OUT / 'summary.md').write_text(text, encoding='utf-8')
    print(summary[summary.period.eq('全期')][['method', 'stress', 'cagr', 'drawdown', 'end_value']].to_string(index=False))


if __name__ == '__main__':
    main()
