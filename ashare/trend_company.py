"""晚间公司研究。逐批还原当时已见的财报和公告，不读事后复核结论。"""
from __future__ import annotations

import csv
import json
from datetime import date, datetime, time
from math import isfinite
from pathlib import Path
from statistics import median
from urllib.parse import urlsplit

from . import assets, company, decision_feed, lens_fundamentals, quality_archive
from .decision_auto import EVENTS


def _day(value):
    try:
        return date.fromisoformat(value).isoformat()
    except (ValueError, TypeError):
        return ''


def _number(value):
    if isinstance(value, (float, int)) and not isinstance(value, bool) and isfinite(value):
        return value


def _batches(data, cutoff):
    batches = []
    day = cutoff.date().isoformat()
    for path in (data / 'decision').glob('????-??-??.json'):
        if path.stem > day or not _day(path.stem):
            continue
        try:
            feed = json.loads(path.read_text('utf-8-sig'))
        except (OSError, ValueError):
            continue
        if not isinstance(feed, dict) or feed.get('day') != path.stem:
            continue
        at = decision_feed.batch_time(feed.get('updated'))
        # 早期原档有跨日补录。只能从采集结束起引用，不能倒填档名对应的晚上。
        if at and path.stem <= str(at.date()) and at <= cutoff:
            batches.append((at, feed))
    return sorted(batches, key=lambda pair: (pair[0], pair[1]['day']))


def _market(data, day):
    closes, industries = {}, {}
    for name in ('market', 'picks'):
        try:
            with (data / 'daily' / day / f'{name}.csv').open(encoding='utf-8-sig', newline='') as f:
                for row in csv.DictReader(f):
                    code = row.get('code')
                    if name == 'market':
                        if row.get('trade_date') != day:
                            continue
                        try:
                            close = float(row['close'])
                            if isfinite(close) and close > 0 and float(row['volume']) > 0:
                                closes[code] = close
                        except (TypeError, ValueError, KeyError):
                            continue
                    if row.get('industry') not in ('', None, '未知', '未分类', '—'):
                        industries[code] = row['industry']
        except (OSError, csv.Error, UnicodeError):
            continue
    return closes, industries


def _records(feed, key):
    rows = feed.get(key)
    return rows if isinstance(rows, dict) else {}


def _history(code, batches, firm, day, clock):
    reports, articles = {}, []
    coverage = ''
    for at, feed in batches:
        stamp = at.strftime('%Y-%m-%d %H:%M')
        report = _records(feed, 'reports').get(code)
        if isinstance(report, dict) and _number(report.get('profit')) is not None:
            period, published = _day(report.get('period')), _day(report.get('published'))
            if period and period <= published <= feed['day']:
                row = {k: _number(report.get(k)) for k in ('profit', 'yoy', 'core', 'ocf', 'ttm', 'bv')}
                row.update(source=report.get('source') or '决策摘要', published=published)
                previous = reports.get(period)
                if not previous or previous['row'] != row:
                    reports[period] = dict(row=row, seen=f'档案首见 {stamp}')
        news = _records(feed, 'news').get(code)
        if not isinstance(news, dict) or not isinstance(news.get('rows'), list):
            continue
        complete = True
        for item in news['rows']:
            if not isinstance(item, dict):
                complete = False
                continue
            published, title = _day(item.get('day')), item.get('title')
            if not published or published > feed['day'] or not isinstance(title, str) or not title.strip():
                complete = False
                continue
            articles.append((published, title.strip(), item.get('url'), news.get('source') or '公告', f'档案首见 {stamp}'))
        if feed['day'] == day and complete:
            start = _day(feed.get('start'))
            window = f'{start} 至 {day}' if start and start <= day else '本批次'
            coverage = f"{news.get('source') or '决策档案'} {window} 公告清单已查（{stamp}）"
            if not news['rows']:
                coverage += '，该范围内未见公告'

    history = sorted(firm.get('records', []), key=lambda r: (r['published'], r.get('time', '23:59'), r['version']))
    visible, _, statements = lens_fundamentals._snapshot(history, day, clock)
    for item in visible:
        label = item.get('title') or item['period'] + item['type']
        if item.get('stage'):
            label += ' · ' + item['stage']
        seen = f"披露 {item['time']}" if item.get('time') else '披露时刻未核，按日终'
        articles.append((item['published'], label, item.get('url'), item.get('ref', item['type']), seen))
    for period, item in statements.items():
        if period > item['published']:
            continue
        current, prior = item['data'], item.get('prior', {})
        scale = lens_fundamentals.UNITS[firm['unit']]
        row = {k: current[k] * scale if k in current else None for k in ('profit', 'core', 'ocf')}
        if row['profit'] is None:
            continue
        if prior.get('profit', 0) > 0:
            row['yoy'] = (current['profit'] / prior['profit'] - 1) * 100
        if prior.get('core', 0) > 0 and row['core'] is not None:
            row['core_yoy'] = (current['core'] / prior['core'] - 1) * 100
        row.update(source=item['ref'], published=item['published'], operation=item.get('operation'), url=item['url'])
        if period == max(statements):
            base = lens_fundamentals._denominator(statements, visible, day, firm)
            row['bv' if firm['kind'] == '银行' else 'ttm'] = base
        if period not in reports or reports[period]['row']['published'] <= item['published']:
            reports[period] = dict(row=row, seen=item.get('time', '时刻未核，按日终'))
    return reports, articles, coverage


