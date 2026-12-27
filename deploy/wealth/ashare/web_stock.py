"""个股分析：从发现页的同一收盘截面取数，只带行情和公开披露。"""
from collections import defaultdict
from datetime import date, timedelta
import hashlib
import json
import logging
import math
from statistics import median

import pandas as pd

from . import assets, brief, decision_auto, decision_feed, evidence, exchange_calendar, paths, stock_file, themes, web


def disclosure_version(feed):
    # 同一分钟也可能重新补数。只核对实际用于个股披露的原档字段。
    fields = {k: feed.get(k) for k in ('day','updated','reports','quotes','news','start','failures')}
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _disclosures(day, feed):
    # 决策档可能在后一天补跑。批次时间只说明本机何时拿到，不能替代公开时刻。
    stamp = feed.get('updated')
    if feed.get('day') != day:
        return {}, {}, {}, '决策档日期不符'
    if not isinstance(stamp, str) or len(stamp) < 16:
        return {}, {}, {}, '当日补数未核'
    at = decision_feed.batch_time(stamp)
    if not at:
        return {}, {}, {}, '补数时间未核'
    if at.date().isoformat() != day:
        return {}, {}, {}, '非当日补数，已排除'
    return feed['reports'], _events(day, feed), feed.get('quotes', {}), at.strftime('%H:%M')


def _earnings(day, reports, *, quality=None):
    """quality 传入字典时，另填公司页口径的财务质量。"""
    result = {}
    cutoff = str(date.fromisoformat(day) - timedelta(days=185))
    archive = paths.DATA / 'research/factor-study/quality/visible.csv.gz'
    if archive.is_file():
        try:
            # 历史长表可能含后续修订，文件晚于观察日时不能用于当时的估算。
            available = date.fromtimestamp(archive.stat().st_mtime).isoformat() <= day
            fields = ('net_profit', 'roe', 'eps_ttm', 'gross_margin', 'net_margin', 'cfo_to_profit', 'debt_ratio')
            frame = pd.read_csv(archive, usecols=lambda c: c in ('code', 'period', 'published', *fields))
            for key in ('period', 'published'):
                frame[key] = pd.to_datetime(frame[key], format='%Y-%m-%d', errors='coerce').dt.strftime('%Y-%m-%d')
            frame = frame[(frame.period < frame.published) & (frame.published <= day)
                          & frame.period.str.endswith(('-03-31', '-06-30', '-09-30', '-12-31'))].copy()
            for field in fields:
                if field in frame:
                    frame[field] = pd.to_numeric(frame[field], errors='coerce').replace([math.inf, -math.inf], math.nan)
            # 同日披露按日终看。独立保留公司页口径，不能被后面的归母利润覆盖。
            visible = frame.sort_values(['period', 'published']).drop_duplicates(['code', 'period'], keep='last')
            latest = visible.drop_duplicates('code', keep='last')
            latest = latest[latest.period >= cutoff].set_index('code').drop(columns='net_profit')
            if quality is not None:
                quality.update(latest.astype(object).where(latest.notna(), None).to_dict('index'))
            profits = visible.dropna(subset=['net_profit'])
            lookup = profits.set_index(['code', 'period']).net_profit
            for r in profits.sort_values('period').drop_duplicates('code', keep='last').itertuples():
                prior = lookup.get((r.code, str(int(r.period[:4]) - 1) + r.period[4:]))
                yoy = float((r.net_profit / prior - 1) * 100) if prior is not None and prior > 0 else None
                roe = getattr(r, 'roe', None)
                result[r.code] = dict(period=r.period, published=r.published, profit=r.net_profit,
                                      roe=roe * 100 if pd.notna(roe) else None,
                                      yoy=yoy, source='BaoStock 存档', label='净利润')
                eps = getattr(r, 'eps_ttm', None)
                if (available and r.published < day and isinstance(eps, (int, float))
                        and math.isfinite(eps) and eps != 0):
                    result[r.code]['epsTtm'] = eps
        except (OSError, ValueError, KeyError, TypeError):
            logging.getLogger(__name__).exception('个股分析：财报存档未读全')
    for code, r in reports.items():
        other = result.get(code, {})
        try:
            period = date.fromisoformat(r['period'])
            published = date.fromisoformat(r['published'])
        except (KeyError, ValueError, TypeError):
            continue
        if (period < published <= date.fromisoformat(day) and r['period'] >= other.get('period', '')
                and r.get('source') in ('新浪', '东财') and r.get('profit') is not None):
            summary = dict(period=str(period), published=str(published), source=r['source'], label='归母净利润')
            for k in ('profit', 'yoy', 'revenue', 'core', 'ocf', 'roe'):
                v = r.get(k)
                summary[k] = v if isinstance(v, (int, float)) and math.isfinite(v) else None
            if summary['profit'] is None:
                continue
            if other.get('period') == r['period']:
                summary['consolidated'] = dict(profit=other['profit'], published=other['published'])
                if 'epsTtm' in other and other['published'] == r['published']:
                    summary['epsTtm'] = other['epsTtm']
            result[code] = summary
    for r in result.values():
        if r['period'] < cutoff:
            r['stale'] = True
    return result


