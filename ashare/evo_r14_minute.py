"""灵活单仓分钟覆盖子集。仅使用 R9 已核日，保留原始来源。"""
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r14 as v


TIMES = ('开盘','0935','0940','0945','1000','1430')


def execution(s,op,low,up,down):
    if op>=up:
        return 0
    if op<=s.limit:
        return op
    return s.limit if s.key=='C2' and low<s.limit and s.limit>down else 0


def prices(px,items):
    checked = pd.read_csv(v.AUX/'minute.csv')
    checked = checked[checked.valid].set_index(['signal','code','day']).source.to_dict()
    costs = {k:{} for k in TIMES}
    evidence,files = [],set()
    for s in items:
        if not s.keep:
            continue
        t,j = s.i+1,s.j
        signal,code,day = px.days[s.i],px.codes[j],px.days[t]
        source = checked.get((signal,code,day))
        if not source:
            continue
        if source=='BaoStock':
            path = v.AUX/'raw'/'minute'/f'{code}-{day}.csv'
            table = pd.read_csv(path,dtype={'time':str})
            table = table[table.date==day].copy()
            table['minute'] = table.time.str[8:12]
        else:
            path = v.AUX/'raw'/'annual'/f'{code}-{day[:4]}.parquet'
            table = pd.read_parquet(path,filters=[('trade_date','==',pd.Timestamp(day).date())])
            table['volume'] = table.volume_source.astype(float)*(1 if day>='2026' else 100)
        files.add(path)
        assert table.minute.is_monotonic_increasing and len(table)==(48 if source=='BaoStock' else 241)
        assert round(float(table.open.iloc[0])*100)==px.open[t,j] and round(float(table.low.min())*100)==px.low[t,j]
        eligible = not (px.halt[t,j] or px.st[t,j] or px.preclose[t,j]!=px.close[s.i,j] or px.open[t,j]>=px.lu[t,j])
        for k in TIMES:
            if k=='开盘':
                op,low = int(px.open[t,j]),int(px.low[t,j])
            else:
                future = table[(table.minute>k)&(table.volume.astype(float)>0)]
                op = round(float(future.open.iloc[0])*100) if len(future) else 0
                low = round(float(future.low.min())*100) if len(future) else 0
            price = execution(s,op,low,int(px.lu[t,j]),int(px.ld[t,j])) if eligible and op else 0
            costs[k][s] = price
            evidence.append(dict(signal=signal,day=day,code=code,key=s.key,source=source,time=k,op=op,low=low,
                                 limit=s.limit,price=price,eligible=eligible))
    return costs,evidence,files


def run(dest):
    px = v.base.Panel(*v.study.history.load_bars(v.study.history.ROOT))
    items,_ = v.signals(px,'连续')
    book = v.m.schedule(s for s in items if s.keep)
    costs,evidence,files = prices(px,items)
    fixed = pd.read_csv(dest/'连续订单.csv')
    fixed = fixed[(fixed['mode']==v.BASE)&fixed.case.eq('常规')]
    lookup = {(px.days[s.i],px.codes[s.j],s.key):s for s in items}
    summary,orders,pairs,ledger = [],[],[],[]
    for k,quotes in costs.items():
        st,nav,o,_,g = v.replay(px,book,{},0,len(px.days),v.BASE,minute=quotes,detail=True)
        assert not st['issue'] and sum(x.get('pnl',0) for x in o)+v.CAP==st['end']
        if k=='开盘':
            restricted = v.m.schedule(quotes)
            np.testing.assert_array_equal(nav,v.replay(px,restricted,{},0,len(px.days),v.BASE)[1])
        for x in fixed.to_dict('records'):
            s = lookup[x['signal'],x['code'],x['key']]
            if s not in quotes:
                continue
            price = quotes[s]
            pnl = 0
            if price:
                row = dict(x,rules='',horizon=int(x['horizon']))
                p = dict(row=row,s=s,start=s.i+1)
                v.enter(px,p,s.i+1,'',10,quotes)
                for t in range(s.i+1,len(px.days)):
                    if not v.advance(px,t,p,10,False)[1]:
                        pnl = row['pnl']
                        break
                else:
                    raise ValueError('分时固定买点未结')
            if k=='开盘':
                assert price==x['entry'] and pnl==(x['pnl'] if x['qty'] else 0)
            pairs.append(dict(time=k,signal=x['signal'],code=x['code'],qty=x['planned_qty'],price=price,pnl=pnl))
        orders.extend(dict(x,time=k) for x in o)
        ledger.extend(dict(x,time=k) for x in g)
        summary.append(dict(time=k,coverage=len(quotes),**{key:y for key,y in st.items() if key!='counts'}))
    table = pd.DataFrame(summary)
    agg = pd.DataFrame(pairs).groupby('time').agg(fixed_orders=('pnl','size'),fixed_pnl=('pnl','sum'),fixed_n=('price',lambda x:x.gt(0).sum()))
    table = table.join(agg,on='time')
    for name,data in [('汇总',table),('价格',evidence),('固定',pairs),('订单',orders),('资金',ledger)]:
        pd.DataFrame(data).to_csv(dest/f'分时{name}.csv',index=False,encoding='utf-8-sig')
    v.base.save(dest/'分时来源.json',{str(f.relative_to(v.r.HOME)):v.base.digest(f) for f in [*files,Path(__file__)]})
    print(table[['time','coverage','fixed_orders','fixed_n','fixed_pnl','n','net','cagr','drawdown','streak','pause']].round(4).to_string(index=False))


if __name__=='__main__':
    run(Path(sys.argv[1]))
