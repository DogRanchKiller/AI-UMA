"""R10 单仓历史研究。价格、权益和费用按分记账。"""
from datetime import datetime
import json
from math import ceil
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r7 as r, evo_r9, evo_r10_signals as signals

ROOT = evo_r9.ROOT.parent/'evo-r10'
OLD = evo_r9.ROOT/'20261220-170121-976586'
SPEC = r.r2.paths.ROOT/'docs'/'第十轮买点频率与资金利用率R10.md'
BASE = evo_r9.BASE
CAP = r.CAPITAL
MODES = ('低波备选','强市企稳','卖后衔接','弹性低吸','回调退出','动态换股','扩充衔接','综合管理')


def buy(px,s,t,limit,qty,budget,stress):
    if s.key!='C2' or limit==s.limit:
        return r.r1.buy(px,s.i,t,s.j,'C' if s.key=='C2' else 'B',budget,stress)
    if stress=='半量成交':
        qty = qty//200*100
        if not qty:
            return 0,0,'半量不足一手'
    j = s.j
    for i in range(s.i+1,t+1):
        if px.halt[i,j] or px.st[i,j]:
            return 0,0,'停牌或ST'
        if not px.open[i,j]:
            return 0,0,'缺价'
        if px.preclose[i,j]!=px.close[i-1,j]:
            return 0,0,'除权换价'
    op = int(px.open[t,j])
    if op>=px.lu[t,j]:
        return 0,0,'涨停'
    if op>limit and (px.low[t,j]>=limit or limit<=px.ld[t,j]):
        return 0,0,'超价或未穿价'
    return qty,min(op,limit),''


def pullback(px,t,j):
    def decide(age,entry,peak,close):
        i = t+age
        if close<px.ma5[i,j] and px.relative[i,j]<=-2:
            amp = signals.amplitude(px,i-1,j)
            if amp is not None and peak-close>=peak*max(.03,2*amp):
                return '异常回调'
        return ''
    return decide


def rotate(px,t,j,row,log,targets,slip,peak):
    # 逐日只检查当晚流水，换股卖出后截断原交易余下的事件。
    for age in range(len(log)-1):
        i = t+age
        current = log[age]
        value = row['equity']+current['equity']
        peak = max(peak,value)
        if value*100<=peak*93:
            return None
        if not age:
            continue
        s = targets.get(i)
        if (not s or j==s.j or current['pending'] or px.close[i,j]>=px.ma5[i,j]
                or not px.market[i-2:i+1,[j,s.j]].all()):
            continue
        old,new = (px.close[i-2:i+1,[j,s.j]]/px.preclose[i-2:i+1,[j,s.j]]).prod(axis=0)
        if new<=1 or new-old<.03 or not r.r2.size(row['equity']+current['equity'],s.limit,100,slip)[0]:
            continue
        if px.halt[i+1,j] or px.open[i+1,j]<=px.ld[i+1,j]:
            row['swap_cancel'] = px.days[i+1]
            continue
        end = log[age+1]
        price = int(px.open[i+1,j])
        fee = r.r1.fee(row['qty']*price,slip)
        pnl = current['cash']+end['adjustment']+price*row['qty']-fee
        end.update(cash=pnl,equity=pnl,action='换股卖出',qty=0,pending='')
        del log[age+2:]
        row.update(reason='换股卖出',end=px.days[i+1],sale=price,sell_fee=fee,fees=row['buy_fee']+fee,
                   after=pnl,pnl=pnl,credit=sum(x['adjustment'] for x in log),target=px.codes[s.j])
        return s


