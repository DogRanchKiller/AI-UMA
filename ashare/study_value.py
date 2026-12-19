"""专项 16。北京时间日终的盈利质量、现金流和行业估值回放。"""
import csv
import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from itertools import islice
from math import isclose, isfinite
from statistics import median

import pandas as pd

from . import (assets, board, brief_changes, company, decision_feed, exchange_calendar,
               flow_audit, lens_fundamentals as lens, paths, scout)


FINANCE = {'银行': '息差、不良率、拨备和核心一级资本', '券商': '净资本和自营波动',
           '保险': '偿付能力和承保质量', '其他金融': '业务构成和资本约束'}


def _kind(industry, firm):
    if firm.get('kind') == '银行' or '银行' in industry:
        return '银行'
    if '证券' in industry or '券商' in industry:
        return '券商'
    if '保险' in industry:
        return '保险'
    if '金融' in industry:
        return '其他金融'
    return firm.get('kind') or ('一般企业' if industry else '行业待核')


def _archive(day, codes, sources, gaps):
    folder = paths.DATA / 'research/factor-study'
    path = folder / 'quality/visible.csv.gz'
    try:
        stamp = datetime.fromtimestamp(path.stat().st_mtime, decision_feed.BJ)
        if stamp.date().isoformat() > day:
            gaps.append('BaoStock 财务快照晚于研究日，已排除。')
            return {}
        history = company._archive(folder, day, codes)['rows']
    except (OSError, EOFError, csv.Error, ValueError, TypeError, KeyError):
        gaps.append('BaoStock 历史财务长表缺档或不可读。')
        return {}
    sources.append(f'BaoStock · quality/visible.csv.gz，本机文件时间 {stamp:%Y-%m-%d %H:%M}。')
    gaps.append('历史长表可能含事后重述，不能还原全部首版。现金流和负债比率仅覆盖小样本。')
    result = {}
    for code, rows in history.items():
        periods = {r[0]: r for r in sorted(rows, key=lambda r: r[1])}
        period = max(periods)
        _, published, net, roe, eps, margin, _, revenue, cash_ratio, debt = periods[period]
        prior = periods.get(str(int(period[:4]) - 1) + period[4:])
        growth = lens._ratio(lens._diff(net, prior[2]), prior[2]) if prior else None
        result[code] = dict(period=period, published=published, source='BaoStock', net=net, ttm=eps,
                            grossMargin=margin, revenue=revenue,
                            roe=roe * 100 if roe is not None else None, cashRatio=cash_ratio,
                            debt=debt * 100 if debt is not None else None,
                            yoy=growth * 100 if growth is not None else None)
    return result


def _summary(report, day):
    if not isinstance(report, dict) or report.get('source') not in ('新浪', '东财'):
        return None
    try:
        period, published = (date.fromisoformat(report[k]).isoformat() for k in ('period', 'published'))
    except (ValueError, KeyError, TypeError):
        return None
    if not period < published <= day:
        return None
    values = {k: v for k, v in report.items() if k in ('profit', 'core', 'ocf', 'yoy', 'roe', 'debt', 'ttm', 'bv', 'revenue')
              and type(v) in (float, int) and isfinite(v)}
    if 'profit' in values:
        return dict(values, period=period, published=published, source=report['source'])


def _statement(firm, day):
    history = sorted(firm['records'], key=lambda r: (r['published'], r.get('time', '23:59'), r['version']))
    visible, _, reports = lens._snapshot(history, day)
    if not reports:
        return None
    latest = reports[max(reports)]
    data, prior = latest['data'], latest.get('prior', {})
    unit = lens.UNITS[firm['unit']]
    values = {k: data[k] * unit for k in ('profit', 'core', 'net', 'ocf', 'capex', 'revenue', 'cost', 'received',
                                        'receivable', 'stock') if data.get(k) is not None}
    values['grossMargin'] = lens._ratio(lens._diff(values.get('revenue'), values.get('cost')), values.get('revenue'))
    values['priorMargin'] = lens._ratio(lens._diff(prior.get('revenue'), prior.get('cost')), prior.get('revenue'))
    growth = lens._ratio(lens._diff(data.get('profit'), prior.get('profit')), prior.get('profit'))
    values['bv' if firm['kind'] == '银行' else 'ttm'] = lens._denominator(reports, visible, day, firm)
    versions = [{k: r.get(k) for k in ('period', 'published', 'time', 'version', 'ref', 'url')}
                for r in visible if r['type'] == '财报']
    return dict(values, period=latest['period'], published=latest['published'], source='三表原文', ref=latest.get('ref'),
                version=latest['version'], versions=versions, roe=data.get('roe'),
                yoy=growth * 100 if growth is not None else None,
                accounts=lens._accounts(reports, firm), risks=lens._operating_risk(reports, firm))


