"""R8 分离破线当日特征和后五日观察结果。"""
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r7 as r

ROOT = r.ROOT.parent/'evo-r8'
OLD = r.ROOT/'20261220-162445-134658'
SPEC = r.SPEC.parent/'第八轮回调识别R8.md'


def snapshot(px,i,j):
    if i<19 or not px.market[i-19:i+1,j].all():
        return None
    c = int(px.close[i,j])
    daily = px.close[i-19:i+1,j]/px.preclose[i-19:i+1,j]
    prices = c/np.cumprod(np.r_[1.,daily[:0:-1]])
    market = []
    for t in range(i-4,i+1):
        mask = px.market[t]
        market.append(np.mean(px.close[t,mask]/px.preclose[t,mask]))
    return dict(below20=bool(c<prices.mean()),newlow=bool(c<prices[1:11].min()),
                heavy=bool(px.volume[i,j]>=1.5*px.volume[i-5:i,j].mean() and daily[-1]<1),
                weak=bool(px.breadth[i-4:i+1].mean()<.45),
                relative=float(100*(daily[-5:].prod()-np.prod(market))),
                ma20=float(prices.mean()),prior_low=float(prices[1:11].min()))


def outcome(px,i,j,b):
    window = slice(i+1,i+6)
    if i+5>=b or not px.market[window,j].all():
        return '不可核',None
    ratio = (px.close[window,j]/px.preclose[window,j]).prod()
    label = ('走弱' if ratio<=.97+1e-12 else '修复' if ratio>=1-1e-12 and
             px.close[i+5,j]>=px.ma5[i+5,j] else '待定')
    return label,float(100*(ratio-1))


def events(px,label):
    t = pd.read_csv(OLD/f'{label}订单.csv')
    dates = {d:i for i,d in enumerate(px.days)}
    end = dates[pd.read_csv(OLD/f'{label}权益.csv').day.iloc[-1]]+1
    for x in t[(t['mode']=='原组合')&(t.key=='E1')&t.sale.gt(0)].itertuples():
        start,j = dates[x.day],px.index[x.code]
        below = 0
        for i in range(start,min(dates[x.end],start+10)):
            if px.halt[i,j]:
                continue
            if px.st[i,j] or (i==dates[x.end]-1 and x.reason=='收盘止损'):
                break
            below = below+1 if px.close[i,j]<px.ma5[i,j] else 0
            if below==2:
                f = snapshot(px,i,j)
                result,ret = outcome(px,i,j,end)
                yield dict(part=label,signal=x.signal,code=x.code,day=x.day,event=px.days[i],
                           age=i-start,available=f is not None,result=result,forward=ret,**(f or {}))
                break


if __name__=='__main__':
    ROOT.mkdir()
    r.r1.save(ROOT/'diagnosis.json',dict(time=datetime.now().astimezone().isoformat(),spec=r.r1.digest(SPEC),
              code=r.r1.digest(Path(__file__)),old=r.r1.digest(OLD/'results.json')))
    frames = r.r2.history.load_bars(r.r2.history.ROOT)
    px = r.r1.Panel(*(x[x.date<'2024'] for x in frames))
    t = pd.DataFrame(x for label in ('早段','前段') for x in events(px,label))
    t.to_csv(ROOT/'前期破线.csv',encoding='utf-8-sig',index=False)
    print(pd.crosstab(t.part,t.result),len(t),t.available.sum())
    for field in ['below20','newlow','heavy','weak',t.relative.le(-2)]:
        print(pd.crosstab(t[field] if isinstance(field,str) else field,t.result))
