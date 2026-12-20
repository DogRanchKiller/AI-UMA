"""R12 离线账户回放。成交、持仓退出和费率沿用 R11，金额为分。"""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
import json
from math import ceil
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r11 as m

ROOT = m.ROOT.parent/'evo-r12'
OLD = m.ROOT/'20261220-173249-395771'
HOME = m.r.r2.paths.ROOT
BASE, ADAPT, CAP = m.BASE, m.MODES[3], m.CAP
MODES = {'动态预算':'1','仓位上限':'2','分离保护':'3','连亏降仓':'4','主仓优先':'5',
         '成本筛选':'6','防守组合':'24','风险组合':'124','六项合用':'123456'}
RULES = {BASE:'',ADAPT:'',**MODES}


@dataclass(frozen=True)
class Signal(m.Signal):
    volatile: bool
    soft: bool
    difficult: bool


def features(px,s):
    i,j = s.i,s.j
    w = slice(i-19,i+1)
    volatile = difficult = True
    if i>=19 and px.market[w,j].all():
        pre = px.preclose[w,j]
        tr = (np.maximum(pre,px.high[w,j])-np.minimum(pre,px.low[w,j]))/pre
        volatile = bool(tr.mean()>.03+1e-12)
        jumps = np.abs(px.open[w,j]-pre)*100>2*pre
        difficult = bool(jumps.sum()>4 or not np.median(px.amount[w,j])>=1e8)
    return Signal(**vars(s),volatile=volatile,soft=bool(2*px.close[i,j]<px.high[i,j]+px.low[i,j]),
                  difficult=difficult)


def plan(s,mode,equity,cash,prior,level,slip):
    rules = RULES[mode]
    cap = equity*(100-25*level)//10000
    weight = max(50,100-20*sum((s.weak,s.volatile,s.soft))) if '1' in rules else 100
    share = cap*weight//100
    bp = 700 if mode==BASE else s.distance
    if '3' in rules:
        bp = max(bp,500)
    size_bp = max(bp,600) if '3' in rules else bp
    ceiling = 100
    if '2' in rules:
        ceiling = 16 if s.weak or s.volatile else 22
        principal = equity*ceiling//100
        cash = min(cash,principal+m.fee(principal,slip))
    qty,budget,risk = m.size(cash,min(share,cap-prior),s.limit,size_bp,slip)
    if not qty:
        return None,'余量不足' if prior else '不足一手'
    if '6' in rules:
        if s.difficult:
            return None,'成交难度'
        if 2*m.fee(qty*s.limit,30)*1000>11*qty*s.limit:
            return None,'往返费高'
    return dict(planned_qty=qty,equity=equity,budget=budget,risk=risk,prior=prior,cap=cap,share=share,
                bp=bp,size_bp=size_bp,ceiling=ceiling,level=level,weight=weight),''


