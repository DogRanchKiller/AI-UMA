"""独立方法研究。只读日期截面和已完成的研究，无账户、发布或补数入口。"""
from __future__ import annotations

import csv
import json
import re
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from functools import lru_cache
from math import isfinite
from statistics import mean, median

import pandas as pd

from . import board, decision_auto, decision_feed, exchange_calendar, paths


CAPITAL = 2_000_000  # 分
METHODS = {
    '首板名单': (1, '完整四榜档案内首次涨停名单，和同晚四榜比较', '封板次日可能买不进'),
    '突破名单': (20, '完整四榜档案内的放量突破名单，和同晚四榜比较', '持有期长，近期存档可能没有足够的退出日'),
    '行业轮动': (5, '当日有行业归属且至少 5 只的行业中，涨跌幅中位数最高且为正，取该行业全部有效股', '单日强势可能迅速逆转，单行业集中'),
    '公告事件': (3, '当日已查公告的样本中，最近七个自然日有标题含「回购」的原文', '标题包括进展、注销或终止，重复观察可能对应同一事件'),
    '盈利成长': (20, '当时最新已披露财报的归母利润为正且同比增长至少 20%', '短期业绩可能有低基数效应，20 日只能观察近期反应'),
    '低估值': (20, '同日历史估值 0 < 滚动市盈率 ≤ 15 且 0 < 市净率 ≤ 1.5', '低估值可能持续，20 日样本不足以解释长期价值'),
}


def _table(title, columns, rows, note):
    return dict(title=title, columns=columns, rows=rows, note=note)


def _pct(value):
    return '—' if value is None else f'{value:+.2f}%'


def _read_json(path, fallback):
    try:
        return json.loads(path.read_text(encoding='utf-8-sig'))
    except (OSError, ValueError):
        return fallback


def _as_number(value):
    try:
        n = float(value)
        return n if isfinite(n) else None
    except (TypeError, ValueError):
        return None


def _cohorts(data, day):
    """只用当天实际入过补查批次的代码，不能反用三个月全部补查股票。"""
    cohorts = defaultdict(dict)
    folder = paths.DATA / 'research' / 'd1-3m-20261211'
    batches = defaultdict(dict)
    for path in sorted((folder / 'news').glob('????-??-??-*.json')):
        when = path.name[:10]
        if when <= day:
            batches[when].update(_read_json(path, {}))
    reports, multiples = {}, {}
    for when, covered in batches.items():
        start = (date.fromisoformat(when) - timedelta(days=6)).isoformat()
        for code, news in covered.items():
            if not board.is_main(code):
                continue
            if code not in reports:
                reports[code] = _read_json(folder / 'reports' / f'{code}.json', [])
                multiples[code] = {r['date']: r for r in _read_json(folder / 'bao' / f'{code}.json', [])
                                   if r.get('code') == code[:2] + '.' + code[2:]}
            q = multiples[code].get(when, {})
            if q.get('isST') != '0':
                continue
            recent = news.get('rows')
            if isinstance(recent, list) and all(start <= r['day'] <= when for r in recent):
                cohorts['公告事件'].setdefault(when, {})[code] = any('回购' in r['title'] for r in recent)
            published = [r for r in reports[code] if r['period'] <= r['published'] <= when]
            if published:
                latest = max(published, key=lambda r: (r['period'], r['published']))
                profit, yoy = _as_number(latest.get('profit')), _as_number(latest.get('yoy'))
                if profit is not None and yoy is not None:
                    cohorts['盈利成长'].setdefault(when, {})[code] = profit > 0 and yoy >= 20
            pe, pb = _as_number(q.get('peTTM')), _as_number(q.get('pbMRQ'))
            if pe is not None and pb is not None:
                cohorts['低估值'].setdefault(when, {})[code] = 0 < pe <= 15 and 0 < pb <= 1.5

    for when, market in data.get('market', {}).items():
        if when > day or not market.get('rows'):
            continue
        if market.get('complete'):
            listed = {c: label for c, label in market['lists'].items() if c in market['rows']}
            for method, text in [('首板名单', '首板'), ('突破名单', '突破')]:
                cohorts[method][when] = {c: text in label for c, label in listed.items()}
        # 只接受当日已落盘的补数，次日回填的估值不可倒推为前一晚已知。
        saved = _read_json(paths.DATA / 'decision' / f'{when}.json', {})
        if saved.get('day') == when and (saved.get('updated') or '')[:10] == when:
            for code, row in market['rows'].items():
                report = saved.get('reports', {}).get(code, {})
                if not report.get('period') or not report['period'] <= report.get('published', '') <= when:
                    report = {}
                profit, yoy = _as_number(report.get('profit')), _as_number(report.get('yoy'))
                if profit is not None and yoy is not None:
                    cohorts['盈利成长'].setdefault(when, {})[code] = profit > 0 and yoy >= 20
                values = decision_feed.multiples(row[3], saved.get('quotes', {}).get(code, {}), report)
                pe, pb = _as_number(values.get('pe')), _as_number(values.get('pb'))
                if pe is not None and pb is not None:
                    cohorts['低估值'].setdefault(when, {})[code] = 0 < pe <= 15 and 0 < pb <= 1.5
                recent = saved.get('news', {}).get(code, {}).get('rows')
                if isinstance(recent, list) and saved.get('start') and all(saved['start'] <= r['day'] <= when for r in recent):
                    cohorts['公告事件'].setdefault(when, {})[code] = any('回购' in r['title'] for r in recent)
        path = paths.DATA / 'daily' / when / 'market.csv'
        if not path.is_file():
            continue
        groups = defaultdict(dict)
        with path.open(encoding='utf-8-sig', newline='') as f:
            for row in csv.DictReader(f):
                code, sector = row['code'], row.get('industry')
                if code in market['rows'] and row.get('trade_date') == when and sector:
                    groups[sector][code] = market['rows'][code][2]
        ranked = {s: median(g.values()) for s, g in groups.items() if len(g) >= 5}
        if ranked:
            top = max(ranked.values())
            cohorts['行业轮动'][when] = {c: top > 0 and ranked[s] == top for s in ranked for c in groups[s]}
    return cohorts