def _events(day, feed):
    start = str(date.fromisoformat(day) - timedelta(days=6))
    result = {}
    for code, group in feed['news'].items():
        rows = []
        if group.get('source') not in ('巨潮', '东财') or not isinstance(group.get('rows'), list):
            continue
        complete = feed.get('start') == start and not any('公告' in s for s in feed.get('failures', []))
        for row in group['rows']:
            try:
                published = date.fromisoformat(row['day']).isoformat()
            except (KeyError, ValueError, TypeError):
                complete = False
                continue
            if not start <= published <= day or not row.get('title'):
                complete = False
                continue
            title = row['title']
            tags = [label for label, terms in (
                ('异常波动', ('异常波动', '交易异动')), ('解禁', ('解禁', '解除限售', '限售股份上市', '限售股上市')),
                ('业绩', ('业绩', '预亏', '预减')), ('风险提示', (*decision_auto.EVENTS, '停牌', '预减'))
            ) if any(term in title for term in terms)]
            rows.append(dict(day=published, title=title, url=row.get('url', ''), tags=tags))
        result[code] = dict(start=start, source=group['source'], complete=complete,
                            rows=sorted(rows, key=lambda r: r['day'], reverse=True))
    return result


def _segments(flow, source, net):
    if net is None:
        raw, amount = flow.get('net'), flow.get('amount')
        excess = raw is not None and amount is not None and abs(raw) > amount
        return None, None, '净额超过成交额，已剔除' if excess else '收盘资金未核'
    if flow.get('source') != source or flow.get('net') != net:
        return None, None, '分时来源或收盘净额不符'
    am, pm = flow.get('am'), flow.get('pm')
    if flow.get('issue') or am is None or pm is None:
        return None, None, flow.get('issue') or '午间资金未核'
    morning, total = flow.get('amAmount'), flow.get('amount')
    if (morning is None or total is None or abs(am) > morning or abs(pm) > total - morning + .01
            or abs(am + pm - net) > .01):
        return None, None, '分段净额与成交额待核'
    return am, pm, ''


def _themes(days):
    # 仅把股票实际出现的最近一次涨停题材关联到它，不用行业代替题材归属。
    history = []
    latest = {}
    for day in days:
        try:
            stocks, groups = themes._heat_snapshot(date.fromisoformat(day))
        except (OSError, ValueError, KeyError, AttributeError):
            stocks, groups = None, {}
        history.append(groups)
        if stocks is None:
            continue
        for row in stocks.itertuples():
            item = dict(day=day, reason=row.reason, board=row.high_days)
            for key, members in groups.items():
                if row.Index in members:
                    item['key'] = key
                    break
            latest[row.Index] = item
    for item in latest.values():
        if key := item.pop('key', None):
            item.update(name=key[1], group=key[0] or key[1], counts=[themes._heat_count(groups, *key) for groups in history])
    return latest