def margin_scenario(*, gross_margin, price_cut, unit_cost_change, fulfillment, delay_days,
                    period_days, revenue=None, volume=None, fixed_expense=None):
    """按同口径原销量测算。比例传小数，单位成本上升为正。金额单位跟随收入。

    volume 仅接受与收入同范围的原销量。固定费用须为未计入营业成本的额外支出。
    回款假设均匀赊销，测算这批收入在延期期间的新增占用上限。
    """
    required = (price_cut, unit_cost_change, fulfillment, delay_days, period_days)
    extra = (v for v in (gross_margin, revenue, volume, fixed_expense) if v is not None)
    if (any(type(v) not in (int, float) or not isfinite(v) for v in (*required, *extra))
            or not 0 <= price_cut < 1 or unit_cost_change < -1 or not 0 <= fulfillment <= 1
            or delay_days < 0 or period_days <= 0 or (gross_margin is not None and gross_margin > 1)
            or (revenue is not None and revenue <= 0) or (volume is not None and volume <= 0)
            or (fixed_expense is not None and fixed_expense < 0)):
        raise ValueError('请核对收入、数量、毛利率、降价和履约比例、费用及账期')
    sales = revenue * (1 - price_cut) * fulfillment if revenue is not None else None
    out = dict(grossMargin=gross_margin, priceCut=price_cut, unitCostChange=unit_cost_change,
               fulfillment=fulfillment, delayDays=delay_days, periodDays=period_days, revenue=revenue,
               volume=volume, fixedExpense=fixed_expense, sales=sales,
               delivered=volume * fulfillment if volume is not None else None,
               delayedCash=sales * min(delay_days / period_days, 1) if sales is not None else None,
               grossProfit=None, marginAfter=None, volumeMultiple=None, requiredVolume=None,
               costCutAtSameVolume=None, breakEvenVolume=None)
    if gross_margin is None:
        return out
    # 原单价归一为 1。保原毛利总额与覆盖额外固定费用是两条不同的销量线。
    cost = 1 - gross_margin
    contribution = gross_margin - price_cut - cost * unit_cost_change
    if isclose(gross_margin - price_cut, cost * unit_cost_change, abs_tol=1e-14, rel_tol=1e-14):
        contribution = 0
    out['marginAfter'] = contribution / (1 - price_cut)
    if revenue is not None:
        out['grossProfit'] = revenue * fulfillment * contribution
    if gross_margin > 0:
        if price_cut == 0:
            out['costCutAtSameVolume'] = 0
        elif cost > 0 and (price_cut <= cost or isclose(price_cut, cost, rel_tol=1e-14)):
            out['costCutAtSameVolume'] = min(price_cut / cost, 1)
        if contribution > 0:
            out['volumeMultiple'] = gross_margin / contribution
            if volume is not None:
                out['requiredVolume'] = volume * out['volumeMultiple']
    if fixed_expense is not None and revenue is not None and volume is not None and contribution > 0:
        out['breakEvenVolume'] = fixed_expense / (revenue / volume * contribution)
    return out


def order_scenario(records, day, *, fulfillment, unit_cost_change, delay_days, period_days, fixed_expense=None):
    """单一履约范围的原文摘录。合同及其修订均为该范围的完整条款，框架上限不入账。"""
    cutoff = date.fromisoformat(day)
    visible = {}
    for r in records:
        if r['type'] not in ('合同', '修订') or date.fromisoformat(r['published']) > cutoff:
            continue
        if date.fromisoformat(r['effective']) > cutoff:
            continue
        if not all(r.get(k) for k in ('order', 'subject', 'product', 'term', 'scope', 'ref')):
            raise ValueError('订单号、签约主体、产品、期限、履约范围和出处须可核')
        key = (r['effective'], r['version'])
        if key in visible and visible[key] != r:
            raise ValueError('同一版本条款有冲突')
        visible[key] = r
    if not visible:
        return None
    terms = [visible[k] for k in sorted(visible)]
    initial, latest = terms[0], terms[-1]
    if (initial['type'] != '合同' or any(r['type'] != '修订' for r in terms[1:])
            or any(r[k] != initial[k] for r in terms[1:] for k in ('order', 'subject', 'product', 'term', 'scope'))):
        raise ValueError('原合同或修订范围待核，不能合并')
    price, cost, quantity = initial.get('price'), initial.get('unitCost'), initial.get('volume')
    if any(r.get('volume', quantity) != quantity for r in terms[1:]):
        raise ValueError('修订数量与原合同不一致，需核实降价适用数量')
    if (any(type(v) not in (int, float) or not isfinite(v) or v <= 0
            for v in (price, quantity, latest.get('price'))) or type(cost) not in (int, float)
            or not isfinite(cost) or cost < 0 or latest['price'] > price):
        raise ValueError('须核对原销量、原单位成本和降价前后单价')
    result = margin_scenario(gross_margin=(price - cost) / price, price_cut=(price - latest['price']) / price,
                             unit_cost_change=unit_cost_change, fulfillment=fulfillment, delay_days=delay_days,
                             period_days=period_days, revenue=quantity * price, volume=quantity, fixed_expense=fixed_expense)
    return dict(result, terms=terms)


