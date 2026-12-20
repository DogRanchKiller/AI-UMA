"""灵活单仓逐日回放。金额为分，所有信号在收盘后决策。"""
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
import json
from math import ceil
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r13 as prev, evo_r12 as r, evo_r11 as m, evo_r1 as base, evo_r2 as study

ROOT = prev.ROOT.parent/'evo-r14'
OLD = prev.ROOT/'20261220-210412-725864'
AUX = ROOT.parent/'evo-r9'
CAP = prev.CAP
BASE = '灵活单仓'
MODES = {BASE:'','市场过滤':'M','量价过滤':'V','行业资金':'F','平价开盘':'E','连亏冷静':'L',
         '利润保护':'P','弱势退出':'W','低位突破':'B','错过补位':'A','市场量价':'MV','市场冷静':'ML',
         '量价保护':'MVLP','量价双退出':'MVLPW','逐年选择':'Y'}


@dataclass(frozen=True)
class Signal(m.Signal):
    blocked: str = ''
    flat_bp: int = 700


def signals(px,label):
    sector = pd.read_csv(AUX/'sector.csv').set_index(['signal','code']).to_dict('index')
    flow = pd.read_csv(AUX/'flow.csv')
    nets = flow[flow.valid].set_index(['day','code']).net.to_dict()
    items,features = [],[]
    for x in pd.read_csv(prev.OLD/f'{label}信号.csv').itertuples():
        i,j = x.i,x.j
        assert px.days[i]==x.signal and px.codes[j]==x.code
        breadth = float(px.breadth[i-4:i+1].mean())
        ratio = float(px.volume[i,j]/px.volume[i-5:i,j].mean())
        rise = float((px.close[i-4:i+1,j]/px.preclose[i-4:i+1,j]).prod()-1)
        peer = sector.get((x.signal,x.code))
        assert not peer or peer['asof']<x.signal
        money = [nets.get((d,x.code)) for d in px.days[i-2:i+1]]
        out = None not in money and sum(y<0 for y in money)>=2 and sum(money)<0
        blocked = ''
        if breadth<.35 or (x.key=='C2' and breadth>=.55):
            blocked += 'M'
        if (x.soft and ratio>=1.5) or rise>.15+1e-12:
            blocked += 'V'
        if (peer and peer['relative']<=-2) or out:
            blocked += 'F'
        s = Signal(i,j,x.key,x.limit,x.keep,x.distance,x.weak,blocked,m.distance(px,i,j,int(px.close[i,j])))
        items.append(s)
        features.append(dict(vars(s),signal=x.signal,code=x.code,breadth=breadth,volume_ratio=ratio,rise=rise,
                             relative=peer['relative'] if peer else None,net3=sum(money) if None not in money else None))
    return items,features


def breakout(px,a,b,items,diagnose):
    pool,coverage = {},[]
    selected = defaultdict(set)
    for s in items:
        if s.keep:
            selected[s.i].add(s.j)
    for t in range(a+20,b-25):
        valid = px.market[t-20:t+1].all(0)&(px.preclose[t-19:t+1]==px.close[t-20:t]).all(0)
        high = px.high[t-20:t].max(0).astype('int64')
        low = px.low[t-20:t].min(0).astype('int64')
        c,pre = px.close[t].astype('int64'),px.preclose[t].astype('int64')
        ok = (valid&(100*high<=115*low)&(c>high)&(c*100>=102*pre)&(c*100<=107*pre)
              &(px.volume[t]>=1.5*px.volume[t-5:t].mean(0))&(px.amount[t]>=2e8)&(2*c>=px.high[t]+px.low[t]))
        js = sorted(np.flatnonzero(ok).tolist(),key=lambda j:-px.amount[t,j])
        if js:
            pool[t] = []
            for j in js:
                limit = (int(c[j])*101+50)//100
                pool[t].append(Signal(t,j,'B',limit,j==js[0],m.distance(px,t,j,limit),False))
        if diagnose:
            # 未来收益只进入遗漏诊断，绝不传回下单条件。
            w = slice(t+1,t+6)
            known = valid&px.market[w].all(0)
            future = np.divide(px.close[w],px.preclose[w],out=np.ones_like(px.close[w],float),where=px.preclose[w]>0).prod(0)
            orig = np.zeros_like(valid)
            orig[list(selected[t])] = True
            top = np.zeros_like(valid)
            top[js[:1]] = True
            for group,mask in [('全主板',valid),('原入选',orig&valid),('突破达标',ok),('突破首位',top)]:
                sample = known&mask
                coverage.append(dict(day=px.days[t],group=group,total=int(mask.sum()),known=int(sample.sum()),
                                     surge=int((sample&(future>=1.1-1e-12)).sum()),flat_down=int((sample&(future<=1+1e-12)).sum())))
    return pool,coverage


