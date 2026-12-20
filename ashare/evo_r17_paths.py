"""逐笔重排、固定股数延迟和分时账户。所有结果只用于事后归因。"""
from collections import defaultdict
import json
from math import ceil
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r17 as r
from .evo_r16_audit import split_pnl


def intraday(px,signals,books,records,out):
    coverage,prices = r.minute.check(px,signals)
    out['分钟覆盖'] = coverage
    out['分钟价格'] = prices
    print(pd.crosstab(coverage.kind,coverage.reason),flush=True)
    lookup = {(px.days[s.i],px.codes[s.j],s.key):s for s in signals}
    quotes = defaultdict(dict)
    for q in prices.itertuples():
        quotes[q.time][lookup[q.signal,q.code,q.key]] = q
    for key in ('E1','C2','N'):
        quotes[key+'晚五分'] = {s:quotes['0935'][s] if s.key==key else q for s,q in quotes['开盘'].items()}
    assert len(quotes)==9
    for name,book in books.items():
        sample = {i:[s for s in g if s in quotes['开盘']] for i,g in book.items()}
        fixed = records[records['mode']==name]
        for k,g in quotes.items():
            assert g.keys()==quotes['开盘'].keys()
            st,nav,orders,_,_ = r.replay(px,book,0,len(px.days),name,quotes=g)
            if k=='开盘':
                np.testing.assert_array_equal(nav,r.replay(px,sample,0,len(px.days),name)[1])
            out['分时订单'].extend(dict(x,mode=name,time=k) for x in orders)
            fixed_delta = 0
            for x in fixed.itertuples():
                s = lookup[x.signal,x.code,x.key]
                if s not in g:
                    continue
                price = g[s].price
                pnl = 0
                if price:
                    row = dict(rules=r.MODES[name],planned_qty=int(x.planned_qty),bp=int(x.bp),risk=int(x.risk),
                               horizon=int(x.horizon),code=x.code,key=x.key)
                    p = dict(row=row,s=s,start=s.i+1)
                    r.v.v.enter(px,p,s.i+1,'',10,{s:price})
                    for t in range(s.i+1,len(px.days)):
                        if not r.v.v.advance(px,t,p,10,False)[1]:
                            pnl = row['pnl']
                            break
                    else:
                        raise ValueError(('固定委托未结',x.signal,x.code))
                original = int(x.pnl) if x.qty else 0
                if k=='开盘':
                    assert price==x.entry and pnl==original
                fixed_delta += pnl-original
                out['固定延迟'].append(dict(mode=name,time=k,signal=x.signal,code=x.code,key=x.key,
                    qty=x.planned_qty,price=price,pnl=pnl,original=original,delta=pnl-original))
            out['分时对照'].append(dict(mode=name,time=k,coverage=sum(map(len,sample.values())),
                fixed_delta=fixed_delta,**{key:x for key,x in st.items() if key!='counts'}))


