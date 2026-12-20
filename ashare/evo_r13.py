"""第十三轮，相关信号只用截至决策收盘已结算的经验。"""
from collections import Counter, defaultdict, deque
from datetime import datetime
import json
from math import ceil
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r12 as r
from . import evo_r11 as m
from . import evo_r1 as base, evo_r2 as study

ROOT = r.ROOT.parent/'evo-r13'
OLD = r.ROOT/'20261220-204907-202938'
MAIN = '主仓优先'
REF = (r.BASE,r.ADAPT,MAIN)
MODES = {'历史质量':'Q','机会精选':'O','空席对照':'B','占用限制':'P','弹性成本':'C','再次确认':'R',
         '趋势延持':'T','健康观察':'H','精选加成本':'OC','七项联用':'QOPCRTH'}
CAP = r.CAP


def continuous(px,t,j,n):
    return (t>=n-1 and px.market[t-n+1:t+1,j].all() and
            np.array_equal(px.preclose[t-n+2:t+1,j],px.close[t-n+1:t,j]))


def retry(px,t,s):
    j = s.j
    if not continuous(px,t,j,5) or px.st[t,j]:
        return None
    close,ref = int(px.close[t,j]),int(px.close[s.i,j])
    limit = (close*(101 if s.key=='E1' else 97)+50)//100
    if (not 97*ref<=100*close<=103*ref or 100*limit>102*s.limit or
            close<px.ma5[t,j] or close*2<px.high[t,j]+px.low[t,j]):
        return None
    return r.features(px,m.Signal(t,j,s.key,limit,True,m.distance(px,t,j,limit),bool(px.breadth[t-4:t+1].mean()<.45)))


def extend(px,t,p):
    j = p['s'].j
    if (p['row']['key']=='E1' and t==p['start']+9 and not p['pending'] and continuous(px,t,j,6)
            and px.close[t,j]>p['entry'] and px.close[t,j]>=px.ma5[t,j]>px.ma5[t-1,j]):
        p['row']['horizon'] = 15


def fill(px,t,p,case,slip):
    s,x = p['s'],p['row']
    q,price,why = base.buy(px,s.i,t,s.j,'B' if s.key=='E1' else 'C',x['budget'],case)
    x.update(day=px.days[t],qty=q,entry=price,reason=why)
    if why:
        return 0
    cost = m.fee(q*price,slip)
    stop = m.stop_price(s.limit,x['size_bp'])
    reserve = q*(s.limit-stop)+m.fee(q*s.limit,slip)+m.fee(q*stop,slip)
    x.update(buy_fee=cost,credit=0,stop=m.stop_price(price,x['bp']),reserved=reserve)
    p.update(mark=price,entry=price,pending='')
    return q*price+cost


def isolated(px,s,b,original=None):
    t = s.i+1
    if original is None:
        x,reason = r.plan(s,MAIN,CAP,CAP,0,0,10)
        if not x:
            return dict(reason=reason,qty=0)
        x.update(key=s.key,code=px.codes[s.j],horizon=10 if s.key=='E1' else 3)
    else:
        x = original.copy()
    p = dict(s=s,row=x,start=t)
    if not fill(px,t,p,'',10):
        return x
    for k in range(t,b):
        if original is not None:
            extend(px,k,p)
        if not m.advance(px,k,p,10,False)[1]:
            x['settled'] = k
            return x
    raise ValueError((px.days[s.i],px.codes[s.j],'单笔未结'))


def bucket(s):
    return s.key,sum((s.weak,s.volatile,s.soft))>=2


def learn(px,items,a,b):
    rows,settlements,history,scores = {},defaultdict(list),defaultdict(lambda:deque(maxlen=40)),{}
    for s in items:
        x = isolated(px,s,b)
        rows[s] = x
        if x['qty']:
            settlements[x['settled']].append((bucket(s),max(-2,min(2,x['pnl']/x['risk']))))
    for t in range(a,b):
        for group,value in settlements[t]:
            history[group].append((t,value))
        for key in ('C2','E1'):
            for flag in (True,False):
                g = history[key,flag]
                scores[t,(key,flag)] = (len(g),sum(v for _,v in g)/len(g) if g else 0,px.days[g[-1][0]] if g else '')
    return rows,scores


