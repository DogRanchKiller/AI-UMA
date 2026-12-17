"""同一境内股票单位，分别用部分零息现金持有一只场内基金。仅供回顾。"""
from datetime import date
from math import ceil, isfinite
from statistics import fmean

from scripts import release
from . import wealth_gold


UNIVERSE = {'518880':'黄金', '511010':'国债，利率风险', '511380':'可转债，含权益及信用风险',
            '513500':'境外股票，增加权益敞口，汇率与收盘时差未剥离'}


def _periods(days, cash, held, annual):
    def risk(values):
        high = values[0]
        worst = 0
        for v in values:
            high = max(high,v)
            worst = max(worst,1-v/high)
        return dict(net=values[-1]/values[0]-1,drawdown=worst)

    # 上年末作为本年起点，首年从扣费前算起。增量按元相加，避免两个组合分母漂移。
    years = {}
    start = 0
    for i,day in enumerate(days):
        if i+1<len(days) and days[i+1][:4]==day[:4]:
            continue
        year = day[:4]
        years[year] = dict(cash=risk(cash[start:i+2]),held=risk(held[start:i+2]),
                           correlation=annual.get(year,{}).get('stock_gold'))
        start = i+1
    groups = {'上涨':[], '下跌':[], '持平':[]}
    changes = []
    for i in range(2,len(cash)):
        stock = cash[i]-cash[i-1]
        extra = held[i]-held[i-1]-stock
        changes.append(extra)
        groups['上涨' if stock>0 else '下跌' if stock<0 else '持平'].append(extra)
    count = ceil(len(changes)*.05)
    blocks = []
    for i in range(60,len(days),60):
        a,b = i-59,i+1
        base = cash[b]/cash[a]-1
        blocks.append(dict(start=days[i-60],end=days[i],cash=base,excess=held[b]/held[a]-1-base))
    return dict(years=years,entry_cost=cash[1]-held[1],
                market={k:dict(days=len(v),increment=sum(v)) for k,v in groups.items()},
                removed=count,trimmed_increment=held[1]-cash[1]+sum(sorted(changes)[:-count]),
                blocks=blocks,mean_excess=fmean(r['excess'] for r in blocks),remaining=(len(days)-1)%60)


def compare(index, code, rows):
    """rows 为按交易日对应的市价、成交份额、事后净值与权益可比标志。"""
    days = sorted(index)
    if len(days)<61 or any(date.fromisoformat(d).isoformat()!=d or not isfinite(index[d]) or index[d]<=0 for d in days):
        raise ValueError('全收益基准不足或无效')
    gaps = {'市价或成交量':[], '净值':[], '分红拆分待核':[]}
    market, nav = {}, {}
    for day in days:
        r = rows.get(day,{})
        price, volume, unit = r.get('price'),r.get('volume'),r.get('nav')
        if not (type(price) in (float,int) and isfinite(price) and price>.001 and type(volume) is int and volume>0):
            gaps['市价或成交量'].append(day)
        else:
            market[day] = price
        if type(unit) not in (float,int) or not isfinite(unit) or unit<=0:
            gaps['净值'].append(day)
        else:
            nav[day] = unit
        if r.get('comparable') is not True:
            gaps['分红拆分待核'].append(day)
    first,last = days[0],days[-1]
    label = {'510300':'沪深300宽基，增加权益敞口','510880':'上证红利，增加权益敞口'}.get(code) or UNIVERSE[code]
    result = dict(asset=label,first=first,last=last,days=len(days),gaps=gaps,
                  status='仅观察',approved=False,forward=0,defensive=None)
    if first not in market:
        return dict(result,reason='无期初成交依据')
    minimum = round((market[first]+.001)*100+5,2)
    result['one_lot'] = minimum
    if minimum>4000:
        return dict(result,reason='预算不足一手，保留现金',qty=0,debit=0)
    if any(gaps.values()):
        return dict(result,reason='区间不齐或权益未核，保留原始缺口')
    stats = wealth_gold.compare(index,market,nav)
    qty = stats['qty']
    if min(rows[d]['volume'] for d in (first,last))<qty:
        return dict(result,reason='端点全天成交量不足，无法按预设份额比较')
    result.update(qty=qty,debit=stats['debit'],net_sale=stats['net_sale'],premium=stats['premium'],
                  cash=stats['cash'],slippage=round(.002*qty,2),double_fits=stats['debit']+5<=4000)
    cash = [20000]+[8000+12000*index[d]/index[first] for d in days]
    held = [20000]+[v-stats['debit']+qty*market[d] for d,v in zip(days,cash[1:])]
    held[-1] = cash[-1]-stats['debit']+stats['net_sale']
    result['periods'] = _periods(days,cash,held,stats['annual'])
    result['normal'],result['double'] = stats['gold'],stats['double']
    result['defensive'] = result['double_fits'] and all(
        r['drawdown_improvement']>0 and r['worst60']['net']>=stats['cash']['worst60']['net']
        for r in (stats['gold'],stats['double']))
    result['reason'] = '回顾达到数值条件，仍缺前向及实际成交' if result['defensive'] else '未满足双档防守条件'
    return result


def study(folder, pack):
    data = release.read(pack)
    if pack.stem!=release.key(data) or data['benchmark']!='H00300' or set(data['assets'])!=set(UNIVERSE):
        raise ValueError('多资产资料摘要、基准或品种不符')
    periods = {}
    for start,first,count in [('2021','2021-01-04',1440),('2023','2023-01-03',955)]:
        index = {d:v for d,v in data['index'].items() if start<=d<='2026-12-11'}
        if len(index)!=count or min(index)!=first or max(index)!='2026-12-11':
            raise ValueError('已核基准日期或分母不符')
        periods[start] = {code:compare(index,code,data['assets'][code]) for code in UNIVERSE}
    report = dict(version='R10-v1',source=pack.stem,periods=periods,
                  scope='2万元含1.2万元同单位境内股票，现金零息，单项替换上限4000元。双边各滑一厘、万2.5最低5元。'
                        '按预设端点持有，人民币计价。缺同档盘口、本人费率和独立前向，禁止据此启用。')
    source = folder/'sealed'/'assets'/(pack.stem+'.json')
    source.parent.mkdir(parents=True,exist_ok=True)
    if not source.exists():
        release.write(source,data)
    elif source!=pack and release.key(release.read(source))!=pack.stem:
        raise ValueError('已封存的多资产资料摘要不符')
    store = folder/'reports'/'assets'
    store.mkdir(parents=True,exist_ok=True)
    dest = store/(release.key(report)+'.json')
    if not dest.exists():
        release.write(dest,report)
    elif release.key(release.read(dest))!=dest.stem:
        raise ValueError('多资产报告摘要不符')
    return dict(file=dest.relative_to(folder).as_posix(),status='仅观察',
                reasons={k:{c:r['reason'] for c,r in v.items()} for k,v in periods.items()})