def replay(px,book,a,b,mode,stress='',detail=False):
    rules = RULES[mode]
    slots = 2 if '5' in rules else 1
    slip = 30 if stress=='三倍滑点' else 10
    delay = int(stress=='买入晚一天')
    cash = peak = CAP
    pause = issue = ''
    orders,events,active,queue,daily,profit = [],[],[],[],[],[]
    nav = np.empty(b-a,dtype=np.int64)
    market = np.empty_like(nav)
    counts = Counter()
    longest = streak = level = multi = together = 0
    for t in range(a,b):
        day = px.days[t]
        for p in queue[:]:
            if p['start']!=t:
                continue
            queue.remove(p)
            s,row = p['s'],p['row']
            qty,price,reason = m.r.r1.buy(px,s.i,t,s.j,'B' if s.key=='E1' else 'C',row['budget'],stress)
            row.update(day=day,qty=qty,entry=price,reason=reason)
            if reason:
                counts[reason] += 1
                if reason=='缺价':
                    issue = day+reason
                continue
            cost = m.fee(qty*price,slip)
            cash -= qty*price+cost
            stop = m.stop_price(s.limit,row['size_bp'])
            reserved = qty*(s.limit-stop)+m.fee(qty*s.limit,slip)+m.fee(qty*stop,slip)
            row.update(buy_fee=cost,credit=0,stop=m.stop_price(price,row['bp']),reserved=reserved)
            p.update(mark=price,entry=price,pending='')
            active.append(p)
        if cash<0:
            raise ValueError((day,'现金透支'))
        closed = value = falling = 0
        for p in active[:]:
            row = p['row']
            gain,mv,action,adj = m.advance(px,t,p,slip,stress=='止损晚卖')
            cash += gain
            value += mv
            if detail:
                events.append(dict(mode=mode,signal=row['signal'],code=row['code'],day=day,action=action,
                                   pending=p['pending'],value=mv,adjustment=adj,stop=m.stop_price(p['entry'],row['bp'])))
            if not mv:
                active.remove(p)
                closed += 1
                pnl = row['pnl']
                profit.append(pnl)
                streak = streak+1 if pnl<0 else 0
                longest = max(longest,streak)
                if '4' in rules:
                    level = max(0,level-1) if pnl>0 else max(level,int(streak>=3)+int(streak>=5))
            elif t>p['start'] and not px.halt[t,p['s'].j] and p['mark']<px.preclose[t,p['s'].j]:
                falling += 1
        equity = cash+value
        nav[t-a],market[t-a] = equity,value
        multi += int(len(active)>1)
        together += int(falling>=2)
        peak = max(peak,equity)
        if not pause and equity*100<=peak*93:
            pause = day
        for p in queue[:]:
            s = p['s']
            ref = int(px.close[s.i,s.j])
            if pause or ('6' in rules and px.market[t,s.j] and abs(int(px.close[t,s.j])-ref)*100>3*ref):
                reason = '暂停撤单' if pause else '延迟撤单'
                p['row'].update(reason=reason,qty=0,entry=0,day=day)
                counts[reason] += 1
                queue.remove(p)
        reserved = sum(p['row']['reserved'] for p in active)+sum(p['row']['risk'] for p in queue)
        frozen = sum(p['row']['budget'] for p in queue)
        if reserved>equity//100:
            counts['存量超过当晚预算'] += 1
        for s in (() if pause else book.get(t,())):
            if len(active)+len(queue)+closed>=slots:
                counts['席位占用'] += 1
                continue
            held = active+queue
            if any(p['s'].j==s.j for p in held):
                counts['同股'] += 1
                continue
            if any(m.correlated(px,t,s.j,p['s'].j) for p in held):
                counts['相关或不可核'] += 1
                continue
            row,reason = plan(s,mode,equity,cash-frozen,reserved,level,slip)
            if reason:
                counts[reason] += 1
                continue
            row.update(mode=mode,key=s.key,signal=day,code=px.codes[s.j],limit=s.limit,
                       horizon=10 if s.key=='E1' else 3,role='机会' if held else '主仓')
            orders.append(row)
            queue.append(dict(s=s,row=row,start=t+1+delay))
            reserved += row['risk']
            frozen += row['budget']
        if detail:
            daily.append(dict(mode=mode,day=day,equity=equity,cash=cash,value=value,held=len(active),
                              waiting=len(queue),frozen=frozen,reserved=reserved,falling=falling,streak=streak,
                              level=level,peak=peak,shock10=round(value*.10),shock19=round(value*.19)))
    if active or queue:
        issue = issue or '未结'
    path = np.r_[CAP,nav]
    years = (pd.Timestamp(px.days[b-1])-pd.Timestamp(px.days[a])).days/365.2425
    top = sum(sorted((x for x in profit if x>0),reverse=True)[:ceil(len(profit)/20)])
    stats = dict(net=100*(equity/CAP-1),end=equity,cagr=100*((equity/CAP)**(1/years)-1),n=len(profit),
                 frequency=len(profit)/years,active=int((market>0).sum()),usage=float(100*(market/nav).mean()),
                 max_usage=float(100*(market/nav).max()),multi=multi,triple=0,together=together,
                 trimmed=100*((equity-top)/CAP-1),top=top,drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()),
                 fees=sum(x.get('fees',0) for x in orders),wins=sum(x>0 for x in profit),streak=longest,
                 pause=pause,issue=issue,counts=dict(counts),beyond=sum(x.get('excess',0)>0 for x in orders),
                 worst=min(profit,default=0))
    return stats,nav,orders,events,daily


def assess(stats,curves,random,label):
    tests = []
    for name in MODES:
        v = curves[name].astype(float)
        tests.extend((v,CAP*v/curves[BASE],CAP*v/curves[ADAPT]))
    corrected = m.r.r2.adjusted_p(np.column_stack(tests)).reshape(-1,3)
    for name,p in zip(MODES,corrected,strict=True):
        st = stats[name]
        g = random[random['mode']==name]
        st['p90'] = float(g.net.quantile(.9)) if g.issue.eq('').all() else None
        st['adjusted'] = p.tolist()
        st['failed'] = m.r.failures(st,stats[BASE],label=='连续')
        if st['net']<=stats[ADAPT]['net']:
            st['failed'].append('未超自适应单仓')
        if label=='连续':
            x = st['stress']['三倍滑点']
            st['targets'] = {'年化':st['cagr']>5,'回撤':st['drawdown']<=5.25,'利用率':st['usage']>8,
                             '连亏':st['streak']<=8,'三倍滑点':x['net']>0 and not x['pause'] and not x['issue']}
            st['failed'].extend(k for k,passed in st['targets'].items() if not passed)
            if st['trimmed']<=0 or st['trimmed']<max(stats[BASE]['trimmed'],stats[ADAPT]['trimmed']):
                st['failed'].append('去极端未过')


