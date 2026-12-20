"""R15 灵活单仓。沿用封存信号与 R14 交易会计，金额单位为分。"""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
import json
from math import ceil
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r14 as v, evo_r14_minute as minute
from .evo_r14 import BASE, CAP, base, m, r, study

ROOT = v.ROOT.parent/'evo-r15'
OLD = v.ROOT/'20261220-212205-606718'
MODES = {BASE:'','强势精选':'S','趋势延长':'T','强势延长':'H','连亏择强':'G','回暖恢复':'R',
         '回本保护':'D','强势低吸':'L','短窗定仓':'U','延长保护':'TD','择强延长':'GH',
         '回暖保护':'RD','低吸定仓':'LU','择强延长保护':'GHD','综合管理':'GHDLU'}


@dataclass(frozen=True)
class Signal(m.Signal):
    strong: bool
    fading: bool
    recovered: bool
    dip: int
    dip_bp: int
    tight: int
    dip_tight: int


def features(px,x):
    i,j = x.i,x.j
    c = int(px.close[i,j])
    breadth = px.breadth[i-9:i+1]
    fading = bool(breadth[5:].mean()<.45 or breadth[5:].mean()<breadth[:5].mean())
    recovered = bool(breadth[-1]>=.5 and breadth[-3:].mean()>=breadth[-6:-3].mean())
    strong = sum((2*c>=px.high[i,j]+px.low[i,j],c>=px.ma5[i,j],x.relative>=2))>=2
    dip = (98*c+50)//100 if x.key=='C2' else x.limit
    bp = m.distance(px,i,j,dip)
    tight,dip_tight = x.distance,bp
    if px.market[i-19:i+1,j].all() and np.array_equal(px.preclose[i-18:i+1,j],px.close[i-19:i,j]):
        w = slice(i-9,i+1)
        pre = px.preclose[w,j]
        vol = 1.5*float(((np.maximum(px.high[w,j],pre)-np.minimum(px.low[w,j],pre))/pre).mean())
        support = int(px.low[i-2:i+1,j].min())-1
        tight,dip_tight = [min(old,max(300,ceil(10000*max(vol,(lim-support)/lim)-1e-9)))
                           for lim,old in [(x.limit,x.distance),(dip,bp)]]
    return Signal(i,j,x.key,x.limit,x.keep,x.distance,x.weak,bool(strong),fading,recovered,dip,bp,tight,dip_tight)


def decide(s,rules,streak):
    if ('S' in rules and not s.strong) or (streak>=3 and (
            'G' in rules and s.fading and not s.strong or 'R' in rules and not s.recovered)):
        return None
    if not s.strong:
        return s
    if 'L' in rules and s.key=='C2':
        return replace(s,limit=s.dip,distance=s.dip_tight if 'U' in rules else s.dip_bp)
    return replace(s,distance=s.tight) if 'U' in rules else s


def enter(px,p,t,case,slip,quotes):
    s,x,original = p['s'],p['row'],p['original']
    if quotes is not None:
        assert not case
        q = quotes[original]
        price = minute.execution(s,q.op,q.low,px.lu[t,s.j],px.ld[t,s.j]) if q.eligible and q.op else 0
        return v.enter(px,p,t,case,slip,{s:price})
    if s.limit==original.limit:
        return v.enter(px,p,t,case,slip,None)
    qty,price,why = m.last.buy(px,original,t,s.limit,x['planned_qty'],x['budget'],case)
    if why:
        x.update(day=px.days[t],qty=0,entry=0,reason=why)
        return 0
    stop = m.stop_price(s.limit,x['bp'])
    risk = qty*(s.limit-stop)+m.fee(qty*s.limit,slip)+m.fee(qty*stop,slip)
    x.update(day=px.days[t],qty=qty,entry=price,reason='',credit=0,stop=m.stop_price(price,x['bp']),
             reserved=risk,buy_fee=m.fee(price*qty,slip))
    p.update(entry=price,mark=price,best=price,pending='')
    return price*qty+x['buy_fee']


def advance(px,t,p,slip,late):
    gain,value,action,adj = v.advance(px,t,p,slip,late)
    x,j = p['row'],p['s'].j
    if value and not px.halt[t,j] and not p['pending']:
        rules,close,entry = x['rules'],p['mark'],p['entry']
        below = close<px.ma5[t,j]
        if 'D' in rules and p['best']*10000>=entry*(10000+x['bp']) and below and close<=entry:
            p['pending'] = '回本保护'
        elif x['extended']:
            p['below'] = p.get('below',0)+1 if below else 0
            if p['below']>=2:
                p['pending'] = '延长破线'
        elif ('T' in rules or 'H' in rules and x['strong']) and t-p['start']==x['horizon']-1:
            if close*100>=103*entry and close>=px.ma5[t,j]>=px.ma5[t-1,j]:
                x.update(horizon=x['horizon']+5,extended=px.days[t])
    return gain,value,action,adj


