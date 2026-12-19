"""按收盘日重建候选个股档案。事后复盘单列，不参与当日核查。"""
import csv
import json
from collections import Counter
from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd

from . import (assets, brief_changes, company, decision_feed, exchange_calendar, flow_audit, lens_trend, paths,
               scout, scout_review, trend_company, trend_research)


def _trends(day, stocks, previous, gaps):
    end = date.fromisoformat(day)
    days = [str(d) for i in range(195, -1, -1) if exchange_calendar.is_session(d := end - timedelta(days=i))]
    nxt = exchange_calendar.next_session(end)
    periods = lens_trend._periods(days, dict(week=nxt and nxt.isocalendar()[:2] != end.isocalendar()[:2],
                                            month=nxt and nxt.month != end.month))
    try:
        grid = trend_research._grid(paths.DATA, days, list(stocks))
    except (OSError, EOFError, ValueError, KeyError):
        gaps.append('复权日线缺档或不可读，趋势与平台待核。')
        return {}
    result = {}
    for code, values in grid.items():
        q = stocks[code]
        picture = trend_research.picture(values, days, periods, q['close'])
        if picture['stage'] == '待核':
            result[code] = (picture['summary'], '', [], '补齐日线并核对收盘价后再判平台')
            continue
        close, high, low, volume, adj = values.T
        parts, risks, change = [], [], ''
        old = previous.get(code)
        summary, check = picture['summary'], picture['check']
        if old and old['name'] == q['name'] and old['bar_ok'] and abs(old['close'] - close[-2]) <= .0001:
            prior = old['close'] * adj[-2] / adj[-1]
            change = f'上日收盘 {old["close"]:.2f} 元'
            if adj[-2] != adj[-1]:
                change += f'，换算至本日口径 {prior:.2f} 元'
            change += f'，复权变化 {q["close"]/prior-1:+.2%}'
            # 上日突破依据是此前20日最高价，不能把上日自己的新高算入原平台。
            if len(values) >= 22 and np.isfinite(values[-22:-1]).all():
                level = (high[-22:-2] * adj[-22:-2]).max() / adj[-2]
                if old['close'] > level * (1 + trend_research.EPS):
                    today = level * adj[-2] / adj[-1]
                    change += f'。上日突破平台 {level:.2f} 元'
                    if adj[-2] != adj[-1]:
                        change += f'，本日等值 {today:.2f} 元'
                    threshold = today * (1 - trend_research.EPS)
                    if q['close'] < threshold:
                        risks.insert(0, f'收盘失守上日平台 {today:.2f} 元，上日突破依据失效')
                        check = f'收盘重新站上 {today:.2f} 元后，再核实量能和同源资金'
                    elif low[-1] < threshold:
                        change += '，盘中跌破后收盘收回'
                    else:
                        change += '，收盘守住'
                    if q['close'] >= threshold and picture['stage'] == '突破失败':
                        summary = f"本日盘中突破 {picture['level']:.2f} 元后回落，收盘仍守住上日平台。"
                        risks.append(f"本日突破线 {picture['level']:.2f} 元未守住")
                        check = f"分别核对上日平台 {today:.2f} 元和本日突破线 {picture['level']:.2f} 元"
        else:
            if old:
                change = '上日行情与日线衔接待核，暂不比较收盘价'
            if picture['stage'] in ('回踩守住', '突破失败'):
                summary = '上日收盘未核，原平台状态待核。'
                check = '补齐上日收盘档并核对复权口径后重判'
            else:
                summary = summary.partition(' → ')[2]
        for n in (20, 60):
            if len(values) > n and np.isfinite(values[-n-1:]).all():
                move = close[-1] * adj[-1] / (close[-n-1] * adj[-n-1]) - 1
                parts.append(f'近{n}日 {move:+.2%}')
                if n == 60 and move < 0 and picture['stage'] == '收盘突破':
                    risks.append(f'收盘突破但近60日仍跌 {abs(move):.2%}，中期反转待核')
            else:
                parts.append(f'近{n}日待核')
        if volume[-1] == q['volume']:
            parts.append(f'成交量为前5日均量 {volume[-1] / volume[-6:-1].mean():.2f} 倍')
        else:
            parts.append('日线与收盘成交量不符')
        for label, key in [('周', 'week'), ('月', 'month')]:
            stamp, trend = picture[key]
            parts.append(f'{label}线截至 {stamp} {trend}')
        result[code] = ('，'.join(parts) + '。' + summary, change, risks, check)
    return result