def threshold(s,n,mean):
    return 110+30*int(n>=12 and mean>.1)-15*int(s.difficult)


def filter_order(s,rules,held,remaining,cap,row,n,mean):
    if 'Q' in rules and n>=12 and mean<0:
        return '同组亏损'
    if held:
        if 'B' in rules:
            return '关闭机会仓'
        if 'O' in rules and (n<12 or mean<=0 or s.soft or s.difficult):
            return '机会质量'
        if 'P' in rules:
            first = held[0]
            if 10*remaining<3*cap or (s.key!='C2' and not (first['s'].key=='E1' and s.i-first['start']>=7)):
                return '占用限制'
    value = row['planned_qty']*s.limit
    if 'C' in rules and 20000*m.fee(value,30)>threshold(s,n,mean)*value:
        return '成本过高'
    return ''


def replay(px,book,a,b,name,learning,case='',detail=False,omit=None):
    rules = MODES.get(name,'')
    slots = 1 if name in REF[:2] else 2
    slip = 30 if case=='三倍滑点' else 10
    delay = int(case=='买入晚一天')
    samples,scores = learning
    orders,events,daily,active,queue,health = [],[],[],[],[],[]
    counts = Counter()
    cash = peak = CAP
    pause = issue = ''
    streak = longest = multi = together = losses = wins = 0
    since = observing = None
    nav = np.empty(b-a,dtype=np.int64)
    market = np.empty_like(nav)
    for t in range(a,b):
        day = px.days[t]
        fresh = book.get(t,())
        retries = []
        for p in queue[:]:
            if p['start']!=t:
                continue
            queue.remove(p)
            debit = fill(px,t,p,case,slip)
            if debit:
                cash -= debit
                active.append(p)
            else:
                why = p['row']['reason']
                counts[why] += 1
                if why=='缺价':
                    issue = day+why
                if 'R' in rules and why=='超价或未穿价' and not p['row']['retry'] and t<b-25:
                    s = retry(px,t,p['s'])
                    if s and all(f.j!=s.j for f in fresh):
                        retries.append((s,p['row']['signal']))
                    else:
                        counts['再确认未过或有新信号'] += 1
        if cash<0:
            raise ValueError('透支')
        value = closed = falling = 0
        for p in active[:]:
            x = p['row']
            if 'T' in rules:
                extend(px,t,p)
            gain,mv,action,adj = m.advance(px,t,p,slip,case=='止损晚卖')
            cash += gain
            value += mv
            if detail:
                events.append(dict(signal=x['signal'],code=x['code'],day=day,action=action,pending=p['pending'],
                                   value=mv,adjustment=adj,stop=m.stop_price(p['entry'],x['bp'])))
            if not mv:
                active.remove(p)
                closed += 1
                streak = streak+1 if x['pnl']<0 else 0
                longest = max(longest,streak)
                if 'H' in rules and since is None:
                    losses = losses+1 if x['pnl']<0 else 0
                    if losses>=3:
                        since = t
                        counts['进入观察'] += 1
            elif t>p['start'] and not px.halt[t,p['s'].j] and p['mark']<px.preclose[t,p['s'].j]:
                falling += 1
        equity = cash+value
        nav[t-a],market[t-a] = equity,value
        multi += int(len(active)>1)
        together += int(falling>=2)
        peak = max(peak,equity)
        if not pause and equity*100<=peak*93:
            pause = day
            for p in queue:
                p['row'].update(day=day,reason='暂停撤单',qty=0,entry=0)
            queue.clear()
        if since is not None and not pause:
            if observing is not None and samples[observing]['settled']==t:
                x = samples[observing]
                wins = wins+1 if x['pnl']>0 else 0
                health.append(dict(trigger=px.days[since],signal=px.days[observing.i],code=x['code'],day=x['day'],
                                   end=day,pnl=x['pnl'],resume=wins==2))
                observing = None
                if wins==2:
                    counts['恢复'] += 1
                    since = None
                    losses = wins = 0
            elif t>since and observing is None:
                # 仅用当日已知的正常模拟成交，结算日才读取盈亏。
                observing = next((s for s in book.get(t-1,()) if s.i>since and samples[s]['qty']),None)
        frozen = sum(p['row']['budget'] for p in queue)
        reserved = sum(p['row']['risk'] for p in queue)+sum(p['row']['reserved'] for p in active)
        if reserved>equity//100:
            counts['存量超过当晚预算'] += 1
        if not pause and since is None and (fresh or retries):
            for s,prior_day in [*((s,'') for s in fresh),*retries]:
                if omit==(t,s.j,s.key):
                    continue
                held = active+queue
                if len(held)+closed>=slots:
                    counts['席位占用'] += 1
                    continue
                if any(p['s'].j==s.j for p in held):
                    counts['同股'] += 1
                    continue
                if any(m.correlated(px,t,s.j,p['s'].j) for p in held):
                    counts['相关或不可核'] += 1
                    continue
                row,why = r.plan(s,name if name in REF else MAIN,equity,cash-frozen,reserved,0,slip)
                n,mean,latest = scores[t,bucket(s)]
                why = why or filter_order(s,rules,held,equity//100-reserved,equity//100,row,n,mean)
                if why:
                    counts[why] += 1
                    continue
                row.update(mode=name,signal=day,key=s.key,code=px.codes[s.j],limit=s.limit,horizon=10 if s.key=='E1' else 3,
                           role='机会' if held else '主仓',retry=bool(prior_day),origin=prior_day or day,n_prior=n,
                           mean_prior=mean,latest=latest,cost_bp=threshold(s,n,mean))
                orders.append(row)
                queue.append(dict(s=s,row=row,start=t+1+delay))
                reserved += row['risk']
                frozen += row['budget']
        if detail:
            daily.append(dict(day=day,equity=equity,cash=cash,value=value,held=len(active),waiting=len(queue),frozen=frozen,
                              reserved=reserved,peak=peak,level=0,streak=streak,watch=since is not None,falling=falling))
    if active or queue:
        issue = issue or '未结'
    done = [x for x in orders if 'pnl' in x]
    profit = [x['pnl'] for x in done]
    top = sum(sorted((x for x in profit if x>0),reverse=True)[:ceil(len(profit)/20)])
    path = np.r_[CAP,nav]
    years = (pd.Timestamp(px.days[b-1])-pd.Timestamp(px.days[a])).days/365.2425
    extra = [x for x in done if x['role']=='机会']
    st = dict(net=100*(equity/CAP-1),end=equity,cagr=100*((equity/CAP)**(1/years)-1),n=len(done),
              usage=float(100*(market/nav).mean()),max_usage=float(100*(market/nav).max()),multi=multi,together=together,
              trimmed=100*((equity-top)/CAP-1),top=top,drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()),
              fees=sum(x['fees'] for x in done),wins=sum(x>0 for x in profit),streak=longest,pause=pause,issue=issue,
              counts=dict(counts),beyond=sum(x['excess']>0 for x in done),worst=min(profit,default=0),
              extra=len(extra),extra_pnl=sum(x['pnl'] for x in extra),watch=since is not None)
    return st,nav,orders,events,daily,health