def enter(px,p,t,case,slip,minute):
    s,x = p['s'],p['row']
    j = s.j
    if minute is not None:
        price = minute[s]
        if not price:
            x.update(day=px.days[t],qty=0,entry=0,reason='分时未成交')
            return 0
        assert price<=s.limit and price<int(px.lu[t,j])
        x.update(day=px.days[t],qty=x['planned_qty'],reason='',entry=price,credit=0,reserved=x['risk'],
                 stop=m.stop_price(price,x['bp']),buy_fee=m.fee(x['planned_qty']*price,slip))
        p.update(entry=price,mark=price,pending='')
        cost = x['buy_fee']+price*x['qty']
    else:
        method = 'C' if s.key=='C2' else 'A' if s.key=='E1' and 'E' in x['rules'] else 'B'
        qty,price,why = base.buy(px,s.i,t,j,method,x['budget'],case)
        x.update(day=px.days[t],qty=qty,entry=price,reason=why)
        if why:
            return 0
        stop = m.stop_price(s.limit,x['bp'])
        x.update(credit=0,buy_fee=m.fee(qty*price,slip),stop=m.stop_price(price,x['bp']),
                 reserved=qty*(s.limit-stop)+m.fee(qty*s.limit,slip)+m.fee(qty*stop,slip))
        p.update(entry=price,mark=price,pending='')
        cost = x['buy_fee']+qty*price
    p['best'] = p['entry']
    return cost


def advance(px,t,p,slip,late):
    x,j = p['row'],p['s'].j
    old = p['mark']
    gain,mv,action,adj = m.advance(px,t,p,slip,late)
    if adj:
        p['best'] = round(p['best']*int(px.preclose[t,j])/old)
    if mv and not px.halt[t,j] and not p['pending']:
        close = p['mark']
        p['best'] = max(p['best'],close)
        if 'P' in x['rules'] and p['best']*100>=106*p['entry'] and 2*close<=p['best']+p['entry']:
            p['pending'] = '利润保护'
        elif 'W' in x['rules'] and t-p['start']>=3 and close<min(p['entry'],px.ma5[t,j]):
            p['pending'] = '弱势退出'
    return gain,mv,action,adj


