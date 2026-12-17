"""趋势研究。根据已落盘行情生成独立页面，跨日只跟踪观察时已知的平台。"""
from __future__ import annotations

import argparse
import json
import os
from collections import Counter
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from . import assets, board, daily, decision_sim, exchange_calendar, horizons, lens_trend, paths, sources, web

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


def _snapshot(quotes, day, days, grid, plan):
    d = date.fromisoformat(day)
    nxt = exchange_calendar.next_session(d)
    periods = lens_trend._periods(days, dict(week=nxt and nxt.isocalendar()[:2] != d.isocalendar()[:2],
                                            month=nxt and nxt.month != d.month))
    rows = {r['code']:r for r in plan.get('rows', [])}
    stocks, anchors = {}, []
    for code, q in quotes.items():
        r = rows.get(code, {})
        close = q['close']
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
    b[fields] = b[fields].apply(pd.to_numeric, errors='coerce')
    b = b[~b.duplicated(['code', 'date'], keep=False)]
    valid = np.isfinite(b[fields]).all(axis=1) & (b[fields] > 0).all(axis=1) & (b.low <= b.close) & (b.close <= b.high)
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


def _markets(data, asof, issues):
    markets = {}
    for path in sorted((data/'daily').glob('????-??-??/market.csv'), reverse=True):
        day = path.parent.name
        if day > asof:
            continue
        summary = path.with_name('summary.json')
        try:
            info = json.loads(summary.read_bytes()) if summary.exists() else {}
            if (not exchange_calendar.is_session(date.fromisoformat(day)) or info.get('day', day) != day
                    or info.get('partial_snapshot') or path.with_name('rebuild_snapshot.pending').exists()):
                raise ValueError
            quotes = sources.saved_table(path, require_date=True)
            if quotes is None or not {'name','close'} <= set(quotes):
                raise ValueError
            quotes = quotes[quotes.name.fillna('').map(board.tradable_name)].copy()
            quotes['close'] = pd.to_numeric(quotes.close, errors='coerce')
            if not quotes.close.gt(0).any():
                raise ValueError
            if 'industry' in quotes:
                quotes['industry'] = quotes.industry.fillna('').replace('-', '')
            if 'pct' in quotes:
                quotes['pct'] = pd.to_numeric(quotes.pct, errors='coerce')
        except (OSError, ValueError, AttributeError):
            issues.append(f'{day} 收盘快照待核，已跳过')
            continue
        markets[day] = quotes.set_index('code').to_dict('index')
        if len(markets) == 5:
            break
    return markets


def build(data: Path, asof: str, *, archive=True):
    from . import trend_company, trend_trials

    issues = []
    current = datetime.now(BJ)
    cutoff = min(asof, str(current.date() - timedelta(days=current.hour < 15)))
    markets = _markets(data, cutoff, issues)
    dates = sorted(markets)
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
        try:
            raw = json.loads(p.read_bytes())
            stamp = datetime.fromisoformat(raw['sealed'])
            decision_sim._seal_target(raw, stamp, p.stem)
            if raw['day'] not in markets or stamp > current or str(stamp.astimezone(BJ).date()) > asof:
                continue
            if not isinstance(raw['rows'], list) or any(
                    not isinstance(r, dict) or not isinstance(r.get('code'), str) or not r.get('reason')
                    or any(not isinstance(r.get(k), list) for k in ('why','against','caution','missing'))
                    or not r.get('method') or not r.get('action') for r in raw['rows']):
                raise ValueError
        except (OSError, KeyError, TypeError, ValueError):
            issues.append(f'{p.stem} 的 D1 预案校验未通过')
            continue
        plans[raw['day']] = raw
    days = []
    d = date.fromisoformat(dates[0])-timedelta(days=195)
    while d.isoformat() <= latest:
        if exchange_calendar.is_session(d):
            days.append(d.isoformat())
        d += timedelta(days=1)
    codes = set().union(*markets.values())
    grid = _grid(data, days, sorted(codes))
    anchors, batches = [], []
    now = datetime.now(BJ).isoformat(timespec='seconds')
    for day in dates:
        path = root/f'{day}.json'
        if archive and day != latest and path.is_file():
            snap = json.loads(path.read_bytes())
        else:
            view = _snapshot(markets[day], day, days[:days.index(day)+1], grid, plans.get(day, {}))
            snap = {k:v for k,v in view.items() if k != 'stocks'}
            snap.update(created=now, replay=now[:10] != day)
            if archive and any(item['stage'] != '待核' for item in view['stocks'].values()):
                snap = _archive(root, day, snap)
            elif day == latest and not snap['anchors'] and set(snap['counts']) == {'待核'}:
                raise ValueError(f'{day} 日线均待核，保留上次完整报告')
        batches.append({k:v for k,v in snap.items() if k not in ('anchors','candidates')})
        plan = plans.get(day, {})
        reasons = {r['code']:r['reason'] for r in plan.get('rows', [])}
        for item in snap['anchors']:
            anchors.append(dict(item, created=snap['created'], replay=snap['replay'], reason=reasons.get(item['code'])))
    # D1 在晚间才封存，日间首次记录的行情锚点保留原值，候选原因使用实际封存批次。
    stocks = view['stocks']
    # 当日行业为空时沿用实验按日期选择的历史截面，避免用当前行业回填过去。
    from .lab import archives
    groups = archives.industries(data/'research/model-lab/sources', [latest]).get(latest, {})
    if 'BaoStock历史行业' in groups:
        for code, group in groups['BaoStock历史行业'].items():
            if code in stocks and not stocks[code]['sector']:
                stocks[code]['sector'] = f'证监会行业 {group} 类'
    company = trend_company.build(data, latest, list(stocks))
    trials = trend_trials.build(data, latest, archive=archive)
    for code, evidence in trials.pop('evidence', {}).items():
        if code in stocks:
            stocks[code]['trial'] = evidence
    view.update(anchors=anchors, batches=batches, company=company, trials=trials, issues=issues, replay=not archive)
    _track(view, data, asof)
    return view