def _stock_trade(days, i, code, quotes, horizon):
    """每个信号独立使用同额现金，只比较可核的完整路径。"""
    if i + 1 >= len(days):
        return '待结算', None
    row = quotes.get((days[i + 1], code))
    if row is None:
        return '路径缺数', None
    if row.open >= board.limit_up(row.preclose):
        return '买不进', 0.
    px = round(row.open * 100)
    shares = CAPITAL // (100 * px) * 100
    while shares and px * shares + decision_auto.fees(px * shares) > CAPITAL:
        shares -= 100
    if not shares:
        return '买不进', 0.
    paid = px * shares + decision_auto.fees(px * shares)
    prev = row.close
    for j in range(i + 2, min(i + horizon + 5, len(days))):
        bar = quotes.get((days[j], code))
        if bar is None or abs(bar.preclose - prev) >= .005:
            return '路径缺数', None
        prev = bar.close
        if j >= i + 1 + horizon and bar.open > board.limit_down(bar.preclose):
            gross = round(bar.open * 100) * shares
            return '已结算', (gross - decision_auto.fees(gross, True) - paid) * 100 / CAPITAL
    return '待结算', None


def _cohort_rows(cohorts, day):
    all_dates = [when for group in cohorts.values() for when in group]
    days, quotes = [], {}
    barfile = paths.DATA / 'bars.csv.gz'
    if all_dates and barfile.is_file():
        # 只读近期日线一次，保留进入对照所需的股票，市场日历独立于股票有没有成交。
        start = min(all_dates)
        days = [d.date().isoformat() for d in pd.date_range(start, day) if exchange_calendar.is_session(d.date())]
        codes = {code for group in cohorts.values() for pool in group.values() for code in pool}
        fields = ['date', 'code', 'open', 'close', 'preclose', 'volume']
        for part in pd.read_csv(barfile, usecols=fields, dtype={'code': str}, chunksize=100_000):
            part = part[part.date.between(start, day) & part.code.isin(codes)]
            valid = part[['open', 'close', 'preclose', 'volume']].gt(0).all(axis=1)
            quotes.update({(r.date, r.code): r for r in part[valid].itertuples()})
    rows = []
    positions = {d: i for i, d in enumerate(days)}
    for name, (horizon, _, _) in METHODS.items():
        stats, returns, base = Counter(), [], []
        for when, pool in cohorts.get(name, {}).items():
            if not any(pool.values()):
                continue
            group, control = [], []
            for code, chosen in pool.items():
                status, ret = (_stock_trade(days, positions[when], code, quotes, horizon)
                               if when in positions else ('路径缺数', None))
                if chosen:
                    stats[status] += 1
                if ret is not None:
                    control.append(ret)
                    if chosen:
                        group.append(ret)
            if group and control and when in positions and positions[when] + 1 + horizon < len(days):
                returns.append(mean(group))
                base.append(mean(control))
        available = sorted(cohorts.get(name, {}))
        span = f'{available[0]} 至 {available[-1]}' if available else '—'
        rows.append([name, len(available), len(returns), stats['已结算'], stats['买不进'],
                     stats['待结算'] + stats['路径缺数'], _pct(mean(returns) if returns else None),
                     _pct(mean(base) if base else None), span])
    return rows


