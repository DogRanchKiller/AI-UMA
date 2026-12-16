"""离线长期对照。复算只读已有档案，--fetch 补齐公开行情。"""
from __future__ import annotations

import argparse
import hashlib
import json

import numpy as np
import pandas as pd

from . import allocation, net, paths


ROOT = paths.DATA / 'research' / 'long-audit' / 'indices'
END = '2026-12-11'
CSI = 'https://www.csindex.com.cn/csindex-home/perf/index-perf'
QQ = 'https://web.ifzq.gtimg.cn/appstock/app/fqkline/get'
INDEX = {'H00300': '沪深300', 'H00015': '上证红利', 'H00905': '中证500', 'H00922': '中证红利'}
FUNDS = ('sh510300', 'sh510880')
# 天天基金 fhsp_510300 / fhsp_510880，登记、除息、发放、每份元。2024 起沿用已核对的本地公告表。
EARLY = {
    'sh510300': [('2014-01-20', '2014-01-21', '2014-01-27', .048),
                 ('2015-01-19', '2015-01-20', '2015-01-23', .035),
                 ('2016-01-19', '2016-01-20', '2016-01-25', .051),
                 ('2017-01-20', '2017-01-23', '2017-01-26', .055),
                 ('2018-01-22', '2018-01-23', '2018-01-26', .046),
                 ('2019-01-15', '2019-01-16', '2019-01-21', .059),
                 ('2019-12-10', '2019-12-11', '2019-12-16', .062),
                 ('2021-01-15', '2021-01-18', '2021-01-21', .072),
                 ('2022-01-18', '2022-01-19', '2022-01-24', .075),
                 ('2023-01-13', '2023-01-16', '2023-01-19', .064)],
    'sh510880': [('2014-01-20', '2014-01-21', '2014-01-27', .059),
                 ('2015-01-19', '2015-01-20', '2015-01-23', .080),
                 ('2016-01-19', '2016-01-20', '2016-01-25', .050),
                 ('2017-01-20', '2017-01-23', '2017-01-26', .091),
                 ('2018-01-22', '2018-01-23', '2018-01-26', .109),
                 ('2019-01-15', '2019-01-16', '2019-01-21', .098),
                 ('2020-01-16', '2020-01-17', '2020-01-22', .144),
                 ('2021-01-15', '2021-01-18', '2021-01-21', .141),
                 ('2022-01-14', '2022-01-17', '2022-01-20', .086),
                 ('2023-01-13', '2023-01-16', '2023-01-19', .138)],
    'sh515180': [('2020-10-23', '2020-10-26', '2020-10-29', .051),
                 ('2021-10-20', '2021-10-21', '2021-10-26', .051),
                 ('2022-10-24', '2022-10-25', '2022-10-28', .044),
                 ('2023-10-23', '2023-10-24', '2023-10-27', .062),
                 ('2024-10-17', '2024-10-18', '2024-10-23', .063),
                 ('2025-10-20', '2025-10-21', '2025-10-24', .061),
                 ('2026-10-15', '2026-10-16', '2026-10-21', .061)]}


def fetch():
    ROOT.mkdir(parents=True, exist_ok=True)
    for code in (*INDEX, '000001'):
        file = ROOT / f'{code}.json'
        if not file.exists():
            rows = net.get_json(CSI, dict(indexCode=code, startDate='20050101', endDate=END.replace('-', '')), retries=1)['data']
            file.write_text(json.dumps(rows, ensure_ascii=False), encoding='utf8')
    for code in EARLY:
        for year in ([2019, *range(2020, 2027, 2)] if code == 'sh515180' else range(2014, 2027, 2)):
            file = ROOT / f'{code}-{year}.json'
            if not file.exists():
                start, end = ('2019-12-01', '2019-12-31') if year == 2019 else (f'{year}-01-01', min(f'{year+1}-12-31', END))
                param = f'{code},day,{start},{end},600,'
                rows = net.get_json(QQ, {'param': param}, retries=1)['data'][code]['day']
                file.write_text(json.dumps(rows, ensure_ascii=False), encoding='utf8')


