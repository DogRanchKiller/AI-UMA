"""从封存信号、原始日线和逐日账户独立核验 R18。"""
from collections import defaultdict
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r18 as r
from .evo_r16_audit import verify, verify_open


def choices(px,signals,screen,rules):
    book = defaultdict(list)
    for x in signals[signals.keep & signals.key.ne('N')].itertuples():
        book[x.signal].append(x)
    for group in book.values():
        group.sort(key=lambda s:0 if s.key=='C2' and 'C' in rules and s.quality else 1 if s.key=='E1' else 2)
    original = set(book)
    first = signals[signals.key.eq('N') & signals.picked_a]
    assert len(screen)==len(first) and screen.index.is_unique
    for x in first.itertuples():
        i,j = x.i,x.j
        dates = original.intersection(px.days[i-5:i])
        close = px.close[i-9:i+1,j].astype('int64')
        weak = close[-1]<close.mean() or close[-5:].sum()<close[-6:-1].sum()
        accept = 'N' in rules and ('H' not in rules or len(dates)<2) and ('W' not in rules or not weak)
        assert screen.at[x.signal,'code']==x.code and screen.at[x.signal,'recent']==len(dates)
        assert screen.at[x.signal,'accepted']==accept
        if accept:
            book[x.signal].append(x)
    return book