def _pressure(item, basic):
    r = item['report']
    if item['kind'] in FINANCE or item['kind'] == '行业待核':
        return ''
    margin, source = r.get('grossMargin'), r['source']
    if margin is None and basic and (basic['period'], basic['published']) == (r['period'], r['published']):
        margin, source = basic['grossMargin'], basic['source']
    if margin is not None and margin > 1:
        margin = None
    revenue = r.get('revenue')
    if revenue is not None and revenue <= 0:
        revenue = None
    if margin is None and revenue is None:
        return '毛利率和收入待核，无法试算降价与延期回款。' if item['focus'] else ''
    period = date.fromisoformat(r['period'])
    days = (period - date(period.year, 1, 1)).days + 1
    # 采集口径不同的收入和毛利率仅各自做压力测试，不相乘倒推合同利润。
    inputs = dict(gross_margin=margin, price_cut=.01, period_days=days,
                  revenue=revenue if source == r['source'] and source != 'BaoStock' else None)
    base = margin_scenario(**inputs, unit_cost_change=0, fulfillment=1, delay_days=0)
    stress = margin_scenario(**inputs, unit_cost_change=.01, fulfillment=1, delay_days=0)
    item['pressure'] = dict(marginSource=source if margin is not None else None, price=base, cost=stress)
    text = []
    if margin is not None:
        text.append(f'{source}毛利率 {margin:.4%}')
        if source == '三表原文':
            text.append(f"营业成本 {r['cost']/1e8:.4f} 亿元")
        if r.get('priorMargin') is not None and source == '三表原文':
            text.append(f"毛利率同比 {(margin-r['priorMargin'])*100:+.2f} 个百分点")
        if margin <= 0:
            text.append('原毛利非正，暂停保毛利销量推算')
        else:
            def required(s):
                multiple = s['volumeMultiple']
                return f'需增量 {multiple-1:.2%}' if multiple is not None else '单位毛利非正，增量无法补足'
            text.append(f'假设降价 1%，保原毛利总额，单位成本不变时{required(base)}，单位成本涨 1% 时{required(stress)}')
            saving = base['costCutAtSameVolume']
            text.append(f'销量不变需降本 {saving:.2%}' if saving is not None else '销量不变时降本也无法补足')
    else:
        text.append('毛利率缺失，保毛利销量和单位降本待核')
    if revenue is not None:
        cash = margin_scenario(gross_margin=margin if inputs['revenue'] is not None else None,
                               revenue=revenue, price_cut=.01, unit_cost_change=0, fulfillment=.9,
                               delay_days=1, period_days=days)
        item['pressure']['partial'] = cash
        label = 'BaoStock 主营收入' if r['source'] == 'BaoStock' else r['source'] + '营收'
        text.append(f'按{label} {revenue/1e8:.4f} 亿元、{days} 天均摊，假设降价 1%、履约 90%')
        if cash['grossProfit'] is not None:
            text.append(f"单位成本不变时毛利 {cash['grossProfit']/1e8:.4f} 亿元")
        text.append(f"若全额赊销，晚收 1 天多占用约 {cash['delayedCash']/1e4:,.2f} 万元")
        if r.get('received') is not None:
            text.append(f"实际销售收现 {r['received']/1e8:.3f} 亿元，可能含税与跨期款")
    elif item['focus']:
        text.append('缺同期收入，延期占用待核')
    return '压力试算（订单量价未核）· ' + '，'.join(text) + '。'