def replay(px,book,extra,a,b,name,years=None,case='',detail=False,omit=(),minute=None):
    slip = 30 if case=='三倍滑点' else 10
    cash = peak = CAP
    pause = issue = ''
    p = queue = None
    orders,events,daily,profit = [],[],[],[]
    counts = Counter()
    streak = longest = 0
    cool_until = -1
    market = np.zeros(b-a,dtype=np.int64)
    nav = np.empty_like(market)
    for t in range(a,b):
        day = px.days[t]
        rules = years[day[:4]] if name=='逐年选择' else MODES[name]
        missed = False
        if queue and t==queue['start']:
            debit = enter(px,queue,t,case,slip,minute)
            if debit:
                cash -= debit
                p = queue
            else:
                x = queue['row']
                counts[x['reason']] += 1
                missed = x['key']!='B' and x['reason']=='超价或未穿价'
                if x['reason']=='缺价':
                    issue = day+'缺价'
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
                if streak>=3:
                    cool_until = t+4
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
            if ('B' in rules or ('A' in rules and missed and not choices)) and t in extra:
                choices = (*choices,extra[t])
            for s in choices:
                if (t,s.j,s.key) in omit or (minute is not None and s not in minute):
                    continue
                if 'L' in rules and t<=cool_until:
                    counts['冷静'] += 1
                    continue
                if any(k in rules for k in s.blocked):
                    counts['筛选'] += 1
                    continue
                flat = 'E' in rules and s.key=='E1'
                if flat:
                    s = replace(s,limit=int(px.close[t,s.j]),distance=s.flat_bp)
                row,why = r.plan(s,prev.MAIN,equity,cash,0,0,slip)
                if why:
                    counts[why] += 1
                    continue
                row.update(mode=name,signal=day,code=px.codes[s.j],key=s.key,limit=s.limit,role='主仓',
                           horizon=3 if s.key=='C2' else 10,rules=rules)
                orders.append(row)
                queue = dict(s=s,row=row,start=t+1+int(case=='买入晚一天'))
                break
        if detail:
            daily.append(dict(day=day,equity=equity,cash=cash,value=mv,held=int(bool(p)),waiting=int(bool(queue)),
                              frozen=queue['row']['budget'] if queue else 0,peak=peak,level=0,streak=streak,
                              reserved=p['row']['reserved'] if p else queue['row']['risk'] if queue else 0))
    if p or queue:
        issue = issue or '未结'
    path = np.r_[CAP,nav]
    span = (pd.Timestamp(px.days[b-1])-pd.Timestamp(px.days[a])).days/365.2425
    top = sum(sorted((x for x in profit if x>0),reverse=True)[:ceil(len(profit)/20)])
    st = dict(net=100*(equity/CAP-1),end=equity,cagr=100*((equity/CAP)**(1/span)-1),n=len(profit),
              usage=float(100*(market/nav).mean()),max_usage=float(100*(market/nav).max()),
              trimmed=100*((equity-top)/CAP-1),top=top,drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()),
              fees=sum(x.get('fees',0) for x in orders if x.get('qty')),wins=sum(x>0 for x in profit),streak=longest,
              pause=pause,issue=issue,counts=dict(counts),beyond=sum(x.get('excess',0)>0 for x in orders),worst=min(profit,default=0))
    return st,nav,orders,events,daily


def annual_stats(days,nav,orders):
    last = CAP
    rows = {}
    for year,g in days.groupby(days.str[:4]):
        values = np.r_[last,nav[g.index]]
        dd = float(100*(1-values/np.maximum.accumulate(values)).max())
        streak = longest = 0
        for x in orders:
            if x.get('end','').startswith(year):
                streak = streak+1 if x['pnl']<0 else 0
                longest = max(longest,streak)
        end = int(values[-1])
        net = 100*(end/last-1)
        rows[year] = dict(net=net,drawdown=dd,streak=longest,score=net-dd-.5*max(longest-5,0))
        last = end
    return rows


def select(annual):
    chosen = {}
    for year in annual[BASE]:
        past = [y for y in annual[BASE] if y<year]
        best = BASE
        if len(past)>=2:
            best = max(list(MODES)[:10],key=lambda k:sum(annual[k][y]['score'] for y in past))
        chosen[year] = MODES[best]
    return chosen