def replay(px,book,a,b,name,case='',detail=False,omit=(),quotes=None):
    rules = MODES[name]
    slip = 30 if case=='三倍滑点' else 10
    cash = peak = CAP
    streak = longest = 0
    pause = issue = ''
    p = queue = None
    orders,events,daily,profit = [],[],[],[]
    counts = Counter()
    nav = np.empty(b-a,dtype=np.int64)
    market = np.zeros_like(nav)
    for t in range(a,b):
        day = px.days[t]
        if queue and t==queue['start']:
            cost = enter(px,queue,t,case,slip,quotes)
            if cost:
                cash -= cost
                p = queue
            else:
                why = queue['row']['reason']
                counts[why] += 1
                if why=='缺价':
                    issue = day+why
            queue = None
        mv = 0
        if p:
            x = p['row']
            gain,mv,action,adj = advance(px,t,p,slip,case=='止损晚卖')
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
            for original in book.get(t,()):
                if original in omit or (quotes is not None and original not in quotes):
                    continue
                s = decide(original,rules,streak)
                if s is None:
                    counts['筛选'] += 1
                    continue
                row,why = r.plan(s,v.prev.MAIN,equity,cash,0,0,slip)
                if why:
                    counts[why] += 1
                    continue
                row.update(signal=day,code=px.codes[s.j],key=s.key,limit=s.limit,strong=s.strong,
                           horizon=3 if s.key=='C2' else 10,rules=rules,extended='',streak_before=streak)
                orders.append(row)
                queue = dict(s=s,original=original,row=row,start=t+1+int(case=='买入晚一天'))
                break
        if detail:
            daily.append(dict(day=day,equity=equity,cash=cash,value=mv,held=int(bool(p)),waiting=int(bool(queue)),
                              frozen=queue['row']['budget'] if queue else 0,peak=peak,level=0,streak=streak,
                              reserved=p['row']['reserved'] if p else queue['row']['risk'] if queue else 0))
    if p or queue:
        issue = issue or '未结'
    if issue:
        raise ValueError((name,case,issue))
    assert cash==CAP+sum(profit)
    if not detail:
        return dict(net=100*(cash/CAP-1),pause=pause,issue=issue)
    span = (pd.Timestamp(px.days[b-1])-pd.Timestamp(px.days[a])).days/365.2425
    path = np.r_[CAP,nav]
    top = sum(sorted((x for x in profit if x>0),reverse=True)[:ceil(len(profit)/20)])
    st = dict(net=100*(cash/CAP-1),end=cash,cagr=100*((cash/CAP)**(1/span)-1),n=len(profit),
              usage=float(100*(market/nav).mean()),max_usage=float(100*(market/nav).max()),
              trimmed=100*((cash-top)/CAP-1),top=top,drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()),
              fees=sum(x.get('fees',0) for x in orders if x.get('qty')),wins=sum(x>0 for x in profit),streak=longest,
              pause=pause,issue=issue,counts=dict(counts),beyond=sum(x.get('excess',0)>0 for x in orders),worst=min(profit,default=0))
    return st,nav,orders,events,daily


def evaluate(px,label,dest,prior):
    ref = pd.read_csv(OLD/f'{label}权益.csv')
    a,b = px.days.index(ref.day.iloc[0]),px.days.index(ref.day.iloc[-1])+1
    assert px.days[a:b]==ref.day.tolist()
    original = pd.read_csv(OLD/f'{label}订单.csv')
    original = original[original['mode']==BASE]
    signals = pd.read_csv(OLD/f'{label}信号.csv')
    items = [features(px,x) for x in signals.itertuples()]
    assert all(px.days[s.i]==x.signal and px.codes[s.j]==x.code and a<=s.i<b-25
               for s,x in zip(items,signals.itertuples(),strict=True))
    book = m.schedule(s for s in items if s.keep)
    data = {'信号':[dict(vars(s),signal=px.days[s.i],code=px.codes[s.j]) for s in items],
            '资金':[],'订单':[],'持仓':[],'随机':[],'年度':[]}
    stats,curves = {},{}
    for name in MODES:
        for case in ('',*study.STRESS):
            st,nav,orders,events,daily = replay(px,book,a,b,name,case,True)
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
        for name in MODES:
            data['随机'].append(dict(mode=name,rep=rep,**replay(px,sample,a,b,name)))
    random = pd.DataFrame(data['随机'])
    tests = []
    for name in list(MODES)[1:]:
        nav = curves[name].astype(float)
        tests.extend((nav,CAP*nav/curves[BASE]))
    for name,p in zip(list(MODES)[1:],study.adjusted_p(np.column_stack(tests)).reshape(-1,2),strict=True):
        st = stats[name]
        st['p90'] = float(random.loc[random['mode']==name,'net'].quantile(.9))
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
        diagnose(px,book,a,b,best,data)
    pd.DataFrame(curves,index=ref.day).to_csv(dest/f'{label}权益.csv',encoding='utf-8-sig')
    for k,rows in data.items():
        pd.DataFrame(rows).to_csv(dest/f'{label}{k}.csv',index=False,encoding='utf-8-sig')
    return stats


