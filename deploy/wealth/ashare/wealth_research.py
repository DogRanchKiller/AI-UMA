"""收盘研究样本。保持旧四榜只读，另列估值分母、缺口和观察轨迹。"""
from collections import Counter, defaultdict
import csv
import json
from datetime import date, timedelta
from decimal import Decimal
from math import isfinite
from xml.etree import ElementTree

from . import board, brief, sources


def coverage(day, market, stocks, reports, observed):
    """按日终行情确定股票池。按日披露的资料下一天才可见。"""
    cutoff = date.fromisoformat(day)
    latest = {}
    for r in reports:
        pub = date.fromisoformat(r['published'])
        if not (r['period'] < r['published'] and cutoff-timedelta(days=365) <= pub < cutoff
                and r.get('observed_on', observed) < day):
            continue
        code = r['code']
        old = latest.get(code)
        if not old or (r['period'],r['published'],r.get('observed_on',observed)) > (
                old['period'],old['published'],old.get('observed_on',observed)):
            latest[code] = r
    rows, excluded = {}, {}
    sectors = defaultdict(Counter)
    for m in market:
        code = m['code']
        if code in rows or code in excluded or m['trade_date'] != day:
            raise ValueError('重复代码或行情日期错误')
        if not board.is_main(code) or not board.tradable_name(m['name']):
            excluded[code] = '非主板或名称不合资格'
            continue
        q = stocks.get(code,{})
        industry = m.get('industry')
        if industry in (None, '', '-'):
            industry = q.get('industry') or '行业待核'
        r = latest.get(code)
        pe = reason = None
        price = float(m['close'] or 'nan')
        if not isfinite(price) or price <= 0 or not float(m['volume'] or 0) > 0:
            reason = '当日无有效成交'
        elif not r:
            reason = '缺可见财报'
        elif r['eps_ttm'] in (None,'') or not isfinite(float(r['eps_ttm'])):
            reason = '缺滚动每股收益'
        elif not float(r['eps_ttm']):
            reason = '滚动每股收益为零'
        else:
            pe = price/float(r['eps_ttm'])
        counters = sectors[industry]
        counters['total'] += 1
        counters[reason or 'covered'] += 1
        if pe is not None and pe < 0:
            counters['negative'] += 1
        rows[code] = dict(industry=industry, pe=pe, reason=reason, period=r['period'] if r else None,
                          published=r['published'] if r else None, eps=r['eps_ttm'] if r else None)
        for field in ('net_profit','cfo_to_profit','debt_ratio','roe'):
            value = r.get(field) if r else None
            if value not in (None,'') and isfinite(float(value)):
                rows[code][field] = float(value)
                counters[field] += 1
            else:
                rows[code][field] = None
    for counts in sectors.values():
        counts['coverage'] = counts['covered']/counts['total']
    return dict(rows=rows, sectors=dict(sectors), excluded=excluded)


def opportunities(day, stocks, picks):
    """探索性条件，只进研究记录。无可比资金或成交量的观察留空。"""
    names = ('行业连板领先','稳步上行','资金活跃横盘','回调资金回流','放量突破')
    groups = {k:{} for k in names}
    leaders = Counter()
    for p in picks:
        if p['list']=='ladder' and p['industry']:
            leaders[p['industry']] = max(leaders[p['industry']],int(p['boards']))
    for p in picks:
        code = p['code']
        if code not in stocks:
            continue
        q = stocks[code]
        flows = q.get('nets') or []
        if p['list']=='ladder' and p['industry'] and int(p['boards'])==leaders[p['industry']]:
            groups[names[0]][code] = [p['industry'],int(p['boards'])]
        if p['list']=='pullback' and len(flows)>=2 and all(x is not None for x in flows[-2:]) and flows[-2]<=0<flows[-1]:
            groups[names[3]][code] = flows[-2:]
        if p['list']=='breakout' and (q.get('vx') or 0)>1:
            groups[names[4]][code] = [q['vx'],q['close']]
    for code, q in stocks.items():
        if brief.screens(day,q)[0] and q.get('r5') is not None and 0<q['r5']<=5:
            groups[names[1]][code] = [q['r5'],q['peer20'],q['ma20'],q['ma60']]
        flows = q.get('nets') or []
        if (q.get('r5') is not None and abs(q['r5'])<=2 and len(flows)==5
                and all(x is not None for x in flows) and sum(x>0 for x in flows)>=4 and sum(flows)>0):
            groups[names[2]][code] = [q['r5'],flows]
    return groups


def review_archive(folder, page, prior):
    """用封存个股页及对应五日的来源复核，缺少收盘页时不沿用旧日资料。"""
    day = folder.name
    stocks, fallback, dates = brief._stocks(day, page)
    summary = json.loads((folder/'summary.json').read_bytes())
    if not stocks or not dates or dates[-1]!=day or dates!=sorted(set(dates)) or summary['day']!=day:
        raise ValueError('个股档案和收盘日期不符')
    labels = []
    for stamp in dates[-5:]:
        path = folder.parent/date.fromisoformat(stamp).isoformat()/'source.txt'
        kind = sources.source_kind(path.read_text(encoding='utf-8-sig').strip()) if path.is_file() else ''
        labels.append(sources.FLOW_NAMES.get(kind))
    with (folder/'picks.csv').open(encoding='utf-8-sig',newline='') as stream:
        picks = list(csv.DictReader(stream))
    return dict(review_close(day,stocks,picks,labels,prior,pool_missing=bool(summary.get('pool_missing'))),
                dates=dates[-5:], industry_fallback=fallback)