def build(data, study=None):
    desk = data['desk']
    day = desk['day']
    market = data['market'][day]
    days = desk['bookDates'][-5:]
    frames = [data['market'].get(d, {}) for d in days]
    # 决策页会把 quotes 换为估算混合的 values，重筛还可能并入后来补查的资料。
    # 两者都不能代替同日原档，否则会丢掉腾讯实报估值和原始批次摘要。
    if study and study.get('day', day) != day:
        study = None
    feed = study['feed'] if study else None
    if feed is None or 'values' in feed or study.get('simulation', {}).get('trial'):
        feed = decision_feed.read(day, previous_funds=False)
    reports, events, quotes, updated = _disclosures(day, feed)
    quality = {}
    earnings = _earnings(day, reports, quality=quality)
    concepts = _themes(days)
    flows = study['flows'] if study else evidence.flows(day)
    industries = defaultdict(list)
    for code, q in desk['stocks'].items():
        if q['industry']:
            industries[q['industry']].append((code, q['pct']))
    pool = set(market['zt']) if market['zt'] is not None else None
    groups, ranks = {}, {}
    for name, members in industries.items():
        moves = [v for _, v in members]
        groups[name] = dict(n=len(moves), mid=median(moves), up=sum(v > 0 for v in moves),
                            zt=sum(c in pool for c, _ in members) if pool is not None else None)
        for code, pct in members:
            ranks[code] = 1 + sum(v > pct for v in moves)
    stocks = {}
    coverage = dict(pe=0, listed=0, reported=0, gap=0, estimates=0, gapEstimates=0, hit=0)
    periods = {key: data['horizons'].index(key) + 7 for key in ('week', 'month', 'r5')}
    index = data['dates'].index(day)
    for code, q in desk['stocks'].items():
        quote = {k: q[k] for k in ('name', 'industry', 'close', 'pct', 'ma20', 'ma60', 'atr', 'high20', 'cross',
                                    'r20', 'r60', 'r120', 'r250', 'peer20', 'market20', 'vx')}
        quote.update({key: market['rows'][code][i] for key, i in periods.items()})
        flow = flows.get(code, {})
        nets = [m['rows'][code][5] if m.get('flow') and code in m.get('rows', {}) else None for m in frames]
        am, pm, issue = _segments(flow, market['flow'], nets[-1])
        change = data['changes'].get(day, {}).get(code)
        volume = data['volume'][code][index] if change and code in data['volume'] else None
        if market['sessions'] < 5:
            quote.update(vx=None, r5=None)
        e = earnings.get(code)
        basis = reports[code] if e and e['label'] == '归母净利润' and not e.get('stale') else {}
        valuation = decision_feed.multiples(q['close'], quotes.get(code, {}), basis)
        if e and not e.get('stale') and e.get('epsTtm'):
            valuation['rollingPe'] = round(q['close'] / e['epsTtm'], 2)
        archive = quality.get(code)
        if archive and (archive.get('eps_ttm') or 0) > 0:
            archive['pe'] = q['close'] / archive['eps_ttm']
            coverage['estimates'] += 1
        stocks[code] = dict(quote, change=change, volume=volume, rank=ranks.get(code),
                            lists=market['lists'].get(code, '' if market['complete'] else None),
                            nets=nets, am=am, pm=pm, splitIssue=issue, ft=flow.get('ft'), profile=desk['overhead'].get(code),
                            earnings=e, quality=archive, valuation=valuation, events=events.get(code), theme=concepts.get(code))
        trend, value, reported, has_pe = brief.screens(day, stocks[code])
        stocks[code]['screens'] = trend, value
        coverage['reported'] += int(reported)
        coverage['pe'] += int(has_pe)
        coverage['listed'] += int(has_pe and code in market['lists'])
        coverage['hit'] += int(value is True)
        if reported and e['profit'] > 0 and e['yoy'] > 0 and not has_pe:
            coverage['gap'] += 1
            coverage['gapEstimates'] += int(bool(archive and 'pe' in archive))
    return dict(day=day, days=days, bookDates=desk['bookDates'], stocks=stocks, groups=groups, sources=[m.get('flow') for m in frames],
                coverage=coverage, timeline=stock_file.timeline(day, desk, data['market'], stocks),
                linked=[i > 0 and m.get('previous') == days[i-1] for i, m in enumerate(frames)],
                quote=market['quote'], updated=updated, disclosureVersion=disclosure_version(feed),
                mid=market['width']['mid'], fallback=day != data['dates'][-1], industryFallback=market['fallback'],
                closed=market['closed'],
                market={day: {'periodEnd': market.get('periodEnd')}}, candleDays=data['candleDays'],
                candles={c: data['candles'][c] for c in stocks if c in data['candles']})


LOCAL_RECORD = '<script type="application/json" id="local-shortlist">'


def shared(text):
    before, marker, rest = text.partition(LOCAL_RECORD)
    return before + rest.partition('</script>')[2] if marker else text


def page(data, study=None, *, report=None):
    if report is None:
        report = build(data, study)
    day = report['day']
    # 账本重放只用未复权收盘价。问答和研究输入不需要这段历史。
    desk = data['desk']
    session = exchange_calendar.next_session(date.fromisoformat(day))
    from . import supplement_close
    report = dict(report, bookDates=desk['bookDates'], nextSession=session and session.isoformat(),
                  supplement=supplement_close.build(day,desk['stocks']),
                  prices={c: q.get('rawCents', []) for c, q in desk['stocks'].items()})
    note = ' · 最新快照缺失，已回退' if report['fallback'] else ''
    body = f'''<main class="wrap discover stock-page">
    <header class="top"><div><h1>个股分析</h1><p>{day} 收盘 · 沪深主板 {len(report['stocks']):,} 只{note}</p></div>
    <form role="search" id="stock-search" data-split><input type="search" id="query" aria-label="股票名称或代码"
      placeholder="股票名称或代码" autocomplete="off" required><button type="submit" class="more pri">查询</button></form></header>
    <div id="matches" role="status"></div><noscript>请启用 JavaScript 查询个股。</noscript>
    <div id="analysis" hidden></div>
    <footer class="note">仅含当日有有效成交的沪深主板股票，排除 ST、退市整理和 N/C 新股。行业缺失时使用本机归类。行情随盘后复盘更新。</footer>
    </main><script type="application/json" id="stock-data">{web._json(report)}</script>'''
    body += LOCAL_RECORD + web._json(stock_file.shortlist(day)) + '</script>'
    scripts = ('daily-change', 'journal-core', 'personal-stocks', 'discover-chart', 'stock-compare', 'trade-cost', 'stock-entry', 'stock-account',
               'plan-review', 'stock-file', 'stock')
    script = ('window.desk = {readOnlyJournal:true, bookDates:[], read:(_, fallback)=>fallback};\n'
              + assets.text('journal.js') + '\n;\n' + '\n;\n'.join(assets.text(f'{name}.js') for name in scripts))
    css = assets.text('discover.css') + assets.text('stock.css')
    return web._doc('个股分析 · 沪深主板', web.nav('个股分析') + body, script, css)
