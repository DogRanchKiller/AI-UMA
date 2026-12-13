"""阶段 3：固定技术条件和观察期，按信号日独立配对，不按市场环境调参。"""

import pandas as pd

from ashare.patterns import COST


def _rules(p):
    # 每组首个期限用于模拟；代表股按信号日指标取最大值，不按回测结果选期限或补位。
    close, ma = p.close, p.ma20
    yield ("涨停延续", (1, 3), "收盘涨停", "5日涨幅", "次日封板可能无法成交",
           p.is_limit, p.r5)
    yield ("突破", (3, 1), "收盘高于此前20日最高价", "越过前高幅度", "跳空后可能跌回前高下方",
           close > p.high20, (close / p.high20 - 1) * 100)
    yield ("修复", (5, 1, 3), "收盘低于20日线且当日上涨", "当日涨幅", "弱势反弹未必回归均线",
           (close < ma) & (p.r1 > 0), p.r1)
    yield ("回调", (20, 5), "收盘高于20日线且5日下跌", "5日跌幅", "回调可能转为趋势反转",
           (close > ma) & (p.r5 < 0), -p.r5)
    yield ("较长趋势", (60, 20), "收盘高于20日线、20日线高于60日线且60日上涨", "60日涨幅",
           "均线滞后，持有期内可能大幅回撤", (close > ma) & (ma > p.ma60) & (p.r60 > 0), p.r60)


def _compare(returns, dates, hit, picks):
    signal = returns.where(hit).groupby(dates).agg(['mean', 'count'])
    other = returns.where(~hit).groupby(dates).agg(['mean', 'count'])
    paired = (signal['count'] > 0) & (other['count'] > 0)
    signal, other = signal[paired], other[paired]
    chosen = returns.loc[picks].set_axis(picks.index).reindex(signal.index).dropna()
    return {
        'days': len(signal), 'signals': int(signal['count'].sum()), 'controls': int(other['count'].sum()),
        'unknown': int((hit & returns.isna()).sum()),
        'net_pct': float(signal['mean'].mean()) if len(signal) else None,
        'control_pct': float(other['mean'].mean()) if len(signal) else None,
        'spread_pp': float((signal['mean'] - other['mean']).mean()) if len(signal) else None,
        'daily_p10_pct': float(signal['mean'].quantile(0.1)) if len(signal) else None,
        'pick_days': len(chosen),
        'pick_net_pct': float(chosen.mean()) if len(chosen) else None,
        'pick_spread_pp': float((chosen - other.loc[chosen.index, 'mean']).mean()) if len(chosen) else None,
    }


def _fmt(value):
    return '—' if value is None else f'{value:+.2f}'


def run(ctx: dict) -> dict:
    day, panel = ctx['day'], ctx['panel']
    # 面板按 date,code 排序；仅保留截至研究日的行，同分时取代码较小者。
    p = panel.iloc[:panel.date.searchsorted(day, side='right')] if not panel.empty else panel
    title = '多周期策略同日对照'
    if p.empty:
        return {'title': title, 'summary': '截至研究日没有可用样本。', 'lines': ['各期均无可比日。'],
                'metrics': {}, 'candidates': []}

    dates = p.date.astype('category')
    today = p.date.eq(day)
    rules = ['|模拟期 / 策略|收盘条件|取最大值|当日触发数|模拟代表|风险|',
             '|---|---|---|---:|---|---|']
    table = ['|策略|持有日|配对日|触发/对照股次|未得结果|触发净%|对照净%|差(点)|触发日均P10%|代表日|代表净%|代表差(点)|',
             '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    candidates, metrics = [], {}
    for name, periods, condition, label, risk, hit, strength in _rules(p):
        # 先在每个信号日选代表，再看各期是否成交、到期。未成交不能换成当日第二名。
        scores = strength[hit].dropna()
        picks = scores.groupby(dates, observed=True).idxmax()
        code = '—'
        if day in picks.index:
            idx = picks.at[day]
            code = str(p.at[idx, 'code'])
            candidates.append({'code': code, 'strategy': name, 'horizon': periods[0],
                               'reason': f'{condition}，{label} {strength.at[idx]:+.2f}%；{risk}'})
        count = int((today & hit).sum()) if today.any() else None
        rules.append(f"|{periods[0]}日 / {name}|{condition}|{label}|{count if count is not None else '缺档'}|{code}|{risk}|")
        metrics[name] = {'today': count, 'periods': {}}
        for h in periods:
            end = p[f'end{h}']
            known = p[f'y{h}'].where(end.le(day) & end.gt(p.date))
            m = _compare(known, dates, hit, picks)
            metrics[name]['periods'][str(h)] = m
            table.append(f"|{name}|{h}|{m['days']}|{m['signals']}/{m['controls']}|{m['unknown']}|"
                         f"{_fmt(m['net_pct'])}|{_fmt(m['control_pct'])}|{_fmt(m['spread_pp'])}|"
                         f"{_fmt(m['daily_p10_pct'])}|{m['pick_days']}|{_fmt(m['pick_net_pct'])}|"
                         f"{_fmt(m['pick_spread_pp'])}|")

    paired = [m for rule in metrics.values() for m in rule['periods'].values() if m['days']]
    positive = sum(m['spread_pp'] > 0 for m in paired)
    history = f'{len(paired)} 个有配对的策略期限中，{positive} 个日均净收益高于对照' if paired else '各期均无可比日'
    current = f'收盘有 {len(candidates)} 个模拟候选' if today.any() else '当日面板缺档'
    lines = [
        f'{day} 收盘确定各组，次日开盘无法买入则失效；从买入开盘起隔表中交易日数开盘退出，'
        f'跌停或停牌最多顺延 3 个交易日。复权净收益已扣 {COST:.1%} 成本。',
        '\n'.join(rules),
        '每组每天按表中指标取一只代表，同分取代码较小者，不能成交不递补。各组独立，同股可重复；'
        '模拟期预先固定，其他期限作对照。较长趋势只看价格，缺少时点基本面，不能视为价值投资。',
        '\n'.join(table),
        '同日未触发该条件的样本作对照。只计两边都有结果的日期，先组内等权，再各日等权；差为净收益之差（百分点）。'
        '代表差只用代表有结果的配对日。P10 是触发组每日平均净收益的第 10 百分位。',
        '未得结果为未到期、缺数或无法成交的触发股次，不计零；排除难成交样本可能产生偏差。'
        '持有期重叠且同时比较多组，结果仅供探索，不是可累加的组合收益。',
    ]
    return {'title': title, 'summary': f'{history}；{day} {current}。', 'lines': lines,
            'metrics': metrics, 'candidates': candidates}
