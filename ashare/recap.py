"""把一个交易日的数据整理成：市场情绪摘要 + 四张名单。

涨停、炸板、跌停、昨日涨停以东财池子为准（有封板时间、炸板次数）；涨停池取不到时，
过去的日子按下一个交易日的昨日涨停池重建（见 daily._pools），再不行改由日线推算。
回调、突破两张名单由日线判断（见 patterns）。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from . import board

LIST_COLS = ['code', 'name', 'industry', 'boards', 'first_seal', 'breaks', 'seal_fund', 'pct', 'close',
             'amount', 'turnover', 'net_main', 'net_am', 'net_pm', 'since_zt', 'drawdown', 'vol_x', 'ma10_gap']


def _yi(v) -> float | None:
    return None if v is None or pd.isna(v) else round(float(v) / 1e8, 2)


MOOD_STRONG = (2, 0.3)    # 昨日涨停今天平均涨 ≥ 2% 且炸板率 ≤ 30%：偏强
MOOD_WEAK = (0, 0.45)     # 平均 < 0%，或炸板率 ≥ 45%：偏弱。盘中页（live）用的也是这两组数


def mood(s: dict) -> str:
    """偏强 / 一般 / 偏弱。只看两个数：昨日涨停今天平均涨跌、炸板率。"""
    avg, rate = s.get('y_zt_avg'), s.get('zb_rate')
    if avg is None or rate is None:
        return '不明'
    if avg >= MOOD_STRONG[0] and rate <= MOOD_STRONG[1]:
        return '偏强'
    if avg < MOOD_WEAK[0] or rate >= MOOD_WEAK[1]:
        return '偏弱'
    return '一般'


def _attach(df: pd.DataFrame, snap, mid, info) -> pd.DataFrame:
    df = df.copy()
    if info is not None and len(info):
        meta = info.drop_duplicates('code', keep='last').set_index('code')
        for col in ('name', 'industry'):
            known = df['code'].map(meta[col]) if col in meta else None
            if col not in df:
                df[col] = known
            elif col == 'industry' and known is not None:
                # 涨停池的行业名被截成 4 个字；info 里有快照给的全称就用全称，热点和资金流向才对得上
                df[col] = known.where(known.notna() & (known != ''), df[col])
            elif known is not None:
                df[col] = df[col].where(df[col].notna() & (df[col] != ''), known)
    if snap is not None and len(snap):
        s = snap.set_index('code')
        df['net_main'] = df['code'].map(s['net_main'])
        for col in ('turnover', 'amount'):
            if col not in df or df[col].isna().all():
                df[col] = df['code'].map(s[col])
    if mid is not None and len(mid) and 'net_main' in df:
        am = df['code'].map(mid.set_index('code')['net_main'])
        df['net_am'], df['net_pm'] = am, df['net_main'] - am
    for col in LIST_COLS:
        if col not in df:
            df[col] = np.nan
    keep = [board.tradable_name(n) if isinstance(n, str) and n else True for n in df['name']]
    df = df[np.array(keep, dtype=bool)]
    return df[LIST_COLS].reset_index(drop=True)


def build(day: str, f: pd.DataFrame, pools: dict, snap=None, mid=None, info=None) -> dict:
    """f：patterns.signals 之后的全量表；pools：kind → DataFrame 或 None，
    涨停池不是东财原样时另带 note（写进摘要的 source）。"""
    today = f[f['date'] == day]
    s = {'day': day}
    zt, zb, dt, yzt = (pools.get(k) for k in ('zt', 'zb', 'dt', 'yzt'))
    if zt is None:  # 池子取不到：用日线推算
        z = today[today['zt']]
        zt = pd.DataFrame({'code': z['code'], 'boards': z['boards'], 'pct': z['pct'] * 100,
                           'close': z['close'], 'amount': z['amount']})
        s['source'] = '日线推算（涨停池没取到，没有封板时间和炸板数据）'
    elif pools.get('note'):
        s['source'] = pools['note']
    s['zt'] = len(zt)
    s['dt'] = len(dt) if dt is not None else int(today['dt'].sum())
    s['zb'] = len(zb) if zb is not None else None
    s['zb_rate'] = round(s['zb'] / (s['zt'] + s['zb']), 3) if s['zb'] is not None and s['zt'] + s['zb'] else None
    if yzt is not None and len(yzt):
        s['y_zt'] = len(yzt)
        s['y_zt_avg'] = round(float(yzt['pct'].mean()), 2)
        promoted = yzt['code'].isin(zt['code'])
        s['y_promote'] = round(float(promoted.mean()), 3)
        first = yzt['y_boards'] == 1
        s['y_first_promote'] = round(float(promoted[first].mean()), 3) if first.any() else None
    else:
        prev = f[(f['date'] < day)]['date'].max() if len(f) else None
        y = f[(f['date'] == prev) & f['zt']]['code'] if prev else pd.Series(dtype=str)
        t = today.set_index('code')
        if len(y):
            s['y_zt'] = len(y)
            s['y_zt_avg'] = round(float(t['pct'].reindex(y).mean() * 100), 2)
            s['y_promote'] = round(float(y.isin(zt['code']).mean()), 3)
    ladder_counts = zt['boards'].value_counts().sort_index(ascending=False)
    s['ladder'] = {int(k): int(v) for k, v in ladder_counts.items()}
    s['top_boards'] = int(zt['boards'].max()) if len(zt) else 0
    if snap is not None and len(snap):
        live = snap[snap['name'].map(board.tradable_name)]
        s['up'], s['down'] = int((live['pct'] > 0).sum()), int((live['pct'] < 0).sum())
        s['amount'] = _yi(live['amount'].sum())
        s['net_main'] = _yi(live['net_main'].sum()) if live['net_main'].notna().any() else None
        if s['net_main'] is not None and mid is not None and len(mid):
            am = mid[mid['code'].isin(live['code'])]['net_main'].sum()
            s['net_am'], s['net_pm'] = _yi(am), _yi(live['net_main'].sum() - am)
    else:
        s['up'], s['down'] = int((today['pct'] > 0).sum()), int((today['pct'] < 0).sum())
        s['amount'] = _yi(today['amount'].sum())
    s['mood'] = mood(s)

    lists = {}
    zt = _attach(zt, snap, mid, info)
    lists['ladder'] = zt[zt['boards'] >= 2].sort_values(['boards', 'first_seal'], ascending=[False, True])
    heat = zt['industry'].fillna('').value_counts()
    first = zt[zt['boards'] == 1].assign(_heat=lambda d: d['industry'].fillna('').map(heat))
    lists['first'] = first.sort_values(['_heat', 'industry', 'first_seal'], ascending=[False, True, True]).drop(columns='_heat')
    s['hot'] = [{'industry': ind, 'zt': int(n),
                 'names': zt[zt['industry'] == ind].sort_values('boards', ascending=False)['name'].head(4).tolist()}
                for ind, n in heat.items() if ind and n >= 2][:6]

    t = today.assign(drawdown=(today['c'] / today['cmax6'] - 1) * 100, vol_x=today['volume'] / today['v5'],
                     ma10_gap=(today['c'] / today['ma10'] - 1) * 100, pct=today['pct'] * 100)
    pb = _attach(t[t['pullback']], snap, mid, info)
    lists['pullback'] = pb.sort_values(['since_zt', 'drawdown']).reset_index(drop=True)
    bo = _attach(t[t['breakout']], snap, mid, info)
    lists['breakout'] = bo.sort_values('amount', ascending=False).reset_index(drop=True)
    if snap is not None and len(snap) and 'industry' in snap:
        flow = snap.groupby('industry')['net_main'].sum().drop('', errors='ignore').sort_values()
        s['flow_in'] = [(k, _yi(v)) for k, v in flow[::-1].head(5).items()]
        s['flow_out'] = [(k, _yi(v)) for k, v in flow.head(5).items()]
    return {'summary': s, 'lists': lists}