def load():
    levels, opens, closes, dividends = {}, {}, {}, {}
    for code in ('000001', *INDEX):
        rows = json.loads((ROOT / f'{code}.json').read_text(encoding='utf8'))
        days = pd.to_datetime([r['tradeDate'] for r in rows], format='%Y%m%d')
        if days.has_duplicates or not days.is_monotonic_increasing or any(r['indexCode'] != code for r in rows):
            raise ValueError(f'{code} 日期或代码错误')
        if code == '000001':
            calendar = days[(days.weekday < 5) & np.array([bool(r['tradingVol']) for r in rows])]
            if calendar[0] != pd.Timestamp('2005-01-04') or calendar[-1] != pd.Timestamp(END):
                raise ValueError('上证交易日期范围不符')
        else:
            levels[INDEX[code]] = pd.Series([r['close'] for r in rows], index=days).loc[calendar]
    tri = pd.DataFrame(levels)
    etf_days = calendar[calendar.year >= 2014]
    saved = {f['code']: f for f in allocation.build(END)['funds']}
    for i, code in enumerate(FUNDS):
        rows = [r for year in range(2014, 2027, 2) for r in
                json.loads((ROOT / f'{code}-{year}.json').read_text(encoding='utf8'))]
        if not pd.to_datetime([r[0] for r in rows]).equals(etf_days) or any(float(r[5]) <= 0 for r in rows):
            raise ValueError(f'{code} 交易日不完整')
        opens[code] = [float(r[1]) for r in rows]
        closes[code] = [float(r[2]) for r in rows]
        for d, close, _, level in saved[code]['rows']:
            if close != closes[code][etf_days.get_loc(d)] or level != tri.loc[d].iloc[i]:
                raise ValueError(f'{code} {d} 未通过本机行情交叉核对')
        for record, ex, pay, amount in [*EARLY[code], *saved[code]['dividends']]:
            if etf_days.get_loc(ex) != etf_days.get_loc(record)+1 or pay < ex or pay not in etf_days:
                raise ValueError(f'{code} {ex} 派息日期错误')
            dividends.setdefault(pd.Timestamp(ex), []).append((i, pd.Timestamp(pay), amount))
    op, close = pd.DataFrame(opens, index=etf_days), pd.DataFrame(closes, index=etf_days)
    for frame in (tri, op, close):
        if not (np.isfinite(frame) & frame.gt(0)).all().all():
            raise ValueError('价格缺失或非正值')
    rows = [r for year in [2019, *range(2020, 2027, 2)] for r in
            json.loads((ROOT / f'sh515180-{year}.json').read_text(encoding='utf8')) if r[0] >= '2019-12-31']
    extra = pd.DataFrame([r[1:3] for r in rows], index=pd.to_datetime([r[0] for r in rows]), dtype=float)
    if (not extra.index.equals(calendar[calendar >= '2019-12-31']) or (extra <= 0).any().any()
            or not np.isfinite(extra).all().all() or any(float(r[5]) <= 0 for r in rows)):
        raise ValueError('515180 交易日或价格错误')
    dist = {}
    for record, ex, pay, amount in EARLY['sh515180']:
        if extra.index.get_loc(ex) != extra.index.get_loc(record)+1 or pay < ex or pay not in extra.index:
            raise ValueError(f'515180 {ex} 派息日期错误')
        dist[pd.Timestamp(ex)] = [(0, pd.Timestamp(pay), amount)]
    return tri, op, close, dividends, extra, dist


def signals(tri):
    # 月末收盘后发出信号，最后一个未走完的月份没有下月成交日。
    pair = tri.iloc[:, :2]
    m = pair.loc[~pair.index.to_period('M').duplicated(keep='last')]
    mom = m.pct_change(12, fill_method=None)
    winner = mom.eq(mom.max(axis=1), axis=0) & mom.gt(0)
    vol = pair.pct_change(fill_method=None).rolling(60).std().loc[m.index]
    inverse = 1 / vol
    const = lambda w: pd.DataFrame(np.tile(w, (len(m), 1)), columns=m.columns, index=m.index)
    return {'沪深300': const([1., 0.]), '上证红利': const([0., 1.]), '各半': const([.5, .5]),
            '双动量': winner.div(winner.sum(axis=1).clip(lower=1), axis=0),
            '十月均线': m.gt(m.rolling(10).mean()).astype(float) * .5,
            '波动倒数': inverse.div(inverse.sum(axis=1), axis=0)}