def evaluate(px,label,dest,prior):
    prev = pd.read_csv(OLD/f'{label}权益.csv')
    ref = pd.read_csv(OLD/f'{label}订单.csv')
    a,b = px.days.index(prev.day.iloc[0]),px.days.index(prev.day.iloc[-1])+1
    assert px.days[a:b]==prev.day.tolist()
    items,groups = [],defaultdict(list)
    for x in pd.read_csv(OLD/f'{label}信号.csv').itertuples():
        if x.key=='D1':
            continue
        assert px.days[x.i]==x.signal and px.codes[x.j]==x.code and a<=x.i<b-25
        assert x.distance==m.distance(px,x.i,x.j,x.limit)
        s = features(px,m.Signal(x.i,x.j,x.key,x.limit,x.keep,x.distance,x.weak))
        items.append(s)
        groups[x.key,x.signal[:4]].append(s)
    book = m.schedule(s for s in items if s.keep)
    stats,curves,orders,events,ledger,random = {},{},[],[],[],[]
    for mode in RULES:
        for case in ('',*m.r.r2.STRESS):
            st,nav,rows,log,daily = replay(px,book,a,b,mode,case,True)
            if st['issue']:
                raise ValueError((label,mode,case,st['issue']))
            if mode in (BASE,ADAPT):
                old = prior[mode]['stress'][case] if case else prior[mode]
                assert all(v==old[k] for k,v in st.items() if k!='counts'),(label,mode,case)
                if not case:
                    np.testing.assert_array_equal(nav,prev[mode])
                    pd.testing.assert_frame_equal(pd.DataFrame(rows)[ref.columns],ref[ref['mode']==mode].reset_index(drop=True),
                                                  check_dtype=False,check_exact=True)
                    if mode==ADAPT:
                        paired = m.paired(px,[replace(s,distance=max(500,s.distance)) for s in items],rows,b)
                        pd.DataFrame(paired).to_csv(dest/f'{label}同买点.csv',index=False,encoding='utf-8-sig')
            if not case:
                stats[mode],curves[mode] = st,nav
                st.update(annual={},stress={})
                last = CAP
                for year,g in prev.groupby(prev.day.str[:4]):
                    end = int(nav[g.index[-1]])
                    st['annual'][year] = 100*(end/last-1)
                    last = end
            else:
                stats[mode]['stress'][case] = st
            for target,data in ((orders,rows),(events,log),(ledger,daily)):
                target.extend(dict(x,case=case or '常规') for x in data)
    quotas = [(g,sum(s.keep for s in g)) for g in groups.values()]
    rng = np.random.default_rng(m.r.r2.SEED)
    for rep in range(100):
        sample = m.schedule(g[i] for g,n in quotas for i in rng.choice(len(g),n,replace=False))
        for mode in RULES:
            st = replay(px,sample,a,b,mode)[0]
            random.append(dict(rep=rep,mode=mode,net=st['net'],issue=st['issue'],pause=st['pause'],n=st['n']))
    assess(stats,curves,pd.DataFrame(random),label)
    pd.DataFrame(curves,index=prev.day).to_csv(dest/f'{label}权益.csv',encoding='utf-8-sig')
    for name,rows in [('订单',orders),('持仓',events),('资金',ledger),('随机',random),
                      ('信号',[dict(vars(s),signal=px.days[s.i],code=px.codes[s.j]) for s in items])]:
        pd.DataFrame(rows).to_csv(dest/f'{label}{name}.csv',index=False,encoding='utf-8-sig')
    return stats


def run():
    reg = ROOT/'registration.json'
    data = json.loads(reg.read_bytes())
    assert list(MODES.values())==data['groups'] and data['seed']==m.r.r2.SEED
    inputs = data['inputs']
    for f,v in inputs.items():
        if m.r.r1.digest(HOME/f)!=v:
            raise ValueError(f)
    dest = ROOT/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    inputs.update({str(f.relative_to(HOME)):m.r.r1.digest(f) for f in (reg,Path(__file__))})
    m.r.r1.save(dest/'lock.json',inputs)
    print(dest,flush=True)
    prior = json.loads((OLD/'results.json').read_bytes())
    result = {}
    for source,labels in [(m.r.r2.history.ROOT,m.LABELS[:4]),(m.r.r6.OLD/'holdout',m.LABELS[4:])]:
        px = m.r.r1.Panel(*m.r.r2.history.load_bars(source))
        for label in labels:
            result[label] = evaluate(px,label,dest,prior[label])
            print(label,'双基准复现',[round(v['cagr'],3) for v in result[label].values()],flush=True)
        del px
    m.r.r1.save(dest/'results.json',result)


if __name__=='__main__':
    run()
