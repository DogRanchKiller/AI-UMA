"""每日精选的打分：按「第 2 天收盘卖」的预计收益给当晚四类形态排序，只看收益，不限回撤。

系数一次算好存在 `assets/pick_rank.json`，运行时不重算、不改。重算用
`data/research/max-return-1224/fit.py`，换系数要换版本号，旧记录仍按当时的版本对账。
只给 `daily_picks` 用，不进名单排序。
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import patterns

FILE = Path(__file__).with_name('assets')/'pick_rank.json'
STOCK = ('amount', 'r5', 'r20', 'r60', 'vol20', 'volx', 'body', 'openpct', 'dip', 'up_shadow', 'ma10gap', 'close', 'amt20')
MARKET = ('breadth', 'mkt5', 'mkt20', 'zt5', 'yzt')


def features(bars, special=()):
    """bars 表算到最后一天，special 是 ST 代码（表里有 isST 列时不用）。返回（带特征的逐日表，每日市场表），都只用当日收盘前已知的数。"""
    f = patterns.signals(patterns.features(bars))
    g = f.groupby('code', sort=False)
    for n in (5, 20, 60):
        f[f'r{n}'] = f.c/g.c.shift(n)-1
    f['vol20'] = f.pct.groupby(f.code).transform(lambda s: s.rolling(20).std())
    f['amt20'] = g.amount.transform(lambda s: s.rolling(20).mean())
    f['volx'] = f.volume/f.v5
    f['openpct'] = f.open/f.preclose-1
    f['body'] = f.close/f.open-1
    f['dip'] = f.low/f.open-1
    f['up_shadow'] = f.close/f.high-1
    f['ma10gap'] = f.c/f.ma10-1
    plain = f.isST.eq(0) if 'isST' in f else ~f.code.isin(special)
    ok = plain & f.n.ge(patterns.MIN_BARS)
    m = f[ok].groupby('date').agg(breadth=('pct', lambda s: (s > 0).mean()), mkt=('pct', 'mean'), zt=('zt', 'sum'))
    m['mkt5'], m['mkt20'] = m.mkt.rolling(5).sum(), m.mkt.rolling(20).sum()
    m['zt5'] = m.zt/m.zt.rolling(20).mean()
    prev = f.zt.groupby(f.code).shift(fill_value=False)
    m['yzt'] = f[ok & prev].groupby('date').pct.mean()
    f['pool'] = ok & f[list(patterns.PATTERNS)].any(axis=1)
    return f, m


def matrix(s, z):
    """s：信号行（含 date、四个形态列和 STOCK）；z：同行的市场标准分。逐日算分位数。"""
    q = s.groupby('date')[list(STOCK)].rank(pct=True).fillna(.5)-.5
    kinds = [s[k].to_numpy(float) for k in patterns.PATTERNS]
    cols = [q[c].to_numpy() for c in STOCK]
    for k in kinds:
        cols += [k, *(k*q[c].to_numpy() for c in STOCK)]
    for c in MARKET:
        v = z[c].to_numpy()
        cols += [v, *(v*k for k in kinds)]
    return np.column_stack([*cols, np.ones(len(s))])


def model():
    return json.loads(FILE.read_text(encoding='utf8'))


def score(day, bars, special=()):
    """返回 {代码: 预计收益}，扣完 0.3% 成本。当天没有日线就报错，不拿旧日子充数。"""
    f, m = features(bars[bars.date <= day], special)
    s = f[f.date.eq(day) & f.pool].reset_index(drop=True)
    if day not in m.index or m.loc[day, ['mkt20', 'zt5']].isna().any():
        raise ValueError(f'{day} 日线不全，不能打分')
    if s.empty:
        return {}
    fit = model()
    z = {c: 0. if pd.isna(m.at[day, c]) else float(np.clip((m.at[day, c]-fit['mean'][c])/fit['std'][c], -3, 3)) for c in MARKET}
    value = matrix(s, pd.DataFrame(z, index=s.index)) @ np.array(fit['weights'])
    return dict(zip(s.code, value.astype(float)))