def account(prices, opening, orders, dividends, start, *, etf, stress=1, delay=1):
    dates = prices.index
    first = dates.searchsorted(pd.Timestamp(start))
    schedule = {dates.get_loc(d)+delay: (d, w) for d, w in zip(orders.index, orders.to_numpy())
                if d in dates and dates.get_loc(d)+1 >= first}
    cash, qty, due = 20000., np.zeros(prices.shape[1]), {}
    ledger, values = [], [cash]
    marks, fills = prices.to_numpy(), opening.to_numpy()
    for j in range(first, len(dates)):
        day = dates[j]
        for k, pay, amount in dividends.get(day, []):
            due[pay] = due.get(pay, 0.) + amount * qty[k]
        cash += due.pop(day, 0.)
        if j in schedule:
            signal, weights = schedule[j]
            price = fills[j]
            reference = marks[dates.get_loc(signal)]
            target = weights * (cash + qty @ reference) / reference
            if etf:
                target = np.floor(target / 100) * 100
            for k in np.argsort(target - qty):
                delta = target[k] - qty[k]
                if abs(delta) < 1e-8:
                    continue
                if etf:
                    dividend = sum(a for i, _, a in dividends.get(day, []) if i == k)
                    change = price[k] / (marks[j-1, k] - dividend) - 1
                    if np.sign(delta) * change >= .0995:
                        continue
                if not etf and delta > 0:
                    delta = min(delta, max(cash, 0.) / (price[k]*(1+.0008*stress)))
                while abs(delta) > 1e-8:
                    value = delta * price[k]
                    fee = stress * ((max(5., abs(value)*.0003) + abs(value)*.0005) if etf else abs(value)*.0008)
                    if value + fee <= cash + 1e-8:
                        break
                    if not etf or delta < 0:
                        raise ValueError('成交金额超过可用现金')
                    delta -= 100
                if abs(delta) < 1e-8:
                    continue
                qty[k] += delta
                cash -= value + fee
                ledger.append((signal, day, k, delta, price[k], fee, cash))
        values.append(cash + qty @ marks[j] + sum(due.values()))
    return pd.Series(values, index=dates[first-1:]), ledger


def stats(nav):
    years = (nav.index[-1]-nav.index[0]).days/365.2425
    return (nav.iloc[-1]/nav.iloc[0])**(1/years)-1, (nav/nav.cummax()-1).min()


def fresh_accounts(tri, op, close, dividends, extra, dist, rules):
    """每个月末重新出发，隔离已有份额、分红和现金余额对起点的影响。"""
    rows = []
    for code, prices, opening, payouts, orders, start in [
            ('510300', close, op, dividends, rules['沪深300'], '2014-12-31'),
            ('510880', close, op, dividends, rules['上证红利'], '2014-12-31'),
            ('515180', extra[[1]], extra[[0]], dist, rules['沪深300'].iloc[:, :1], '2019-12-31')]:
        ends = orders.loc[start:].index[:-1]
        for i, signal in enumerate(ends[:-12]):
            last = ends[min(i + 60, len(ends)-1)]
            first = prices.index[prices.index.get_loc(signal) + 1]
            nav, _ = account(prices.loc[signal:last], opening.loc[signal:last], orders.loc[signal:last],
                             payouts, first, etf=True)
            for months in (12, 36, 60):
                if i + months < len(ends):
                    end = ends[i+months]
                    rows.append((code, signal, first, end, months, nav.at[end]/20000-1,
                                 tri.at[end, '沪深300']/tri.at[signal, '沪深300']-1))
    result = pd.DataFrame(rows, columns=['代码', '信号日', '首个交易日', '期末', '月数', '基金累计', '指数累计'])
    control = result[result.代码 == '510300'][['信号日', '月数', '基金累计']]
    return result.merge(control.rename(columns={'基金累计':'同额300ETF'}), on=['信号日', '月数'], validate='m:1')