def review_close(day, stocks, picks, flow_sources, prior, *, pool_missing=False):
    """同一资金口径才可比较。缺源、缺池和未命中分别记录。"""
    groups = opportunities(day, stocks, picks)
    ladder, trend, active, pullback, breakout = groups
    blocked = {}
    for kind, n in ((active,5),(pullback,2)):
        window = flow_sources[-n:]
        if len(window)!=n or len(set(window))!=1 or window[0] not in ('新浪','东财'):
            blocked[kind] = '资金来源不齐或不同源'
    if pool_missing:
        blocked.update({ladder:'涨停池待核', pullback:'历史涨停池待核'})
    pending = {k:dict.fromkeys(set(prior.get(k,{})) | groups[k].keys(),why) for k,why in blocked.items()}
    for kind in blocked:
        groups[kind] = {}
    for kind, records in prior.items():
        if kind in blocked:
            continue
        for code in records.keys()-groups[kind].keys():
            q = stocks.get(code,{})
            nets = q.get('nets') or []
            need = {active:5, pullback:2}.get(kind)
            if (not q or (need and (len(nets)<need or None in nets[-need:]))
                    or (kind==trend and (q.get('r5') is None or brief.screens(day,q)[0] is None))
                    or (kind==active and q.get('r5') is None) or (kind==breakout and q.get('vx') is None)):
                pending.setdefault(kind,{})[code] = '条件资料不齐'
    history = changes(day, groups, prior, stocks, pending=pending)
    return dict(day=day, history=history, blocked=blocked, sources=flow_sources,
                counts={k:len(v) if k not in blocked else None for k,v in groups.items()})


def changes(day, groups, prior, stocks, *, pending=None):
    result = {}
    for kind, hits in groups.items():
        old = prior.get(kind,{})
        result[kind] = {}
        missing = (pending or {}).get(kind,{})
        for code in sorted(hits.keys() | old.keys() | missing.keys()):
            history = old.get(code,[])
            if history and history[-1]['day']>=day:
                raise ValueError('复核日期必须递增')
            if code in hits:
                previous = next((x['state'] for x in reversed(history) if x['state']!='资料待核'),None)
                state = '继续观察' if previous in ('首见','继续观察','再次出现') else ('再次出现' if previous else '首见')
            elif code not in stocks or code in missing:
                state = '资料待核'
            else:
                state = '条件未再满足'
            result[kind][code] = history+[dict(day=day,state=state,basis=hits.get(code,missing.get(code)))]
    return result


def basket(raw, fund, day, reference_prices):
    """上交所当日申赎篮子。昨收为当日除权参考价，固定替代按清单金额。"""
    doc = ElementTree.fromstring(raw)
    if (doc.tag!='SSEPortfolioCompositionFile' or doc.findtext('FundInstrumentID')!=fund
            or date.fromisoformat(doc.findtext('TradingDay')).isoformat()!=day):
        raise ValueError('申赎清单代码或日期不符')
    nav = Decimal(doc.findtext('NAVperCU'))
    cash = Decimal(doc.findtext('EstimatedCashComponent'))
    rows = {}
    for item in doc.findall('ComponentList/Component'):
        market = {'101':'sh','102':'sz'}[item.findtext('UnderlyingSecurityID')]
        code = market+item.findtext('InstrumentID')
        qty = int(item.findtext('Quantity'))
        flag = item.findtext('SubstitutionFlag')
        if code in rows or qty<0 or flag not in ('0','1','2'):
            raise ValueError('成分重复或替代字段无效')
        fixed = item.findtext('SubstitutionCashAmount')
        price = reference_prices.get(code)
        value = None
        if fixed is not None:
            value = Decimal(fixed)
        elif flag!='2' and price is not None and Decimal(str(price))>0:
            value = Decimal(str(price))*qty
        if value is not None and (not value.is_finite() or value<0):
            raise ValueError('篮子金额无效')
        rows[code] = dict(quantity=qty, flag=flag, source='清单替代金额' if fixed else '当日昨收',
                          amount=str(value) if value is not None else None)
    if not rows or len(rows)!=int(doc.findtext('RecordNumber')) or not nav>0:
        raise ValueError('清单行数或净值无效')
    missing = [c for c,r in rows.items() if r['amount'] is None]
    diff = None if missing else cash+sum(Decimal(r['amount']) for r in rows.values())-nav
    for row in rows.values():
        row['weight'] = float(Decimal(row['amount'])/nav) if diff==0 else None
    return dict(fund=fund, day=day, unit=int(doc.findtext('CreationRedemptionUnit')), cash=str(cash),
                previous_nav=str(nav), components=rows, missing=missing, balanced=diff==0,
                difference=str(diff) if diff is not None else None, scope='申赎清单估算，实际持仓待核')


def follow_exit(day, sessions, closes, benchmark):
    """基准与个股须同日且同口径。按交易日历对齐，缺点不往后找。"""
    start = sessions.index(day)
    result = {}
    for n in (1,3,5,20,60):
        end = sessions[start+n] if start+n<len(sessions) else None
        item = dict(day=end, stock=None, benchmark=None, excess=None)
        if end:
            for key, series in [('stock',closes),('benchmark',benchmark)]:
                if (series.get(day) or 0)>0 and (series.get(end) or 0)>0:
                    item[key] = series[end]/series[day]-1
            if None not in (item['stock'],item['benchmark']):
                item['excess'] = item['stock']-item['benchmark']
        result[n] = item
    return result
