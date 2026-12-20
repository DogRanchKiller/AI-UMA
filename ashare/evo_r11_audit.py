"""从原始收盘价、订单和权益调整重建第十一轮账户。"""
import json
from math import ceil
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r11 as m
from .evo_r9_audit import charge


def verify(st,orders,events,ledger,curve,prices):
    go = ledger.set_index('day')
    days = go.index.tolist()
    assert days==curve.index.tolist()
    loc = {d:i for i,d in enumerate(days)}
    n = len(days)
    cash,market,reserved,held,frozen = np.zeros((5,n),dtype=np.int64)
    cash[0] = m.CAP
    slots = set()
    adjustments = events.groupby(['signal','code']).adjustment.sum().to_dict()
    keys = set()
    for x in orders.itertuples():
        assert x.signal<x.day and x.planned_qty%100==0 and x.qty%100==0 and x.qty<=x.planned_qty
        i,t = loc[x.signal],loc[x.day]
        limit_stop = int(x.limit*(10000-x.size_bp)+5000)//10000
        budget = x.planned_qty*x.limit+charge(x.planned_qty*x.limit)
        risk = budget-x.planned_qty*limit_stop+charge(x.planned_qty*limit_stop)
        assert x.budget==budget and x.risk==risk and x.risk<=x.share
        assert x.prior==reserved[i] and x.prior+risk<=x.cap<=x.equity//100 and x.equity==curve.iloc[i]
        frozen[i:t] += budget
        reserved[i:t] += risk
        if not x.qty:
            continue
        key = x.signal,x.code
        assert key not in keys and x.day<x.end and 0<x.entry<=x.limit
        keys.add(key)
        end = loc[x.end]
        assert x.qty==x.planned_qty and x.reserved==x.risk
        reserved[t:end] += risk
        held[t:end] += 1
        buy = charge(x.qty*x.entry)
        sell = charge(x.qty*x.sale)
        assert buy+sell==x.fees and buy==x.buy_fee and sell==x.sell_fee
        assert adjustments[key]==x.credit and x.pnl==x.qty*(x.sale-x.entry)+x.credit-x.fees
        assert x.excess==max(0,-x.pnl-risk)
        cash[t] -= x.qty*x.entry+buy
        cash[end] += x.qty*x.sale-sell
        mark = 0
        for k in range(t,end+1):
            assert (k,x.code) not in slots
            slots.add((k,x.code))
            p = prices.get((days[k],x.code))
            if p is not None:
                if k==t:
                    assert p.isST==0 and (x.entry==round(100*p.open) or
                                          x.key=='C2' and x.entry==x.limit and round(100*p.low)<x.limit)
                if k>t:
                    cash[k] += (mark-round(p.preclose*100))*x.qty
                mark = round(p.close*100)
            if k<end:
                market[k] += x.qty*mark
    assert len(events)==len(slots) and len(keys)==st['n']
    cash = cash.cumsum()
    for col,actual in [('cash',cash),('value',market),('held',held),('frozen',frozen),('reserved',reserved),('equity',cash+market)]:
        np.testing.assert_array_equal(go[col],actual,err_msg=col)
    np.testing.assert_array_equal(curve,cash+market)
    assert (frozen<=cash).all() and market[-1]==0 and cash[-1]==st['end']
    assert (held>=2).sum()==st['multi'] and (held==3).sum()==st['triple']
    assert (orders.pnl< -orders.risk).sum()==st['beyond']
    assert orders.fees.sum()==st['fees'] and orders.pnl.sum()+m.CAP==st['end']
    assert orders.pnl.clip(lower=0).nlargest(ceil(len(keys)/20)).sum()==st['top']
    peak = curve.cummax().clip(lower=m.CAP)
    hit = curve[curve*100<=peak*93]
    assert (hit.index[0] if len(hit) else '')==st['pause']
    if st['pause']:
        assert orders.signal.lt(st['pause']).all()
    assert abs(100*(1-curve/peak).max()-st['drawdown'])<1e-9
    assert abs(100*(market/curve).mean()-st['usage'])<1e-9
    assert abs((100*((curve.iloc[-1]/m.CAP)**(365.2425/(pd.Timestamp(days[-1])-pd.Timestamp(days[0])).days)-1))-st['cagr'])<1e-9