def _quality(r, kind):
    label = '净利润' if r['source'] == 'BaoStock' else '归母'
    profit = r.get('net' if label == '净利润' else 'profit')
    text = [f"{r['period']} 累计，{r['published']} 披露，{r['source']}",
            f'{label} {profit / 1e8:.3f} 亿元' if profit is not None else f'{label}未核',
            '同比 ' + lens._fmt(r.get('yoy'), '%'), 'ROE ' + lens._fmt(r.get('roe'), '%')]
    if 'version' in r:
        text.append(f"原文第 {r['version']} 版")
    if 'core' in r:
        text.append(f"扣非 {r['core'] / 1e8:.3f} 亿元")
        r['coreRatio'] = lens._ratio(r['core'], r.get('profit'))
        text.append('扣非占归母 ' + lens._percent(r['coreRatio']))
        if profit is not None and r['core'] <= 0 < profit:
            text.append('归母为正但扣非未盈利，需核非经常性损益')
    if kind in FINANCE or kind == '行业待核':
        r.pop('cashRatio', None)
        if kind == '银行' and 'accounts' in r:
            accounts = dict(r['accounts']['rows'])
            text.extend(k + ' ' + accounts[k] for k in ('净利息收益率', '不良贷款率', '拨备覆盖率', '核心一级资本充足率'))
        elif kind in FINANCE:
            text.append(FINANCE[kind] + '待核')
        return text
    if 'accounts' in r:
        accounts = dict(r['accounts']['rows'])
        text.extend(k + ' ' + accounts[k] for k in ('资产负债率', '应收账款周转天数', '存货周转天数'))
    elif r.get('debt') is not None:
        text.append('资产负债率 ' + lens._fmt(r['debt'], '%'))
    if 'ocf' in r:
        text.append(f"经营净现金 {r['ocf'] / 1e8:.3f} 亿元")
        r['cashRatio'] = lens._ratio(r['ocf'], r.get('net'))
        if profit is not None and profit > 0 and r['ocf'] < 0:
            text.append('盈利但经营净现金为负，需核回款和备货')
        if 'capex' in r:
            r['cashAfterCapex'] = r['ocf'] - r['capex']
            text.append(f"减购建付现 {r['capex'] / 1e8:.3f} 亿元后余 {r['cashAfterCapex'] / 1e8:.3f} 亿元")
    text.append('经营净现金/合并净利 ' + lens._percent(r.get('cashRatio')))
    return text


def _valuation(item, samples, archive):
    key = item['metric']
    code = item['code']
    source = item['multipleSource']
    text = [f"收盘 {item['close']:.2f} 元，{key} {lens._fmt(item['multiple'], '倍')}（{source}）"]
    # 摘要与行情覆盖较窄。若另有同口径全板截面，连同本股一起切换，绝不拼接两个来源的倍数。
    if source != 'BaoStock估算' and len(samples) - int(code in samples) < 3 and code in archive and len(archive) >= 4:
        samples, source = archive, 'BaoStock估算'
        item['base'] = item['close'] / archive[code]
        text.append(f'另按 BaoStock 同期滚动收益比较，本股 PE {archive[code]:.2f} 倍')
    peers = {c: v for c, v in samples.items() if c != code}
    mid = median(peers.values()) if peers else None
    item.update(peerCount=len(peers), peerMedian=mid, peerSource=source)
    if item['focus'] or 'accounts' in item['report']:
        item['peerMultiples'] = peers
    text.append(f'另 {len(peers)} 家同行中位数 {mid:.2f} 倍' if peers else '同口径同行不足')
    base = item['base']
    if base is None or base <= 0:
        return text + ['缺可核正每股基数，未作情景估值']
    if item['multiple'] is not None and item['multiple'] < 0:
        return text + ['行情倍数与每股基数符号冲突，暂停试算']
    # 无充足同行时，只展示相对自身现价的敏感性，避免单个同业决定估值。
    anchor = mid if len(peers) >= 3 else item['close'] / base
    label = '同行中位' if len(peers) >= 3 else '自身收盘隐含'
    prices = [round(base * (1 + growth) * anchor * (1 + change), 2)
              for growth, change in ((-.1, -.2), (0, 0), (.1, .2))]
    item.update(anchor=anchor, anchorSource=label, scenarios=prices)
    basis = '每股净资产' if key == 'PB' else '滚动每股收益'
    text.append(f'{basis} {base:.8g} 元 × {label} {anchor:.8g} 倍，悲观/基准/乐观 '
                + '/'.join(f'{p:.2f}' for p in prices) + ' 元')
    return text