def evaluate(px,label,dest,prior):
    ref = pd.read_csv(OLD/f'{label}权益.csv')
    a,b = px.days.index(ref.day.iloc[0]),px.days.index(ref.day.iloc[-1])+1
    assert px.days[a:b]==ref.day.tolist()
    original = pd.read_csv(OLD/f'{label}订单.csv')
    original = original[original['mode']=='空席对照']
    items,features = signals(px,label)
    book = m.schedule(s for s in items if s.keep)
    pool,coverage = breakout(px,a,b,items,label=='连续')
    extra = {t:g[0] for t,g in pool.items()}
    data = {'信号':features,'突破':[dict(vars(s),signal=px.days[t],code=px.codes[s.j]) for t,g in pool.items() for s in g],
            '资金':[],'订单':[],'持仓':[],'随机':[]}
    stats,curves,annual,years = {},{},{},{}
    for name in MODES:
        if name=='逐年选择':
            years = select(annual)
        for case in ('',*study.STRESS):
            st,nav,orders,events,daily = replay(px,book,extra,a,b,name,years,case,True)
            if st['issue']:
                raise ValueError((label,name,case,st['issue']))
            if name==BASE:
                target = prior['stress'][case] if case else prior
                assert all(target[k]==z for k,z in st.items() if k!='counts'),(label,case)
                cols = ['signal','code','key','limit','planned_qty','budget','risk','day','entry','qty','stop',
                        'reserved','end','sale','fees','credit','pnl','reason','excess']
                old = original[original.case==(case or '常规')][cols].reset_index(drop=True)
                pd.testing.assert_frame_equal(pd.DataFrame(orders)[cols],old,check_dtype=False,check_exact=True)
                if not case:
                    np.testing.assert_array_equal(nav,ref['空席对照'])
            if not case:
                stats[name],curves[name] = st,nav
                annual[name] = annual_stats(ref.day,nav,orders)
                st.update(annual={y:x['net'] for y,x in annual[name].items()},stress={})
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
        alt = {t:g[rng.integers(len(g))] for t,g in pool.items()}
        for name in MODES:
            st = replay(px,sample,alt,a,b,name,years)[0]
            data['随机'].append(dict(mode=name,rep=rep,net=st['net'],pause=st['pause'],issue=st['issue']))
    random = pd.DataFrame(data['随机'])
    tests = []
    for name in list(MODES)[1:]:
        nav = curves[name].astype(float)
        tests.extend((nav,CAP*nav/curves[BASE]))
    for name,p in zip(list(MODES)[1:],study.adjusted_p(np.column_stack(tests)).reshape(-1,2),strict=True):
        st = stats[name]
        g = random[random['mode']==name]
        st['p90'] = float(g.net.quantile(.9)) if g.issue.eq('').all() else None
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
        data['遗漏'] = coverage
        data['错过'] = []
        for name in (BASE,max(list(MODES)[1:],key=lambda k:stats[k]['cagr'])):
            rows = [x for x in data['订单'] if x['mode']==name and x['case']=='常规' and x.get('pnl',0)>0]
            top = sorted(rows,key=lambda x:-x['pnl'])[:ceil(stats[name]['n']/20)]
            for group in [[x] for x in top]+[top]:
                omit = {(px.days.index(x['signal']),px.index[x['code']],x['key']) for x in group}
                st,_,o,_,_ = replay(px,book,extra,a,b,name,years,omit=omit)
                assert not st['issue'] and sum(x.get('pnl',0) for x in o)==st['end']-CAP
                data['错过'].append(dict(mode=name,signal=group[0]['signal'] if len(group)==1 else '同时',
                    code=group[0]['code'] if len(group)==1 else '',direct=sum(x['pnl'] for x in group),
                    delta=st['end']-stats[name]['end'],**{k:st[k] for k in ('end','net','n','drawdown','streak','pause')}))
    data['年度'] = [dict(mode=k,year=y,selected=years[y],**row) for k,g in annual.items() for y,row in g.items()]
    pd.DataFrame(curves,index=ref.day).to_csv(dest/f'{label}权益.csv',encoding='utf-8-sig')
    for k,rows in data.items():
        pd.DataFrame(rows).to_csv(dest/f'{label}{k}.csv',index=False,encoding='utf-8-sig')
    return stats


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
            result[label] = evaluate(px,label,dest,prior[label]['空席对照'])
            print(label,'复现',[round(s['cagr'],4) for s in result[label].values()],flush=True)
        del px
    base.save(dest/'results.json',result)


if __name__=='__main__':
    run()