def _events(articles, risks, missing):
    events, urls, titles = [], {}, {}
    for published, title, url, source, seen in articles:
        try:
            parts = urlsplit(url) if isinstance(url, str) else None
        except ValueError:
            parts = None
        if not parts or parts.scheme != 'https' or not parts.hostname:
            url = ''
        key = (published, ''.join(title.split()))
        link = url.split('#')[0].split('?')[0]
        event = urls.get(link) or titles.get(key)
        if not event:
            event = dict(date=published, title=f'{title}（{source}，{seen}）', url=url)
            events.append(event)
        elif not event['url'] and url:
            event['url'] = url
        if link:
            urls[link] = event
        titles[key] = event
    if any(not event['url'] for event in events):
        missing.append('部分公告缺原文链接，仅有标题')
    events.sort(key=lambda event: event['date'], reverse=True)
    for event in events:
        title = event['title'].rsplit('（', 1)[0]
        if any(word in title for word in (*EVENTS, '异常波动', '业绩下修')):
            risks.append(f"{event['date']} 公告标题待核对原文：{title}")
            break
    return events


def _earnings(reports, bank, evidence, risks, missing):
    periods = sorted(reports, reverse=True)
    if not periods:
        missing.append('缺可核财报，盈利和现金兑现未知')
        return '盈利待核', {}
    period = periods[0]
    row = reports[period]['row']
    profit, yoy, core, ocf = (row.get(k) for k in ('profit', 'yoy', 'core', 'ocf'))
    label = row.get('label', '归母净利润')
    headline = f'{period} 累计{label} {profit / 1e8:.3f} 亿元'
    if yoy is not None:
        headline += f'，同比 {yoy:+.1f}%'
    else:
        missing.append('缺可比上年同期利润或正基数')
    evidence.append(f"{headline}（{row['source']}，{row['published']} 披露，{reports[period]['seen']}）")
    if profit <= 0:
        risks.append(f'{label}非正，尚未确认盈利')
    if yoy is not None and yoy < 0:
        risks.append(f'{label}同比下降 {abs(yoy):.1f}%')
    if core is None:
        missing.append('扣非利润未核')
    elif core <= 0:
        risks.append(f'扣非归母 {core / 1e8:.3f} 亿元，扣非后未盈利')
    else:
        evidence.append(f'同期扣非归母 {core / 1e8:.3f} 亿元')
    if row.get('core_yoy') is not None:
        target = risks if row['core_yoy'] < 0 else evidence
        target.append(f"扣非归母同比 {row['core_yoy']:+.1f}%")
    if not bank:
        if ocf is None:
            missing.append('经营现金流未核')
        elif ocf < 0:
            risks.append(f'同期经营净现金流 {ocf / 1e8:.3f} 亿元，回款待核')
        else:
            evidence.append(f'同期经营净现金流 {ocf / 1e8:.3f} 亿元')
    if row.get('operation'):
        evidence.append(row['operation'])
    if len(periods) > 1 and periods[1][:4] == period[:4] and yoy is not None:
        prev = reports[periods[1]]
        earlier = prev['row']
        if earlier.get('yoy') is not None:
            evidence.append(f"{periods[1]} 累计同比 {earlier['yoy']:+.1f}% → 本期 {yoy:+.1f}%"
                            f"（前期 {earlier['source']}，{earlier['published']} 披露，{prev['seen']}）")
            return headline, row
    missing.append('缺年内前一期可比增速，无法核对盈利变化')
    return headline, row


def _valuation(code, bank, close, row, quotes, industries, stamp, evidence, risks, missing):
    key, label, basis = ('pb', '市净率', '每股净资产') if bank else ('pe', '市盈率', '滚动每股收益')
    multiple = quotes.get(code, {}).get(key)
    industry = industries.get(code)
    peers = [q[key] for c, q in quotes.items() if industry and c != code and industries.get(c) == industry
             and q.get(key) is not None and q[key] > 0]
    if multiple is not None:
        text = f'腾讯{label} {multiple:.2f} 倍（{stamp} 采集）'
        if multiple > 0 and peers:
            text += f'，{industry}同源正倍数中位数 {median(peers):.2f} 倍（另 {len(peers)} 家）'
        evidence.append(text)
        if not bank and multiple > 40:
            risks.append(f'腾讯市盈率 {multiple:.2f} 倍，估值对盈利变化敏感')
    if not peers or multiple is None or multiple <= 0:
        missing.append(f'缺当日同业同源正{label}对照')
    base = row.get('bv' if bank else 'ttm')
    if not close or not base or base <= 0:
        missing.append(f'缺当日有效收盘或正{basis}，估值情景未算')
        return
    ratio = close / base
    evidence.append(f'情景演算按当日未复权收盘 {close:.2f} 元 ÷ {basis} {base:.4f} 元，隐含{label} {ratio:.2f} 倍。'
                    f'假设每股基数增长 10%，倍数收缩 20%，对应 {base * 1.1:.4f} × {ratio * .8:.2f} ≈ '
                    f'{close * .88:.2f} 元（-12%，仅作敏感性分析）')