def diagnostic(px,items,learning,book,a,b,orders,dest):
    by_key = {(px.days[s.i],px.codes[s.j],s.key):s for s in items}
    baseline = [x for x in orders if x['qty']]
    total = sum(x['pnl'] for x in baseline)
    paths,paired = [],[]
    key = lambda x:(x['signal'],x['code'],x['key'])
    fixed = {key(x) for x in baseline}
    for row in baseline:
        s = by_key[key(row)]
        info = dict(signal=row['signal'],code=row['code'],key=s.key,role=row['role'],direct=row['pnl'])
        alt = isolated(px,s,b,row)
        paired.append(dict(info,horizon=alt['horizon'],end=alt['end'],delta=alt['pnl']-row['pnl']))
        if row['role']=='机会':
            st,_,other,*_ = replay(px,book,a,b,MAIN,learning,omit=(s.i,s.j,s.key))
            assert not st['issue']
            changed = {key(x) for x in other if x['qty']}
            diff = total-(st['end']-CAP)
            paths.append(dict(info,contribution=diff,later=diff-row['pnl'],added=len(changed-fixed),
                              lost=len(fixed-changed)-1,alternate_end=st['end'],pause=st['pause']))
    for name,rows in [('逐笔撤去机会仓',paths),('固定买点延持',paired)]:
        pd.DataFrame(rows).to_csv(dest/f'{name}.csv',index=False,encoding='utf-8-sig')


