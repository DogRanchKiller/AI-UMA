"""阶段 8：独立研究版本账。历史重算用于横比，观察只认信号当天锁下的两组名单。"""

import json
import math
from datetime import datetime, timedelta, timezone
from statistics import fmean

import numpy as np


_WAIT = 9  # 次日进、持有五日、最多顺延三日；和阶段 6 一样整批等齐
_MIN = 20
_CHINA = timezone(timedelta(hours=8))


def _history(rows, day):
    history = {}
    for row in rows:
        date, end = row['date'], row['end']
        if not end or not date < end <= day:
            continue
        if any(row[k] is None or not math.isfinite(row[k]) for k in ('model', 'base')):
            continue
        history[date] = dict(end=end, model=float(row['model']), base=float(row['base']))
    return history


def _lock(ctx, learning, now):
    ranking = learning.get('ranking')
    if not ranking:
        return None
    # 复用当天排序，不用日后重训的结果反推当时选股。基准按阶段 6 的有效池及同分规则。
    panel, day = ctx['panel'], ctx['day']
    dates = panel['date']
    batch = panel.iloc[dates.searchsorted(day):dates.searchsorted(day, side='right')]
    batch = batch[np.isfinite(batch[['r1', 'r5', 'r20', 'vx']]).all(axis=1)]
    if len(batch) < 2:
        return None
    k = min(10, max(1, len(batch) // 5))
    return {'at': now.isoformat(), 'model': [r['code'] for r in ranking[:k]],
            'base': batch.nlargest(k, 'r5')['code'].astype(str).tolist()}


def _settle(ctx, pending, forward):
    """只结算原先锁定的代码；缺一整组时留待补数，不以后排补位。"""
    if not pending:
        return
    panel, calendar = ctx['panel'], ctx['calendar']
    deadlines = dict(zip(calendar, calendar[_WAIT:]))
    for date, lock in list(pending.items()):
        if date not in deadlines or deadlines[date] > ctx['day']:
            continue
        dates = panel['date']
        batch = panel.iloc[dates.searchsorted(date):dates.searchsorted(date, side='right')]
        results = {r.code: (r.y5, r.end5) for r in batch.dropna(subset=['end5', 'y5']).itertuples()
                   if date < r.end5 <= deadlines[date] and math.isfinite(r.y5)}
        pairs = {key: [results[c] for c in lock[key] if c in results] for key in ('model', 'base')}
        if all(pairs.values()):
            forward[date] = {key: fmean(y for y, _ in group) for key, group in pairs.items()}
            forward[date]['end'] = max(end for group in pairs.values() for _, end in group)
            forward[date]['lock'] = lock
            forward[date]['settled'] = ctx['day']
            del pending[date]


def _stats(rows):
    gaps = [r['model'] - r['base'] for r in rows]
    return {'days': len(gaps), 'excess_pp': fmean(gaps) if gaps else None,
            'model_pct': fmean(r['model'] for r in rows) if rows else None,
            'base_pct': fmean(r['base'] for r in rows) if rows else None,
            'wins': sum(g > 0 for g in gaps), 'losses': sum(g < 0 for g in gaps)}


def _compare(current, previous):
    # 同一信号日仍可能因数据修订、退出顺延而不可比。
    shared = current.keys() & previous.keys()
    matched = [d for d in sorted(shared) if current[d]['end'] == previous[d]['end']
               and math.isclose(current[d]['base'], previous[d]['base'], abs_tol=1e-9)]
    return {**_stats([{'model': current[d]['model'], 'base': previous[d]['model']} for d in matched]),
            'excluded': len(shared) - len(matched)}


def _gate(forward):
    # 五日持有相互重叠，同一段行情不重复投票。
    last = ''
    samples = []
    for date, row in sorted(forward.items()):
        if date > last:
            samples.append(row)
            last = row['end']
    stats = _stats(samples)
    n = stats['days']
    if n < _MIN:
        verdict = '观察不足'
    elif stats['excess_pp'] < 0 and stats['losses'] * 2 > n:
        verdict = '建议淘汰'
    elif stats['excess_pp'] > 0 and stats['wins'] * 2 > n:
        verdict = '保留观察'
    else:
        verdict = '证据不一致，继续观察'
    return {**stats, 'verdict': verdict}


def _gap(stats):
    return '无可比结果' if not stats['days'] else f"{stats['days']} 批，均差 {stats['excess_pp']:+.3f} 个百分点"


def run(ctx: dict) -> dict:
    day, version = ctx['day'], ctx['version']
    learning = ctx['results']['6']
    history = _history(learning['paired'], day)
    now = datetime.now(_CHINA)
    today = now.date().isoformat()
    path = ctx['out'] / 'versions' / 'registry.json'
    book = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {
        'latest': '', 'versions': {}, 'runs': []}
    versions = book['versions']
    replay = day < book['latest']
    if version not in versions and not replay:
        versions[version] = {'registered': max(day, today), 'previous': next(reversed(versions), None),
                             'history': {}, 'pending': {}, 'forward': {}}
    entry = versions.get(version)
    if not replay:
        book['latest'] = day
        if history:
            entry['history'] = history
        if day == today and now.hour >= 15 and day > entry['registered'] and day not in entry['pending']:
            lock = _lock(ctx, learning, now)
            if lock:
                entry['pending'][day] = lock
        # 换版本时，旧版已经锁定但还没到期的批次仍要跟完。
        for saved in versions.values():
            _settle(ctx, saved['pending'], saved['forward'])

    # 回放不引用当时尚未登记的版本、结算和门槛结论。
    previous = entry['previous'] if not replay else None
    comparison = _compare(history, versions[previous]['history'] if previous else {})
    forward = entry['forward'] if not replay else {}
    gate = _gate(forward)
    if replay:
        gate['verdict'] = '回放不评判'
    registered = entry['registered'] if not replay else None
    metrics = {'version': version, 'registered': registered, 'replay': replay,
               'history': _stats(list(history.values())), 'previous': previous, 'comparison': comparison,
               'pending': len(entry['pending']) if not replay else 0,
               'forward': _stats(list(forward.values())), 'gate': gate}
    book['runs'].append({'at': now.isoformat(), 'day': day, **metrics})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(book, ensure_ascii=False, allow_nan=False), encoding='utf-8')
    tmp.replace(path)

    summary = ('历史回放，仅记运行，不更新版本和前向观察。' if replay else
               f"研究版 {version[:12]}，前向不重叠 {gate['days']} 批：{gate['verdict']}。")
    lines = [f"历史试算（五日净收益，模型减阶段 6 基准）：{_gap(metrics['history'])}。"]
    if not replay:
        lines.append(f"历史横比前版 {previous[:12]}（同信号日、同结果日、同基准收益，新减旧）：{_gap(comparison)}；"
                     f"另有 {comparison['excluded']} 批口径不符。" if previous else '首个登记版本，暂无前版可比。')
        lines.append(f"登记截止 {registered}；只锁此后信号日当天运行的模型和基准名单，等足 {_WAIT} 个交易日。"
                     f"前向模型减基准：{_gap(metrics['forward'])}；待到期或缺数 {metrics['pending']} 批。"
                     '组内只计可核算结果，缺失不补位，可能有成交偏差。')
        lines.append(f"按日期取首批、其后只取晚于上一批结果日的信号：{_gap(gate)}，胜 {gate['wins']}、负 {gate['losses']}。"
                     f"至少 {_MIN} 批才判断：均差为负且过半落后建议淘汰，均差为正且过半领先保留观察，否则继续观察。")
    lines.append('历史试算不参与门槛。仅作研究筛查，不证明收益优势，不自动替换正式系统。')
    return {'title': '研究版本与前向观察', 'summary': summary, 'lines': lines, 'metrics': metrics}