def _list_history(days, stocks, previous, sources, gaps):
    """仅为相邻两日已确认从四榜外转入的个股追溯旧榜。遇到断档即停。"""
    pending = {code for code, q in stocks.items() if q['origin'] not in ('四榜外', '四榜归属待核')
               and code in previous and previous[code]['origin'] == '四榜外'
               and previous[code]['name'] == q['name']}
    history = {}
    oldest = ''
    for day in days:
        if not pending:
            break
        close = flow_audit.inspect(day, 0).close
        if not close.quotes_ok or not {'name', 'close', 'volume'} <= set(close.rows):
            gaps.append(f'{day} 收盘档缺失或待核，四榜追溯到此停止。')
            break
        rows = close.rows.copy()
        fields = ['volume', 'close', 'pct']
        rows[fields] = rows[fields].apply(pd.to_numeric, errors='coerce')
        rows = rows[np.isfinite(rows[fields]).all(axis=1) & rows.volume.gt(0) & rows.close.gt(0)]
        lists, complete = scout._lists(day, rows, [])
        if not complete:
            gaps.append(f'{day} 四榜与涨停池核对不完整，停止向前判断再入。')
            break
        oldest = day
        for code in tuple(pending):
            if code not in rows.index or rows.at[code, 'name'] != stocks[code]['name']:
                pending.remove(code)
            elif code in lists:
                history[code] = (day, '、'.join(sorted(lists[code])))
                pending.remove(code)
            else:
                history[code] = (day, '')
    if oldest:
        sources.append(f'四榜追溯最早至 {oldest}，逐股遇缺报价、名称不符或榜单断档停止。')
    return history


def _change(code, q, old, history, scan, prior, price, feed, previous_feed, risks):
    yesterday = prior.get('day')
    if not old or old['name'] != q['name']:
        return '相邻日待核', f'{yesterday or "上一交易日"} 缺可比个股记录，不判首次、退出或再入'
    before, now = old['origin'], q['origin']
    since, earlier = history.get(code, ('', ''))
    if '四榜归属待核' in (before, now):
        label = '榜单待核'
    elif before == '四榜外' and now != '四榜外':
        label = '退出后再入' if earlier else ('区间首次覆盖' if since else '本日上榜')
    elif before != '四榜外' and now == '四榜外':
        label = '退出四榜'
    elif now != '四榜外':
        label = '连续上榜' if before == now else '榜别变化'
    else:
        label = '四榜外'
    changes = [f'{yesterday} → {scan["day"]}，{before} → {now}']
    if since:
        changes.append(f'上次上榜 {since} {earlier}' if earlier else f'{since} 起连续可核范围内首次上榜')
    if old['groups'] != q['groups']:
        changes.append('初筛记录 ' + ('、'.join(old['groups']) or '未见') + ' → ' + ('、'.join(q['groups']) or '未见'))
    if price:
        changes.append(price)
    if prior['flow_source'] != scan['flow_source']:
        changes.append(f"资金来源 {prior['flow_source']} → {scan['flow_source']}，不跨源判断转向")
    else:
        for key, name in [('net', '全天'), ('pm', '午后')]:
            a, b = old[key], q[key]
            if a is None or b is None:
                changes.append(name + '资金缺可比值')
                continue
            changes.append(f'{name}净额 {a/1e4:+.2f} → {b/1e4:+.2f} 万元')
            if a > 0 > b:
                risks.append(name + '资金由净入转净出')
            elif a < 0 < b:
                changes[-1] += '，由净出转净入'
    old_pe, new_pe = (_quoted_pe(trend_company._records(batch, 'quotes').get(code)) for batch in (previous_feed, feed))
    if old_pe is not None and new_pe is not None:
        changes.append(f'腾讯市盈率 {old_pe:.2f} → {new_pe:.2f} 倍')
    elif old_pe is not None or new_pe is not None:
        changes.append('上日缺腾讯市盈率，不判估值变化' if old_pe is None else '本日缺腾讯市盈率，不沿用旧值')
    reports = []
    for batch in (previous_feed, feed):
        r = trend_company._records(batch, 'reports').get(code)
        if (isinstance(r, dict) and trend_company._number(r.get('profit')) is not None
                and '' < trend_company._day(r.get('period')) <= trend_company._day(r.get('published')) <= batch['day']):
            reports.append(r)
    if len(reports) == 2:
        a, b = reports
        if a['period'] != b['period'] or a.get('source') != b.get('source'):
            changes.append(f"财报期或来源变化 {a['period']} {a.get('source')} → {b['period']} {b.get('source')}，不直接相减")
        elif any(a.get(k) != b.get(k) for k in ('profit', 'core', 'ttm', 'published', 'yoy')):
            risks.append('同报告期摘要发生变化，须核原文、修订日期和每股收益')
            for key, title, scale, unit in [('profit', '归母净利润', 1e4, '万元'), ('core', '扣非归母', 1e4, '万元'),
                                             ('ttm', '滚动每股收益', 1, '元'), ('yoy', '同比', 1, '%')]:
                if a.get(key) == b.get(key):
                    continue
                pair = [trend_company._number(r.get(key)) for r in reports]
                values = ' → '.join('待核' if v is None else f'{v/scale:.6g}' for v in pair)
                changes.append(f"{a['period']} {title} {values} {unit}")
            if a['published'] != b['published']:
                changes.append(f"披露日期 {a['published']} → {b['published']}")
    return label, '。'.join(changes)


