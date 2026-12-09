"""四种买点的判定，以及「次日开盘买、按规则卖」的事后结果。

盘后名单里的回调、突破和历史体检用的是同一套函数。首板、连板的盘后名单取自东财涨停池；
体检里由日线判断（收盘到涨停价就算涨停，要求上市满 MIN_BARS 个交易日），两边略有出入。

买点（T 日收盘后判断，T+1 开盘买）：
- 首板：T 日涨停，T-1 日没涨停。
- 连板：T 日涨停且连续涨停 ≥2 天；「龙头」是当天主板最高的那一档。
- 回调：前 1–5 天内涨停过，T 日没涨停也没跌停；收盘比这几天的最高收盘低 4% 以上；
        T 日成交量不到前 5 日最大量的六成（缩量）；收盘仍在 10 日均线上方。
- 突破：收盘创 20 日新高，成交量 ≥ 前 5 日均量的 2 倍，涨幅 ≥3% 但没涨停，
        收盘离当天最高价不到 2%（没有长上影）。

卖出规则（A 股 T+1，买入当天卖不了）：第 2 天起，盘中跌到 -7% 就止损；
收盘涨停就继续拿；否则当天收盘卖；最多拿 10 天。跌停封死卖不出，顺延。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import board

MIN_BARS = 30          # 上市不满这么多天不判断形态
STOP = -0.07
COST = 0.003           # 2026-12-06 起每笔合计扣 0.3%
MAX_HOLD = 10
PATTERNS = {'first': '首板', 'ladder': '连板', 'pullback': '回调', 'breakout': '突破'}


def _limit(pre: pd.Series, k: float) -> pd.Series:
    return np.floor(pre * k * 100 + 0.5 + 1e-6) / 100


def upper_limit(pre: pd.Series) -> pd.Series:
    return _limit(pre, float(board.LIMIT))


def closed_at_limit(b: pd.DataFrame, lu: pd.Series) -> pd.Series:
    return (b['close'] >= lu - 1e-3) & (b['high'] <= lu + 1e-3)


def has_price_limit(b, history_start, n=None):
    """窗口开始已在交易的老股不能当新股；新股按自身有成交的日线计数。"""
    group = b.groupby('code', sort=False)
    first = group.date.transform('first')
    debut = first.gt(history_start) | group.preclose.transform(lambda s: pd.isna(s.iloc[0]))
    age = group.cumcount()+1 if n is None else n
    return ~debut | (age > np.where(first >= '2023-04-10', 5, 1))


def volume_break(change):
    return change.abs() > .20 + 1e-12


def features(b: pd.DataFrame) -> pd.DataFrame:
    """b：bars 表（可含多只）。返回按 code、date 排序并加好特征列的新表。"""
    f = b.sort_values(['code', 'date']).reset_index(drop=True)
    for col in ('open', 'high', 'low', 'close'):
        f[col[0]] = f[col] * f['adj']
    g = f.groupby('code', sort=False)
    f['market_day'] = pd.factorize(f['date'], sort=True)[0].astype('int32')
    f['n'] = g.cumcount() + 1
    f['pct'] = f['close'] / f['preclose'] - 1
    limited = has_price_limit(f, f.date.min(), f.n)
    f['lu'] = upper_limit(f['preclose']).where(limited)
    f['ld'] = _limit(f['preclose'], 0.9).where(limited)
    f['zt'] = closed_at_limit(f, f['lu'])
    f['dt'] = f['close'] <= f['ld'] + 1e-3
    f['locked'] = (f['high'] - f['low'] < 1e-3) & (f['low'] <= f['ld'] + 1e-3)
    # 收盘卖单成交不了时，找之后第一个开盘高于跌停价的日线，可超出原持仓上限。
    blocked = f['dt'] | f['locked']
    open_row = f.index.to_series().where(~limited | (f['open'] > f['ld']))
    next_open = open_row.groupby(f['code']).bfill().groupby(f['code']).shift(-1)
    f['close_fill'] = f['c'].where(~blocked, next_open.map(f['o']))
    f['close_wait'] = (next_open - f.index).where(blocked, 0)
    f['one_word'] = f['zt'] & (f['high'] - f['low'] < 1e-3)
    # 连续涨停天数：每段连续 True 内部累加
    block = (~f['zt']).astype(int).groupby(f['code']).cumsum()
    f['boards'] = f['zt'].astype(int).groupby([f['code'], block]).cumsum()
    f['ma10'] = g['c'].transform(lambda s: s.rolling(10).mean())
    f['hh20'] = g['h'].transform(lambda s: s.shift().rolling(20).max())
    split = volume_break(g.adj.pct_change(fill_method=None)).cumsum()
    volume = f.groupby([f.code, split], sort=False).volume
    f['v5'] = volume.transform(lambda s: s.shift().rolling(5).mean())
    f['vmax5'] = volume.transform(lambda s: s.shift().rolling(5).max())
    f['cmax6'] = g['c'].transform(lambda s: s.rolling(6, min_periods=1).max())
    idx = pd.Series(np.where(f['zt'], f.index, np.nan), index=f.index)
    last_zt = idx.groupby(f['code']).transform(lambda s: s.shift().ffill())
    f['since_zt'] = f.index - last_zt          # 距上一次涨停的交易日数（不含当天）
    return f


def signals(f: pd.DataFrame) -> pd.DataFrame:
    """在 features 结果上加四个布尔列和 top（当天最高板）。"""
    ok = f['n'] >= MIN_BARS
    f['first'] = ok & f['zt'] & (f['boards'] == 1)
    f['ladder'] = ok & f['zt'] & (f['boards'] >= 2)
    top = f[f['ladder']].groupby('date')['boards'].transform('max')
    f['top'] = False
    f.loc[top.index, 'top'] = f.loc[top.index, 'boards'] == top
    f['pullback'] = (ok & ~f['zt'] & ~f['dt'] & f['since_zt'].between(1, 5) & (f['c'] <= f['cmax6'] * 0.96)
                     & (f['volume'] < f['vmax5'] * 0.6) & (f['c'] >= f['ma10']))
    f['breakout'] = (ok & ~f['zt'] & (f['c'] > f['hh20']) & (f['volume'] >= f['v5'] * 2)
                     & (f['pct'] >= 0.03) & (f['close'] >= f['high'] * 0.98))
    return f


def outcomes(f: pd.DataFrame, rows) -> pd.DataFrame:
    """对 f 中的信号行（行号列表）算 T+1 开盘买入后的结果。

    列：buy（能否买进）、gap（T+1 开盘相对 T 收盘）、day1（买入当天收盘浮盈）、
    d2 / d3（第 2、3 天收盘卖）、rule（按卖出规则）、hold（规则下持有天数）、exit（卖出原因）。
    未来行情还不够时对应列为 NaN。收益已扣 0.3% 成本（day1 是浮盈，不扣）。
    """
    code = f['code'].to_numpy()
    o, l, c = (f[k].to_numpy(float) for k in 'olc')
    open_raw, lu = f['open'].to_numpy(float), f['lu'].to_numpy(float)
    zt, one_word = f['zt'].to_numpy(bool), f['one_word'].to_numpy(bool)
    locked, fill, wait = (f[k].to_numpy() for k in ('locked', 'close_fill', 'close_wait'))
    day = f['market_day'].to_numpy()
    last_day = f['market_day'].max()
    n = len(f)
    out = []
    for i in rows:
        rec = {'row': i, 'buy': np.nan, 'gap': np.nan, 'day1': np.nan, 'd2': np.nan, 'd3': np.nan,
               'rule': np.nan, 'hold': np.nan, 'exit': '待定'}
        j = i + 1
        if day[i] == last_day:
            out.append(rec)
            continue
        if j >= n or code[j] != code[i] or day[j] != day[i] + 1:
            rec.update(buy=0, exit='次日停牌，买不进')
            out.append(rec)
            continue
        rec['gap'] = round(o[j] / c[i] - 1, 12)
        if open_raw[j] >= lu[j] - 1e-3:
            rec.update(buy=0, exit='一字/开盘涨停，买不进' if one_word[j] else '开盘涨停，买不进')
            out.append(rec)
            continue
        px = o[j]
        rec['buy'] = 1
        rec['day1'] = c[j] / px - 1
        for k, key in ((j + 1, 'd2'), (j + 2, 'd3')):
            if k < n and code[k] == code[i]:
                rec[key] = fill[k] / px - 1 - COST
        for k in range(j + 1, j + 1 + MAX_HOLD):
            if k >= n or code[k] != code[i]:
                break
            last = k == j + MAX_HOLD
            if not locked[k] and l[k] <= px * (1 + STOP) * (1 + 1e-9):   # 恰好碰到 -7% 也算（浮点误差）
                sell, why = min(o[k], px * (1 + STOP)), '止损'
            elif zt[k] and not last:
                continue
            else:
                sell, why = fill[k], '满10天' if last else '收盘卖'
                if np.isnan(sell):
                    break
                if wait[k]:
                    why += '（跌停顺延开盘卖）'
                    k += int(wait[k])
            rec.update(rule=sell / px - 1 - COST, hold=k - j, exit=why)
            break
        out.append(rec)
    return pd.DataFrame(out)