def check_size(o,g,book,rules,case,pause):
    slip = 30 if case=='三倍滑点' else 10
    def fee(value):
        return max(500,(15*value+5000)//10000)+(slip*value+5000)//10000
    orders = {x.signal:x for x in o.itertuples()}
    assert len(orders)==len(o) and orders.keys()<=book.keys()
    blocked = set(g.loc[g.held.eq(1),'day'])
    if case=='买入晚一天':
        blocked.update(g.day.shift(-1)[g.day.isin(orders)])
    equity = g.set_index('day').equity.to_dict()
    for day,group in book.items():
        x = orders.get(day)
        if day in blocked or pause and day>=pause:
            assert x is None
            continue
        balance = equity[day]
        for s in group:
            stop = (s.limit*(10000-s.distance)+5000)//10000
            buffer = (s.limit*s.gap+9999)//10000 if 'J' in rules and s.gap>=200 else 0
            unit = s.limit-stop+buffer
            qty = min(balance//s.limit,balance//100//unit)//100*100
            while qty:
                total = qty*unit+fee(qty*s.limit)+fee(qty*stop)
                if total<=balance//100 and qty*s.limit+fee(qty*s.limit)<=balance:
                    break
                qty -= 100
            if qty:
                assert x and (x.code,x.key,x.bp,x.gap)==(s.code,s.key,s.distance,s.gap)
                assert (x.planned_qty,x.cushion,x.risk+x.cushion)==(qty,qty*buffer,total)
                break
        else:
            assert x is None


def check_order(x,px,loc,case,rules):
    i,t,j = loc[x.signal],loc[x.day],px.index[x.code]
    assert t==i+1+int(case=='买入晚一天')
    assert x.limit==(int(px.close[i,j])*(97 if x.key=='C2' else 101)+50)//100
    valid = all(not px.halt[k,j] and not px.st[k,j] and px.close[k-1,j]==px.preclose[k,j] for k in range(i+1,t+1))
    op = px.open[t,j]
    valid = valid and op<px.lu[t,j] and (op<=x.limit or x.key=='C2' and px.low[t,j]<x.limit and x.limit>px.ld[t,j])
    qty = x.planned_qty//200*100 if case=='半量成交' else x.planned_qty
    assert x.qty==(qty if valid else 0) and x.entry==(min(op,x.limit) if x.qty else 0)
    horizon = 10 if x.key=='E1' else 3
    early = None
    if x.qty:
        end = loc[x.end] if pd.notna(x.end) else len(px.days)
        price,last,pending = x.entry,x.entry,''
        for k in range(t,min(end+1,len(px.days))):
            if px.halt[k,j]:
                if k>=t+horizon and not pending:
                    pending = '到期停牌'
                continue
            if k>t:
                price = round(price*int(px.preclose[k,j])/last)
            last = int(px.close[k,j])
            stop = (price*(10000-x.bp)+5000)//10000
            op,down = px.open[k,j],px.ld[k,j]
            if pending:
                if op<=down:
                    continue
                reason = pending
            elif k>t and (op<=stop or px.low[k,j]<stop):
                if case=='止损晚卖' or op<=down:
                    pending = '延迟止损'
                    continue
                reason = '止损'
            elif k>=t+horizon:
                if last<=down:
                    pending = '到期跌停'
                    continue
                reason = '到期收盘'
            else:
                if last<=stop:
                    pending = '收盘止损'
                elif px.st[k,j]:
                    pending = '转ST'
                elif k==t+1 and x.key=='N' and 'X' in rules and last<price and last<px.ma5[k,j]:
                    early,horizon = px.days[k],2
                continue
            assert k==end and x.reason==reason,(x.signal,x.code,k,end,reason,x.reason)
            break
        else:
            assert x.reason=='未结' and x.pending==pending and end==len(px.days)
    recorded = getattr(x,'early_signal',None)
    assert x.horizon==horizon and (pd.isna(recorded) if early is None else recorded==early)


def audit(dest):
    for f,h in json.loads((dest/'lock.json').read_bytes()).items():
        assert r.base.digest(r.v.r.HOME/f)==h,f
    stats = json.loads((dest/'results.json').read_bytes())
    summary = []
    for source,labels in [(r.study.history.ROOT,r.m.LABELS[:4]),(r.m.r.r6.OLD/'holdout',r.m.LABELS[4:])]:
        px = r.base.Panel(*r.study.history.load_bars(source))
        loc = {day:i for i,day in enumerate(px.days)}
        for label in labels:
            orders,events,ledger,random,nav,screen = [pd.read_csv(dest/f'{label}{n}.csv') for n in
                ('订单','持仓','资金','随机','权益','筛选')]
            signals = pd.read_csv(r.OLD/f'{label}信号.csv')
            assert len(random)==1100 and not random.duplicated(['mode','rep']).any()
            assert label=='旧档' or random.issue.isna().all()
            codes = [c[:2]+'.'+c[2:] for c in orders.code.unique()]
            bars = pd.read_parquet(source/'daily_bs.parquet',columns=['date','code','close','preclose','open','low','isST'],
                filters=[('code','in',codes),('tradestatus','==',1),('date','>=',nav.day.iloc[0]),('date','<=',nav.day.iloc[-1])])
            prices = {(x.date,x.code.replace('.','')):x for x in bars.itertuples()}
            keys = ['mode','case']
            od,ev = orders.groupby(keys),events.groupby(keys)
            for name,rules in r.MODES.items():
                sample = random[random['mode']==name]
                assert set(sample.rep)==set(range(100))
                if name in r.NEW:
                    p90 = stats[label][name]['p90']
                    assert p90 is None if sample.issue.notna().any() else abs(p90-sample.net.quantile(.9))<1e-9
                book = choices(px,signals,screen[screen['mode']==name].set_index('signal'),rules)
                for case,g in ledger[ledger['mode']==name].groupby('case',sort=False):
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
                    assert (o.risk+o.cushion<=o.share).all() and (o.share==o.equity//100).all() and o.signal.lt(g.day.iloc[-25]).all()
                    check_size(o,g,book,rules,case,st['pause'])
                    for x in o.itertuples():
                        check_order(x,px,loc,case,rules)
                    if case=='常规':
                        np.testing.assert_array_equal(g.equity,nav[name])
                    i = (1-g.equity/g.peak).idxmax()
                    after = g[(g.index>i)&(g.equity>=g.peak[i])]
                    done = o[o.pnl.notna()]
                    losses = done[done.end<=g.day[g.streak.idxmax()]].tail(st['streak'])
                    assert losses.pnl.lt(0).all() and len(losses)==st['streak']
                    summary.append(dict(label=label,mode=name,case=case,orders=len(o),trough=g.day[i],peak=g.peak[i],
                        recovery=after.day.iloc[0] if len(after) else '',recovery_days=after.index[0]-i if len(after) else None,
                        losing_pnl=losses.pnl.sum(),peak_plan=100*((o.risk+o.cushion)/o.equity).max(),over_1pct=(-100*done.pnl>done.equity).sum(),
                        failed='、'.join(st.get('failed',[])),**{k:y for k,y in st.items() if not isinstance(y,(list,dict))}))
            print(label,'复核通过',flush=True)
        del px
    table = pd.DataFrame(summary)
    assert len(table)==275
    r.save_csv(dest,'账户复核',table[table.case=='常规'])
    r.save_csv(dest,'压力复核',table[table.case!='常规'])
    print(table.groupby('case')[['orders','n','over_1pct','beyond']].sum())
    print('未结',table.issue.ne('').sum(),'最大计划风险',table.peak_plan.max())


if __name__=='__main__':
    audit(Path(sys.argv[1]))