def assess(stats,curves,random,label,late):
    columns = []
    for name in MODES:
        nav = curves[name].astype(float)
        columns.extend([nav,*(CAP*nav/curves[k] for k in REF)])
    adjusted = study.adjusted_p(np.column_stack(columns)).reshape(-1,4)
    for name,p in zip(MODES,adjusted,strict=True):
        st = stats[name]
        g = random[random['mode']==name]
        st['p90'] = float(g.net.quantile(.9)) if g.issue.eq('').all() else None
        st['adjusted'] = p.tolist()
        failed = m.r.failures(st,stats[r.BASE],label=='连续')
        failed.extend('未超'+k for k in REF[1:] if st['net']<=stats[k]['net'])
        if label=='连续':
            high = st['stress']['三倍滑点']
            lag = late[name]['stress']['买入晚一天']
            st['targets'] = {'年化':st['cagr']>5,'回撤':st['drawdown']<=5.25,'利用率':st['usage']>8,
                             '连亏':st['streak']<=8,'机会仓':st['extra_pnl']>0,
                             '三倍滑点':high['net']>0 and not high['pause'] and not high['issue'],
                             '后段延迟':lag['net']>late[MAIN]['stress']['买入晚一天']['net'] and not lag['pause'] and not lag['issue']}
            failed.extend(k for k,v in st['targets'].items() if not v)
            if st['trimmed']<=0 or st['trimmed']<max(stats[k]['trimmed'] for k in REF):
                failed.append('去极端未过')
        st['failed'] = failed


