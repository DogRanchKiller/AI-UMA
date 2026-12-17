"""名单记账和事后表现。

每次收盘把当天四张名单写进 data/picks.csv（同一天重跑会覆盖当天的行），
再用本地日线重算所有历史名单的结果写进 data/track.csv。
「早上和下午资金冲突」靠这里积累：按次日开盘高低（就是集合竞价结果）
和前一天下午主力净额方向分组，样本够了再看哪种情况更靠谱。
"""
from __future__ import annotations

import json
import os
from datetime import datetime

import numpy as np
import pandas as pd

from . import bars, board, paths, patterns, sources

PICK_COLS = ['date', 'list', 'code', 'name', 'industry', 'boards', 'net_main', 'net_am', 'net_pm']
GAP_ORDER = ['低开', '平开', '高开', '大幅高开']
BASELINE = '同日随便买（同样做法）'
GAP_TEXT = '低开 ≤ -2%，平开 > -2% 且 < 2%，高开 ≥ 2% 且 < 5%，大幅高开 ≥ 5%'


def gap_labels(values) -> np.ndarray:
    g = np.round(values, 12)
    return np.select([g <= -0.02, g < 0.02, g < 0.05, g >= 0.05], GAP_ORDER, default='')


def gap_label(g: float) -> str:
    return '' if pd.isna(g) else gap_labels(g).item()


def flow_label(am, pm) -> str:
    if pd.isna(am) or pd.isna(pm):
        return ''
    return f"上午{'进' if am > 0 else '出' if am < 0 else '平'}下午{'进' if pm > 0 else '出' if pm < 0 else '平'}"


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


def tracking_features(picks, f, b):
    # 对照的上市满 30 天条件也需要信号日之前的行情。
    dates = sorted(f.date.unique())
    if len(picks) and dates and picks.date.min() <= dates[min(patterns.MIN_BARS - 1, len(dates) - 1)]:
        b = b if b is not None else bars.load()
        if len(b) and b.date.min() < dates[0]:
            return patterns.features(b)
    return f


def evaluate_current(picks, f, b):
    return evaluate(picks, tracking_features(picks, f, b))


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


def _baseline(f, dates, info):
    """先选信号日的股票，再由 outcomes 判断次日是否能成交。"""
    candidates = f.loc[f.date.isin(dates) & f.n.ge(patterns.MIN_BARS) & f.volume.gt(0), ['code', 'date']]
    main = {code for code in candidates.code.unique() if board.is_main(code)}
    names = info.set_index('code').name
    indices = []
    for day, group in candidates[candidates.code.isin(main)].groupby('date'):
        day_names = group.code.map(names)
        snapshot = paths.DAILY / day / 'market.csv'
        if snapshot.is_file():
            snap = sources.saved_table(snapshot)
            if snap is None or snap.empty or 'name' not in snap:
                continue  # 这天有存档但无法核实当时的名称，跳过该日对照
            day_names = group.code.map(snap.set_index('code').name).fillna(day_names)
        indices.extend(group.index[day_names.fillna('').map(board.tradable_name)])
    if not indices:
        return pd.DataFrame()
    out = patterns.outcomes(f, indices)
    out['date'] = f.date.iloc[indices].to_numpy()
    out['list'] = BASELINE
    return out


def _archive_status(day, rows):
    """发布档是事后可核的截面。用首页行业封存另核四榜成员和时刻。"""
    from . import focus_forward, user_picks

    folder = paths.day_dir(day)
    marker = folder / 'published.txt'
    market = folder / 'market.csv'
    if not marker.exists() and not market.exists():
        return '补算或缺档'
    try:
        if marker.read_text('utf8').strip() != '已发布':
            return '待核'
        snap = sources.saved_table(market, require_date=True)
        batch = focus_forward.snapshot(day)
        members = sorted((r['list'], r['code']) for r in batch['rows'])
        if (snap is None or not set(rows.code) <= set(snap.code)
                or members != sorted(zip(rows['list'], rows.code))):
            return '待核'
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return '待核'
    try:
        sealed = json.loads((paths.DATA / 'focus-forward' / f'{day}.json').read_bytes())
        at = datetime.fromisoformat(sealed.pop('at'))
        if (not batch['missing'] and sealed == batch
                and datetime.fromisoformat(day+'T15:00+08:00') <= at < user_picks._cutoff(day, [])):
            return '事前封存'
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass  # 旧发布档没有独立时刻，不能按文件修改时间补认。
    return '仅发布档'


