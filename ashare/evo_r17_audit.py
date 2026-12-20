"""R17 独立按日线核账、复查选股时点、止损和到期。"""
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r17 as r
from .evo_r16_audit import verify, verify_open


def check_order(x,px,loc,case):
    i,t,j = loc[x.signal],loc[x.day],px.index[x.code]
    assert t==i+1+int(case=='买入晚一天')
    assert x.limit==(int(px.close[i,j])*(97 if x.key=='C2' else 101)+50)//100
    assert x.horizon==(10 if x.key=='E1' else 2 if x.key=='N' and 'B' in r.MODES[x.mode] else 3)
    valid = all(not px.halt[k,j] and not px.st[k,j] and px.close[k-1,j]==px.preclose[k,j] for k in range(i+1,t+1))
    op = px.open[t,j]
    valid = valid and op<px.lu[t,j] and (op<=x.limit or x.key=='C2' and px.low[t,j]<x.limit and x.limit>px.ld[t,j])
    qty = x.planned_qty//200*100 if case=='半量成交' else x.planned_qty
    assert x.qty==(qty if valid else 0) and x.entry==(min(op,x.limit) if x.qty else 0)
    if not x.qty:
        return
    end = loc[x.end] if pd.notna(x.end) else len(px.days)
    assert end>t
    trigger = ''
    price = x.entry
    last = price
    for k in range(t,min(end+1,len(px.days))):
        due = k-t>=x.horizon
        if px.halt[k,j]:
            if due and not trigger:
                trigger = '到期停牌'
            continue
        if k>t:
            price = round(price*int(px.preclose[k,j])/last)
        last = int(px.close[k,j])
        stop = (price*(10000-x.bp)+5000)//10000
        op,down = px.open[k,j],px.ld[k,j]
        if trigger:
            if op<=down:
                continue
            reason = trigger
        elif k>t and (op<=stop or px.low[k,j]<stop):
            if case=='止损晚卖' or op<=down:
                trigger = '延迟止损'
                continue
            reason = '止损'
        elif due:
            if last<=down:
                trigger = '到期跌停'
                continue
            reason = '到期收盘'
        else:
            if last<=stop:
                trigger = '收盘止损'
            elif px.st[k,j]:
                trigger = '转ST'
            continue
        assert k==end and x.reason==reason,(x.signal,x.code,k,end,reason,x.reason)
        return
    assert x.reason=='未结' and x.pending==trigger and end==len(px.days)


def audit(dest):
    for f,h in json.loads((dest/'lock.json').read_bytes()).items():
        assert r.base.digest(r.v.r.HOME/f)==h,f
    stats = json.loads((dest/'results.json').read_bytes())
    summary = []
    for source,labels in [(r.study.history.ROOT,r.m.LABELS[:4]),(r.m.r.r6.OLD/'holdout',r.m.LABELS[4:])]:
        px = r.base.Panel(*r.study.history.load_bars(source))
        loc = {day:i for i,day in enumerate(px.days)}
        for label in labels:
            orders,events,ledger,random,nav,signals = [pd.read_csv(dest/f'{label}{n}.csv') for n in
                ('订单','持仓','资金','随机','权益','信号')]
            assert len(random)==1200 and not random.duplicated(['mode','rep']).any() and random.issue.isna().all()
            codes = [c[:2]+'.'+c[2:] for c in orders.code.unique()]
            bars = pd.read_parquet(source/'daily_bs.parquet',columns=['date','code','close','preclose','open','low','isST'],
                filters=[('code','in',codes),('tradestatus','==',1),('date','>=',nav.day.iloc[0]),('date','<=',nav.day.iloc[-1])])
            prices = {(x.date,x.code.replace('.','')):x for x in bars.itertuples()}
            keys = ['mode','case']
            od,ev = orders.groupby(keys),events.groupby(keys)
            original = signals[signals.keep & signals.key.ne('N')]
            by_day = {d:list(g.itertuples()) for d,g in original.groupby('signal')}
            chosen = {a:signals[signals.key.eq('N') & signals['picked_a' if a else 'keep']].set_index('signal').code.to_dict() for a in (False,True)}
            for (name,case),g in ledger.groupby(keys,sort=False):
                g = g.reset_index(drop=True)
                o,e = od.get_group((name,case)),ev.get_group((name,case))
                st = stats[label][name] if case=='常规' else stats[label][name]['stress'][case]
                if st['issue']:
                    assert label=='旧档'
                    verify_open(st,o,e,g,prices,case)
                else:
                    verify(st,o,e,g,prices,case,r.v.v.prev.MAIN)
                assert (g.held+g.waiting<=1).all() and o.prior.eq(0).all() and (g.cash>=g.frozen).all()
                assert (g.equity==g.cash+g.value).all() and np.array_equal(g.peak,g.equity.clip(lower=r.CAP).cummax())
                assert (o.risk<=o.share).all() and (o.share==o.equity//100).all() and o.signal.lt(g.day.iloc[-25]).all()
                assert (o.planned_qty%100==0).all() and (o.qty<=o.planned_qty).all()
                rules = r.MODES[name]
                for x in o.itertuples():
                    check_order(x,px,loc,case)
                    if x.key=='N':
                        assert 'N' in rules and chosen['A' in rules][x.signal]==x.code
                    else:
                        options = by_day[x.signal]
                        assert any(s.code==x.code and s.key==x.key and s.quality==x.quality for s in options)
                        if len(options)==2:
                            trend,low = sorted(options,key=lambda y:y.key!='E1')
                            first = low if low.quality and ('C' in rules or 'D' in rules and not trend.quality) else trend
                            if first.code!=x.code:
                                qty,_,_ = r.m.size(int(x.equity),int(x.share),first.limit,first.distance,30 if case=='三倍滑点' else 10)
                                assert qty==0,(name,x.signal,first.code,qty)
                if case=='常规':
                    np.testing.assert_array_equal(g.equity,nav[name])
                i = (1-g.equity/g.peak).idxmax()
                after = g[(g.index>i)&(g.equity>=g.peak[i])]
                done = o[o.pnl.notna()]
                losses = done[done.end<=g.day[g.streak.idxmax()]].tail(st['streak'])
                assert losses.pnl.lt(0).all() and len(losses)==st['streak']
                summary.append(dict(label=label,mode=name,case=case,orders=len(o),trough=g.day[i],
                    recovery=after.day.iloc[0] if len(after) else '',recovery_days=after.index[0]-i if len(after) else None,
                    losing_pnl=losses.pnl.sum(),peak_plan=100*(o.risk/o.equity).max(),over_1pct=(-100*done.pnl>done.equity).sum(),
                    failed='、'.join(st.get('failed',[])),**{k:y for k,y in st.items() if not isinstance(y,(list,dict))}))
            print(label,'独立复核通过',flush=True)
        del px
    table = pd.DataFrame(summary)
    assert len(table)==300
    r.save_csv(dest,'账户复核',table[table.case=='常规'])
    r.save_csv(dest,'压力复核',table[table.case!='常规'])
    print(table.groupby('case')[['orders','n','over_1pct','beyond']].sum())
    print('未结',table.issue.ne('').sum(),'最大计划风险',table.peak_plan.max())


if __name__=='__main__':
    audit(Path(sys.argv[1]))
