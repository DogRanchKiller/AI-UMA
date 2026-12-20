"""R17 只在显式采集时联网。回放从锁定的本地行情逐日核对。"""
from io import BytesIO
import socket
import sys

import numpy as np
import pandas as pd
import requests

from . import evo_r16 as v
from .evo_r9_check import clock
from .evo_r14_minute import TIMES, execution

ROOT = v.ROOT.parent/'evo-r17'
OLD = v.ROOT/'20261220-221651-885776'
RAW = ROOT/'raw'


def trend(px,i):
    if i<19:
        return np.zeros(len(px.codes),bool),0,0
    close = px.close[i-19:i+1]
    valid = px.market[i-19:i+1].all(0)&(px.preclose[i-18:i+1]==close[:-1]).all(0)
    above = valid & (20*close[-1]>=close.sum(0))
    return above,int(above.sum()),int(valid.sum())


def filter_pool(px,pool):
    accepted = {}
    for i,g in pool.items():
        above,n,total = trend(px,i)
        _,prev,den = trend(px,i-1)
        if n*den>prev*total:
            good = [s for s in g if above[s.j]]
            if good:
                accepted[i] = good
    return accepted


def targets(items,pool,good):
    out = {s:'原策略' for s in items if s.keep}
    for g in pool.values():
        out[g[0]] = '修复'
    for g in good.values():
        out.setdefault(g[0],'新增首位')
    return out


def load(px,s,path):
    i,j = s.i+1,s.j
    day,code = px.days[i],px.codes[j]
    if path.suffix=='.csv':
        if path.stat().st_size<=50:
            return '无分时',None
        frame = pd.read_csv(path,dtype={'time':str})
        t = frame[frame.date==day].copy()
        assert t.code.eq(code[:2]+'.'+code[2:]).all() and t.time.str[:8].eq(day.replace('-','')).all()
        t['minute'] = t.time.str[8:12]
        expected = clock(5)
    else:
        t = pd.read_parquet(path,filters=[('trade_date','==',pd.Timestamp(day).date())])
        assert t.symbol.eq(code[:2].upper()+'.'+code[2:]).all()
        t['volume'] = t.volume_source.astype(float)*(1 if day>='2026' else 100)
        t['amount'] = t.amount_source.astype(float)
        expected = ['0930']+clock(1)
    if t.empty:
        return '无分时',None
    if t.minute.tolist()!=expected:
        return '时点不全',None
    o,h,l,c,vol,amt = t[['open','high','low','close','volume','amount']].to_numpy(float).T
    if not vol.sum():
        return '无成交',None
    daily = [a[i,j] for a in (px.open,px.high,px.low,px.close)]
    if not (np.isfinite([o,h,l,c,vol,amt]).all() and (l>0).all() and (vol>=0).all() and (amt>=0).all()
            and (h>=np.maximum(o,c)).all() and (l<=np.minimum(o,c)).all()
            and np.max(np.abs(100*np.array([o[0],h.max(),l.min(),c[-1]])-daily))<.5
            and abs(vol.sum()/(100*px.volume[i,j])-1)<=.001 and abs(amt.sum()/px.amount[i,j]-1)<=.001):
        return '价量不符',None
    return '通过',t


