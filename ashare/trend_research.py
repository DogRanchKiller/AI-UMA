"""趋势研究。根据已落盘行情生成独立页面，跨日只跟踪观察时已知的平台。"""
from __future__ import annotations

import argparse
import csv
import json
import os
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import assets, board, daily, exchange_calendar, horizons, lens_trend, paths, web

BJ = timezone(timedelta(hours=8))
EPS = horizons.EPS


def signals(c):
    m5, m10, m20, m30 = (c[-n:].mean() if len(c) >= n else np.nan for n in (5, 10, 20, 30))
    direction = '走高' if c[-1] > c[-6] else '走低' if c[-1] < c[-6] else '持平'
    short = ('线上' if c[-1] >= m5 else '线下') + '，均线' + direction
    alignment = '多头' if m5 > m10 > m20 else '空头' if m5 < m10 < m20 else '交错'
    cross = '资料不足'
    if np.isfinite(m30):
        cross = '重合' if abs(m10-m30) <= EPS*m30 else '10 日在上' if m10 > m30 else '10 日在下'
        if cross != '重合':
            for end in range(len(c)-1, 29, -1):
                old = c[end-10:end].mean() - c[end-30:end].mean()
                if not np.isfinite(old) or abs(old) > EPS*m30:
                    if old*(m10-m30) < 0:
                        cross = '今日上穿' if m10 > m30 else '今日下穿'
                    break
    return short, alignment, cross, [round(float(x), 3) if np.isfinite(x) else None for x in (m5, m10, m20, m30)]


def picture(values, days, periods, expected):
    c, high, low, volume, adj = values.T
    if not np.isfinite(expected) or not np.isfinite(c[-1]) or abs(c[-1]-expected) > .0001:
        return dict(stage='待核', summary='收盘价缺失或与当日快照不一致')
    if len(c) < 21 or not np.isfinite(values[-21:]).all():
        missing = next((d for d, x in zip(days[-21:], values[-21:]) if not np.isfinite(x).all()), None)
        return dict(stage='待核', summary=f'{missing} 量价缺档或停牌' if missing else '未满 21 个交易日')
    scale = adj/adj[-1]
    c, high, low = c*scale, high*scale, low*scale
    states, levels = lens_trend._phases(c, high, low)
    stage, prev = states[-1], states[-2]
    idx = -2 if prev == 4 and (stage == 5 or (stage == 6 and c[-1] < levels[-2]*(1-EPS))) else -1
    level = float(levels[idx])
    short, alignment, cross, means = signals(c)
    week = lens_trend._period_row('周', periods['周'], days, (c, high, low, volume, adj))
    month = lens_trend._period_row('月', periods['月'], days, (c, high, low, volume, adj))
    summary = f'{lens_trend.STAGES[prev]} → {lens_trend.STAGES[stage]}。5 日{short}。'
    if alignment == '多头' and short.startswith('线下'):
        summary += '短线回落，5、10、20 日线仍为多头排列。'
    if stage == 4 and cross == '10 日在下':
        summary += '收盘突破前高，10 日线仍低于 30 日线。'
    elif stage == 5:
        summary += '盘中触及原平台，收盘守住。'
    elif stage == 6:
        summary += '收盘未守住平台，原突破依据减弱。'
    if stage in (4, 5):
        check = f'后续收盘低于 {level:.2f} 元，原平台失守。盘中触及单独记录。'
    elif stage == 6:
        check = f'收盘重新站上 {level:.2f} 元后再核对突破。'
    elif stage in (2, 3):
        check = '复查收盘、5 日线和 20 日线的顺序，排列改变则重判。'
    else:
        check = f'观察能否收在此前 20 日高点 {level:.2f} 元上方。'
    return dict(stage=lens_trend.STAGES[stage], summary=summary, short=short, alignment=alignment,
                cross=cross, means=means, level=level, check=check, adj=float(adj[-1]), anchor=days[idx],
                week=week[1:3], month=month[1:3], prices=[round(float(v), 3) if np.isfinite(v) else None for v in c[-40:]])


