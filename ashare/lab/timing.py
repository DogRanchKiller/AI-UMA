"""对同一个收盘首选做单因素成交对照。"""
from statistics import fmean

import numpy as np
import pandas as pd

from .. import patterns, sources


def _trades(tape, i, j, seam, atr=None):
    a = tape.index[i+1, j]
    if a < 0 or i < seam <= i+1:
        return {}
    entry = {}
    if tape.open[a] < tape.upper[a]:
        entry['开盘'] = tape.open[a]
    if tape.close[a] < tape.upper[a]:
        entry['收盘'] = tape.close[a]
    discounts = {f'回调{n}%': n for n in (1,2,3,5)}
    if atr is not None:
        discounts['半ATR'] = min(5., max(1., atr*50))
    for name, discount in discounts.items():
        limit = np.floor(tape.preclose[a] * (100-discount) + .500001) / 100
        if tape.low[a] < limit:
            entry[name] = min(limit, tape.open[a])
    # 收盘后才知道是否走弱，最早下一个开盘卖出。
    targets = {key: i+4 for key in entry}
    if '开盘' in entry:
        entry['隔日退出'] = entry['走弱退出'] = entry['开盘']
        targets['隔日退出'] = i+2
        targets['走弱退出'] = i+4
        for d in (i+1, i+2):
            k = tape.index[d, j]
            if k < 0:
                del targets['走弱退出']
                break
            if tape.close[k]*tape.adj[k] <= entry['开盘']*tape.adj[a]*.97 + 1e-9:
                targets['走弱退出'] = d+1
                break
        entry['趋势退出'] = entry['开盘']
        peak = cost = tape.open[a]*tape.adj[a]
        for d in range(i+1, i+7):
            k, prev = tape.index[d,j], tape.index[d-1,j]
            if k < 0 or prev < 0 or i < seam <= d:
                break
            close = tape.close[k]*tape.adj[k]
            peak = max(peak, close)
            wick = tape.high[k] >= max(tape.close[k],tape.open[k])*1.03
            stalled = (tape.volume[k] >= tape.volume[prev]*1.5 and close <= tape.close[prev]*tape.adj[prev]*1.01
                       and not patterns.volume_break(pd.Series([tape.adj[k]/tape.adj[prev]-1])).iat[0])
            if (wick or stalled or close < tape.low[prev]*tape.adj[prev] or close <= peak*.95
                    or (d >= i+3 and close <= cost) or d == i+6):
                targets['趋势退出'] = d+1
                break
    result = dict.fromkeys(entry)
    for key, target in targets.items():
        for day in range(target, min(target+4, len(tape.days))):
            if i < seam <= day:
                break
            k = tape.index[day, j]
            if k >= 0 and tape.open[k] > tape.lower[k]:
                result[key] = float((tape.open[k]*tape.adj[k] / (entry[key]*tape.adj[a]) - 1 - patterns.COST)*100)
                break
    return result


def compare(ctx, tape, rows, records, wait):
    from .adaptive import pct

    trials, extended = [], []
    auction = dict(files=0, matched=0, checked=0)
    for i, rec in records.items():
        k = rec['rich']
        code, j = rows.code.iat[k], rows.j.iat[k]
        if i+1 >= len(tape.days):
            continue
        file = ctx['data'] / 'daily' / tape.days[i+1] / 'auction.csv'
        if file.is_file():
            snap = sources.saved_table(file)
            a = tape.index[i+1, j]
            if snap is not None and 'close' in snap:
                auction['files'] += 1
                hit = pd.to_numeric(snap.close[snap.code == code], errors='coerce')
                if len(hit) == 1 and a >= 0 and np.isfinite(hit.iloc[0]):
                    auction['checked'] += 1
                    auction['matched'] += int(abs(hit.iloc[0] - tape.open[a]) < .0001)
        if i + wait >= len(tape.days):
            continue
        seam = ctx['breaks'].get(code)
        trial = _trades(tape, i, j, tape.days.index(seam) if seam else -1, rows.range_pct.iat[k]) if rows.next_eligible.iat[k] else {}
        trials.append(trial)
        if i+wait+3 < len(tape.days):
            extended.append(trial)
    lines = ['固定扩充特征首选。次日开盘、按次日参考价低3%挂单、事先约定次日收盘进入，均在信号后第4日开盘退出。',
             '回调须最低价穿过限价，开盘更低按开盘算。开盘或收盘涨停不按该价买。收盘价仅作尾盘代理。',
             '另两组开盘买，隔日开盘卖，或前两个收盘较买价跌至少3%时下一开盘卖，否则照常退出。跌停或停牌时最多等3日。',
             '新增回调1%、2%、5%和半个14日ATR（按信号价换算，限制在1%至5%）。未买到列只统计开盘已结算但该方案没有成交的日期，列示开盘的原本净均。',
             f'趋势退出留足10日，共 {len(extended)} 次计划。收盘查长上影、放量滞涨、跌破前低、较峰值回撤5%，任一触发次日开盘退出。三日仍盈利可延长至六日。',
             f'其他方案共 {len(trials)} 次计划。净均看各自已结算交易，差值只比较与开盘三日组都能结算的日期。',
             '|方案|买入|净均|配对|差（点）|未买到日数|未买到原净均|', '|---|---:|---:|---:|---:|---:|---:|']
    cases = {}
    for key in ('开盘', '回调1%', '回调2%', '回调3%', '回调5%', '半ATR', '收盘', '隔日退出', '走弱退出', '趋势退出'):
        sample = extended if key == '趋势退出' else trials
        missed = [r['开盘'] for r in sample if key not in r and r.get('开盘') is not None]
        values = [r[key] for r in sample if r.get(key) is not None]
        delta = [r[key]-r['开盘'] for r in sample if r.get(key) is not None and r.get('开盘') is not None]
        cases[key] = v = dict(filled=sum(key in r for r in sample), resolved=len(values), pairs=len(delta),
                              missed=len(missed), missed_net=fmean(missed) if missed else None,
                              mean=fmean(values) if values else None, diff=fmean(delta) if delta else None)
        gap = f"{v['diff']:+.3f}" if delta else '—'
        lines.append(f"|{key}|{v['filled']}|{pct(v['mean'])}|{len(delta)}|{gap}|{len(missed)}|{pct(v['missed_net'])}|")
    lines.append(f"竞价快照 {auction['files']} 日，首选有 {auction['checked']} 日可核，其中 {auction['matched']} 日与开盘同价。仅查价，未按看完竞价再以竞价成交试算。")
    return dict(plans=len(trials), cases=cases, auction=auction, lines=lines)