def _track(view, data, asof):
    from . import trend_tracking

    now = datetime.now(BJ)
    live = asof == str(now.date()) and asof > view['day'] and exchange_calendar.is_session(now.date())
    pending = live and now.hour < 16
    view['status'] = ''
    if live:
        if now.strftime('%H:%M') < '09:25':
            view['status'] = f'{asof} 等待竞价'
        elif now.hour < 15:
            view['status'] = f'{asof} 日内跟踪 · 更新至 {now:%H:%M}'
        elif pending:
            view['status'] = f'{asof} 等待收盘快照'
        else:
            view['status'] = f'{asof} 收盘待核，沿用 {view["day"]} 收盘'
        if now.strftime('%H:%M') < '09:25' or (now.hour < 15 and not (data/'daily'/asof/'auction.csv').exists()
                                               and not (data/'minute'/asof/'slots').exists()):
            if now.strftime('%H:%M') >= '09:25':
                view['status'] = f'{asof} 暂无竞价或分钟报价'
            asof = str(now.date() - timedelta(days=1))
    while asof > view['day'] and not exchange_calendar.is_session(date.fromisoformat(asof)):
        asof = str(date.fromisoformat(asof) - timedelta(days=1))
    tracks = trend_tracking.build(data, asof, view['anchors'], pending=pending and asof == str(now.date()))
    for a in view['anchors']:
        key = f"{a['day']}/{a['code']}"
        a['track'] = tracks.get(key, dict(summary='跟踪数据待核', rows=[]))
    view['asof'] = asof
    view['created'] = now.isoformat(timespec='seconds')


def intraday(day):
    """复用昨晚静态页中的原判断，仅更新竞价和分钟跟踪。"""
    path = paths.REPORTS/'趋势研究.html'
    try:
        html = path.read_text(encoding='utf-8')
        raw = html.split('id="research">', 1)[1].split('</script>', 1)[0]
        view = json.loads(raw)
        if not isinstance(view, dict) or not {'day','asof','anchors','stocks','trials','company'} <= view.keys():
            raise ValueError('缺少研究资料')
    except (FileNotFoundError, IndexError, ValueError):
        refresh(paths.DATA, paths.REPORTS)
        return
    if view['day'] >= str(day) or view['asof'] > str(day):
        return
    if any(view['day'] < p.parent.name < str(day) for p in (paths.DATA/'daily').glob('????-??-??/market.csv')):
        refresh(paths.DATA, paths.REPORTS)
        return
    _track(view, paths.DATA, str(day))
    daily._write_text(page(view), path)


def page(report):
    day = report['day']
    notices = ['历史重算 · 未计入前向观察'] if report.get('replay') else []
    if report.get('status'):
        notices.append(report['status'])
    notices.extend(report.get('issues', []))
    status = ''.join(f'<p class="muted">{web._e(note)}</p>' for note in notices)
    body = f'''<main class="wrap tr">
    <header class="top"><div><h1>趋势研究</h1><p>{day} 收盘 · <a href="决策.html">投资决策</a></p></div>
    <form id="find" role="search"><input id="query" type="search" aria-label="股票名或代码" placeholder="股票名或代码" autocomplete="off"><button>查找</button></form></header>
    {status}<nav id="modes" aria-label="研究栏目"></nav><div id="content"></div>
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
