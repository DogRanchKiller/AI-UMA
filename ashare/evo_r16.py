"""R16 隔离单仓研究。金额为分，缺口和保护距离为基点。"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
import json
from math import ceil
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r15 as prev, evo_r14 as v
from .evo_r14 import BASE, CAP, base, m, r, study

ROOT = prev.ROOT.parent/'evo-r16'
OLD = prev.ROOT/'20261220-214407-885631'
MODES = {BASE:'','本金封顶':'F','二次精选':'Q','弱市择强':'M','缺口预留':'J','趋势退出':'T',
         '动态恢复':'R','普跌修复':'N','同日择优':'C','封顶预留':'FJ','环境恢复':'MR',
         '择优修复':'CN','预留退出':'JT','环境互补':'MRCN','综合互补':'JMRTCN'}


@dataclass(frozen=True)
class Signal(m.Signal):
    quality: bool
    falling: bool
    gap: int


def feature(px,i,j,key,keep,limit,bp,relative,prior):
    c = int(px.close[i,j])
    high,low = int(px.high[i,j]),int(px.low[i,j])
    liquid = px.volume[i,j]>=px.volume[i-5:i,j].mean()
    if prior is None:
        prior = 2*c>=high+low and c>=px.ma5[i,j]
    quality = bool(prior and sum((relative>=2,liquid,3*c>=2*high+low))>=2)
    w = slice(i-19,i+1)
    breadth = px.breadth[w]
    weak = bool(breadth.mean()<.45 or (breadth[-5:]<.25).sum()>=2)
    falling = bool(breadth[-5:].mean()<min(.45,breadth[-10:-5].mean()))
    gap = 200
    if px.market[w,j].all():
        pre = px.preclose[w,j].astype('int64')
        drops = (np.maximum(0,pre-px.open[w,j])*10000+pre-1)//pre
        gap = int(np.partition(drops,-2)[-2])+50*int(np.median(px.amount[w,j])<2e8)
    return Signal(i,j,key,limit,keep,bp,weak,quality,falling,gap)


def signals(px,label,a,b):
    original = pd.read_csv(OLD/f'{label}信号.csv')
    relative = pd.read_csv(prev.OLD/f'{label}信号.csv')[['signal','code','key','relative']]
    items,pool = [],{}
    for x in original.merge(relative,on=['signal','code','key'],how='left',validate='one_to_one').itertuples():
        assert px.days[x.i]==x.signal and px.codes[x.j]==x.code and a<=x.i<b-25
        items.append(feature(px,x.i,x.j,x.key,x.keep,x.limit,x.distance,x.relative,x.strong))
    selected = m.schedule(s for s in items if s.keep)
    for i in range(a+20,b-25):
        if px.breadth[i-1]>=.25 or px.breadth[i]<.55:
            continue
        close,pre = px.close[i].astype('int64'),px.preclose[i].astype('int64')
        vol = px.volume[i-5:i].mean(0)
        eligible = (px.market[i-20:i+1].all(0)&(px.preclose[i-19:i+1]==px.close[i-20:i]).all(0)
                    &(px.close[i-1]<px.ma5[i-1])&(close>=px.ma5[i])&(100*close>=102*pre)
                    &(100*close<=106*pre)&(3*close>=2*px.high[i]+px.low[i])
                    &(px.amount[i]>=2e8)&(px.volume[i]>=vol)&(vol>0))
        for s in selected.get(i,()):
            eligible[s.j] = False
        js = sorted(np.flatnonzero(eligible).tolist(),key=lambda j:-float(px.volume[i,j])/vol[j])
        if js:
            pool[i] = []
            for j in js:
                limit = (int(close[j])*101+50)//100
                pool[i].append(feature(px,i,j,'N',j==js[0],limit,m.distance(px,i,j,limit),np.nan,None))
    return items,pool


def plan(s,rules,equity,peak,streak,slip):
    row,why = r.plan(s,v.prev.MAIN,equity,equity,0,0,slip)
    if why:
        return None,why
    share = min(row['cap'],CAP//100) if 'F' in rules else row['cap']
    if 'R' in rules and s.falling and (equity*100<=peak*97 or streak>=3):
        share = min(share,equity*3//400)
    cushion = (s.limit*s.gap+9999)//10000 if 'J' in rules else 0
    qty = row['planned_qty']
    stop = m.stop_price(s.limit,s.distance)
    while row['risk']+qty*cushion>share:
        qty -= 100
        if not qty:
            return None,'预留后不足一手'
        budget = qty*s.limit+m.fee(qty*s.limit,slip)
        row.update(planned_qty=qty,budget=budget,risk=budget-qty*stop+m.fee(qty*stop,slip))
    row.update(share=share,cushion=qty*cushion,streak_before=streak,quality=s.quality,weak=s.weak,
               falling=s.falling,gap=s.gap,limit=s.limit,key=s.key,rules=rules,horizon=10 if s.key=='E1' else 3)
    return row,''


def advance(px,t,p,slip,late,nets):
    gain,mv,action,adj = v.advance(px,t,p,slip,late)
    x,j = p['row'],p['s'].j
    if mv and not p['pending'] and not px.halt[t,j] and x['key']=='E1' and 'T' in x['rules']:
        close = p['mark']
        if p['best']*100>=103*p['entry'] and close<min(px.ma5[t,j],px.preclose[t,j]):
            volume = px.volume[t,j]>=1.5*px.volume[t-5:t,j].mean() and 2*close<=px.high[t,j]+px.low[t,j]
            net = nets.get((px.days[t],x['code']))
            if volume or (net is not None and net<0):
                p['pending'] = '趋势退出'
                x.update(exit_signal=px.days[t],volume_exit=bool(volume),flow_exit=net is not None and net<0)
    return gain,mv,action,adj


def replay(px,book,extra,a,b,name,nets,case='',detail=False,omit=(),quotes=None):
    rules = MODES[name]
    slip = 30 if case=='三倍滑点' else 10
    cash = peak = CAP
    streak = longest = 0
    pause = ''
    p = queue = None
    orders,events,daily,profit = [],[],[],[]
    counts = Counter()
    nav = np.empty(b-a,dtype=np.int64)
    market = np.zeros_like(nav)
    for t in range(a,b):
        day = px.days[t]
        if queue and t==queue['start']:
            cost = prev.enter(px,queue,t,case,slip,quotes)
            if cost:
                cash -= cost
                p = queue
            else:
                reason = queue['row']['reason']
                if reason=='缺价':
                    raise ValueError((name,day,reason))
                counts[reason] += 1
            queue = None
        mv = 0
        if p:
            x = p['row']
            gain,mv,action,adj = advance(px,t,p,slip,case=='止损晚卖',nets)
            cash += gain
            if detail:
                events.append(dict(signal=x['signal'],code=x['code'],day=day,action=action,pending=p['pending'],
                                   value=mv,adjustment=adj,stop=m.stop_price(p['entry'],x['bp']),best=p['best']))
            if not mv:
                profit.append(x['pnl'])
                streak = streak+1 if x['pnl']<0 else 0
                longest = max(longest,streak)
                p = None
        equity = cash+mv
        nav[t-a],market[t-a] = equity,mv
        peak = max(peak,equity)
        if not pause and equity*100<=peak*93:
            pause = day
            if queue:
                queue['row'].update(day=day,qty=0,entry=0,reason='暂停撤单')
                queue = None
        if not pause and not p and not queue:
            choices = book.get(t,())
            if 'C' in rules and len(choices)>1:
                choices = sorted(choices,key=lambda s:not (s.key=='C2' and s.quality))
            if 'N' in rules and t in extra:
                choices = (*choices,extra[t])
            for s in choices:
                if s in omit or (quotes is not None and s not in quotes):
                    continue
                if ('Q' in rules or 'M' in rules and s.weak) and not s.quality:
                    counts['筛选'] += 1
                    continue
                row,why = plan(s,rules,equity,peak,streak,slip)
                if why:
                    counts[why] += 1
                    continue
                row.update(signal=day,code=px.codes[s.j])
                orders.append(row)
                queue = dict(s=s,original=s,row=row,start=t+1+int(case=='买入晚一天'))
                break
        if detail:
            daily.append(dict(day=day,equity=equity,cash=cash,value=mv,held=int(bool(p)),waiting=int(bool(queue)),
                              frozen=queue['row']['budget'] if queue else 0,peak=peak,level=0,streak=streak,
                              reserved=p['row']['reserved'] if p else queue['row']['risk'] if queue else 0))
    assert queue is None
    issue = ''
    if p:
        x = p['row']
        issue = '未结'
        x.update(reason='未结',pending=p['pending'],last_mark=p['mark'],open_value=mv,
                 floating=mv-x['entry']*x['qty']+x['credit']-x['buy_fee'])
    assert equity==CAP+sum(profit)+(x['floating'] if p else 0)
    st = dict(net=100*(equity/CAP-1),pause=pause,issue=issue)
    if not detail:
        return st
    span = (pd.Timestamp(px.days[b-1])-pd.Timestamp(px.days[a])).days/365.2425
    path = np.r_[CAP,nav]
    top = sum(sorted((x for x in profit if x>0),reverse=True)[:ceil(len(profit)/20)])
    st.update(end=equity,cagr=100*((equity/CAP)**(1/span)-1),n=len(profit),usage=float(100*(market/nav).mean()),
              max_usage=float(100*(market/nav).max()),trimmed=100*((equity-top)/CAP-1),top=top,
              drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()),fees=sum(x.get('fees',x.get('buy_fee',0)) for x in orders),
              wins=sum(x>0 for x in profit),streak=longest,counts=dict(counts),
              beyond=sum(x.get('excess',0)>0 for x in orders),worst=min(profit,default=0))
    return st,nav,orders,events,daily


def diagnose(px,book,a,b,best,data,nets):
    lookup = {(px.days[s.i],px.codes[s.j],s.key):s for g in book.values() for s in g}
    quotes = defaultdict(dict)
    for q in pd.read_csv(prev.OLD/'分时价格.csv').itertuples():
        s = lookup[q.signal,q.code,q.key]
        assert px.days[s.i+1]==q.day and s.limit==q.limit
        quotes[q.time][s] = q
    for key in ('C2','E1'):
        quotes[key+'晚五分'] = {s:quotes['0935'][s] if s.key==key else q for s,q in quotes['开盘'].items()}
    old = pd.read_csv(OLD/'连续分时.csv')
    old = old[old['mode']==BASE].set_index('time')
    data['分时'],data['分时订单'] = [],[]
    for name in (BASE,best):
        for time,g in quotes.items():
            assert len(g)==516 and g.keys()==quotes['开盘'].keys()
            st,nav,o,_,_ = replay(px,book,{},a,b,name,nets,detail=True,quotes=g)
            if time=='开盘':
                subset = m.schedule(s for rows in book.values() for s in rows if s in g)
                np.testing.assert_array_equal(nav,replay(px,subset,{},a,b,name,nets,detail=True)[1])
            if name==BASE:
                assert all(st[k]==old.at[time,k] for k in ('end','fees','streak','n'))
            data['分时'].append(dict(mode=name,time=time,coverage=len(g),**{k:y for k,y in st.items() if k!='counts'}))
            data['分时订单'].extend(dict(x,mode=name,time=time) for x in o)


def evaluate(px,label,dest,prior,nets):
    ref = pd.read_csv(OLD/f'{label}权益.csv')
    a,b = px.days.index(ref.day.iloc[0]),px.days.index(ref.day.iloc[-1])+1
    assert px.days[a:b]==ref.day.tolist()
    original = pd.read_csv(OLD/f'{label}订单.csv')
    original = original[original['mode']==BASE]
    items,pool = signals(px,label,a,b)
    book = m.schedule(s for s in items if s.keep)
    extra = {t:g[0] for t,g in pool.items()}
    all_signals = items+[s for g in pool.values() for s in g]
    data = {'信号':[dict(vars(s),signal=px.days[s.i],code=px.codes[s.j]) for s in all_signals],
            '资金':[],'订单':[],'持仓':[],'随机':[],'年度':[]}
    stats,curves = {},{}
    for name in MODES:
        for case in ('',*study.STRESS):
            st,nav,orders,events,daily = replay(px,book,extra,a,b,name,nets,case,True)
            if name==BASE:
                target = prior['stress'][case] if case else prior
                assert all(target[k]==z for k,z in st.items() if k!='counts'),(label,case)
                cols = ['signal','code','key','limit','planned_qty','budget','risk','day','entry','qty','stop',
                        'reserved','end','sale','fees','credit','pnl','reason','excess']
                old = original[original.case==(case or '常规')][cols].reset_index(drop=True)
                pd.testing.assert_frame_equal(pd.DataFrame(orders)[cols],old,check_dtype=False,check_exact=True)
                if not case:
                    np.testing.assert_array_equal(nav,ref[BASE])
            if not case:
                stats[name],curves[name] = st,nav
                annual = v.annual_stats(ref.day,nav,orders)
                data['年度'].extend(dict(mode=name,year=y,**row) for y,row in annual.items())
                st.update(annual={y:x['net'] for y,x in annual.items()},stress={})
            else:
                stats[name]['stress'][case] = st
            for k,rows in [('资金',daily),('订单',orders),('持仓',events)]:
                data[k].extend(dict(x,mode=name,case=case or '常规') for x in rows)
    groups = defaultdict(list)
    for s in items:
        groups[s.key,px.days[s.i][:4]].append(s)
    quotas = [(g,sum(s.keep for s in g)) for g in groups.values()]
    rng = np.random.default_rng(study.SEED)
    for rep in range(100):
        sample = m.schedule(g[i] for g,n in quotas for i in rng.choice(len(g),n,replace=False))
        alt = {}
        for t,g in pool.items():
            used = {s.j for s in sample.get(t,())}
            available = [s for s in g if s.j not in used]
            if available:
                alt[t] = available[rng.integers(len(available))]
        for name in MODES:
            data['随机'].append(dict(mode=name,rep=rep,**replay(px,sample,alt,a,b,name,nets)))
    random = pd.DataFrame(data['随机'])
    tests = []
    for name in list(MODES)[1:]:
        nav = curves[name].astype(float)
        tests.extend((nav,CAP*nav/curves[BASE]))
    for name,p in zip(list(MODES)[1:],study.adjusted_p(np.column_stack(tests)).reshape(-1,2),strict=True):
        st = stats[name]
        group = random[random['mode']==name]
        st['p90'] = float(group.net.quantile(.9)) if group.issue.eq('').all() else None
        st['adjusted'] = p.tolist()
        st['failed'] = m.r.failures(st,stats[BASE],label=='连续')
        if label=='连续':
            high = st['stress']['三倍滑点']
            criteria = {'年化':st['cagr']>5,'回撤':st['drawdown']<=5.25,'连亏':st['streak']<=8,
                        '利用率':st['usage']>8,'去极端':st['trimmed']>=stats[BASE]['trimmed'] and st['trimmed']>0,
                        '三倍滑点':high['net']>0 and not high['issue'] and not high['pause']}
            st['targets'] = criteria
            st['failed'].extend(k for k,ok in criteria.items() if not ok)
    if label=='连续':
        best = max(list(MODES)[1:],key=lambda k:stats[k]['cagr'])
        diagnose(px,book,a,b,best,data,nets)
        data['错过'] = []
        lookup = {(px.days[s.i],px.codes[s.j],s.key):s for s in all_signals if s.keep}
        for name in (BASE,best):
            done = [x for x in data['订单'] if x['mode']==name and x['case']=='常规' and x['qty']]
            top = sorted(done,key=lambda x:-x['pnl'])[:ceil(len(done)/20)]
            assert all(x['pnl']>0 for x in top)
            for g in [[x] for x in top]+[top]:
                omit = {lookup[x['signal'],x['code'],x['key']] for x in g}
                st = replay(px,book,extra,a,b,name,nets,detail=True,omit=omit)[0]
                data['错过'].append(dict(mode=name,signal=g[0]['signal'] if len(g)==1 else '同时',
                    code=g[0]['code'] if len(g)==1 else '',direct=sum(x['pnl'] for x in g),
                    **{k:st[k] for k in ('end','net','n','drawdown','streak','pause')}))
    pd.DataFrame(curves,index=ref.day).to_csv(dest/f'{label}权益.csv',encoding='utf-8-sig')
    for k,rows in data.items():
        pd.DataFrame(rows).to_csv(dest/f'{label}{k}.csv',index=False,encoding='utf-8-sig')
    return stats


def run():
    reg = ROOT/'registration.json'
    spec = json.loads(reg.read_bytes())
    assert spec['groups']==list(MODES.values())[1:] and spec['seed']==study.SEED
    inputs = spec['inputs']
    for f,value in inputs.items():
        if base.digest(r.HOME/f)!=value:
            raise ValueError(f)
    dest = ROOT/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    inputs.update({str(f.relative_to(r.HOME)):base.digest(f) for f in (reg,Path(__file__))})
    base.save(dest/'lock.json',inputs)
    print(dest,flush=True)
    prior = json.loads((OLD/'results.json').read_bytes())
    flow = pd.read_csv(v.AUX/'flow.csv')
    nets = flow[flow.valid].set_index(['day','code']).net.to_dict()
    result = {}
    for source,labels in [(study.history.ROOT,m.LABELS[:4]),(m.r.r6.OLD/'holdout',m.LABELS[4:])]:
        px = base.Panel(*study.history.load_bars(source))
        for label in labels:
            result[label] = evaluate(px,label,dest,prior[label][BASE],nets)
            print(label,'复现',[round(s['cagr'],4) for s in result[label].values()],flush=True)
        del px
    base.save(dest/'results.json',result)


if __name__=='__main__':
    run()
