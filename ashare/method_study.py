"""离线逐年前推：python -m ashare.method_study。日常出页只读小摘要。"""
from __future__ import annotations

import json
from datetime import date

import numpy as np
import pandas as pd

from . import bars, paths, patterns, regime


HORIZONS = ((1, 3), (20, 40), (5, 10))  # 买入到预定卖出的市场日间隔
WAIT = 3
FIRST_TEST = 2023
VERSION = 1


def _file():
    return paths.DATA / 'research' / 'method-study.json'


def build(day: str) -> dict:
    """旧页面不能读到未来的研究结果，也不在日常任务里重跑历史。"""
    try:
        data = json.loads(_file().read_text(encoding='utf-8'))
        if (isinstance(data, dict) and data.get('version') == VERSION
                and date.fromisoformat(data['end']) <= date.fromisoformat(str(day))
                and isinstance(data['methods'], list) and len(data['methods']) == 3):
            json.dumps(data, allow_nan=False)
            return data
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def _history():
    old = bars.seed('2019-01-01')
    new = bars.load()
    seam = old.date.max()
    tail = new.loc[new.date > seam].sort_values(['code', 'date']).copy()
    if tail.empty:
        return old
    # 同一原价的因子在两份文件中可能只差末位；用接缝昨收衔接，避免平价误判突破。
    # 接缝时停牌的股票不能直接混用两个因子基准；从它首次恢复交易处对齐。
    last = old.drop_duplicates('code', keep='last').set_index('code')
    first = tail.drop_duplicates('code', keep='first').set_index('code')
    scale = (last.close * last.adj) / (first.preclose * first.adj)
    tail['adj'] *= tail.code.map(scale).fillna(1.)
    return pd.concat([old, tail], ignore_index=True)


def _panels(b):
    """日期×股票；停牌留空，滚动窗口按全市场日期计。"""
    days, dates = pd.factorize(b.date, sort=True)
    codes, names = pd.factorize(b.code)
    idx = days, codes

    def wide(values, fill=np.nan):
        a = np.full((len(dates), len(names)), fill)
        a[idx] = values
        return a

    valid = (b.volume > 0) & (b.adj > 0) & (b.close > 0) & (b.open > 0) & (b.preclose > 0)
    close = pd.DataFrame(wide((b.close * b.adj).where(valid)))
    names_ok = regime.known_names_ok(b)
    eligible = close.rolling(61).count().eq(61).to_numpy() & wide(names_ok, False)
    upper = patterns.upper_limit(b.preclose)
    lower = patterns._limit(b.preclose, .9)
    limit = wide(patterns.closed_at_limit(b, upper), False)
    first = limit.copy()
    first[1:] &= ~limit[:-1]
    high = close.shift().rolling(60).max()
    trend = (close > high * (1 + 1e-8)).to_numpy()
    mean = close.rolling(20).mean()
    band = mean - 2 * close.rolling(20).std(ddof=0)
    reversion = ((close.shift() < band.shift()) & (close >= band) & (close < mean)
                 & (close > close.shift())).to_numpy()
    opening = b.open * b.adj
    buy = wide(opening.where(valid & names_ok & (b.open < upper)))
    sell = wide(opening.where(valid & (b.open > lower)))
    return dates, eligible, (first, trend, reversion), buy, sell


def _trades(buy, sell, i, h):
    entry = buy[i + 1]
    target = i + 1 + h
    price = sell[target].copy()
    waiting = ~np.isfinite(price)
    for j in range(1, WAIT + 1):
        missing = ~np.isfinite(price)
        price[missing] = sell[target + j, missing]
    return (price / entry - 1 - patterns.COST) * 100, waiting


def _period(dates, eligible, signal, buy, sell, rows, h):
    # 两个候选期限使用同一批信号日；不能用年后才知道的卖价选下一年期限。
    records = []
    for i in rows:
        pool = eligible[i]
        chosen = pool & signal[i]
        if not chosen.any():
            continue
        ret, waiting = _trades(buy, sell, i, h)
        filled = np.isfinite(buy[i + 1])
        done = np.isfinite(ret)
        a, base = ret[chosen & done], ret[pool & done]
        records.append(dict(day=dates[i], i=i, n=chosen.sum(), blocked=(chosen & ~filled).sum(),
                            pending=(chosen & filled & ~done).sum(), delayed=(chosen & waiting & done).sum(),
                            base_n=pool.sum(), base_done=len(base), done=len(a), wins=(a > 0).sum(),
                            value=a.mean() if len(a) else np.nan, base=base.mean() if len(base) else np.nan))
    return pd.DataFrame(records)


