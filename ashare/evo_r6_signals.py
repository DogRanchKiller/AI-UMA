"""R6 逐信号配对诊断。每个机会从相同本金出发，不跨机会复利。"""
from datetime import datetime
from math import ceil
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r1 as r1, evo_r2 as r2, evo_r3 as r3, evo_r4 as r4


ROOT = r4.ROOT.parent/'evo-r6'
HORIZONS = (1, 2, 3, 5, 10, 20)
KEYS = tuple(k[:2] for k in r3.KEYS)
CAPITAL = r2.CAPITAL


def fingerprints():
    paths = [Path(__file__), *(Path(m.__file__) for m in (r1, r2, r3, r4, r2.history, r2.patterns)),
             r2.history.ROOT/'daily_bs.parquet', r2.history.ROOT/'meta.csv']
    return {f.name:r1.digest(f) for f in paths}


def features(px, key, i, j):
    c = int(px.close[i,j])
    wide = float(px.breadth[i-4:i+1].mean())
    return dict(limit=(c*dict(A=100,B=101,C=97,D=100,E=101)[key[0]]+50)//100,
                state='强' if wide>=.55 else '弱' if wide<.45 else '震荡',
                above=bool(c>=px.ma5[i,j]), rising=bool(c>=px.preclose[i,j]),
                volume=bool(px.volume[i,j]>=px.volume[i-5:i,j].mean()))


def peers(px, i, j):
    # 当晚在价格与成交额的对数空间找最近三只，不使用次日能否成交筛选。
    pool = np.flatnonzero(px.market[i] & (px.amount[i]>0))
    pool = pool[pool!=j]
    dist = np.log(px.close[i,pool]/px.close[i,j])**2 + np.log(px.amount[i,pool]/px.amount[i,j])**2
    return pool[np.argsort(dist,kind='stable')[:3]]


def opportunities(px, key, i, j, b):
    f = features(px,key,i,j)
    qty,_ = r2.size(CAPITAL,f['limit'],100,10)
    value = qty*f['limit']
    rule = {'D':'A','E':'B'}.get(key[0],key[0])
    n,entry,reason = r1.buy(px,i,i+1,j,rule,value+r1.fee(value,10) if qty else 0)
    for h in HORIZONS:
        row = dict(key=key,signal=px.days[i],code=px.codes[j],day=px.days[i+1],before=CAPITAL,
                   horizon=h,qty=n,entry=entry,reason=reason,**f)
        issue = '缺价' if reason=='缺价' else ''
        if n:
            _,issue = r4.hold(px,i+1,b,j,row,r4.BASE,10,False,None)
            if not issue:
                row['net'] = 100*row['pnl']/(n*entry)
                row['cost'] = 100*row['fees']/(n*entry)
        row['issue'] = issue
        row['intent'] = None if issue else 100*row.get('pnl',0)/CAPITAL
        yield row


def summarize(g):
    rates = g.net.dropna().sort_values()
    n = len(rates)
    return dict(signals=len(g),fills=n,issues=int(g.issue.ne('').sum()),net=rates.mean(),
                gross=(g.net+g.cost).mean(),cost=g.cost.mean(),median=rates.median(),
                win=100*rates.gt(0).mean(),trim=rates.iloc[:n-ceil(n/20)].mean(),
                intent=g.intent.mean(),pairs=g.delta.count(),delta=g.delta.mean())


def diagnose():
    dest = ROOT/'signals'
    dest.mkdir(parents=True)
    r1.save(dest/'run.json',dict(time=datetime.now().astimezone().isoformat(),inputs=fingerprints(),
            keys=KEYS,horizons=HORIZONS,cutoff='2024-01-01',peers=3))
    frames = r2.history.load_bars(r2.history.ROOT)
    px = r1.Panel(*(t[t.date<'2024-01-01'] for t in frames))
    del frames
    orders = r2.schedules(px)
    split = next(i for i,d in enumerate(px.days) if d>='2021')
    rows = []
    for part,a,b in [('早段',0,split),('前段',split,len(px.days))]:
        for key in KEYS:
            for i,(origin,j) in orders[key]:
                if origin<a or i>=b-25:
                    continue
                for rank,k in enumerate([j,*peers(px,i,j)]):
                    for row in opportunities(px,key,i,k,b):
                        rows.append(dict(part=part,origin=px.days[origin],rank=rank,**row))
    table = pd.DataFrame(rows)
    fields = ['part','key','signal','horizon']
    base = table[table['rank']>0].groupby(fields).intent.agg(['count','mean'])
    signals = table[table['rank']==0].join(base,on=fields)
    signals['delta'] = (signals.intent-signals['mean']).where(signals['count']==3)
    stats = []
    for keys,g in signals.groupby(['part','key','horizon']):
        label = dict(zip(['part','key','horizon'],keys))
        stats.append(dict(**label,feature='全部',value='全部',**summarize(g)))
        for col in ('state','above','rising','volume'):
            for v,x in g.groupby(col):
                stats.append(dict(**label,feature=col,value=v,**summarize(x)))
    for name,t in [('逐信号',signals),('匹配对照',table[table['rank']>0]),('买点分组',pd.DataFrame(stats))]:
        t.to_csv(dest/f'{name}.csv',index=False,encoding='utf-8-sig')
    print('信号、匹配行、异常',len(signals)//len(HORIZONS),len(table)-len(signals),table.issue.ne('').sum())


if __name__=='__main__':
    diagnose()