def path_checks(px,a,b,label,name,book,orders,curve,out):
    lookup = {(px.days[s.i],px.codes[s.j],s.key):s for g in book.values() for s in g}
    st,nav,_,_,_ = r.replay(px,book,a,b,name)
    np.testing.assert_array_equal(nav,curve)
    filled = orders[orders.qty.gt(0)]
    originals = {(x.signal,x.code,x.key):x for x in filled.itertuples()}
    visits = []
    if label=='连续':
        amounts = filled[filled.pnl.gt(0)].sort_values('pnl',ascending=False,kind='stable')
        annual = curve.groupby(curve.index.str[:4]).last()
        increments = annual-annual.shift(fill_value=r.CAP)
        best = increments.idxmax()
        for key,n in [('1笔',1),('3笔',3),('5%',ceil(len(filled)/20)),('10%',ceil(len(filled)/10))]:
            top = amounts.head(n)
            removed = int(top.pnl.sum())
            out['集中度'].append(dict(mode=name,cut=key,n=len(top),removed=removed,year='',
                share=100*removed/(st['end']-r.CAP) if st['end']>r.CAP else None,net=100*((st['end']-removed)/r.CAP-1)))
            batch = [lookup[x.signal,x.code,x.key] for x in top.itertuples()]
            visits.append((key,batch))
            if key=='10%':
                visits.extend(('大盈利',[s]) for s in batch)
        removed = int(increments.max())
        out['集中度'].append(dict(mode=name,cut='最佳年',year=best,removed=removed,
            share=100*removed/(st['end']-r.CAP) if st['end']>r.CAP else None,net=100*((st['end']-removed)/r.CAP-1)))
        visits.append(('最佳年',[s for (day,_,_),s in lookup.items() if day.startswith(best)]))
    visits.extend(('修复',[lookup[k]]) for k in originals if k[2]=='N')
    for kind,batch in visits:
        skip = set(batch)
        alt,_,new,_,_ = r.replay(px,book,a,b,name,omit=skip)
        assert not alt['issue'] or label=='旧档'
        assert not any(lookup[x['signal'],x['code'],x['key']] in skip for x in new)
        meta = dict(label=label,mode=name,kind=kind)
        if len(batch)==1:
            s = batch[0]
            meta.update(signal=px.days[s.i],code=px.codes[s.j],key=s.key)
        gain = st['end']-alt['end']
        row = dict(**meta,contribution=gain,issue=st['issue'],alt_issue=alt['issue'],dd_change=st['drawdown']-alt['drawdown'],
                   streak_change=st['streak']-alt['streak'],**{k:alt[k] for k in ('end','n','cagr','drawdown','streak','pause')})
        out['遗漏重排'].append(row)
        if kind!='修复':
            continue
        x = originals[meta['signal'],meta['code'],'N']
        changed = {(y['signal'],y['code'],y['key']):y for y in new}
        done = {k:y for k,y in changed.items() if 'pnl' in y}
        closed = {k:z for k,z in originals.items() if pd.notna(z.pnl)}
        added = sum(y['pnl'] for k,y in done.items() if k not in closed)
        lost = sum(z.pnl for k,z in closed.items() if k not in done)
        common = sum(y['pnl']-closed[k].pnl for k,y in done.items() if k in closed)
        floating = st['end']-r.CAP-sum(z.pnl for z in closed.values())-sum(y.get('floating',0) for y in new)
        assert lost-added-common+floating==gain
        category = ('未结对照' if st['issue'] or alt['issue'] else '高价值' if x.pnl>0 and gain>0 else '低效率盈利' if x.pnl>0 and gain<0 else
                    '负贡献' if x.pnl<0 and gain<0 else '其他')
        row.update(pnl=x.pnl,added=added,lost=lost,common=common,floating=floating,category=category,
                   buffer=x.pnl<=0 and st['drawdown']<alt['drawdown'])
        for i in range(px.days.index(x.day),px.days.index(x.end) if pd.notna(x.end) else b):
            for other in book.get(i,()):
                if other.key=='N':
                    continue
                code = px.codes[other.j]
                y = changed.get((px.days[i],code,other.key))
                out['占仓阻挡'].append(dict(**meta,blocked=px.days[i],other=code,strategy=other.key,
                    status=('成交' if y['qty'] else y['reason']) if y else '重排未下单',pnl=y.get('pnl') if y else None))
        for k in sorted(set(closed)|set(done)):
            old,y = closed.get(k),done.get(k)
            if old and y and old.qty==y['qty'] and old.pnl==y['pnl']:
                continue
            out['路径变化'].append(dict(**meta,day=k[0],ticker=k[1],strategy=k[2],qty=old.qty if old else 0,
                alt_qty=y['qty'] if y else 0,pnl=old.pnl if old else 0,alt_pnl=y['pnl'] if y else 0))


def run(dest,minutes=False):
    for f,h in json.loads((dest/'lock.json').read_bytes()).items():
        assert r.base.digest(r.v.r.HOME/f)==h,f
    out = defaultdict(list)
    px = r.base.Panel(*r.study.history.load_bars(r.study.history.ROOT))
    for label in (('连续',) if minutes else r.m.LABELS):
        if label=='旧档':
            del px
            px = r.base.Panel(*r.study.history.load_bars(r.m.r.r6.OLD/'holdout'))
        curves = pd.read_csv(dest/f'{label}权益.csv',index_col='day')
        a,b = px.days.index(curves.index[0]),px.days.index(curves.index[-1])+1
        items,pool = r.v.signals(px,label,a,b)
        good = r.minute.filter_pool(px,pool)
        base = r.m.schedule(s for s in items if s.keep)
        normal,selected = ({i:g[0] for i,g in d.items()} for d in (pool,good))
        books = {name:r.schedule(base,normal,selected,rules) for name,rules in r.MODES.items()}
        data = pd.read_csv(dest/f'{label}订单.csv')
        data = data[data.case.eq('常规')]
        if minutes:
            intraday(px,r.minute.targets(items,pool,good),books,data,out)
            files = [Path(__file__),*sorted(r.minute.RAW.glob('*/*'))]
            for col in ('minute_path','annual_path'):
                files.extend(r.v.r.HOME/f for f in sorted(out['分钟覆盖'][col].dropna().unique()))
            r.base.save(dest/'分时与重排锁.json',{str(f.relative_to(r.v.r.HOME)):r.base.digest(f) for f in files})
            continue
        for name,book in books.items():
            orders = data[data['mode']==name]
            path_checks(px,a,b,label,name,book,orders,curves[name],out)
            right = orders[orders.pnl.notna()]
            for reference in (r.BASE,'同日择优','择优修复','双向择优','优质修复','双向择优修复','双向优质修复'):
                if name==reference:
                    continue
                left = data[data['mode'].eq(reference)&data.pnl.notna()]
                pair = split_pnl(left,right)
                out['配对归因'].append(pair.assign(label=label,mode=name,reference=reference))
        print(label,'重排完成',flush=True)
    if not minutes:
        out['配对归因'] = pd.concat(out['配对归因'],ignore_index=True)
    for name,rows in out.items():
        r.save_csv(dest,name,rows)


if __name__=='__main__':
    run(Path(sys.argv[1]),sys.argv[2:]==['minute'])