def replay(px,book,a,b,mode,stress='',detail=False):
    expand = mode in MODES[6:]
    swap = mode in ('动态换股','综合管理')
    adaptive = mode in ('回调退出','综合管理')
    quick = expand or mode=='卖后衔接'
    allowed = {'C2','E1'}
    if expand or mode=='低波备选':
        allowed.add('备选')
    if expand or mode=='强市企稳':
        allowed.add('强市')
    slip = 30 if stress=='三倍滑点' else 10
    targets = {s.i:s for s in book if s.key=='E1'} if swap else {}
    nav = np.full(b-a,CAP,dtype=np.int64)
    market = np.zeros_like(nav)
    free,peak,equity = a,CAP,CAP
    pause = issue = ''
    orders,events,profit = [],[],[]
    fees = streak = longest = 0
    replacement = None
    pos = 0
    while (pos<len(book) or replacement) and not pause:
        switching = replacement is not None
        if switching:
            s,replacement = replacement,None
            plan = s.i+1
        else:
            s = book[pos]
            pos += 1
            plan = s.i
            if plan<free or s.key not in allowed:
                continue
        limit = s.elastic if s.key=='C2' and (expand or mode=='弹性低吸') else s.limit
        qty,risk = r.r2.size(equity,limit,100,slip)
        if not qty:
            if switching:
                orders[-1]['swap_failed'] = '卖后不足一手'
            continue
        budget = qty*limit+r.r1.fee(qty*limit,slip)
        t,j = plan+1+int(stress=='买入晚一天'),s.j
        n,price,reason = buy(px,s,t,limit,qty,budget,stress)
        row = dict(mode=mode,key=s.key,rank=s.rank,code=px.codes[j],signal=px.days[s.i],plan=px.days[plan],
                   day=px.days[t],limit=limit,planned_qty=qty,risk=risk,equity=equity,budget=budget,
                   qty=n,entry=price,reason=reason,before=0,horizon=3 if s.key=='C2' else 10,swap=switching)
        orders.append(row)
        if reason:
            if reason=='缺价':
                issue = px.days[t]+reason
                break
            free = t
            continue
        log = []
        rule = pullback(px,t,j) if adaptive and s.key!='C2' else None
        _,error = r.r4.hold(px,t,b,j,row,mode,slip,stress=='止损晚卖',log,rule)
        if swap:
            replacement = rotate(px,t,j,row,log,targets,slip,peak)
        if error and not replacement:
            issue = px.days[t]+error
            break
        for age,x in enumerate(log):
            current = equity+x['equity']
            nav[t+age-a] = current
            market[t+age-a] = x['equity']-x['cash']
            peak = max(peak,current)
            if not pause and current*100<=peak*93:
                pause = px.days[t+age]
        free = t+len(log)-int(quick)
        equity += row['pnl']
        nav[t+len(log)-a:] = equity
        profit.append(row['pnl'])
        fees += row['fees']
        streak = streak+1 if row['pnl']<0 else 0
        longest = max(streak,longest)
        if detail:
            events.extend(log)
    path = np.r_[CAP,nav]
    years = (pd.Timestamp(px.days[b-1])-pd.Timestamp(px.days[a])).days/365.2425
    top = sum(sorted((v for v in profit if v>0),reverse=True)[:ceil(len(profit)/20)])
    stats = dict(net=100*(equity/CAP-1),cagr=100*((equity/CAP)**(1/years)-1),end=equity,n=len(profit),
                 frequency=len(profit)/years,active=int((market>0).sum()),usage=float(100*(market/nav).mean()),
                 drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()),trimmed=100*((equity-top)/CAP-1),
                 wins=sum(v>0 for v in profit),fees=fees,streak=longest,top=top,issue=issue,pause=pause,
                 swaps=sum(x['reason']=='换股卖出' for x in orders),swap_fills=sum(x['swap'] and x['qty']>0 for x in orders))
    return stats,nav,market,orders,events


def opportunities(px,book,b):
    for s in book:
        if s.key not in ('备选','强市'):
            continue
        qty,risk = r.r2.size(CAP,s.limit,100,10)
        cost = qty*s.limit
        n,price,reason = buy(px,s,s.i+1,s.limit,qty,cost+r.r1.fee(cost,10) if qty else 0,'')
        row = dict(signal=px.days[s.i],day=px.days[s.i+1],code=px.codes[s.j],key=s.key,rank=s.rank,
                   qty=n,entry=price,limit=s.limit,reason=reason,before=0,risk=risk,horizon=10)
        if n:
            _,row['issue'] = r.r4.hold(px,s.i+1,b,s.j,row,BASE,10,False,None)
        yield row