def evaluate(px,label,dest,prior,late):
    prev = pd.read_csv(OLD/f'{label}权益.csv')
    reference = pd.read_csv(OLD/f'{label}订单.csv')
    a,b = px.days.index(prev.day.iloc[0]),px.days.index(prev.day.iloc[-1])+1
    assert prev.day.tolist()==px.days[a:b]
    items,groups = [],defaultdict(list)
    for x in pd.read_csv(OLD/f'{label}信号.csv').itertuples():
        s = r.Signal(*(getattr(x,k) for k in r.Signal.__dataclass_fields__))
        assert a<=s.i<b-25 and px.codes[s.j]==x.code and px.days[s.i]==x.signal
        items.append(s)
        groups[s.key,x.signal[:4]].append(s)
    book = m.schedule(s for s in items if s.keep)
    learning = learn(px,items,a,b)
    samples,scores = learning
    evidence,compat = [],[]
    for s in items:
        x = samples[s]
        n,mean,latest = scores[s.i,bucket(s)]
        info = dict(signal=px.days[s.i],code=px.codes[s.j],key=s.key)
        evidence.append(dict(info,keep=s.keep,group=bucket(s)[1],n_prior=n,mean_prior=mean,latest=latest,
                             qty=x['qty'],reason=x['reason'],end=x.get('end'),pnl=x.get('pnl'),risk=x.get('risk')))
        if s.keep:
            for level in (0,1,2):
                old,why = r.plan(s,'六项合用',CAP,CAP,0,level,10)
                new,reason = r.plan(s,MAIN,CAP,CAP,0,level,10)
                cost = reason or filter_order(s,'C',[],0,0,new,n,mean)
                joint = reason or filter_order(s,'QC',[],0,0,new,n,mean)
                compat.append(dict(info,percent=100-25*level,old=why or '可行',cost=cost or '可行',joint=joint or '可行'))
    stats,curves,random = {},{},[]
    outputs = {'订单':[],'资金':[],'持仓':[],'观察':[],'学习':evidence,'兼容':compat}
    for name in (*REF,*MODES):
        for case in ('',*study.STRESS):
            st,nav,orders,events,daily,health = replay(px,book,a,b,name,learning,case,True)
            if st['issue']:
                raise ValueError((label,name,case,st['issue']))
            if name in REF:
                old = prior[name]['stress'][case] if case else prior[name]
                assert all(v==old[k] for k,v in st.items() if k in old and k!='counts'),(label,name,case)
                ref = reference[(reference['mode']==name)&(reference.case==(case or '常规'))].drop(columns='case')
                pd.testing.assert_frame_equal(pd.DataFrame(orders)[ref.columns],ref.reset_index(drop=True),
                                              check_dtype=False,check_exact=True)
                if not case:
                    np.testing.assert_array_equal(nav,prev[name])
                    if name==MAIN and label=='连续':
                        diagnostic(px,items,learning,book,a,b,orders,dest)
            if not case:
                stats[name],curves[name] = st,nav
                st.update(annual={},stress={})
                last = CAP
                for year,g in prev.groupby(prev.day.str[:4]):
                    end = int(nav[g.index[-1]])
                    st['annual'][year] = 100*(end/last-1)
                    last = end
            else:
                stats[name]['stress'][case] = st
            for k,rows in [('订单',orders),('资金',daily),('持仓',events),('观察',health)]:
                outputs[k].extend(dict(x,mode=name,case=case or '常规') for x in rows)
    quotas = [(g,sum(s.keep for s in g)) for g in groups.values()]
    rng = np.random.default_rng(study.SEED)
    for rep in range(100):
        sample = m.schedule(g[i] for g,n in quotas for i in rng.choice(len(g),n,replace=False))
        for name in stats:
            st = replay(px,sample,a,b,name,learning)[0]
            random.append(dict(rep=rep,mode=name,net=st['net'],n=st['n'],pause=st['pause'],issue=st['issue']))
    outputs['随机'] = random
    assess(stats,curves,pd.DataFrame(random),label,late)
    pd.DataFrame(curves,index=prev.day).to_csv(dest/f'{label}权益.csv',encoding='utf-8-sig')
    for key,rows in outputs.items():
        pd.DataFrame(rows).to_csv(dest/f'{label}{key}.csv',index=False,encoding='utf-8-sig')
    return stats


def run():
    reg = ROOT/'registration.json'
    data = json.loads(reg.read_bytes())
    assert data['groups']==list(MODES.values()) and data['seed']==study.SEED
    inputs = data['inputs']
    for f,v in inputs.items():
        if base.digest(r.HOME/f)!=v:
            raise ValueError(f)
    dest = ROOT/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    inputs.update({str(f.relative_to(r.HOME)):base.digest(f) for f in (reg,Path(__file__))})
    base.save(dest/'lock.json',inputs)
    print(dest,flush=True)
    prior = json.loads((OLD/'results.json').read_bytes())
    results = {}
    for source,labels in [(study.history.ROOT,m.LABELS[:4]),(m.r.r6.OLD/'holdout',m.LABELS[4:])]:
        px = base.Panel(*study.history.load_bars(source))
        for label in labels:
            results[label] = evaluate(px,label,dest,prior[label],results.get('后段'))
            print(label,'三基准复现',[round(v['cagr'],3) for v in results[label].values()],flush=True)
        del px
    base.save(dest/'results.json',results)


if __name__=='__main__':
    run()