def _quality(cutoff, codes, sources, gaps):
    folder = paths.DATA / 'research/factor-study'
    archive = folder / 'quality/visible.csv.gz'
    try:
        saved = datetime.fromtimestamp(archive.stat().st_mtime, decision_feed.BJ)
        if saved > cutoff:
            gaps.append('BaoStock 快照晚于研究日，已排除。')
            return {}, ''
        rows = company._archive(folder, str(cutoff.date()), codes)['rows']
    except (OSError, EOFError, csv.Error, ValueError, KeyError, TypeError):
        gaps.append('BaoStock 财报快照缺失或不可读，无法对照滚动每股收益。')
        return {}, ''
    stamp = f'快照写入 {saved:%Y-%m-%d %H:%M}，首版未核'
    sources.append(f'BaoStock quality/visible.csv.gz，{stamp}')
    return rows, stamp


def _quoted_pe(quote):
    return trend_company._number(quote.get('pe')) if isinstance(quote, dict) else None


def _valuation(close, quote, stamp, row, eps, risks, missing):
    facts, prices = [], []
    pe = _quoted_pe(quote)
    signs = {v > 0 for v in (pe, eps, row.get('ttm')) if v is not None and v != 0}
    if pe is not None:
        facts.append(f'腾讯市盈率 {pe:.2f} 倍（{stamp} 采集）')
        if pe > 0:
            prices.append(round(pe, 2))
        else:
            missing.append('腾讯市盈率非正，不作正倍数比较')
    else:
        missing.append('缺同日收盘后腾讯市盈率')
    for source, base in [('BaoStock', eps), (row.get('source'), row.get('ttm'))]:
        if base is None:
            continue
        if base <= 0:
            facts.append(f'{source} 滚动每股收益 {base:.6f} 元，非正不算市盈率')
            continue
        ratio = round(close / base, 2)
        prices.append(ratio)
        facts.append(f'收盘 {close:.2f} 元 ÷ {source} 滚动每股收益 {base:.6f} 元 = {ratio:.2f} 倍')
        if source == '新浪':
            facts.append('新浪按基本每股收益计算，年报取全年，其他期取上年全年加本期累计减上年同期')
    conflict = len(set(prices)) > 1
    if len(signs) > 1:
        risks.append('估值与盈利口径存在正负分歧，待核股本、报告期及披露版本')
    if conflict:
        risks.append('市盈率口径有差异，须核对每股收益、股本及除权口径，不能据此认定哪项有误')
    elif len(prices) < 2:
        missing.append('缺可比每股收益或报价，无法交叉复算')
    return facts, dict(comparable=len(prices) >= 2, conflicts=conflict, sign_conflicts=len(signs) > 1)