def evaluate(px,extra,label,dest):
    prior = pd.read_csv(OLD/f'{label}权益.csv')
    a,b = px.days.index(prior.day.iloc[0]),px.days.index(prior.day.iloc[-1])+1
    if px.days[a:b]!=prior.day.tolist():
        raise ValueError('交易日不匹配')
    items = signals.pool(px,label,a,b,extra)
    book = [s for s in items if s.keep]
    stats,curves,values,orders,events,random = {},{},{},[],[],[]
    for mode in (BASE,*MODES):
        s,nav,market,rows,log = replay(px,book,a,b,mode,detail=True)
        if s['issue']:
            raise ValueError((label,mode,s['issue']))
        if mode==BASE:
            np.testing.assert_array_equal(nav,prior[BASE])
            prev = pd.read_csv(OLD/f'{label}订单.csv')
            cols = ['signal','code','key','limit','risk','budget','day','qty','entry','end','sale','reason','fees','pnl']
            pd.testing.assert_frame_equal(pd.DataFrame(rows)[cols],prev[prev['mode']==BASE][cols].reset_index(drop=True),
                                          check_dtype=False,check_exact=True)
        stats[mode],curves[mode],values[mode] = s,nav,market
        orders.extend(rows)
        events.extend(log)
        s['annual'] = {}
        last = CAP
        for year,g in prior.groupby(prior.day.str[:4]):
            end = int(nav[g.index[-1]])
            s['annual'][year] = 100*(end/last-1)
            last = end
        s['stress'] = {k:replay(px,book,a,b,mode,k)[0] for k in r.r2.STRESS}
    for rep,sample in enumerate(signals.random_books(px,items)):
        for mode in stats:
            s = replay(px,sample,a,b,mode)[0]
            random.append(dict(mode=mode,rep=rep,net=s['net'],n=s['n'],issue=s['issue'],pause=s['pause']))
    table = pd.DataFrame(random)
    tests = []
    for mode in MODES:
        c = curves[mode].astype(float)
        tests.extend([c,CAP*c/curves[BASE]])
    base = stats[BASE]
    for mode,pair in zip(MODES,r.r2.adjusted_p(np.column_stack(tests)).reshape(-1,2)):
        s = stats[mode]
        sample = table[table['mode']==mode]
        s['p90'] = float(sample.net.quantile(.9)) if sample.issue.eq('').all() else None
        s['adjusted'] = pair.tolist()
        s['failed'] = r.failures(s,base,label=='连续')
        if label=='连续':
            if s['n']<=base['n']:
                s['failed'].append('成交频率未提高')
            if s['usage']<=base['usage']:
                s['failed'].append('资金利用率未提高')
            if s['drawdown']>base['drawdown']:
                s['failed'].append('回撤扩大')
            if s['trimmed']<=0 or s['trimmed']<base['trimmed']:
                s['failed'].append('去极端不达标')
    for name,frame in [('权益',curves),('市值',values)]:
        pd.DataFrame(frame,index=prior.day).to_csv(dest/f'{label}{name}.csv',encoding='utf-8-sig')
    for name,frame in [('订单',pd.DataFrame(orders)),('持仓',pd.DataFrame(events)),('随机',table),
                       ('独立试算',pd.DataFrame(opportunities(px,book,b))),
                       ('信号',pd.DataFrame([dict(vars(s),signal=px.days[s.i],code=px.codes[s.j]) for s in items]))]:
        frame.to_csv(dest/f'{label}{name}.csv',index=False,encoding='utf-8-sig')
    return stats


def run():
    plan = json.loads((ROOT/'registration.json').read_bytes())
    if (plan['spec']!=r.r1.digest(SPEC) or plan['seed']!=r.r2.SEED or plan['base']!=r.r1.digest(OLD/'results.json')
            or plan['inputs']!=r.r6.signals.fingerprints()):
        raise ValueError('登记不符')
    dest = ROOT/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    files = [SPEC,Path(__file__),ROOT/'registration.json',signals.check.RAW/'shenwan_industry.zip',
             *(Path(m.__file__) for m in (signals,signals.check,r,r.r1,r.r2,r.r4,r.r2.history,r.r2.patterns)),
             *(source/n for source in (r.r2.history.ROOT,r.r6.OLD/'holdout') for n in ('daily_bs.parquet','meta.csv')),
             *(r.OLD/f'{s}决策.csv' for s in evo_r9.LABELS),
             *(OLD/f'{s}{k}.csv' for s in evo_r9.LABELS for k in ('权益','订单'))]
    r.r1.save(dest/'lock.json',{str(f.relative_to(r.r2.paths.ROOT)):r.r1.digest(f) for f in files})
    print(dest,flush=True)
    result = {}
    for source,labels in [(r.r2.history.ROOT,evo_r9.LABELS[:4]),(r.r6.OLD/'holdout',evo_r9.LABELS[4:])]:
        px = r.r1.Panel(*r.r2.history.load_bars(source))
        px.relative = signals.sectors(px)
        extra = list(signals.alternates(px))
        for label in labels:
            result[label] = evaluate(px,extra,label,dest)
            print(label,[round(v['cagr'],3) for v in result[label].values()],flush=True)
        del px
    r.r1.save(dest/'results.json',result)


if __name__=='__main__':
    run()