def _pairs(frame):
    if frame.empty:
        return pd.DataFrame(columns=['day', 'i', 'value', 'base', 'gap'])
    paired = frame.dropna(subset=['value', 'base'])
    return paired.assign(gap=paired.value - paired.base)


def _summary(frame, step):
    counts = {k: int(frame[k].sum()) if len(frame) else 0 for k in
              ('n', 'blocked', 'pending', 'delayed', 'done', 'base_n', 'base_done')}
    pair = _pairs(frame)
    result = dict(**counts, days=len(pair), signal_days=len(frame))
    if pair.empty:
        return result
    # 隔开最长持有及顺延期，检查日均差是否依赖重叠窗口。
    spaced, next_i = [], 0
    for r in pair.itertuples():
        if r.i >= next_i:
            spaced.append(r.gap)
            next_i = r.i + step
    trimmed = pair.gap.sort_values().iloc[:-int(np.ceil(len(pair) * .05))]
    return dict(**result, start=pair.day.iloc[0], last=pair.day.iloc[-1],
                net=round(float(pair.value.mean()), 4), base=round(float(pair.base.mean()), 4),
                gap=round(float(pair.gap.mean()), 4), worst=round(float(pair.value.min()), 4),
                win=round(float(frame.wins.sum() / counts['done'] * 100), 2),
                spaced=round(float(np.mean(spaced)), 4), independent=len(spaced),
                trimmed=round(float(trimmed.mean()), 4) if len(trimmed) else None)


def _walk(dates, eligible, signal, buy, sell, choices):
    years = dates.str[:4].astype(int).to_numpy()
    step = 1 + max(choices) + WAIT
    training = {h: [] for h in choices}
    tests, folds = [], []
    for year in np.unique(years):
        idx = np.flatnonzero(years == year)
        rows = idx[:-step]
        if year >= FIRST_TEST:
            scores = {h: float(np.mean(v)) for h, v in training.items() if v}
            if len(scores) != len(choices):
                raise ValueError(f'{year} 年前没有足够的已结算训练样本')
            selected = max(scores, key=scores.get)
        for h in choices:
            frame = _period(dates, eligible, signal, buy, sell, rows, h)
            training[h].extend(_pairs(frame).gap.tolist())
            if year >= FIRST_TEST and h == selected:
                tests.append(frame)
                folds.append(dict(year=int(year), hold=h, train=[round(scores[k], 4) for k in choices],
                                  excluded=int((eligible[idx[-step:]] & signal[idx[-step:]]).sum()),
                                  **_summary(frame, step)))
    return dict(choices=list(choices), folds=folds, total=_summary(pd.concat(tests, ignore_index=True), step))


def _checkup(end):
    file = paths.DATA / 'checkup_trades.csv.gz'
    if not file.exists():
        return None
    t = pd.read_csv(file, usecols=['date', 'list', 'buy', 'rule'])
    if t.empty or t.date.max() > end:
        return None
    daily = t[t.buy.eq(1)].groupby(['date', 'list']).rule.mean().unstack()
    rows = []
    for key, title in [('first', '首板'), ('ladder', '连板'), ('pullback', '回调'), ('breakout', '突破')]:
        pair = daily.reindex(columns=[key, 'all']).dropna() * 100
        if len(pair):
            rows.append(dict(title=title, days=len(pair), net=round(float(pair[key].mean()), 4),
                             base=round(float(pair['all'].mean()), 4)))
    return dict(start=t.date.min(), end=t.date.max(), rows=rows)


def main():
    dates, eligible, signals, buy, sell = _panels(_history())
    end = dates[-1]
    methods = [_walk(dates, eligible, s, buy, sell, h) for s, h in zip(signals, HORIZONS)]
    data = dict(version=VERSION, start=dates[0], end=end, methods=methods, checkup=_checkup(end),
                cost=patterns.COST * 100, wait=WAIT, first_test=FIRST_TEST)
    file = _file()
    file.parent.mkdir(parents=True, exist_ok=True)
    tmp = file.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    tmp.replace(file)
    print(file, dates[0], end, [m['total']['days'] for m in methods])


if __name__ == '__main__':
    main()
