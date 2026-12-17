"""gold-cash-v1，预设区间买入持有，金额元。股票腿以相同指数单位计价。"""
from math import isfinite
from statistics import correlation, StatisticsError


def _window(days, returns):
    end = min(range(60, len(days)), key=returns.__getitem__)
    return dict(start=days[end-60], end=days[end], net=returns[end])


def _performance(days, values, turnover, fees):
    peak = start = bottom = streak = longest = 0
    high, worst = 20000, 0
    for i, value in enumerate(values):
        if value >= high:
            high, peak = value, i
        dd = 1-value/high
        if dd > worst:
            worst, start, bottom = dd, peak, i
        streak = streak+1 if value < (values[i-1] if i else 20000) else 0
        longest = max(streak, longest)
    recovery = next((i for i in range(bottom, len(days))
                     if values[i] >= max(20000, values[start])), None)
    windows = {i:values[i]/values[i-60]-1 for i in range(60, len(days))}
    return dict(net=values[-1]/20000-1, drawdown=worst, peak=days[start], trough=days[bottom],
                recovery=days[recovery] if recovery is not None else None,
                recovery_days=recovery-start if recovery is not None else None,
                worst60=_window(days, windows), consecutive_losses=longest,
                turnover=turnover/20000, fees=fees), windows


def compare(index, market, nav):
    """三个输入均为日期到价格，净值仅作事后拆解，不能用来替代成交价。"""
    days = sorted(index)
    if len(days) < 61 or index.keys() != market.keys() or not index.keys() <= nav.keys():
        raise ValueError('交易日不齐或不足 60 期')
    if any(not isfinite(data[d]) or data[d] <= 0 for data in (index, market, nav) for d in days):
        raise ValueError('价格或净值无效')
    first, last = days[0], days[-1]
    buy, sell = market[first]+.001, market[last]-.001
    qty = int(3995/(buy*100))*100
    if not qty or sell <= 0:
        raise ValueError('无法按预设单位交易')
    entry, exit_value = round(qty*buy, 2), round(qty*sell, 2)
    costs = [max(5, round(v*.00025, 2)) for v in (entry, exit_value)]
    cash = [8000+12000*index[d]/index[first] for d in days]
    base, base_windows = _performance(days, cash, 0, 0)
    premiums = {d:market[d]/nav[d]-1 for d in days}
    annual = {}
    for year in sorted({d[:4] for d in days}):
        indexes = [i for i,d in enumerate(days) if d[:4]==year and i]
        if not indexes:
            continue
        stock, gold = ([v[days[i]]/v[days[i-1]]-1 for i in indexes] for v in (index, market))
        try:
            corr = correlation(stock, gold)
        except StatisticsError:
            corr = None
        annual[year] = dict(pairs=len(indexes), stock_gold=corr)
    result = dict(first=first, last=last, days=len(days), qty=qty, debit=entry+costs[0],
                  net_sale=exit_value-costs[1], cash=base, annual=annual,
                  premium=dict(entry=premiums[first], exit=premiums[last], low=min(premiums.values()),
                               high=max(premiums.values()), pnl=qty*((market[last]-nav[last])-(market[first]-nav[first]))))
    for multiple, name in [(1,'gold'), (2,'double')]:
        values = [v-entry-multiple*costs[0]+qty*market[d] for d,v in zip(days,cash)]
        values[-1] = cash[-1]+exit_value-entry-multiple*sum(costs)
        report, windows = _performance(days, values, entry+exit_value, multiple*sum(costs))
        relative = {i:v-base_windows[i] for i,v in windows.items()}
        report.update(worst_relative=_window(days,relative), weaker_windows=sum(v<0 for v in relative.values()),
                      drawdown_improvement=base['drawdown']-report['drawdown'],
                      net_difference=report['net']-base['net'])
        result[name] = report
    return result
