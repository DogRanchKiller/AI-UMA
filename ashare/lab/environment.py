"""按信号日的市场宽度分组，对照三种形态的五日净收益。"""

import numpy as np
import pandas as pd


def _breadth(p):
    flags = pd.DataFrame({
        'above': p.close > p.ma20,
        'up': p.r1 > 0,
        'down': p.r1 < 0,
    })
    days = flags.groupby(p.date).mean()
    high, low = days.above >= .6, days.above <= .4
    rising, falling = days.up > days.down, days.up < days.down
    days['state'] = np.select(
        [high & rising, high & falling, low & rising, low & falling],
        ['高位走强', '高位回落', '低位回升', '低位走弱'], default='分化')
    return days


def _compare(group):
    paired = group.dropna(subset=['strategy', 'market'])
    spread = paired.strategy - paired.market
    n, trades = len(paired), int(group.trades.sum())
    if not n:
        verdict = '无配对'
    elif n < 30 or trades < 50:
        verdict = '样本少'
    elif spread.mean() <= 0:
        verdict = '未跑赢'
    elif paired.strategy.mean() <= 0:
        verdict = '跑赢但未盈利'
    elif spread.median() <= 0:
        verdict = '均值占优，中位数未占优'
    else:
        verdict = '样本内占优'
    return {
        'days': n, 'signals': int(group.signals.sum()), 'trades': trades,
        'net_pct': float(paired.strategy.mean()) if n else None,
        'market_pct': float(paired.market.mean()) if n else None,
        'excess_pp': float(spread.mean()) if n else None,
        'median_pp': float(spread.median()) if n else None,
        'verdict': verdict,
    }


def run(ctx: dict) -> dict:
    day, p = ctx['day'], ctx['panel']
    report = {'title': '市场环境与五日表现', 'summary': '缺少可用主板样本，无法划分环境。',
              'lines': [], 'metrics': {}, 'states': {}}
    if p.empty:
        return report
    days = _breadth(p)
    report['states'] = days.state.to_dict()
    lines = report['lines']
    if day in days.index:
        now = days.loc[day]
        latest = f'{day} {now.state}'
        lines.append(f'{latest}：主板样本中 {now.above:.1%} 站上20日线，'
                     f'上涨 {now.up:.1%}，下跌 {now.down:.1%}。')
    else:
        latest = f'{day} 缺少当日样本'
    lines.extend([
        '站上20日线占比 ≥60% 为高位、≤40% 为低位；上涨家数多于下跌为走强或回升，'
        '反之为回落或走弱。中间区间或涨跌家数相同记分化。',
        '突破：收盘超过此前20日最高；回调：收盘在20日线上且近5日下跌；'
        '修复：收盘在20日线下且当日上涨。各条件独立统计。',
    ])

    # 次日开盘进入，隔5日退出，最多再等3日；整日留足窗口，避免只统计先卖出的股票。
    calendar = [d for d in ctx['calendar'] if d <= day]
    mature = days.index.intersection(calendar[:-9])
    groups = {}
    report['metrics'] = {'mature_days': len(mature), 'groups': groups}
    if mature.empty:
        report['summary'] = f'{latest}，尚无留足五日持有及顺延窗口的信号日。'
        return report

    y = p.y5.where(p.end5.notna() & p.end5.le(day) & np.isfinite(p.y5))
    market = y.groupby(p.date).mean().reindex(mature)
    masks = {
        '突破': p.close > p.high20,
        '回调': (p.close > p.ma20) & (p.r5 < 0),
        '修复': (p.close < p.ma20) & (p.r1 > 0),
    }
    for name, mask in masks.items():
        daily = y[mask].groupby(p.date[mask]).agg(signals='size', trades='count', strategy='mean')
        daily = daily.reindex(mature)
        daily['market'] = market
        for state, group in daily.groupby(days.state):
            groups.setdefault(state, {})[name] = _compare(group)

    lines.extend([
        f'已留足窗口的信号日：{mature.min()} 至 {mature.max()}，共 {len(mature)} 日。'
        '次日开盘进入，隔5个交易日开盘退出，最多顺延3日，已扣成本。'
        '有效/触发按笔计；不可成交或结果缺失不算零。',
        '同日先分别等权算策略与全体有结果的主板样本（含策略股），再对配对日等权。'
        '差值为策略减主板，单位百分点；中位差取逐日差值中位数。',
        '|环境|策略|配对日|有效/触发|五日净均|同日主板|平均差|中位差|观察|',
        '|---|---|---:|---:|---:|---:|---:|---:|---|',
    ])
    wins = enough = 0
    for state, strategies in groups.items():
        for name, row in strategies.items():
            values = [row[k] for k in ('net_pct', 'market_pct', 'excess_pp', 'median_pp')]
            cells = '|'.join('—' if v is None else f'{v:+.2f}{unit}'
                             for v, unit in zip(values, ('%', '%', '', '')))
            lines.append(f"|{state}|{name}|{row['days']}|{row['trades']}/{row['signals']}|"
                         f"{cells}|{row['verdict']}|")
            wins += row['verdict'] == '样本内占优'
            enough += row['verdict'] not in ('无配对', '样本少')
    lines.append('不足30个配对日或50笔有效结果只列数值。样本内占优要求净均、平均差、中位差均为正。'
                 '各策略配对日可能不同，持有期重叠；多组探索未做样本外验证，不能据此认定稳定优势。')
    result = f'{enough} 组样本达标，其中 {wins} 组样本内占优' if enough else '各组配对样本均不足'
    report['summary'] = f'{latest}；历史环境与策略对照中，{result}。'
    return report
