"""R21 收盘确认。区间按确认日截取，起点前的行情仍可用于预热和发起信号。"""
from types import SimpleNamespace
import warnings

import numpy as np
import pandas as pd

from . import evo_r2 as r2, evo_r6 as r6, evo_r11 as r11, evo_r14 as r14
from . import evo_r16 as r16, evo_r17_minute as minute
from .evo_r1 import Panel


def peer_strength(px, start, stop):
    """R14 使用的 R9 同业观察，键为 (确认日, 代码)。缺测不沿用其他日期。"""
    source = r14.AUX/'sector.csv'
    if not source.is_file():
        return {}
    days = set(px.days[start:stop])
    frame = pd.read_csv(source, usecols=['signal', 'code', 'asof', 'relative'])
    valid = frame.signal.isin(days) & (frame['asof'] < frame.signal) & np.isfinite(frame.relative)
    relative = frame[valid].set_index(['signal', 'code']).relative
    if not relative.index.is_unique:
        raise ValueError('同日同股有多条同业观察')
    return relative.to_dict()


def _original(px, start, stop):
    # E1 用截至发起日的 60 根日线计算趋势，次日确认。C2 最多追溯三日发起的回调。
    offset = max(0, start-60)
    fields = ('days', 'close', 'preclose', 'market', 'amount', 'ma5', 'high')
    dips = px.signals['C']
    origins = {i-offset: dips[i] for i in range(max(0, start-3), stop-1) if i in dips}
    view = SimpleNamespace(codes=px.codes, signals={'C': origins},
                           **{k: getattr(px, k)[offset:stop] for k in fields})
    orders = r2.schedules(view)
    peers = peer_strength(px, start, stop)
    items, missing = [], []
    # R6 决策文件先 C2 后 E1。调度时才由 R11 重排同日顺序。
    for key, field in [('C2', 'volume'), ('E1', 'state')]:
        seq = [(i+offset, (origin+offset, j)) for i, (origin, j) in orders[key] if i+offset >= start]
        decisions = r6.decisions(px, key, seq, field)
        for i, (_, j) in seq:
            f = decisions[i]
            limit = f['limit']
            relative = peers.get((px.days[i], px.codes[j]), np.nan)
            if np.isnan(relative):
                missing.append(px.days[i])
            # R15 strong 三取二，缺同业时该项不计。R16 再用相同的相对强度判断 quality。
            mid = 2*int(px.close[i,j]) >= px.high[i,j]+px.low[i,j]
            strong = sum((mid, f['above'], relative >= 2)) >= 2
            items.append(r16.feature(px, i, j, key, f['keep'], limit,
                                     r11.distance(px, i, j, limit), relative, strong))
    if missing:
        warnings.warn(f'{min(missing)} 至 {max(missing)} 有 {len(missing)} 条信号缺同业相对强度，'
                      '按原规则该项不计，可能影响同日择优和低吸确认。', stacklevel=3)
    return items


def _repairs(px, start, stop, selected):
    # R16 普跌修复按确认日往前看 20 日，先排除已入选的同股，再按量比稳定排序。
    pool = {}
    for i in range(max(20, start), stop):
        if px.breadth[i-1] >= .25 or px.breadth[i] < .55:
            continue
        close, pre = px.close[i].astype('int64'), px.preclose[i].astype('int64')
        vol = px.volume[i-5:i].mean(0)
        eligible = (px.market[i-20:i+1].all(0) & (px.preclose[i-19:i+1] == px.close[i-20:i]).all(0)
                    & (px.close[i-1] < px.ma5[i-1]) & (close >= px.ma5[i]) & (100*close >= 102*pre)
                    & (100*close <= 106*pre) & (3*close >= 2*px.high[i]+px.low[i])
                    & (px.amount[i] >= 2e8) & (px.volume[i] >= vol) & (vol > 0))
        for s in selected.get(i, ()):
            eligible[s.j] = False
        ranked = sorted(np.flatnonzero(eligible).tolist(), key=lambda j: -float(px.volume[i,j])/vol[j])
        for rank, j in enumerate(ranked):
            limit = (int(close[j])*101+50)//100
            s = r16.feature(px, i, j, 'N', rank == 0, limit, r11.distance(px, i, j, limit), np.nan, None)
            pool.setdefault(i, []).append(s)
    return minute.filter_pool(px, pool)


def build(px: Panel, start: int, stop: int) -> tuple[list[r16.Signal], dict[int, list[r16.Signal]]]:
    """返回 [start, stop) 全部 C2/E1 与通过 R17 趋势检查的 N 池，含各池未入选记录。"""
    if not 0 <= start <= stop <= len(px.days):
        raise ValueError('确认日区间超出日线范围')
    if start == stop:
        return [], {}
    items = _original(px, start, stop)
    selected = r11.schedule(s for s in items if s.keep)
    return items, _repairs(px, start, stop, selected)