def build(day: str) -> dict:
    gaps, sources, rows, details = [], [], [], {}
    result = dict(day=day, summary=f'{day} 收盘待核，企业估值暂停。', rows=rows, gaps=gaps,
                  sources=sources, byCode=details, coverage={})
    try:
        when = date.fromisoformat(day)
    except (TypeError, ValueError):
        gaps.append('研究日格式无效。')
        return result
    if str(when) != day or not exchange_calendar.is_session(when):
        gaps.append('交易日未核。')
        return result
    close = flow_audit.inspect(day, 0).close
    if not close.quotes_ok or not {'close', 'volume'} <= set(close.rows):
        gaps.append(close.issue or '收盘价或成交量缺档。')
        return result
    market = close.rows.loc[close.rows.index.map(board.is_main)].copy()
    for k in ('close', 'volume'):
        market[k] = pd.to_numeric(market[k], errors='coerce')
        market = market.loc[market[k].between(0, float('inf'), inclusive='neither')].copy()
    if market.empty:
        gaps.append('缺有效的非 ST 主板成交价。')
        return result
    if len(market) < len(close.rows):
        gaps.append(f'收盘档剔除非主板或价量无效 {len(close.rows)-len(market)} 家。')
    sources.append(f'daily/{day}/market.csv，未复权收盘价。北京时间日终回放，含盘后披露。')
    market['sector'] = scout._industries(market, islice(brief_changes._prior_days(day), 60), gaps)
    listed, _ = scout._lists(day, market, gaps)
    feed = decision_feed.read(day, previous_funds=False)
    stamp = decision_feed.batch_time(feed.get('updated'))
    if not stamp or stamp.date() != when or stamp.hour < 15:
        gaps.append('收盘补数缺档、时间未核或跨日，未引用该批财报及行情倍数。')
        feed = {'reports': {}, 'quotes': {}}
    else:
        sources.append(f'decision/{day}.json，{stamp:%H:%M} 补数，腾讯估值及新浪、东财财报摘要。')
    basic = _archive(day, market.index, sources, gaps)
    firms = json.loads(assets.text('company.json'))
    cutoff = str(when - timedelta(days=185))
    samples = defaultdict(dict)
    counts = Counter()
    for q in market.itertuples():
        code = q.Index
        industry = '' if q.sector in ('未知', '未分类', '—') else q.sector
        firm = firms.get(code, {})
        original = _statement(firm, day) if firm else None
        report = _summary(feed['reports'].get(code), day)
        focus = code in listed or code in feed['reports'] or code in feed['quotes']
        counts['focus'] += focus
        counts['summary'] += bool(report)
        counts['original'] += bool(original)
        counts['focusOriginal'] += bool(focus and original)
        # 先选最新报告期，同期优先选原文，避免跨来源拼出现金兑现率。
        r = max(filter(None, (original, report, basic.get(code))), key=lambda x: x['period'], default={})
        kind = _kind(industry, firm if original else {})
        metric = 'PB' if kind in FINANCE else 'PE'
        basis = 'bv' if metric == 'PB' else 'ttm'
        base = r.get(basis) if r.get('period', '') >= cutoff and kind != '行业待核' else None
        quote = feed['quotes'].get(code, {})
        multiple = quote.get(metric.lower()) if isinstance(quote, dict) else None
        if type(multiple) in (int, float) and isfinite(multiple) and multiple != 0:
            source = '腾讯'
        elif base is not None and base > 0:
            multiple, source = q.close / base, r['source'] + '估算'
        else:
            multiple, source = None, '未核'
        group = (industry, metric, source, r.get('period'))
        if industry and base is not None and base > 0 and multiple is not None and multiple > 0:
            samples[group][code] = multiple
            old = basic.get(code, {})
            if (metric == 'PE' and old.get('period') == r['period'] and old['published'] == r['published']
                    and old.get('ttm') is not None and old['ttm'] > 0):
                samples[industry, metric, 'BaoStock估算', r['period']][code] = q.close / old['ttm']
        details[code] = dict(code=code, name=q.name, industry=industry, kind=kind, focus=focus,
                             close=q.close, report=r, base=base, metric=metric, multiple=multiple,
                             multipleSource=source)
        if original and original is not r:
            details[code]['olderStatement'] = original
    for code, item in sorted(details.items(), key=lambda x: ('accounts' not in x[1]['report'], not x[1]['focus'], x[0])):
        r = item['report']
        text = _quality(r, item['kind']) if r else ['财务资料未核']
        if r and r['period'] < cutoff:
            text.append('报告期距今超过 185 天，暂停试算')
        group = (item['industry'], item['metric'], item['multipleSource'], r.get('period'))
        alternate = (item['industry'], item['metric'], 'BaoStock估算', r.get('period'))
        valuation = _valuation(item, samples.get(group, {}), samples.get(alternate, {}))
        counts['profit'] += r.get('profit', r.get('net')) is not None
        counts['cash'] += r.get('cashRatio') is not None
        counts['scenario'] += 'scenarios' in item
        counts['peerScenario'] += item.get('anchorSource') == '同行中位'
        title = f"{item['name']} · {item['industry'] or item['kind']}" + (' · 重点' if item['focus'] else '')
        if 'accounts' not in r:
            title += ' · 缺三表原文'
        detail = '，'.join(text) + '。\n\n' + '，'.join(valuation) + '。'
        if 'scenarios' in item:
            detail += '\n情景试算未验证。悲观与乐观分别按每股基数下调和上调 10%、倍数下调和上调 20% 计算。'
        pressure = _pressure(item, basic.get(code)) if r.get('period', '') >= cutoff else ''
        if pressure:
            detail += '\n\n' + pressure
        if r.get('ref'):
            detail += '\n原文依据 · ' + r['ref']
        case = item.get('pressure', {})
        counts['marginStress'] += case.get('price', {}).get('volumeMultiple') is not None
        counts['costStress'] += case.get('cost', {}).get('volumeMultiple') is not None
        counts['cashStress'] += 'partial' in case
        counts['focusMargin'] += item['focus'] and case.get('price', {}).get('volumeMultiple') is not None
        counts['focusCash'] += item['focus'] and 'partial' in case
        rows.append(dict(code=code, title=title, detail=detail))
    counts['market'] = len(market)
    result['coverage'] = dict(counts)
    result['summary'] = (f"{day} 主板 {len(market)} 家，利润可核 {counts['profit']} 家，现金兑现率可核 {counts['cash']} 家。"
                         f"重点 {counts['focus']} 家中 {counts['focusOriginal']} 家有三表原文，全板原文 {counts['original']} 家。"
                         f"可试算 {counts['scenario']} 家，其中 {counts['peerScenario']} 家使用同行中位数。"
                         f"假设降价 1%，可算保毛利销量增幅 {counts['marginStress']} 家，另加单位成本上涨 1% 后可算 {counts['costStress']} 家。"
                         f"回款压力可算 {counts['cashStress']} 家。重点股中销量增幅、回款占用分别可算 {counts['focusMargin']}、{counts['focusCash']} 家。")
    sources.extend(['ashare/assets/company.json，按披露日与版本重建三表，时刻缺失按日终。',
                    '以同一产品组合、成本随销量同比例变化为假设。原毛利率 m、降价率 d、单位成本涨幅 c，保原毛利总额所需销量倍数为 m ÷ [m − d − (1 − m) × c]，销量不变需降本 d ÷ (1 − m)。',
                    '回款压力按累计收入 × 99% × 90% ÷ 本期自然日数估算全额赊销多等一天的占用。降价、履约率、成本和账期均为敏感性假设。',
                    '三表每股收益用近四季归母净利除以已生效股本，摘要及长表用各自滚动每股收益。银行按普通股每股净资产。',
                    '重点为四榜与当日决策补数并集。同行取同业、同报告期、同来源的正倍数与正每股基数，剔除自身。',
                    '情景价＝每股基数 ×（1＋变动率）× 基准倍数 ×（1＋倍数变动率）。悲观 −10%/−20%，基准均不变，乐观 +10%/+20%。'])
    gaps.extend(['同行少于 3 家只做自身敏感性试算。情景参数是假设，未验证未来收益。',
                 '原订单、签约主体、价格修订范围、交付、账龄及产能待核。框架上限与子公司合同不累加。未据此判断真实销量、盈亏平衡量、净利润或行业价格战。',
                 '无原文时按摘要营收或长表主营收入估回款占用，毛利率可取报告期和披露日均一致的 BaoStock 快照。跨来源不相乘，金融企业不套用。',
                 f"重点股中 {counts['focus']-counts['focusOriginal']} 家缺三表原文。购建付现含维持和扩产，扣减后余额未作企业自由现金流折现。",
                 '摘要缺合并净利时不以归母代算现金兑现率。金融企业用 PB，经营净现金不作工业企业式评价。',
                 '持仓和自选未读取，三表明细限本地原文。'])
    return result