def evaluate(tri, op, close, dividends, extra_prices, dist):
    rules = signals(tri)
    report = ['# 多年配置与实际 ETF 对照', '', f'截至 {END}。以下均为历史复算。2020 年起单独检验，未用后段筛参数。', '',
              '沪深300、上证红利、中证500、中证红利采用中证指数全收益序列。上证综指有成交量的工作日作为日历。'
              '指数段含发布前回溯记录和 ETF 上市前的记录，仅作方法对照。基金段用 510300、510880 的未复权开收盘和现金分红。看到指数表现后追加 515180，单独列示为探索性检验。', '',
              '月末收盘判断。双动量取过去 12 个月回报更高且为正的一只，否则持现金，平局平分。十月均线给各一半预算，收盘低于或等于自身十个月均线的部分留现金。波动倒数按最近 60 个交易日的日收益标准差倒数分配。各半每月恢复等权。', '',
              '每段从 2 万元重启，现金无息，期末按收盘估值。指数按下一交易日收盘模拟，单边 0.08%。目标份数用信号日收盘价计算，成交时资金不足则缩量。ETF 按次日开盘估计，先卖后买，整手，开盘同向涨跌幅达到 9.95% 时跳过该笔。佣金单边万三最低 5 元，滑点万五，未模拟竞价排队。除息日记应收，发放日可用，每月再投资。', '',
              '基准为同期沪深300全收益指数，另列同规则持有 300 的对照。完整年按自然年，滚动三年按月末相隔 36 个月，窗口重叠。双费同时加倍佣金、最低费和滑点。延后一天仅改变成交时点。']
    report += ['', '## 中证红利相对沪深300全收益的持有期检验', '',
               '起点为所列年份前一年底。把每个月末都当作可能的起点，窗口截止 2026 年 11 月最后一个交易日。'
               '最差差值是两者区间累计收益之差，单位为百分点。月度观察窗口高度重叠。', '',
               '|起始年|中证红利年化|300 年化|持有年数|跑赢窗口|最差差值|最差窗口终月|', '|---|---:|---:|---:|---:|---:|---|']
    for year in (2007, 2010, 2015, 2020):
        prices = tri.loc[tri.index[tri.index.year == year-1][-1]:, ['沪深300', '中证红利']]
        m = prices.resample('ME').last().iloc[:-1]
        for months in (36, 60, 120):
            returns = m.pct_change(months).dropna()
            if returns.empty:
                continue
            gap = returns['中证红利'] - returns['沪深300']
            report.append(f"|{year}|{stats(prices['中证红利'])[0]:.2%}|{stats(prices['沪深300'])[0]:.2%}|{months//12}|"
                          f"{(gap>0).sum()}/{len(gap)}|{gap.min()*100:+.2f}|{gap.idxmin():%Y-%m}|")
    years = tri.resample('YE').last().pct_change().loc['2007':'2025']
    report += ['', '### 用互不重叠的年份复核', '',
               '2007 年起每五年切一段，最后一段只含四个完整年。按完整年度回报连乘再取年均复利。下表均为含分红指数，未计交易费用。', '',
               '|期间|中证红利年化|沪深300 年化|中证500 年化|上证红利年化|中证红利胜过 300 的年份|',
               '|---|---:|---:|---:|---:|---:|']
    for first in range(2007, 2026, 5):
        part = years.loc[str(first):str(first+4)]
        rates = (1+part).prod() ** (1/len(part)) - 1
        wins = (part['中证红利'] > part['沪深300']).sum()
        report.append(f"|{first}–{part.index[-1].year}|{rates['中证红利']:.2%}|{rates['沪深300']:.2%}|"
                      f"{rates['中证500']:.2%}|{rates['上证红利']:.2%}|{wins}/{len(part)}|")
    logs = np.log1p(years)
    draws = np.random.default_rng(20261211).integers(0, len(years), size=(10000, len(years)))
    rates = np.exp(logs.mean())
    omit = np.exp((logs.sum()-logs)/(len(years)-1))
    sample = pd.DataFrame(np.exp(logs.to_numpy()[draws].mean(axis=1)), columns=years.columns)
    report += ['', '2007–2025 年按相同年份配对重抽 10,000 次，另逐年剔除一次。下表均为中证红利减对照的年化差，单位为百分点。', '',
               '|对照|年化差|逐年剔除最小差|重抽中间 95% 区间|', '|---|---:|---:|---:|']
    for name in ('沪深300', '中证500', '上证红利'):
        low, high = (sample['中证红利']-sample[name]).quantile([.025, .975])*100
        report.append(f"|{name}|{(rates['中证红利']-rates[name])*100:+.2f}|"
                      f"{(omit['中证红利']-omit[name]).min()*100:+.2f}|{low:+.2f} 至 {high:+.2f}|")
    starts = fresh_accounts(tri, op, close, dividends, extra_prices, dist, rules)
    starts.to_csv(ROOT/'分月起投.csv', index=False, encoding='utf-8-sig', float_format='%.10g')
    report += ['', '## 每月重新投入两万元', '',
               '510880 从 2014 年末、515180 从 2019 年末开始逐月测试。每个起点独立开设现金账户，按相同规则复算 510300。'
               '只纳入截至 2026 年 11 月底已满期的窗口。按收盘市值结算，未扣末日卖出费。相邻窗口重叠。分月起投.csv 收益列为小数。', '',
               '|基金|持有年数|胜过 300 全收益|胜过 510300|亏损窗口|相对 300 全收益最差累计差（百分点）|对应信号月|',
               '|---|---:|---:|---:|---:|---:|---|']
    for (code, months), sample in starts[starts.代码 != '510300'].groupby(['代码', '月数']):
        gap = sample.基金累计 - sample.指数累计
        report.append(f'|{code}|{months//12}|{(gap>0).sum()}/{len(sample)}'
                      f'|{(sample.基金累计>sample.同额300ETF).sum()}/{len(sample)}|{(sample.基金累计<0).sum()}/{len(sample)}|'
                      f'{gap.min()*100:+.2f}|{sample.at[gap.idxmin(), "信号日"]:%Y-%m}|')
    all_rows = []
    for label, start, etf in [('指数早段','2007',False),('指数近段','2020',False),('基金全段','2015',True),('基金近段','2020',True)]:
        last = '2019' if label == '指数早段' else END
        price = (close if etf else tri.iloc[:, :2]).loc[:last]
        opening = op.loc[:last] if etf else price
        begin = price.index.searchsorted(pd.Timestamp(start))
        index = tri.loc[price.index[begin-1]:price.index[-1]]
        bench = index.iloc[:, 0]/index.iloc[0, 0]*20000
        lines = {'300全收益': bench}
        if not etf:
            for code in ('中证500', '中证红利'):
                lines[code] = index[code]/index[code].iloc[0]*20000
        sensitivity = {}
        cases = dict(rules)
        if label == '基金近段':
            cases['中证红利ETF'] = rules['沪深300'].iloc[:, :1]
            lines['中证红利指数'] = index['中证红利']/index['中证红利'].iloc[0]*20000
        for name, orders in cases.items():
            if name == '中证红利ETF':
                args = extra_prices[[1]], extra_prices[[0]], orders, dist, start
            else:
                args = price, opening, orders, dividends if etf else {}, start
            nav, ledger = account(*args, etf=etf)
            lines[name] = nav
            high_cost = account(*args, etf=etf, stress=2)[0]
            later = account(*args, etf=etf, delay=2)[0]
            sensitivity[name] = (stats(high_cost)[0], stats(later)[0], len(ledger))
            all_rows.extend((label, name, s, d, 2 if name == '中证红利ETF' else k, *r) for s, d, k, *r in ledger)
        frame = pd.DataFrame(lines)
        frame.to_csv(ROOT / f'{label}净值.csv', float_format='%.6f')
        years = frame.resample('YE').last().pct_change().iloc[1:]
        complete = years[years.index.year < 2026]
        monthly = frame.resample('ME').last()
        if last == END:
            monthly = monthly.iloc[:-1]
        rolling = monthly.pct_change(36).dropna()
        report += ['', f'## {label} · {start} 至 {price.index[-1].date()}', '',
                   '|策略|年化|最大回撤|胜过300全收益的完整年|滚动三年胜率|双费年化|延后一天年化|成交笔数|',
                   '|---|---:|---:|---:|---:|---:|---:|---:|']
        for name, series in frame.items():
            annual, dd = stats(series)
            y = (complete[name] > complete.iloc[:, 0]).sum()
            r = (rolling[name] > rolling.iloc[:, 0]).sum()
            beats = f'{y}/{len(complete)}|{r}/{len(rolling)}' if name != '300全收益' else '—|—'
            extra = '—|—|—'
            if name in sensitivity:
                cost, lag, n = sensitivity[name]
                extra = f'{cost:.2%}|{lag:.2%}|{n}'
            report.append(f'|{name}|{annual:.2%}|{dd:.2%}|{beats}|{extra}|')
        report += ['', '### 跑赢是否集中在个别年份', '',
                   '按完整自然年做 10,000 次配对有放回抽样，报告复合年化之差的 2.5% 和 97.5% 分位。'
                   '逐年剔除一次，另列剔除后最小年化差。年度少、市场周期相关，结果只衡量敏感性，未作多重比较修正。', '',
                   '|策略|年化差重抽区间（百分点）|逐年剔除最小差（百分点）|最差滚动三年累计差（百分点）|', '|---|---:|---:|---:|']
        draws = np.random.default_rng(20261211).integers(0, len(complete), size=(10000, len(complete)))
        logs = np.log1p(complete.to_numpy())
        resampled = np.exp(logs[draws].mean(axis=1))
        omitted = np.exp((logs.sum(axis=0)-logs)/(len(logs)-1))
        for k, name in enumerate(frame.columns[1:], 1):
            lo, hi = np.quantile(resampled[:, k]-resampled[:, 0], [.025, .975])*100
            worst = (omitted[:, k]-omitted[:, 0]).min()*100
            low = (rolling[name]-rolling.iloc[:, 0]).min()*100
            report.append(f'|{name}|{lo:+.2f} 至 {hi:+.2f}|{worst:+.2f}|{low:+.2f}|')
        report += ['', '|年度|'+'|'.join(frame.columns)+'|', '|---|'+'---:|'*len(frame.columns)]
        for day, row in years.iterrows():
            year = '2026 至 12-11' if day.year == 2026 else str(day.year)
            report.append(f'|{year}|'+'|'.join(f'{v:.2%}' for v in row)+'|')
    pd.DataFrame(all_rows, columns=['区间','策略','信号日','交易日','资产序号','份数变化','价格','费用含滑点','现金']).to_csv(
        ROOT/'成交.csv', index=False, float_format='%.6f')
    report += ['', '## 证据与复算', '', '资产序号 0 为沪深300，1 为上证红利，2 为中证红利。前两只基金的收盘和全收益指数均与本机 2024 年起存档逐日核对。'
               '指数和 ETF 覆盖有重叠，近段也包含在基金全段内，不能相加当成独立验证。', '',
               f'[中证指数]({CSI}?indexCode=H00300&startDate=20050101&endDate=20261211) · [腾讯行情]({QQ}?param=sh510300,day,2014-01-01,2015-12-31,600,) · '
               '[300 分红](https://fundf10.eastmoney.com/fhsp_510300.html) · [上证红利分红](https://fundf10.eastmoney.com/fhsp_510880.html) · [中证红利分红](https://fundf10.eastmoney.com/fhsp_515180.html)', '',
               '复算运行 `python -m ashare.long_audit`，初次缺行情时加 `--fetch`。同目录保留逐日净值、逐笔成交及来源文件校验值。']
    (ROOT/'配置对照.md').write_text('\n'.join(report)+'\n',encoding='utf8')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fetch', action='store_true')
    if parser.parse_args().fetch:
        fetch()
    data = load()
    evaluate(*data)
    files = [*ROOT.glob('H*.json'), ROOT/'000001.json', *ROOT.glob('sh*-2*.json')]
    (ROOT/'sha256.txt').write_text(''.join(f'{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n' for f in sorted(files)), encoding='utf8')
    print(len(data[0]), len(data[1]), len(data[4]), sum(map(len, data[3].values())) + len(data[5]), ROOT/'配置对照.md')