def _business(day, code, close, batches, firm, quality, saved, quotes, stamp):
    reports, articles, coverage = trend_company._history(code, batches, firm, day, '23:59')
    archive = {r[0]: r for r in sorted(quality, key=lambda r: r[1]) if r[2] is not None}
    if archive and max(archive) > max(reports, default=''):
        period = max(archive)
        _, published, profit, *_ = archive[period]
        prior = archive.get(str(int(period[:4]) - 1) + period[4:])
        yoy = (profit / prior[2] - 1) * 100 if prior and prior[2] > 0 else None
        reports[period] = dict(row=dict(profit=profit, label='净利润', yoy=yoy, published=published,
                                        source='BaoStock'), seen=saved)
    facts, risks, missing = [], [], []
    _, row = trend_company._earnings(reports, firm.get('kind') == '银行', facts, risks, missing)
    events = trend_company._events(articles, risks, missing)
    if coverage and not any('公告' in str(s) for _, batch in batches if batch['day'] == day
                            for s in batch.get('failures', [])):
        facts.append(coverage)
    else:
        missing.append('当日公告清单待核')
    if events:
        event = events[0]
        facts.append(f"最近披露 {event['date']} {event['title']} {event['url']}".rstrip())
    if row.get('url'):
        facts.append('财报原文索引 ' + row['url'])
    elif row:
        missing.append('仅有摘要，财报原文、三表和订单兑现未核')
    period = max(reports, default='')
    eps = None
    if period and (date.fromisoformat(day) - date.fromisoformat(period)).days > 185:
        missing.append('报告期超过185天，不复算估值')
        row = {}
    elif period in archive and archive[period][1] == row['published'] < day:
        eps = archive[period][4]
    valuation, checks = _valuation(close, quotes.get(code), stamp, row, eps, risks, missing)
    verify = []
    if checks['sign_conflicts'] or checks['conflicts']:
        verify.append('按同报告期核对股本变动及每股收益，再比较估值')
    if (row.get('yoy') is not None and row['yoy'] < 0) or (row.get('core') is not None and row['core'] <= 0):
        verify.append('下期披露时复查扣非盈亏、归母同比和经营现金流')
    if not row:
        verify.append('取得有效财报原文后重核盈利与估值')
    return facts + valuation, risks, missing, dict(reports=bool(reports), **checks), verify


