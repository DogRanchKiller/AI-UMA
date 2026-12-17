"""仅用持仓时点可见的成分，按同一股票底仓比较基金替换零息现金。"""
from collections import Counter
from datetime import date
from statistics import covariance

from .exchange_calendar import next_session
from .wealth_assets import compare
from .wealth_book import _value
from .wealth_review import _visible, positive


FUNDS = {'sh510300':'宽基','sh510880':'红利','sh518880':'黄金'}


def _contributions(weights, totals, day):
    if not weights:
        return {}
    common = set.intersection(*(set(totals.get(c,{})) for c in weights))
    dates = sorted(d for d in common if d<=day)[-21:]
    if len(dates)<21 or dates[-1]!=day or any(next_session(date.fromisoformat(a))!=date.fromisoformat(b)
                                            for a,b in zip(dates,dates[1:])):
        return {}
    parts = {c:[w*(totals[c][b]/totals[c][a]-1) for a,b in zip(dates,dates[1:])] for c,w in weights.items()}
    portfolio = list(map(sum,zip(*parts.values())))
    variance = covariance(portfolio,portfolio)
    return {c:covariance(v,portfolio)/variance for c,v in parts.items()} if variance else {}


def lookthrough(state, mark, snapshots, totals):
    equity = state['curve'][-1]['equity']
    if not equity or state['disputes'] or state['risk']=='待重估':
        return None
    at = mark['at']
    direct, indirect, sources = Counter(), Counter(), []
    unknown = 0
    for code,qty in state['positions'].items():
        weight = _value(qty,mark['prices'][code])/equity
        if code not in FUNDS:
            direct[code] += weight
            continue
        versions = _visible(snapshots.get(code,[]),at)
        row = versions.get(max(versions,default=''),{})
        parts = row.get('weights',{})
        if any(not positive(v) and v!=0 for v in parts.values()) or sum(parts.values())>1+1e-10:
            raise ValueError('成分权重无效')
        gap = weight*max(0,1-sum(parts.values()))
        unknown += gap
        sources.append(dict(code=code,day=row.get('day'),visible=row.get('visible'),weight=weight,
                            source=row.get('source','无可见披露'),unknown=gap))
        for name,part in parts.items():
            indirect[name] += weight*part
    weights = direct+indirect
    risk = _contributions(weights,totals,at[:10])
    return dict(at=at,unknown=unknown,funds=sources,names=[
        dict(code=c,direct=direct[c],indirect=indirect[c],weight=w,risk=risk.get(c))
        for c,w in weights.most_common()])


def allocation(market, benchmark, at):
    # 与 R10 同期初金额、相同股票单位、无后续出入金。统一按明确的比较区间截取。
    first = market.get('start','')
    index = {d:v for d,v in benchmark.items() if d>=first}
    days = sorted(index)
    aligned = (len(days)>=61 and (not first or first==days[0]) and all(
        next_session(date.fromisoformat(a))==date.fromisoformat(b) for a,b in zip(days,days[1:])))
    results = []
    for code,name in FUNDS.items():
        series = _visible(market.get('funds',{}).get(code,[]),at)
        rows = {d:r for d,r in series.items() if d>=first}
        end = max(rows,default='')
        r = rows.get(end,{})
        price, nav = r.get('price'),r.get('nav')
        item = dict(code=code,name=name,day=end,price=price,nav=nav,nav_day=r.get('nav_day'),
                    iopv=r.get('iopv'),source=r.get('source'),premium=None,spread=None,lot=None,
                    tracking=None,reason='缺同日市价、净值或全收益基准')
        results.append(item)
        if not end:
            continue
        bid,ask = r.get('bid'),r.get('ask')
        if (r.get('quote_at')==r.get('price_at') and r.get('price_at','')[:10]==end
                and positive(bid) and positive(ask) and bid<=ask and r['price_at']<=r['visible']):
            item['spread'] = 2*(ask-bid)/(ask+bid)
            if r.get('ask_qty',0)>=100:
                item['lot'] = round(ask*100+max(5,ask*100*.00025),2)
        if not (positive(price) and positive(nav) and r.get('nav_day')==end and r.get('source')):
            continue
        item['premium'] = price/nav-1
        if not aligned or end!=days[-1] or end!=at[:10]:
            item['reason'] = '基准不足 61 日、交易日不齐或净值过期'
            continue
        if any(d not in rows or rows[d].get('nav_day')!=d or not rows[d].get('source') or
               rows[d].get('price_at')!=d+'T15:00:00' or rows[d]['visible']<rows[d]['price_at'] or
               rows[d].get('comparable') is not True for d in days):
            item['reason'] = '估值时点错开或分红折算待核'
            continue
        if all(positive(rows[d].get('target')) for d in (days[0],end)) and positive(rows[days[0]].get('nav')):
            item['tracking'] = nav/rows[days[0]]['nav']-r['target']/rows[days[0]]['target']
        stats = compare(index,code[2:],rows)
        item['reason'] = stats['reason']
        if 'normal' in stats:
            item.update(first=days[0],qty=stats['qty'],cost=stats['normal']['fees']+stats['slippage'],
                        cash=stats['cash']['net'],cash_dd=stats['cash']['drawdown'],
                        net=stats['normal']['net'],drawdown=stats['normal']['drawdown'])
    return results
