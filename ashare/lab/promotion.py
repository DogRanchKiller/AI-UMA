"""三日环境方案独立登记。锁住当日选择，历史结果不能顶替登记后的观察。"""
import json
from datetime import datetime
from statistics import fmean

import numpy as np

from .. import daily, patterns
from .iteration import _CHINA


def _stats(pairs):
    selected, last = [], ''
    for r in sorted(pairs, key=lambda r: r['date']):
        if r['date'] > last:
            selected.append(r)
            last = r['end']
    equity = peak = 1.
    drawdown = 0.
    for r in selected:
        equity *= 1 + (r['model'] or 0)/100
        peak = max(peak, equity)
        drawdown = max(drawdown, (1-equity/peak)*100)
    n = len(selected)
    trades = sum(r['model'] is not None for r in selected)
    net = fmean(r['model'] or 0 for r in selected) if n else None
    return dict(batches=n, trades=trades, net=net, stressed=net-patterns.COST*100*trades/n if n else None,
                base=fmean(r['base'] for r in selected) if n else None,
                market=fmean(r['market'] for r in selected) if n else None, drawdown=drawdown if n else None)


def _settle(ctx, entry, wait):
    panel, days = ctx['panel'], ctx['calendar']
    deadlines = dict(zip(days, days[wait:]))
    for day, lock in list(entry['pending'].items()):
        if day not in deadlines:
            continue
        end = deadlines[day]
        batch = panel.iloc[panel.date.searchsorted(day):panel.date.searchsorted(day, side='right')]
        valid = batch.end3.gt(day) & batch.end3.le(end) & np.isfinite(batch.y3)
        net = batch.loc[valid].set_index('code').y3.reindex(lock['universe'])
        model, base = lock['model'], lock['base']
        if not np.isfinite(net.get(base, np.nan)) or (model is not None and not np.isfinite(net.get(model, np.nan))):
            continue
        entry['settled'][day] = dict(date=day, end=end, model=float(net[model]) if model else None,
                                     base=float(net[base]), market=float(net.mean()), lock=lock, settled=ctx['day'])
        del entry['pending'][day]


def _passed(stats):
    return (stats['trades'] > 0 and stats['net'] > max(0, stats['market'], stats['base'])
            and stats['stressed'] > 0 and stats['drawdown'] <= 20)


def evaluate(ctx, rows, records, pairs, wait, *, now=None):
    from .adaptive import pct

    now = now or datetime.now(_CHINA)
    today, day = now.date().isoformat(), ctx['day']
    file = ctx['out'] / 'versions' / 'three-day.json'
    book = json.loads(file.read_text(encoding='utf-8')) if file.exists() else {'latest': '', 'versions': {}}
    replay = day < book['latest'] or day > today
    if replay:
        return dict(verdict='回放不评判。', lines=['回放不读取后来的观察结论。'])
    versions = book['versions']
    if ctx['version'] not in versions:
        years = []
        for year in sorted({r['date'][:4] for r in pairs}):
            group = [r for r in pairs if r['date'].startswith(year)]
            if len(group) >= 100:
                net = fmean(r['model'] or 0 for r in group)
                years.append(net > max(0, fmean(r['market'] for r in group), fmean(r['base'] for r in group)))
        versions[ctx['version']] = dict(registered=today, cutoff=day, history=_stats(pairs), years=len(years),
                                        wins=sum(years), pending={}, settled={})
    entry = versions[ctx['version']]
    rec = records.get(len(ctx['calendar'])-1)
    if (day == today and now.hour >= 15 and day > entry['registered'] and rec and
            day not in entry['pending'] and day not in entry['settled']):
        panel = ctx['panel']
        codes = panel.code.iloc[panel.date.searchsorted(day):].tolist()
        model = rec['adaptive']
        entry['pending'][day] = dict(at=now.isoformat(), base=rows.code.iat[rec['base']],
                                     model=rows.code.iat[model] if model is not None else None, universe=codes)
    for saved in versions.values():
        _settle(ctx, saved, wait)
    book['latest'] = day
    daily._write_text(json.dumps(book, ensure_ascii=False, allow_nan=False), file)
    past, forward = entry['history'], _stats(entry['settled'].values())
    enough = entry['years'] >= 3 and entry['wins']*3 >= entry['years']*2
    history_ok = enough and past['batches'] >= 100 and past['trades'] >= 50 and _passed(past)
    live_ok = forward['batches'] >= 30 and forward['trades'] >= 20 and _passed(forward)
    verdict = ('历史未达标。' if not history_ok else '前向未达标。' if not live_ok else '可提交人工复核。')
    lines = [f"环境方案{verdict}登记于 {entry['registered']}，历史固定至 {entry['cutoff']}。达标年度 {entry['wins']}/{entry['years']}。",
             f"登记次日起仅在信号当天收盘后首次锁定，待核 {len(entry['pending'])} 日，已结算 {len(entry['settled'])} 日。每批留足七日再取下一批。",
             '|阶段|批次/交易|净均|双倍成本|最大回撤|', '|---|---:|---:|---:|---:|']
    for name, stats in [('历史', past), ('前向', forward)]:
        dd = '—' if stats['drawdown'] is None else f"{stats['drawdown']:.2f}%"
        lines.append(f"|{name}|{stats['batches']}/{stats['trades']}|{pct(stats['net'])}|{pct(stats['stressed'])}|{dd}|")
    lines.extend(['按每年至少100个共同日，至少3年且三分之二年度净均为正并超过原四项与全样本。历史至少100批且成交50批，登记后至少30批且成交20批。',
                  '两个阶段均须净均为正并超过两个基准，往返成本翻倍后仍为正，按每批全额复投的批末最大回撤不超过20%。只给研究意见。'])
    return dict(verdict=verdict, registered=entry['registered'], history=past, forward=forward, years=entry['years'],
                wins=entry['wins'], pending=len(entry['pending']), history_ok=history_ok, live_ok=live_ok, lines=lines)