def _weights(group):
    done = group.loc[group.buy.eq(1) & group.rule.notna()]
    daily = done.groupby('date').rule.mean()
    best = daily.idxmax() if len(daily) else None
    return dict(days=len(daily), count=len(done), daily=_pct(daily.mean()), trade=_pct(done.rule.mean()),
                best=best, peak=_pct(daily.max()), peak_count=int(done.date.eq(best).sum()),
                trimmed=_pct(daily.drop(best).mean()) if len(daily) > 1 else None)


def _attribution(t, through):
    # 当日复盘生成时尚未发布，次日再验封存。当天名单仍列入待开盘。
    status = {d: _archive_status(d, g) for d, g in t.groupby('date') if d < through}
    published = [d for d, state in status.items() if state in ('事前封存', '仅发布档')]
    sealed = [d for d, state in status.items() if state == '事前封存']
    backfill = [d for d, state in status.items() if state == '补算或缺档']
    groups = {}
    for key, g in t.groupby('list'):
        bought = g[g.buy.eq(1)]
        blocked = g[g.buy.eq(0)]
        missing = g.exit.eq('没有该日行情')
        cash = g.rule.where(g.buy.eq(1)).mask(g.buy.eq(0), 0.)
        full = _weights(g)
        full['origin'] = status.get(full['best'], '待核')
        if full['peak_count'] == 1:
            single = bought.loc[bought.date.eq(full['best']) & bought.rule.notna()].iloc[0]
            full['single'] = single.code[2:]
        groups[key] = dict(
            all=full, published=_weights(g[g.date.isin(published)]),
            sealed=_weights(g[g.date.isin(sealed)]), backfill=_weights(g[g.date.isin(backfill)]),
            limit=int(blocked.exit.str.contains('涨停').sum()), halt=int(blocked.exit.eq('次日停牌，买不进').sum()),
            pending=int((g.buy.isna() & ~missing).sum()), missing=int(missing.sum()),
            holding=int(bought.rule.isna().sum()), delayed=int(bought.exit.str.contains('跌停顺延').sum()),
            cash=_pct(cash.mean()), periods={})
        for label, dates in [('全部', None), ('事前', sealed)]:
            sample = bought if dates is None else bought[bought.date.isin(dates)]
            groups[key]['periods'][label] = [(int(sample[k].count()), _pct(sample[k].mean()))
                                              for k in ('day1', 'd2', 'd3')]
    return dict(groups=groups, through=through, published=len(published), sealed=sealed,
                backfill=len(backfill), unchecked=[d for d, state in status.items() if state == '待核'])


def review_summary(t, f, info):
    """只供复盘。收益和比例先逐日等权，再对有该项结果的日期等权。"""
    base = _baseline(f, t.date.unique(), info)
    cols = ['list', 'date', 'buy', 'day1', 'd2', 'd3', 'rule', 'exit']
    trades = pd.concat([t.loc[t.exit.ne('没有该日行情'), cols], base.reindex(columns=cols)], ignore_index=True)
    trades['win'] = trades.rule.gt(0).astype(float).where(trades.rule.notna())
    trades['stop'] = trades.exit.eq('止损').astype(float).where(trades.rule.notna())
    metrics = ['day1', 'd2', 'd3', 'rule', 'win', 'stop']
    daily = trades.groupby(['list', 'date'])[metrics].mean()
    rows = []
    for key, group in trades.groupby('list', sort=False):
        means = daily.loc[key]
        row = dict(list=key, days=len(means), n=len(group),
                   blocked=group.buy.eq(0).sum() if group.buy.notna().any() else None)
        row.update({col: _pct(means[col].mean()) for col in metrics})
        if key != BASELINE and not base.empty:
            diff = (means.rule - daily.loc[BASELINE].rule).dropna()
            row.update(paired=len(diff), difference=_pct(diff.mean()),
                       margin=_pct(2 * diff.sem()) if len(diff) >= 2 else None)
        rows.append(row)
    if base.empty or base.buy.isna().all():
        rows = [row for row in rows if row['list'] != BASELINE]
        rows.append(dict.fromkeys(['days', 'n', 'blocked', *metrics], None) | {'list': BASELINE})
    summary = pd.DataFrame(rows)
    summary.attrs['signal_days'] = t.date.nunique()
    if len(t):
        summary.attrs['attribution'] = _attribution(t, f.date.max())
    return summary