def check(px,signals):
    coverage,quotes = [],[]
    for s,kind in signals.items():
        i,j = s.i+1,s.j
        day,code = px.days[i],px.codes[j]
        row = dict(signal=px.days[s.i],day=day,code=code,key=s.key,kind=kind)
        coverage.append(row)
        if px.halt[i,j] or not px.volume[i,j]:
            row.update(reason='停牌' if px.halt[i,j] else '无成交')
            continue
        row['reason'] = '缺档'
        for folder,filename in [('minute',f'{code}-{day}.csv'),('annual',f'{code}-{day[:4]}.parquet')]:
            for root in (v.v.AUX/'raw',RAW):
                path = root/folder/filename
                if not path.exists():
                    continue
                reason,t = load(px,s,path)
                row[folder+'_check'] = reason
                row[folder+'_path'] = str(path.relative_to(v.r.HOME))
                row.update(reason=reason,source=str(path.relative_to(v.r.HOME)))
                if t is not None:
                    break
            if row['reason']=='通过':
                break
        if row['reason']!='通过':
            continue
        row['bars'] = len(t)
        eligible = bool(not px.st[i,j] and px.preclose[i,j]==px.close[s.i,j] and px.open[i,j]<px.lu[i,j])
        for k in TIMES:
            if k=='开盘':
                op,low = int(px.open[i,j]),int(px.low[i,j])
            else:
                future = t[(t.minute>k)&(t.volume.astype(float)>0)]
                op = round(float(future.open.iloc[0])*100) if len(future) else 0
                low = round(float(future.low.min())*100) if len(future) else 0
            price = execution(s,op,low,int(px.lu[i,j]),int(px.ld[i,j])) if eligible and op else 0
            quotes.append(dict(**row,time=k,op=op,low=low,eligible=eligible,price=price,limit=s.limit))
    return pd.DataFrame(coverage),pd.DataFrame(quotes)


def collect(px,signals):
    import baostock as bs
    for name in ('minute','annual'):
        (RAW/name).mkdir(exist_ok=True,parents=True)
    coverage,_ = check(px,signals)
    print(pd.crosstab(coverage.kind,coverage.reason),flush=True)
    todo = coverage[~coverage.reason.isin(['通过','停牌','无成交'])]
    socket.setdefaulttimeout(25)
    if len(todo) and bs.login().error_code=='0':
        try:
            for x in todo.itertuples():
                file = RAW/'minute'/f'{x.code}-{x.day}.csv'
                if file.exists() or (v.v.AUX/'raw'/'minute'/file.name).exists():
                    continue
                q = bs.query_history_k_data_plus(x.code[:2]+'.'+x.code[2:],
                    'date,time,code,open,high,low,close,volume,amount',start_date=x.day,end_date=x.day,
                    frequency='5',adjustflag='3')
                frame = q.get_data()
                if q.error_code!='0':
                    print('五分钟接口中止',q.error_code)
                    break
                frame.to_csv(file,index=False,mode='x')
        finally:
            bs.logout()
    coverage,_ = check(px,signals)
    print(pd.crosstab(coverage.kind,coverage.reason),flush=True)
    base = 'https://hf-mirror.com/datasets/yuanbosz/a-share-minute-bars/resolve/main/tables/minute_bars'
    for x in coverage[~coverage.reason.isin(['通过','停牌','无成交'])].itertuples():
        year = x.day[:4]
        file = RAW/'annual'/f'{x.code}-{year}.parquet'
        if file.exists() or (v.v.AUX/'raw'/'annual'/file.name).exists():
            continue
        prefix = 'public' if year=='2026' else 'archive'
        symbol = x.code[:2].upper()+'.'+x.code[2:]
        try:
            response = requests.get(f'{base}/year={year}/{prefix}-{symbol}.parquet',timeout=35)
            if response.status_code==404:
                print('缺年档',x.code,year)
                continue
            response.raise_for_status()
        except requests.RequestException as err:
            print('年档中止',type(err).__name__,x.code,year)
            break
        frame = pd.read_parquet(BytesIO(response.content))
        assert frame.symbol.eq(symbol).all()
        file.open('xb').write(response.content)


if __name__=='__main__':
    panel = v.base.Panel(*v.study.history.load_bars(v.study.history.ROOT))
    items,pool = v.signals(panel,'连续',0,len(panel.days))
    signals = targets(items,pool,filter_pool(panel,pool))
    if sys.argv[1:]==['collect']:
        collect(panel,signals)
    coverage,_ = check(panel,signals)
    print(pd.crosstab(coverage.kind,coverage.reason),coverage.bars.value_counts())