def diagnose(px,book,a,b,best,data):
    lookup = {(px.days[s.i],px.codes[s.j],s.key):s for g in book.values() for s in g}
    data['错过'],data['分时'],data['分时订单'] = [],[],[]
    for name in (BASE,best):
        filled = [x for x in data['订单'] if x['mode']==name and x['case']=='常规' and x['qty']]
        top = sorted(filled,key=lambda x:-x['pnl'])[:ceil(len(filled)/20)]
        for group in [[x] for x in top]+[top]:
            omit = {lookup[x['signal'],x['code'],x['key']] for x in group}
            st = replay(px,book,a,b,name,detail=True,omit=omit)[0]
            data['错过'].append(dict(mode=name,signal=group[0]['signal'] if len(group)==1 else '同时',
                code=group[0]['code'] if len(group)==1 else '',direct=sum(x['pnl'] for x in group),
                **{k:st[k] for k in ('end','net','n','drawdown','streak','pause')}))
    quotes = defaultdict(dict)
    for q in pd.read_csv(OLD/'分时价格.csv').itertuples():
        s = lookup[q.signal,q.code,q.key]
        assert q.day==px.days[s.i+1] and q.limit==s.limit
        quotes[q.time][s] = q
    assert all(quotes[k].keys()==quotes['开盘'].keys() for k in minute.TIMES)
    for key in ('C2','E1'):
        quotes[key+'晚五分'] = {s:quotes['0935'][s] if s.key==key else q for s,q in quotes['开盘'].items()}
    old = pd.read_csv(OLD/'分时汇总.csv').set_index('time')
    for name in dict.fromkeys([BASE,'强势低吸',best]):
        for time,available in quotes.items():
            st,nav,o,_,_ = replay(px,book,a,b,name,detail=True,quotes=available)
            if time=='开盘':
                restricted = m.schedule(s for g in book.values() for s in g if s in available)
                np.testing.assert_array_equal(nav,replay(px,restricted,a,b,name,detail=True)[1])
            if name==BASE and time in old.index:
                assert all(st[k]==old.at[time,k] for k in ('end','n','streak','fees'))
            data['分时'].append(dict(mode=name,time=time,coverage=len(available),**{k:z for k,z in st.items() if k!='counts'}))
            data['分时订单'].extend(dict(x,mode=name,time=time) for x in o)
    fixed = pd.read_csv(OLD/'分时固定.csv')
    cols = ['signal','code','qty']
    pair = fixed[fixed.time=='开盘'].merge(fixed[fixed.time=='0935'],on=cols,validate='one_to_one',suffixes=('_open','_late'))
    assert len(pair)==old.at['开盘','fixed_orders']
    pair['delta'] = pair.pnl_late-pair.pnl_open
    pair['key'] = pair.merge(pd.read_csv(OLD/'分时价格.csv').query('time=="开盘"')[['signal','code','key']],
                             on=['signal','code'],how='left',validate='one_to_one').key
    data['固定延迟'] = pair.to_dict('records')


def run():
    reg = ROOT/'registration.json'
    plan = json.loads(reg.read_bytes())
    assert plan['groups']==list(MODES.values())[1:] and plan['seed']==study.SEED
    inputs = plan['inputs']
    for f,value in inputs.items():
        if base.digest(r.HOME/f)!=value:
            raise ValueError(f)
    dest = ROOT/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    inputs.update({str(f.relative_to(r.HOME)):base.digest(f) for f in (reg,Path(__file__))})
    base.save(dest/'lock.json',inputs)
    print(dest,flush=True)
    prior = json.loads((OLD/'results.json').read_bytes())
    result = {}
    for source,labels in [(study.history.ROOT,m.LABELS[:4]),(m.r.r6.OLD/'holdout',m.LABELS[4:])]:
        px = base.Panel(*study.history.load_bars(source))
        for label in labels:
            result[label] = evaluate(px,label,dest,prior[label][BASE])
            print(label,'复现',[round(s['cagr'],4) for s in result[label].values()],flush=True)
        del px
    base.save(dest/'results.json',result)


if __name__=='__main__':
    run()