def build(data: Path, asof: str, codes: list[str]) -> dict[str, dict]:
    """按北京时间回放。YYYY-MM-DD 表示日终，带时刻时仅取此前结束的批次。"""
    cutoff = decision_feed.batch_time(asof) or datetime.combine(date.fromisoformat(asof), time.max, decision_feed.BJ)
    day, clock = str(cutoff.date()), cutoff.strftime('%H:%M')
    batches = _batches(data, cutoff)
    firms = json.loads(assets.text('company.json'))
    histories = {code: _history(code, batches, firms.get(code, {}), day, clock) for code in dict.fromkeys(codes)}
    # 长表没有首版历史。截止日只约束行内容，还要等这份快照实际落盘。
    fallback = {code for code, (reports, _, _) in histories.items() if not reports}
    if fallback and day > quality_archive.CUTOFF:
        folder = data / 'research/factor-study'
        quality = {}
        try:
            saved = datetime.fromtimestamp((folder / 'quality/visible.csv.gz').stat().st_mtime, decision_feed.BJ)
            if saved <= cutoff:
                quality = company._archive(folder, quality_archive.CUTOFF, fallback)['rows']
        except (OSError, EOFError, csv.Error, ValueError, KeyError, TypeError):
            pass
        for code, rows in quality.items():
            profits = {p: profit for p, _, profit, *_ in rows}
            for period, published, profit, _, eps, *_ in rows:
                if profit is None:
                    continue
                prior = profits.get(str(int(period[:4]) - 1) + period[4:])
                yoy = (profit / prior - 1) * 100 if prior and prior > 0 else None
                row = dict(profit=profit, label='净利润', yoy=yoy, ttm=eps, published=published, source='BaoStock')
                histories[code][0][period] = dict(row=row, seen=f'快照写入 {saved:%Y-%m-%d %H:%M}，首版未核')

    closes, industries = _market(data, day) if clock >= '15:00' else ({}, {})
    quotes, stamp = {}, ''
    for at, feed in batches:
        if feed['day'] == day and at.hour >= 15:
            stamp = at.strftime('%Y-%m-%d %H:%M')
            quotes = {code: {key: _number(q.get(key)) for key in ('pe', 'pb')}
                      for code, q in _records(feed, 'quotes').items() if isinstance(q, dict)}
    result = {}
    for code, (reports, articles, coverage) in histories.items():
        bank = firms.get(code, {}).get('kind') == '银行' or '银行' in industries.get(code, '')
        evidence, risks, missing = [], [], []
        summary, row = _earnings(reports, bank, evidence, risks, missing)
        events = _events(articles, risks, missing)
        if coverage:
            evidence.append(coverage)
        else:
            missing.append('当日公告清单未核，历史记录不代表完整覆盖')
        if row and not row.get('url'):
            missing.append('仅有财报摘要，财报原文与三表明细未核')
        if reports and (cutoff.date() - date.fromisoformat(max(reports))).days > 185:
            missing.append('最近一期报告期距今超过 185 天，盈利数据可能过时')
        if code not in industries and code not in firms:
            missing.append('当日行业未核，估值仅列通用市盈率口径')
        _valuation(code, bank, closes.get(code), row, quotes, industries, stamp, evidence, risks, missing)
        sector = industries.get(code, '')
        if code == 'sh600031':
            sector = '工程机械'
        clause = next((section for name, section in [('工程机械', '第十条涉及工程机械再制造'),
                       ('汽车零部件', '第十条涉及汽车零部件再制造'), ('家用电器', '第六条支持节能家电换新'),
                       ('银行', '第十八条涉及设备更新信贷与贴息')] if name in sector), None)
        if clause and (day, clock) >= ('2024-03-13', '18:57'):
            events.append(dict(date='2024-03-13', title=f'国务院国发〔2024〕7号 · {clause}（18:57 公开，行业背景）',
                               url='https://www.gov.cn/zhengce/content/202403/content_6939232.htm'))
            missing.append('政策仅说明行业方向，公司适用资格、相关收入占比和订单履约未核')
        else:
            missing.append('政策原文与订单履约未核')
        missing.append('缺事前可追溯预期，超预期程度未知')
        if risks:
            summary += '。首要反证待核：' + risks[0]
        result[code] = dict(summary=summary, evidence=evidence, risks=risks, events=events, missing=missing)
    return result