def _quant_rows(study, day):
    if not study or not study.get('end') or study['end'] > day:
        return []
    rows = []
    for name, method in zip(('首板短线', '突破波段', '均值回归'), study.get('methods', [])):
        for fold in method['folds']:
            rows.append([name, fold['year'], fold['hold'], fold['done'], fold['blocked'], fold['pending'],
                         _pct(fold.get('net')), _pct(fold.get('base')), _pct(fold.get('spaced'))])
    return rows


PATH_RULES = {
    '一次建仓': '第 1 日开盘全额建仓，第 6 日开盘退出',
    '定时分批': '第 1 日半仓，第 3 日开盘投入剩余现金',
    '回踩确认': '前四日内最低价触及信号收盘价且收盘站回，次日首次建仓',
    '顺势加仓': '第 1 日半仓，前四日收盘较首笔涨 3% 后次日投入余款',
    '分批减仓': '第 1 日建仓，前四日收盘较买价涨 5% 后次日卖半仓，按整手向下取整',
    '移动退出': '第 1 日建仓，收盘较入场以来最高收盘或买价回撤 5%，次日退出',
    'ATR 波动止损': '第 1 日建仓，收盘低于或等于买价减两倍信号日 ATR14，次日退出',
    '时间退出': '第 1 日建仓，持两个交易日后第 3 日开盘退出',
    '空仓': '全程持有现金，利息为零',
}


def _run_path(mode, bars, signal_close, atr, fee):
    """行情以分记价。每次开盘只执行此前的指令，收盘后才安排下一笔。"""
    cash, shares, first, high_close = CAPITAL, 0, 0, 0
    peak, drawdown, fills = CAPITAL, 0., 0
    order = '买' if mode not in ('回踩确认', '空仓') else ''
    half_entry = mode in ('定时分批', '顺势加仓')
    acted = False
    for i, bar in enumerate(bars, 1):
        if shares and (i >= 6 or (i == 3 and mode == '时间退出')):
            order = '清仓'
        if bar is None:
            if i > 5 and not shares:
                break
            return None
        op, low, close, upper, lower = bar
        if order == '买':
            budget = CAPITAL // 2 if i == 1 and half_entry else cash
            # 竞价前按涨停价预留含费资金定手数，实际低开的差额留在现金。
            qty = budget // (upper * 100) * 100 if op < upper else 0
            while qty and upper * qty + fee(upper * qty) > budget:
                qty -= 100
            if qty:
                cash -= op * qty + fee(op * qty)
                shares += qty
                first = first or op
                fills += 1
            order = ''
        elif order and op > lower:
            qty = shares if order == '清仓' else shares // 200 * 100
            if qty:
                cash += op * qty - fee(op * qty, True)
                shares -= qty
                fills += 1
            order = ''
        value = cash + shares * close
        peak = max(peak, value)
        drawdown = min(drawdown, (value / peak - 1) * 100)
        if i >= 6 and not shares:
            break
        high_close = max(high_close, first, close) if shares else 0
        if order or i >= 5:
            continue
        if mode == '定时分批' and i == 2:
            order = '买'
        elif mode == '回踩确认' and not acted and low <= signal_close <= close:
            order, acted = '买', True
        elif mode == '顺势加仓' and shares and not acted and close * 100 >= first * 103:
            order, acted = '买', True
        elif mode == '分批减仓' and shares >= 200 and not acted and close * 100 >= first * 105:
            order, acted = '减半', True
        elif mode == '移动退出' and shares and close * 100 <= high_close * 95:
            order = '清仓'
        elif mode == 'ATR 波动止损' and shares and close <= first - 2 * atr:
            order = '清仓'
    if shares:
        return None
    return (cash - CAPITAL) * 100 / CAPITAL, drawdown, fills


