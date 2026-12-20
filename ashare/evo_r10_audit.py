"""按流水复核 R10 账户，同时区分新信号、被替代的交易和相同交易的盈亏变化。"""
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r9_audit as previous, evo_r10 as study


def attribute(a,b):
    fields = ['signal','code','key','day','end','reason','qty','pnl']
    t = a[fields].merge(b[fields],on=['signal','code'],how='outer',indicator=True,validate='one_to_one',
                        suffixes=('_base','_new'))
    t['group'] = t['_merge'].map({'left_only':'失去','right_only':'新增','both':'共同'})
    t['delta'] = (t.pnl_new.fillna(0)-t.pnl_base.fillna(0))/100
    return t.drop(columns='_merge')


def verify(s,orders,events,nav,market):
    previous.verify(orders,events,nav,s)
    assert orders.budget.le(orders.equity).all() and orders.plan.lt(orders.day).all()
    assert orders.plan.ge(orders.signal).all()
    assert not events.day.duplicated().any()
    values = (events.equity-events.cash).set_axis(events.day).reindex(nav.index,fill_value=0)
    np.testing.assert_array_equal(values,market)
    assert (values>=0).all() and (values<=nav).all() and s['active']==(values>0).sum()
    assert abs(s['usage']-100*(values/nav).mean())<1e-9
    days = (pd.Timestamp(nav.index[-1])-pd.Timestamp(nav.index[0])).days
    assert abs(s['cagr']-100*((nav.iloc[-1]/study.CAP)**(365.2425/days)-1))<1e-9
    peak = nav.cummax().clip(lower=study.CAP)
    hit = nav[nav*100<=peak*93]
    assert (hit.index[0] if len(hit) else '')==s['pause']
    if len(hit):
        assert orders.plan.lt(s['pause']).all()
    for x in orders.itertuples():
        stop = (x.limit*93+50)//100
        loss = x.planned_qty*(x.limit-stop)+previous.charge(x.planned_qty*x.limit)+previous.charge(x.planned_qty*stop)
        assert loss==x.risk and x.planned_qty%100==0
        if x.swap:
            assert x.plan>x.signal and (orders.end.eq(x.plan)&orders.reason.eq('换股卖出')).any()


def audit(dest):
    for file,digest in json.loads((dest/'lock.json').read_bytes()).items():
        assert study.r.r1.digest(study.r.r2.paths.ROOT/file)==digest,file
    stats = json.loads((dest/'results.json').read_bytes())
    summary,stress,groups,changes,years = [],[],[],[],[]
    for label,result in stats.items():
        orders,events,nav,market,random,solo = [pd.read_csv(dest/f'{label}{n}.csv') for n in
                                               ('订单','持仓','权益','市值','随机','独立试算')]
        base = orders[(orders['mode']==study.BASE)&orders.qty.gt(0)]
        pool = pd.read_csv(dest/f'{label}信号.csv')
        picked = pool[pool.keep]
        assert not picked.duplicated(['signal','key','rank']).any()
        assert not picked[picked.key.isin(['备选','强市','E1'])].duplicated(['signal','code']).any()
        assert len(solo)==picked.key.isin(['备选','强市']).sum()
        assert len(random)==900 and not random.duplicated(['rep','mode']).any()
        for mode,s in result.items():
            o = orders[orders['mode']==mode]
            filled = o[o.qty>0]
            verify(s,o,events[events['mode']==mode],nav.set_index('day')[mode],market.set_index('day')[mode])
            assert len(o.merge(picked,on=['signal','key','rank','code'],validate='1:1'))==len(o)
            for year,g in nav.groupby(nav.day.str[:4]):
                trades = filled[filled.day.str.startswith(year)]
                value = market.loc[g.index,mode]
                years.append(dict(label=label,mode=mode,year=year,n=len(trades),active=(value>0).sum(),
                                  usage=100*(value/g[mode]).mean(),net=s['annual'][year]))
            sample = random[random['mode']==mode]
            summary.append(dict(label=label,mode=mode,orders=len(o),mean_pnl=filled.pnl.mean()/100,
                                random_issue=sample.issue.notna().sum(),p_delta=s.get('adjusted',[None,None])[1],
                                failed='、'.join(s.get('failed',[])),**{k:v for k,v in s.items()
                                if k not in ('stress','annual','failed','adjusted')}))
            for case,v in s['stress'].items():
                stress.append(dict(label=label,mode=mode,case=case,**v))
            for key,g in o.groupby('key'):
                groups.append(dict(label=label,mode=mode,key=key,orders=len(g),n=g.pnl.count(),
                                   wins=g.pnl.gt(0).sum(),pnl=g.pnl.sum()/100,fees=g.fees.sum()/100))
            if mode!=study.BASE:
                change = attribute(base,filled)
                assert abs(change.delta.sum()-(s['end']-result[study.BASE]['end'])/100)<1e-6
                changes.append(change.assign(label=label,mode=mode))
        for key,g in solo.groupby('key'):
            groups.append(dict(label=label,mode='独立试算',key=key,orders=len(g),n=g.pnl.count(),
                               wins=g.pnl.gt(0).sum(),pnl=g.pnl.sum()/100,fees=g.fees.sum()/100))
    for name,frame in [('账户验收',pd.DataFrame(summary)),('执行压力',pd.DataFrame(stress)),('逐年表现',pd.DataFrame(years)),
                       ('买点分组',pd.DataFrame(groups)),('交易差异',pd.concat(changes,ignore_index=True))]:
        frame.to_csv(dest/f'{name}.csv',index=False,encoding='utf-8-sig')
    table = pd.DataFrame(summary)
    print('accounts',len(table),'trades',table.n.sum(),'stress',len(stress),'random gaps',table.random_issue.sum())
    print(table[table.label=='连续'][['mode','n','active','usage','cagr','net','drawdown','trimmed','pause','swaps','swap_fills']].round(3).to_string(index=False))


if __name__=='__main__':
    audit(Path(sys.argv[1]))