def _snapshot(data, day, days, grid, plan):
    with (data/'daily'/day/'market.csv').open(encoding='utf-8-sig') as f:
        quotes = {r['code']:r for r in csv.DictReader(f) if r['trade_date'] == day
                  and board.is_main(r['code']) and board.tradable_name(r['name'])}
    if not quotes:
        raise ValueError(f'{day} 无可核对的主板快照')
    d = date.fromisoformat(day)
    nxt = exchange_calendar.next_session(d)
    periods = lens_trend._periods(days, dict(week=nxt and nxt.isocalendar()[:2] != d.isocalendar()[:2],
                                            month=nxt and nxt.month != d.month))
    rows = {r['code']:r for r in plan.get('rows', [])}
    stocks, anchors = {}, []
    for code, q in quotes.items():
        r = rows.get(code, {})
        close = float(q['close'] or 'nan')
        item = picture(grid[code][:len(days)], days, periods, close)
        item.update(code=code, name=q['name'], close=close, sector=q.get('industry') or r.get('sector') or '',
                    pct=q.get('pct'))
        if r:
            item['sim'] = {k:r[k] for k in ('action', 'method', 'reason', 'why', 'against', 'caution', 'missing') if k in r}
            entry = r.get('entry') or {}
            item['sim']['context'] = [entry[k] for k in ('industry', 'pace', 'stage') if entry.get(k)]
        stocks[code] = item
        if item['stage'] in ('收盘突破', '回踩守住'):
            anchors.append(dict(day=day, **{k:item[k] for k in ('code','name','close','level','adj','summary','anchor','stage','check','week','month')}))
    return dict(day=day, stocks=stocks, anchors=anchors, counts=dict(Counter(i['stage'] for i in stocks.values())),
                candidates=[c for c in rows if c in stocks], sealed=plan.get('sealed'), market=plan.get('market'))


def _grid(data, days, codes):
    fields = ['close','high','low','volume','adj']
    chunks = pd.read_csv(data/'bars.csv.gz', usecols=['date','code',*fields], chunksize=50000)
    b = pd.concat(p[p.date.between(days[0], days[-1]) & p.code.isin(codes)] for p in chunks)
    valid = (b[fields] > 0).all(axis=1) & (b.low <= b.close) & (b.close <= b.high)
    b.loc[~valid, fields] = np.nan
    values = b.set_index(['code','date'])[fields].reindex(pd.MultiIndex.from_product([codes,days]))
    return dict(zip(codes, values.to_numpy(float).reshape(len(codes),len(days),len(fields))))


def _archive(folder, day, entry):
    # 先完成临时文件再创建只写一次的链接，盘中更新不覆盖首次判断。
    path = folder/f'{day}.json'
    if not path.exists():
        tmp = folder/f'.{day}-{os.getpid()}.tmp'
        try:
            tmp.write_text(web._json(entry), encoding='utf-8')
            try:
                os.link(tmp, path)
            except FileExistsError:
                pass
        finally:
            tmp.unlink(missing_ok=True)
    return json.loads(path.read_bytes())


