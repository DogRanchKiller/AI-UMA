"""名单记账和事后表现。

每次收盘把当天四张名单写进 data/picks.csv（同一天重跑会覆盖当天的行），
再用本地日线重算所有历史名单的结果写进 data/track.csv。
「早上和下午资金冲突」靠这里积累：按次日开盘高低（就是集合竞价结果）
和前一天下午主力净额方向分组，样本够了再看哪种情况更靠谱。
"""
from __future__ import annotations

import os

import numpy as np
import pandas as pd

from . import paths, patterns

PICK_COLS = ['date', 'list', 'code', 'name', 'industry', 'boards', 'net_main', 'net_am', 'net_pm']
GAP_ORDER = ['低开', '平开', '高开', '大幅高开']
GAP_TEXT = '低开 ≤ -2%，平开 > -2% 且 < 2%，高开 ≥ 2% 且 < 5%，大幅高开 ≥ 5%'


def gap_labels(values) -> np.ndarray:
    g = np.round(values, 12)
    return np.select([g <= -0.02, g < 0.02, g < 0.05, g >= 0.05], GAP_ORDER, default='')


def gap_label(g: float) -> str:
    return '' if pd.isna(g) else gap_labels(g).item()


def flow_label(am, pm) -> str:
    if pd.isna(am) or pd.isna(pm):
        return ''
    return f"上午{'进' if am > 0 else '出'}下午{'进' if pm > 0 else '出'}"


def _write(df: pd.DataFrame, path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    df.to_csv(tmp, index=False, encoding='utf-8-sig')
    os.replace(tmp, path)


def load_picks(path=None) -> pd.DataFrame:
    path = path or paths.PICKS
    if not os.path.exists(path):
        return pd.DataFrame(columns=PICK_COLS)
    return pd.read_csv(path, dtype={'date': str, 'code': str}, encoding='utf-8-sig')


def record(day: str, lists: dict, path=None) -> pd.DataFrame:
    path = path or paths.PICKS
    old = load_picks(path)
    rows = [df.assign(date=day, list=key)[PICK_COLS] for key, df in lists.items() if len(df)]
    new = pd.concat([old[old['date'] != day], *rows], ignore_index=True) if rows else old[old['date'] != day]
    new = new.sort_values(['date', 'list']).reset_index(drop=True)
    _write(new, path)
    return new


def evaluate(picks: pd.DataFrame, f: pd.DataFrame) -> pd.DataFrame:
    """picks 每行配上 patterns.outcomes 的结果；f 是 features 表。"""
    if picks.empty:
        return picks.assign(**{k: [] for k in ('buy', 'gap', 'day1', 'd2', 'd3', 'rule', 'hold', 'exit')})
    pos = pd.Series(f.index, index=pd.MultiIndex.from_arrays([f['code'], f['date']]))
    keys = pd.MultiIndex.from_arrays([picks['code'], picks['date']])
    rows = pos.reindex(keys)
    has = rows.notna().to_numpy()
    out = picks.reset_index(drop=True).copy()
    for col in ('buy', 'gap', 'day1', 'd2', 'd3', 'rule', 'hold'):
        out[col] = np.nan
    out['exit'] = '没有该日行情'
    if has.any():
        res = patterns.outcomes(f, rows[has].astype(int).tolist())
        for col in res.columns.drop('row'):
            out.loc[has, col] = res[col].to_numpy()
    out['gap_label'] = gap_labels(out['gap'])
    out['flow'] = [flow_label(a, p) for a, p in zip(out['net_am'], out['net_pm'])]
    return out


def save_track(track: pd.DataFrame, path=None) -> None:
    _write(track, path or paths.TRACK)


def summarize(t: pd.DataFrame, by: str | None = None) -> pd.DataFrame:
    """按名单（可再按 by 分组）汇总：天数、只数、买不进、各口径平均收益和胜率（%）。"""
    keys = ['list'] + ([by] if by else [])
    t = t[t['exit'] != '没有该日行情']
    rows = []
    for key, g in t.groupby(keys, sort=False):
        key = key if isinstance(key, tuple) else (key,)
        bought = g[g['buy'] == 1]
        done = bought[bought['rule'].notna()]
        rows.append({**dict(zip(keys, key)), 'days': g['date'].nunique(), 'n': len(g),
                     'blocked': int((g['buy'] == 0).sum()), 'done': len(done),
                     'day1': _pct(bought['day1'].mean()), 'd2': _pct(bought['d2'].mean()),
                     'd3': _pct(bought['d3'].mean()), 'rule': _pct(done['rule'].mean()),
                     'win': _pct((done['rule'] > 0).mean()) if len(done) else None,
                     'stop': _pct((done['exit'] == '止损').mean()) if len(done) else None})
    return pd.DataFrame(rows)


def _pct(v):
    return None if v is None or pd.isna(v) else round(float(v) * 100, 2)