def audit(dest):
    lock = json.loads((dest/'lock.json').read_bytes())
    assert all(m.r.r1.digest(m.r.r2.paths.ROOT/name)==digest for name,digest in lock.items())
    stats = json.loads((dest/'results.json').read_bytes())
    summary,stress,annual,legs = [],[],[],[]
    for label,group in stats.items():
        source = m.r.r6.OLD/'holdout' if label=='旧档' else m.r.r2.history.ROOT
        orders,events,ledger,nav,random = [pd.read_csv(dest/f'{label}{suffix}.csv') for suffix in
                                           ('订单','持仓','资金','权益','随机')]
        codes = [c[:2]+'.'+c[2:] for c in orders.code.unique()]
        bars = pd.read_parquet(source/'daily_bs.parquet',columns=['date','code','close','preclose','open','low','isST'],
                               filters=[('code','in',codes),('tradestatus','==',1),('date','>=',nav.day.iloc[0]),('date','<=',nav.day.iloc[-1])])
        prices = {(x.date,x.code.replace('.','')):x for x in bars.itertuples()}
        assert len(random)==1000 and not random.duplicated(['mode','rep']).any()
        for mode,s in group.items():
            o = orders[orders['mode']==mode]
            days = ledger[ledger['mode']==mode]
            verify(s,o,events[events['mode']==mode],days,nav.set_index('day')[mode],prices)
            done = o[o.qty>0]
            summary.append(dict(label=label,mode=mode,orders=len(o),short=s['counts'].get('单份不足一手',0),
                peak_plan=100*((o.prior+o.risk)/o.equity).max(),max_shock10=days.shock10.max()/100,
                max_shock19=days.shock19.max()/100,mean_bp=done.bp.mean(),avg_cost=done.fees.mean()/100,
                total_excess=done.excess.sum()/100,p_delta=s.get('adjusted',[None,None])[1],
                random_missing=random.loc[random['mode']==mode,'issue'].notna().sum(),failed='、'.join(s.get('failed',[])),
                **{k:v for k,v in s.items() if k not in ('failed','adjusted','annual','stress','counts')}))
            for key,g in done.groupby('key'):
                legs.append(dict(label=label,mode=mode,key=key,n=len(g),wins=g.pnl.gt(0).sum(),pnl=g.pnl.sum()/100,
                                 fee=g.fees.sum()/100,qty=g.qty.mean(),bp=g.bp.mean()))
            for year,g in days.groupby(days.day.str[:4]):
                annual.append(dict(label=label,mode=mode,year=year,net=s['annual'][year],usage=100*(g.value/g.equity).mean(),
                                   trades=done.day.str.startswith(year).sum(),multi=g.held.ge(2).sum()))
            for case,v in s['stress'].items():
                stress.append(dict(label=label,mode=mode,case=case,**{k:w for k,w in v.items() if k!='counts'}))
    for name,rows in [('账户验收',summary),('压力结果',stress),('逐年表现',annual),('信号分组',legs)]:
        pd.DataFrame(rows).to_csv(dest/f'{name}.csv',index=False,encoding='utf-8-sig')
    table = pd.DataFrame(summary)
    print('accounts',len(table),'trades',table.n.sum(),'stress',len(stress),'random gaps',table.random_missing.sum())
    print(table[table.label=='连续'][['mode','n','multi','usage','cagr','net','drawdown','trimmed','pause','beyond','short']].round(3).to_string(index=False))


if __name__=='__main__':
    audit(Path(sys.argv[1]))