def build(data: Path, asof: str, *, archive=True):
    from . import trend_company, trend_trials

    dates = sorted(p.parent.name for p in (data/'daily').glob('????-??-??/market.csv') if p.parent.name <= asof)[-5:]
    if not dates:
        raise ValueError('没有可用的主板收盘快照')
    latest = dates[-1]
    root = data/'trend_research'/'snapshots'
    if archive:
        root.mkdir(parents=True, exist_ok=True)
    plans = {}
    for p in sorted((data/'decision'/'D1'/'plans').glob('????-??-??.json')):
        if p.stem > latest:
            target = exchange_calendar.next_session(date.fromisoformat(latest))
            if not target or p.stem != target.isoformat():
                continue
        if p.stem <= dates[0]:
            continue
        raw = json.loads(p.read_bytes())
        if (raw['day'] in dates and raw['target'] == p.stem and raw.get('sealed')
                and raw['day'] <= raw['sealed'][:10] <= asof
                and str(exchange_calendar.next_session(date.fromisoformat(raw['day']))) == p.stem):
            plans[raw['day']] = raw
    days = []
    d = date.fromisoformat(dates[0])-timedelta(days=195)
    while d.isoformat() <= latest:
        if exchange_calendar.is_session(d):
            days.append(d.isoformat())
        d += timedelta(days=1)
    codes = set()
    for day in dates:
        with (data/'daily'/day/'market.csv').open(encoding='utf-8-sig') as f:
            codes.update(r['code'] for r in csv.DictReader(f))
    grid = _grid(data, days, sorted(codes))
    anchors, batches = [], []
    now = datetime.now(BJ).isoformat(timespec='seconds')
    for day in dates:
        path = root/f'{day}.json'
        if archive and day != latest and path.is_file():
            snap = json.loads(path.read_bytes())
        else:
            view = _snapshot(data, day, days[:days.index(day)+1], grid, plans.get(day, {}))
            snap = {k:v for k,v in view.items() if k != 'stocks'}
            snap.update(created=now, replay=now[:10] != day)
            if archive:
                snap = _archive(root, day, snap)
        batches.append({k:v for k,v in snap.items() if k not in ('anchors','candidates')})
        plan = plans.get(day, {})
        reasons = {r['code']:r['reason'] for r in plan.get('rows', [])}
        for item in snap['anchors']:
            anchors.append(dict(item, created=snap['created'], replay=snap['replay'], reason=reasons.get(item['code'])))
    # D1 在晚间才封存，日间首次记录的行情锚点保留原值，候选原因使用实际封存批次。
    stocks = view['stocks']
    company = trend_company.build(data, latest, list(stocks))
    trials = trend_trials.build(data, latest, archive=archive)
    for code, evidence in trials.pop('evidence', {}).items():
        if code in stocks:
            stocks[code]['trial'] = evidence
    view.update(anchors=anchors, batches=batches, company=company, trials=trials)
    _track(view, data, asof)
    return view


def _track(view, data, asof):
    from . import trend_tracking

    now = datetime.now(BJ)
    if (asof == str(now.date()) and asof > view['day'] and now.hour < 15
            and not (data/'daily'/asof/'auction.csv').exists() and not (data/'minute'/asof/'slots').exists()):
        asof = str(now.date() - timedelta(days=1))
    tracks = trend_tracking.build(data, asof, view['anchors'], pending=asof == str(now.date()) and now.hour < 15)
    for a in view['anchors']:
        key = f"{a['day']}/{a['code']}"
        a['track'] = tracks.get(key, dict(summary='跟踪数据待核', rows=[]))
    view['asof'] = asof
    view['created'] = now.isoformat(timespec='seconds')


def intraday(day):
    """复用昨晚静态页中的原判断，仅更新竞价和分钟跟踪。"""
    path = paths.REPORTS/'趋势研究.html'
    if not path.exists():
        return
    html = path.read_text(encoding='utf-8')
    raw = html.split('id="research">', 1)[1].split('</script>', 1)[0]
    view = json.loads(raw)
    if view['day'] >= str(day) or view['asof'] > str(day):
        return
    _track(view, paths.DATA, str(day))
    daily._write_text(page(view), path)


def page(report):
    day = report['day']
    body = f'''<main class="wrap tr">
    <header class="top"><div><h1>趋势研究</h1><p>{day} 收盘 · <a href="决策.html">投资决策</a></p></div>
    <form id="find" role="search"><input id="query" type="search" aria-label="股票名或代码" placeholder="股票名或代码" autocomplete="off"><button>查找</button></form></header>
    <nav id="modes" aria-label="研究栏目"></nav><div id="content"></div>
    <footer class="note">读取本机存档，分钟数据仅代表采样时刻。独立研究和模拟结果不构成个人委托。生成于 {report['created'][:19].replace('T',' ')} 北京时间。</footer>
    </main><script type="application/json" id="research">{web._json(report)}</script>'''
    return web._doc('趋势研究 · 沪深主板', body, assets.text('trend-research.js'), assets.text('trend-research.css'))


def refresh(data, reports, asof=None):
    result = build(data, asof or datetime.now(BJ).date().isoformat(), archive=asof is None)
    output = f'趋势研究-{asof}.html' if asof else '趋势研究.html'
    daily._write_text(page(result), reports/output)
    return f"{result['day']} 主板 {len(result['stocks'])}，候选 {len(result['candidates'])}，跟踪 {len(result['anchors'])} 股次"


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--asof', type=date.fromisoformat)
    args = parser.parse_args()
    print(refresh(paths.DATA, paths.REPORTS, args.asof.isoformat() if args.asof else None))
