"""R10 盘后信号与历史波动。"""
from dataclasses import dataclass

import numpy as np
import pandas as pd

from . import evo_r9_check as check
from .evo_r7 import r2, OLD


@dataclass(frozen=True)
class Signal:
    i: int
    j: int
    key: str
    limit: int
    keep: bool
    rank: int = 1
    elastic: int = 0


def amplitude(px,i,j):
    if i<19 or not px.market[i-19:i+1,j].all():
        return None
    w = slice(i-19,i+1)
    return float(((px.high[w,j]-px.low[w,j])/px.preclose[w,j]).mean())


def sectors(px):
    dates = {d:i for i,d in enumerate(px.days)}
    symbols = {c[2:]+'.'+c[:2].upper():j for j,c in enumerate(px.codes)}
    result = np.full(px.market.shape,np.nan)
    ratios = np.divide(px.close,px.preclose,out=np.ones(px.market.shape),where=px.market)
    for day,state in check.membership():
        if day not in dates:
            continue
        i = dates[day]+1
        if i<4 or i>=len(px.days):
            continue
        groups = np.full(len(px.codes),-1,dtype=int)
        for level,symbol,group in state:
            if level==1 and symbol in symbols:
                j = symbols[symbol]
                groups[j] = int(group[1:]) if groups[j]==-1 else -2
        groups[~px.market[i-4:i+1].all(axis=0)] = -1
        perf = 100*(ratios[i-4:i+1].prod(axis=0)-1)
        for group in np.unique(groups[groups>=0]):
            same = np.flatnonzero(groups==group)
            if len(same)<11:
                continue
            # 先排序一次，再按排除自身后的两个中间位置取同业中位数。
            idx = same[np.argsort(perf[same])]
            rank = np.arange(len(idx))
            left,right = (len(idx)-2)//2,(len(idx)-1)//2
            median = (perf[idx[left+(rank<=left)]]+perf[idx[right+(rank<=right)]])/2
            result[i,idx] = perf[idx]-median
    return result


def alternates(px):
    ret = np.divide(px.close,px.preclose,out=np.ones(px.market.shape),where=px.market)
    for i in range(59,len(px.days)-1):
        eligible = np.flatnonzero(px.market[i-59:i+1].all(axis=0)&(px.amount[i]>=2e8))
        if not len(eligible):
            continue
        daily = ret[i-59:i+1,eligible]
        prices = np.cumprod(daily,axis=0)
        last,mid = prices[-1],prices[-20:].mean(axis=0)
        mask = ((last>mid)&(mid>prices.mean(axis=0))&(last>=prices[-21]*1.05)&(last<=prices[-21]*1.20))
        pool = eligible[mask]
        if len(pool)<2:
            continue
        ranked = pool[np.argsort(daily[-20:,mask].std(axis=0),kind='stable')]
        t = i+1
        keep = bool(.45<=px.breadth[t-4:t+1].mean()<.55)
        for rank,j in enumerate(ranked[1:5],2):
            close = int(px.close[t,j])
            if px.market[t,j] and px.preclose[t,j]==px.close[i,j] and close>=max(px.preclose[t,j],px.ma5[t,j]):
                yield Signal(t,int(j),'备选',(close*101+50)//100,keep,rank)


def pool(px,label,a,b,extra):
    result = [s for s in extra if s.i-1>=a and s.i<b-25]
    dates = {day:i for i,day in enumerate(px.days)}
    for x in pd.read_csv(OLD/f'{label}决策.csv').itertuples():
        i,j = dates[x.signal],px.index[x.code]
        elastic = x.limit
        if x.strategy=='C2':
            amp = amplitude(px,i,j)
            if amp is not None:
                elastic = int(int(px.close[i,j])*(1-min(.04,max(.015,.75*amp)))+.5)
        elif not x.keep:
            strong = (x.state=='强' and px.close[i-1,j]<px.preclose[i-1,j]
                      and int(px.close[i,j])*100<=int(px.preclose[i,j])*102
                      and px.volume[i,j]<=1.5*px.volume[i-5:i,j].mean())
            if strong:
                result.append(Signal(i,j,'强市',x.limit,True))
        result.append(Signal(i,j,x.strategy,x.limit,x.keep,elastic=elastic))
    return sorted(result,key=lambda s:(s.i,('E1','C2','强市','备选').index(s.key),s.rank))


def random_books(px,items):
    # 先抽 E1，再在其余 E1 中抽强市，防止同一次确认占用两个名额。
    rng = np.random.default_rng(r2.SEED)
    groups = {}
    for s in items:
        groups.setdefault(px.days[s.i][:4],{}).setdefault(s.key,[]).append(s)
    for _ in range(100):
        chosen = []
        for year in groups.values():
            for key in ('E1','C2','备选'):
                g = year.get(key,[])
                n = sum(s.keep for s in g)
                indices = rng.permutation(len(g))
                chosen.extend(g[i] for i in indices[:n])
                if key=='E1':
                    for i in indices[n:n+len(year.get('强市',[]))]:
                        s = g[i]
                        chosen.append(Signal(s.i,s.j,'强市',s.limit,True))
        yield sorted(chosen,key=lambda s:(s.i,('E1','C2','强市','备选').index(s.key),s.rank))
