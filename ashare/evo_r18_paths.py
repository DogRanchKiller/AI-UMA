"""复核 R18 成交延迟、资金路径和收益集中度。"""
from collections import defaultdict
from math import ceil
from pathlib import Path
import json
import sys

import numpy as np
import pandas as pd

from . import evo_r18 as r
from .evo_r16_audit import split_pnl


def prices(px,items,pool,good):
    targets = r.prev.minute.targets(items,pool,good)
    lookup = {(px.days[s.i],px.codes[s.j],s.key):s for s in targets}
    costs = defaultdict(dict)
    frame = pd.read_csv(r.OLD/'分钟价格.csv')
    for q in frame[frame.time.isin(r.TIMES)].itertuples():
        s = lookup[q.signal,q.code,q.key]
        i,j = s.i+1,s.j
        assert q.day==px.days[i] and q.limit==s.limit
        for policy in (r.POLICY[:1] if q.time=='开盘' else r.POLICY):
            price = r.delayed(s,q,int(px.open[i,j]),int(px.lu[i,j]),int(px.ld[i,j]),policy)
            if policy=='原执行':
                assert price==q.price
            costs[q.time,policy][s] = price
    assert len(costs)==10 and all(len(g)==735 and g.keys()==costs['开盘','原执行'].keys() for g in costs.values())
    return costs


def intraday(px,name,book,costs,orders,out):
    old = pd.read_csv(r.OLD/'分时对照.csv',float_precision='round_trip').set_index(['mode','time'])
    lookup = {(px.days[s.i],px.codes[s.j],s.key):s for g in book.values() for s in g}
    available = costs['开盘','原执行']
    restricted = {i:[s for s in g if s in available] for i,g in book.items()}
    fixed = [(x,lookup[x.signal,x.code,x.key]) for x in orders.itertuples() if lookup[x.signal,x.code,x.key] in available]
    for (time,policy),quotes in costs.items():
        st,nav,tr,_,_ = r.replay(px,book,0,len(px.days),name,quotes=quotes)
        assert not st['issue']
        if time=='开盘':
            np.testing.assert_array_equal(nav,r.replay(px,restricted,0,len(px.days),name)[1])
        if policy=='原执行' and name in r.CONTROLS:
            assert all(st[k]==old.at[(name,time),k] for k in ('end','n','fees','streak','drawdown','cagr'))
        meta = dict(mode=name,time=time,policy=policy)
        out['分时委托'].extend(dict(**meta,**x) for x in tr)
        delta = 0
        for x,s in fixed:
            pnl = 0
            if quotes[s]:
                row = dict(key=x.key,code=x.code,rules=r.MODES[name],risk=x.risk,bp=x.bp,
                           planned_qty=x.planned_qty,horizon=10 if x.key=='E1' else 3)
                p = dict(s=s,row=row,start=s.i+1)
                r.v.v.enter(px,p,s.i+1,'',10,quotes)
                for t in range(s.i+1,len(px.days)):
                    if not r.advance(px,t,p,10,False)[1]:
                        pnl = row['pnl']
                        break
                else:
                    raise ValueError((x.signal,x.code,'延迟未结'))
            original = int(x.pnl) if x.qty else 0
            if time=='开盘':
                assert quotes[s]==x.entry and pnl==original
            change = pnl-original
            delta += change
            status = ('双方成交' if quotes[s] else '错过') if x.qty else ('补入' if quotes[s] else '均未成交')
            out['固定委托'].append(dict(**meta,signal=x.signal,code=x.code,key=x.key,qty=x.planned_qty,
                entry=x.entry,price=quotes[s],status=status,pnl=pnl,original=original,delta=change))
        if name in r.CONTROLS and policy=='原执行':
            assert delta==old.at[(name,time),'fixed_delta']
        out['分时汇总'].append(dict(**meta,coverage=sum(map(len,restricted.values())),fixed_delta=delta,
            **{k:y for k,y in st.items() if k!='counts'}))