def _path_table(day):
    pickfile, barfile = paths.DATA / 'picks.csv', paths.DATA / 'bars.csv.gz'
    picks = set()
    if pickfile.is_file():
        with pickfile.open(encoding='utf-8-sig', newline='') as stream:
            for r in csv.DictReader(stream):
                if (r['date'] <= day and r['list'] in ('first', 'ladder', 'pullback', 'breakout')
                        and board.is_main(r['code']) and board.tradable_name(r['name'])):
                    picks.add((r['date'], r['code']))
    latest = sorted({d for d, _ in picks})[-20:]
    picks = {(d, c) for d, c in picks if d in latest}
    days, quotes = [], {}
    if picks and barfile.is_file():
        start = date.fromisoformat(latest[0]) - timedelta(days=40)
        days = [d.date().isoformat() for d in pd.date_range(start, day) if exchange_calendar.is_session(d.date())]
        codes = {c for _, c in picks}
        fields = ['date', 'code', 'open', 'high', 'low', 'close', 'preclose', 'volume']
        for part in pd.read_csv(barfile, usecols=fields, chunksize=100_000):
            part = part[part.date.between(start.isoformat(), day) & part.code.isin(codes)]
            valid = (part.low.gt(0) & part.preclose.gt(0) & part.volume.gt(0) &
                     part.open.between(part.low, part.high) & part.close.between(part.low, part.high))
            for r in part[valid].itertuples():
                quotes[r.date, r.code] = tuple(round(x * 100) for x in (r.open, r.high, r.low, r.close, r.preclose))
    index = {d: i for i, d in enumerate(days)}
    results = {mode: [] for mode in PATH_RULES}
    paired_days, excluded = set(), Counter()
    fee = lru_cache(maxsize=16384)(decision_auto.fees)
    for when, code in sorted(picks):
        i = index.get(when)
        if i is None or i < 13:
            excluded['缺行情或除权'] += 1
            continue
        if i + 6 >= len(days):
            excluded['观察期未满'] += 1
            continue
        history = [quotes.get((d, code)) for d in days[i-13:i+1]]
        if any(b is None for b in history) or any(b[4] != a[3] for a, b in zip(history, history[1:])):
            excluded['缺行情或除权'] += 1
            continue
        atr = mean(max(b[1], b[4]) - min(b[2], b[4]) for b in history)
        signal_close = prev = history[-1][3]
        future = []
        for d in days[i+1:i+10]:
            b = quotes.get((d, code))
            if b is None or b[4] != prev:
                future.append(None)
                break
            op, _, low, close, pre = b
            future.append((op, low, close, (pre * 110 + 50) // 100, (pre * 90 + 50) // 100))
            prev = close
        if None in future[:6]:
            excluded['缺行情或除权'] += 1
            continue
        sample = {m: _run_path(m, future, signal_close, atr, fee) for m in PATH_RULES}
        if None in sample.values():
            excluded['延卖未结或缺档'] += 1
            continue
        paired_days.add(when)
        for mode, out in sample.items():
            results[mode].append(out)
    rows = []
    base = results['一次建仓']
    for mode, items in results.items():
        n = len(items)
        net = mean(r[0] for r in items) if n else None
        diff = mean(r[0] - ref[0] for r, ref in zip(items, base)) if n else None
        rows.append([mode, PATH_RULES[mode], n, sum(r[2] > 0 for r in items), _pct(net),
                     '—' if diff is None else f'{diff:+.2f}',
                     '—' if not n else f'{sum(r[0] < 0 for r in items) / n:.1%}',
                     _pct(mean(r[1] for r in items) if n else None), _pct(min((r[1] for r in items), default=None))])
    span = f'{latest[0]} 至 {latest[-1]}' if latest else '无信号档案'
    note = (f'{span}，最近最多 20 个有四榜记录的日期，同股同日去重 {len(picks)} 笔，配对 {len(paired_days)} 日。'
            f'观察期未满 {excluded["观察期未满"]} 笔，缺行情或除权 {excluded["缺行情或除权"]} 笔，延卖未结或缺档 {excluded["延卖未结或缺档"]} 笔。'
            '每信号独立 2 万元，股次等权。收盘判定，按次日涨停价预留含费资金定手数，开盘成交。涨停不买，跌停卖单保留至可卖开盘，最迟第 9 日。'
            '除提前退出外，第 6 日统一清仓。未买现金收益为零。ATR14 为截至信号日连续 14 个交易日真实波幅的均值。'
            '回撤按每笔初始现金及逐日收盘权益计算，最差值取所有配对样本中最大跌幅。信号窗口可重叠，各笔不合并为账户。')
    return _table('同一批信号的进出路径', ['路径', '执行条件', '配对股次', '有成交股次', '平均净收益', '较一次建仓（百分点）',
                                 '亏损占比', '平均最大回撤', '最差最大回撤'], rows, note)


def _exit_rows(day):
    folder = paths.DATA / 'position_study'
    cutoff = _read_json(folder / 'registration.json', {}).get('登记日')
    if not cutoff or cutoff > day or not (folder / 'summary.csv').is_file():
        return []
    actions = {'主比较': '+7% 后次日卖半仓 / 整仓持有', 'E1 追踪3天': '3 日追踪 / 固定止损',
               'E1 追踪10天': '10 日追踪 / 固定止损', 'E2 加仓': '半仓起步，+7% 后加仓 / 继续半仓'}
    with (folder / 'summary.csv').open(encoding='utf-8-sig', newline='') as f:
        rows = list(csv.DictReader(f))
    # 汇总没有各笔结算日期。前向推进后旧段尾部也可能使用登记日以后的行情。
    report = folder / '报告.md'
    text = report.read_text(encoding='utf-8') if report.is_file() else ''
    stamp = re.search(rf'登记日 {re.escape(cutoff)}，前向第 (\d+) / 120 个市场日', text)
    if not stamp:
        return []
    forward_days = int(stamp[1])
    if forward_days:
        # 汇总文件写入当日之后可直接使用。报告晚于研究日时不猜最后一笔的实际卖出日。
        last_write = max(report.stat().st_mtime, (folder / 'summary.csv').stat().st_mtime)
        if datetime.fromtimestamp(last_write).date().isoformat() > day:
            return []
    return [[actions[r['比较']], r['时段'], int(r['结算']), _pct(100 * float(r['实验收益'])),
             _pct(100 * float(r['对照收益'])), _pct(100 * float(r['按天平均'])),
             _pct(100 * float(r['去最好百分之五日后按天平均']))] for r in rows
            if r['名单'] == '合并样本' and r['比较'] in actions and int(r['结算'])]


def _fund_run(rows, dividends, parts):
    """月初预定等额预算，按前收盘定手数，按当日收盘和现金核对成交。"""
    cash, qty, buys, blocked, paid, due = CAPITAL, 0, 0, 0, 0, 0
    held, receivables = {}, defaultdict(int)
    events = {ex: (record, pay, amount) for record, ex, pay, amount in dividends}
    peak, worst, scheduled = CAPITAL, 0., 0
    for i, row in enumerate(rows):
        d, price = row[:2]
        prev = rows[max(i - 1, 0)]
        if d in events:
            record, pay, amount = events[d]
            dist = round(held.get(record, 0) * amount * 100)
            due += dist
            if pay:
                receivables[pay] += dist
        for pay in [pay for pay in receivables if pay <= d]:
            cash += receivables[pay]
            due -= receivables.pop(pay)
        if i and scheduled < parts and (scheduled == 0 or d[:7] != prev[0][:7]):
            scheduled += 1
            budget = min(cash, CAPITAL * scheduled // parts - paid)
            lots = int(budget // round(prev[1] * 10000))
            unit = round(price * 10000)  # 每一整手的分数
            reference = prev[1] - (events[d][2] if d in events else 0)
            upper = (round(reference * 1000) * 110 + 50) // 100
            if (len(row) > 4 and row[4] is False) or round(price * 1000) >= upper:
                blocked += 1
            else:
                while lots:
                    gross = lots * unit
                    fee = max(500, round(gross * .0003))
                    if gross + fee <= budget:
                        cash -= gross + fee
                        paid += gross + fee
                        qty += 100 * lots
                        buys += 1
                        break
                    lots -= 1
        held[d] = qty
        value = cash + due + round(qty * price * 100)
        peak = max(peak, value)
        worst = min(worst, value / peak - 1)
    return [buys, blocked, _pct((value / CAPITAL - 1) * 100), _pct(100 * worst)]


def build(data, desk) -> dict:
    day = desk['day']
    quant = _quant_rows(desk.get('study'), day)
    cohorts = _cohorts(data, day)
    trades = _cohort_rows(cohorts, day)
    exits = _exit_rows(day)
    funds = []
    for fund in desk.get('allocation', {}).get('funds', []):
        if fund.get('priceType') != 'raw' or fund.get('dividends') is None:
            continue
        end = min(day, fund.get('dividendEnd', day))
        rows = [r for r in fund['rows'] if r[0] <= end]
        if len(rows) < 2:
            continue
        first, last = rows[0], rows[-1]
        benchmark = None
        if len(first) >= 4 and len(last) >= 4 and first[3] and last[3]:
            benchmark = (last[3] / first[3] - 1) * 100
        for parts, label in ((1, '一次建仓持有'), (6, '分六个月建仓')):
            funds.append([fund['name'], label, first[0] + ' 至 ' + last[0], *_fund_run(rows, fund['dividends'], parts),
                          _pct(benchmark)])
    rules = [['首板短线', '首板收盘后观察', '次日开盘入，持 1 或 3 日开盘出', '追涨遇封板可能无法开仓'],
             ['突破波段', '收盘突破此前 60 日收盘高点', '次日开盘入，持 20 或 40 日开盘出', '震荡行情容易假突破'],
             ['均值回归', '前收跌出 20 日两倍标准差下轨，当日回升至轨内且仍低于均线', '次日开盘入，持 5 或 10 日开盘出', '持续下跌时反弹可能很短']]
    rules.extend([name, entry, f'次日开盘入，持 {h} 日后开盘出', risk] for name, (h, entry, risk) in METHODS.items())
    rules.extend([['个股红利', '观察已公告现金分红及当时价格计算的股息率', '需逐次登记日、除息及派息，完整年度后比较', '缺全市场逐期派息与成分样本，未测'],
                  ['指数与红利 ETF', '首日收盘后计划一次建仓或分六个月建仓', '持有至期末按收盘估值，空仓现金利息按零', '分批建仓初期现金多，上涨时可能落后全收益指数']])
    paired = [f['gap'] for method in desk['study']['methods'] for f in method['folds']
              if f.get('gap') is not None] if quant else []
    title = (f'{len(paired)} 个年度方法对照中，{sum(gap < 0 for gap in paired)} 个低于同日主板'
             if paired else '历史截面有限，分方法核对收益')
    return dict(title=title,
                summary=f'截至 {day}，短线、波段和回归有 {len(quant)} 个逐年记录。行业、公告和基本面按同日可核股票比较，空白表示尚无可核收益。',
                metrics=[['有逐年结果的方法', str(len({r[0] for r in quant}))], ['有配对日的截面方法', str(sum(r[2] > 0 for r in trades))],
                         ['场内基金', str(len(funds) // 2)]],
                tables=[_table('入场、退出和弱点', ['方法', '当日条件', '退出或观察期限', '弱点'], rules, '收盘条件最早下一交易日执行。'),
                        _table('量价方法逐年前推', ['方法', '测试年', '持有日', '结算笔', '买入受阻', '卖出未结', '净收益', '同日主板', '避开重叠后的差'], quant,
                               '已有方法研究。只用以前年度选期限，信号日等权，往返成本 0.3%，涨停不买、跌停最多等三日。此表为单位资金收益，未按整手折算。'),
                        _table('按信号日比较实际可用的截面', ['方法', '有资料日', '配对日', '成交结算', '未买留现金', '未结或缺数', '含费收益', '同日同池含费', '信号资料区间'], trades,
                               '每只独立 2 万元，按整手收佣金万二点五（最低 5 元）、过户费十万分之一、卖出印花税万五。未买现金收益为零，跌停顺延最多三日，缺数、除权和未到期单列。收益按信号日等权。名单对照同日四榜，行业对照当天有原存行业的股票，公告与估值财报对照同日具备对应字段的补查样本。'),
                        _table('分批止盈、止损与加仓', ['实验 / 对照', '时段', '结算笔', '实验收益', '对照收益', '日均差', '去最好 5% 日后'], exits,
                               '已登记的四榜合并实验。每笔独立、2 万元上限、风险额 400 元，100 股整手、T+1、含费。固定止损 7%，追踪止损只上移。收益分母是预算仓位成本，差按信号日等权。形成期与已看过段均属已见历史。'),
                        _path_table(day),
                        _table('指数与红利 ETF 的资金使用', ['基金', '方式', '估值区间', '成交笔', '受阻笔', '含费收益', '最大回撤', '同期全收益指数'], funds,
                               '每组 2 万元，第二日开始按前收盘定手数，100 份整手，佣金万三、最低 5 元，零利息空仓基准为 0%。记录日持仓享分红，到账前不可再投。收盘估算，停牌标记或涨停不买，缺逐笔盘口。期末持有未卖，指数不扣费。')],
                notes=['长期成长、价值和个股红利需要多年披露版本、逐期成分及退市样本，当前短期或基金结果不能外推。',
                       '各表的样本、基准和收益分母不同。历史主板样本有幸存者偏差。未成交、稀少样本和重复信号都会影响比较。'])