def build(day: str) -> dict:
    scan = scout.build(day)
    gaps = ['初筛全市场核对，' + gap for gap in scan['gaps']]
    sources = [f'{day} 收盘、午间与四榜存档，按主动选股程序核对主板范围']
    rows = []
    result = dict(summary=f'{day} 缺可核收盘档，未生成个股档案。', rows=rows, gaps=gaps, sources=sources,
                  retrospective=[])
    if not scan.get('universe'):
        return result
    days = brief_changes._prior_days(day)
    yesterday = next(days, None)
    prior = scout.build(yesterday) if yesterday else {}
    previous = prior.get('universe', {})
    if previous:
        sources.append(f'相邻交易日 {yesterday} 与 {day} 收盘、初筛和四榜。首次覆盖仅指连续可核区间。')
    else:
        gaps.append(f'{yesterday or "上一交易日"} 缺可核收盘档，不跨日比较。')
    cutoff = datetime.combine(date.fromisoformat(day), time.max, decision_feed.BJ)
    batches = trend_company._batches(paths.DATA, cutoff)
    feed, previous_feed, stamp = {}, {}, ''
    for at, item in batches:
        if item['day'] == day and at.hour >= 15:
            feed, stamp = item, at.strftime('%Y-%m-%d %H:%M')
        elif previous and item['day'] == yesterday == str(at.date()) and at.hour >= 15:
            previous_feed = item
            sources.append(f'decision/{yesterday}.json，收盘后补数 {at:%Y-%m-%d %H:%M} 北京时间')
    quotes = trend_company._records(feed, 'quotes')
    if stamp:
        sources.append(f'decision/{day}.json，收盘后补数 {stamp} 北京时间')
    else:
        gaps.append('无当日收盘后补数，旧档只用于追溯已披露财报和事件。')
    extra = quotes.keys() | trend_company._records(feed, 'reports').keys()
    stocks = {c: q for c, q in scan['universe'].items() if q['groups'] or c in extra}
    outgoing = {c: q for c, q in previous.items() if q['groups'] and c not in stocks}
    for code, old in outgoing.items():
        current = scan['universe'].get(code)
        if current and current['name'] == old['name']:
            stocks[code] = current
    unmatched = len(outgoing.keys() - stocks.keys())
    if unmatched:
        gaps.append(f'上日候选中 {unmatched} 只本日缺同名可核报价，未计退出。')
    if not stocks:
        result['summary'] = f'{day} 有收盘档，未找到可匹配的候选或补数个股。'
        return result
    sources.extend(['bars.csv.gz，按研究日复权重算，收盘价用未复权口径',
                    '公司披露索引与历次决策补数，截至研究日北京时间日终，程序回放不计入事前 AI 研究'])
    history = _list_history(days, stocks, previous, sources, gaps)
    trends = _trends(day, stocks, previous, gaps)
    quality, saved = _quality(cutoff, stocks, sources, gaps)
    firms = json.loads(assets.text('company.json'))
    coverage = dict(candidates=sum(bool(q['groups']) for q in stocks.values()), reports=0,
                    comparable=0, conflicts=0, sign_conflicts=0, split=0)
    transitions = Counter()
    for code, q in stocks.items():
        facts, risks, missing, checks, verify = _business(
            day, code, q['close'], batches, firms.get(code, {}), quality.get(code, []), saved, quotes, stamp)
        for key, found in checks.items():
            coverage[key] += found
        net, pm = q['net'], q['pm']
        flow = '全天净额待核' if net is None else f"{scan['flow_source']}全天净额 {net/1e4:+.2f} 万元"
        if net is not None and pm is not None:
            coverage['split'] += 1
            flow += f'，上午 {(net-pm)/1e4:+.2f} 万元，午后按同源差额 {pm/1e4:+.2f} 万元'
            if pm < 0 or pm * (net - pm) < 0:
                risks.append('午后净流出' if pm < 0 else '上午净流出，分段方向不同')
        else:
            missing.append('分时资金待核')
        if net is not None and net < 0:
            risks.append('全天资金净流出')
        trend, price, contrary, check = trends.get(code, ('趋势待核', '', [], '补齐日线后核实平台'))
        risks.extend(contrary)
        if net is not None and net * q['pct'] < 0:
            risks.append('价格与全天资金方向相反')
        label, change = _change(code, q, previous.get(code), history, scan, prior, price, feed, previous_feed, risks)
        transitions[label] += 1
        if label in ('退出四榜', '退出后再入'):
            verify.append('重新核对上榜依据和原平台，旧结论不自动延续')
        if net is None or pm is None or net * q['pct'] < 0 or pm * (net - pm) < 0 or (previous and prior['flow_source'] != scan['flow_source']):
            verify.append('待下次同源午间与收盘快照齐全后复核资金方向')
        groups = '、'.join(q['groups']) or ('补数覆盖' if code in extra else '上日候选跟踪')
        title = f"{q['name']} {code[2:]} · {groups} · {label}"
        detail = [f"{day} 收盘 {q['close']:.2f} 元（{q['pct']:+.2f}%）"]
        if risks:
            detail.append('反证与风险　' + '，'.join(risks))
        detail.extend(['相邻日变化　' + change, '重新核实　' + '。'.join([check.rstrip('。'), *verify]),
                       '资金　' + flow, '走势　' + trend])
        if facts:
            detail.append('经营与估值　' + '。'.join(s.rstrip('。') for s in facts))
        if missing:
            detail.append('待核　' + '，'.join(missing))
        rows.append(dict(title=title, code=code, detail='。\n\n'.join(s.rstrip('。') for s in detail) + '。'))
    notes, invalid = scout_review.records(day)
    for note in notes:
        if note['code'] in stocks and note['name'] == stocks[note['code']]['name']:
            result['retrospective'].append({k: note[k] for k in ('code', 'recorded', 'analyst', 'finding', 'counter', 'verify')})
    if invalid:
        gaps.append(f'{invalid} 条事后研究未通过资料或时间核对。')
    if result['retrospective']:
        sources.append(f"scout-reviews/{day} 有 {len(result['retrospective'])} 条事后复盘，按回执时间单列。")
    gaps.append('财报摘要不能证明订单兑现，市盈率差异按两位小数对照，原始分母差异原因待核。')
    result['coverage'] = coverage
    result['transitions'] = dict(transitions)
    movement = '，'.join(f'{label} {count} 只' for label, count in transitions.items())
    result['summary'] = (f"{day} 程序回放 {len(rows)} 只，含初筛候选 {coverage['candidates']} 只，"
                         f"{movement}。"
                         f"可核分时资金 {coverage['split']} 只、有财报记录 {coverage['reports']} 只，"
                         f"正市盈率可比 {coverage['comparable']} 只，其中数值不同 {coverage['conflicts']} 只。"
                         f"另核出正负分歧 {coverage['sign_conflicts']} 只。")
    return result