def removals(px,name,label,book,a,b,orders,st,out):
    lookup = {(px.days[s.i],px.codes[s.j],s.key):s for g in book.values() for s in g}
    original = {(x.signal,x.code,x.key):x for x in orders.itertuples() if x.qty}
    for key,x in original.items():
        if x.key!='N':
            continue
        alt,_,tr,_,_ = r.replay(px,book,a,b,name,omit={lookup[key]})
        changed = {(y['signal'],y['code'],y['key']):y for y in tr}
        assert not alt['issue'] and key not in changed
        done = {k:y for k,y in changed.items() if y['qty']}
        added = sum(y['pnl'] for k,y in done.items() if k not in original)
        lost = sum(y.pnl for k,y in original.items() if k not in done)
        common = sum(y['pnl']-original[k].pnl for k,y in done.items() if k in original)
        gain = st['end']-alt['end']
        assert lost-added-common==gain
        meta = dict(label=label,mode=name,signal=x.signal,code=x.code)
        direct = 0
        for i in range(px.days.index(x.day),px.days.index(x.end)):
            for s in book.get(i,()):
                if s.key=='N':
                    continue
                y = changed.get((px.days[i],px.codes[s.j],s.key))
                status = ('成交' if y['qty'] else y['reason']) if y else '重排未下单'
                direct += int(status=='成交')
                out['占仓阻挡'].append(dict(**meta,blocked=px.days[i],other=px.codes[s.j],strategy=s.key,status=status,
                                              alternate=y.get('pnl') if y else None))
        out['逐笔贡献'].append(dict(**meta,pnl=x.pnl,contribution=gain,added=added,lost=lost,common=common,direct=direct,
            dd_change=st['drawdown']-alt['drawdown'],**{k:alt[k] for k in ('end','cagr','drawdown','streak','pause')}))
        for k in sorted(set(original)|set(done)):
            before,after = original.get(k),done.get(k)
            if before and after and before.qty==after['qty'] and before.pnl==after['pnl']:
                continue
            out['路径变化'].append(dict(**meta,day=k[0],ticker=k[1],strategy=k[2],qty=before.qty if before else 0,
                alt_qty=after['qty'] if after else 0,pnl=before.pnl if before else 0,alt_pnl=after['pnl'] if after else 0))
    if label!='连续':
        return
    positive = orders[orders.pnl.gt(0)].sort_values('pnl',ascending=False,kind='stable')
    for cut,n in [('1笔',1),('3笔',3),('5%',ceil(st['n']/20)),('10%',ceil(st['n']/10))]:
        top = positive.head(n)
        skip = {lookup[x.signal,x.code,x.key] for x in top.itertuples()}
        removed = int(top.pnl.sum())
        alt = r.replay(px,book,a,b,name,omit=skip)[0]
        assert not alt['issue']
        out['集中度'].append(dict(mode=name,cut=cut,removed=removed,direct_net=100*((st['end']-removed)/r.CAP-1),
            share=100*removed/(st['end']-r.CAP) if st['end']>r.CAP else None,
            **{k:alt[k] for k in ('end','cagr','drawdown','streak','pause')}))


def run(dest):
    for f,h in json.loads((dest/'lock.json').read_bytes()).items():
        assert r.base.digest(r.v.r.HOME/f)==h,f
    px = r.base.Panel(*r.study.history.load_bars(r.study.history.ROOT))
    stats = json.loads((dest/'results.json').read_bytes())
    out = defaultdict(list)
    for label in ('连续','后段'):
        ref = pd.read_csv(dest/f'{label}权益.csv',index_col='day')
        a,b = px.days.index(ref.index[0]),px.days.index(ref.index[-1])+1
        items,pool = r.v.signals(px,label,a,b)
        good = r.prev.minute.filter_pool(px,pool)
        selected = {i:g[0] for i,g in good.items()}
        original = r.m.schedule(s for s in items if s.keep)
        data = pd.read_csv(dest/f'{label}订单.csv')
        data = data[data.case.eq('常规')]
        if label=='连续':
            costs = prices(px,items,pool,good)
        for name,rules in r.MODES.items():
            book = r.schedule(px,original,selected,rules)
            orders = data[data['mode'].eq(name)]
            st = stats[label][name]
            for other in (r.BASE,'同日择优',r.MAIN):
                if name!=other:
                    left = data[data['mode'].eq(other)&data.pnl.notna()]
                    pair = split_pnl(left,orders[orders.pnl.notna()])
                    assert pair.delta.sum()==st['end']-stats[label][other]['end']
                    out['配对归因'].append(pair.assign(label=label,reference=other,mode=name))
            removals(px,name,label,book,a,b,orders,st,out)
            if label!='连续':
                continue
            intraday(px,name,book,costs,orders,out)
            for capital in (1500000,r.CAP,2500000):
                s,nav,_,_,_ = r.replay(px,book,a,b,name,capital=capital)
                if capital==r.CAP:
                    np.testing.assert_array_equal(nav,ref[name])
                out['整手敏感性'].append(dict(mode=name,capital=capital,**{k:y for k,y in s.items() if k!='counts'}))
            years = ref[name].groupby(ref.index.str[:4]).last()
            for i in range(2,len(years)):
                start = r.CAP if i==2 else years.iloc[i-3]
                out['滚动三年'].append(dict(mode=name,first=years.index[i-2],last=years.index[i],start=start,
                    end=years.iloc[i],net=100*(years.iloc[i]/start-1),pause=st['pause']))
        print(label,'路径复算完成',flush=True)
    out['配对归因'] = pd.concat(out['配对归因'],ignore_index=True)
    for name,rows in out.items():
        r.save_csv(dest,name,rows)
    print({k:len(rows) for k,rows in out.items()})


if __name__=='__main__':
    run(Path(sys.argv[1]))
