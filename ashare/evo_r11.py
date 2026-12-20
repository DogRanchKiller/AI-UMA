"""R11 多股共用一个现金和风险预算。价格和金额用分，保护距离用基点。"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
import json
from math import ceil
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r10 as last, evo_r7 as r

ROOT = last.ROOT.parent/'evo-r11'
OLD = last.ROOT/'20261220-171013-097415'
SPEC = r.r2.paths.ROOT/'docs'/'第十一轮风险预算与自适应保护R11.md'
BASE, CAP, LABELS = last.BASE, last.CAP, last.evo_r9.LABELS
MODES = ('固定双仓','固定三仓','仅改保护','自适应单仓','自适应双仓','自适应三仓','余量调度','环境降险','超跌修复')
fee = r.r1.fee


@dataclass(frozen=True)
class Signal:
    i: int
    j: int
    key: str
    limit: int
    keep: bool
    distance: int
    weak: bool


def distance(px,i,j,limit):
    w = slice(i-19,i+1)
    if (i<19 or not px.market[w,j].all() or
            not np.array_equal(px.preclose[i-18:i+1,j],px.close[i-19:i,j])):
        return 700
    pre = px.preclose[w,j]
    tr = (np.maximum(px.high[w,j],pre)-np.minimum(px.low[w,j],pre))/pre
    support = (limit-int(px.low[i-4:i+1,j].min())+1)/limit
    return min(700,max(300,ceil(max(1.5*float(tr.mean()),support)*10000-1e-9)))


def candidates(px,label,a,b,repair):
    dates = {d:i for i,d in enumerate(px.days)}
    items = []
    for x in pd.read_csv(r.OLD/f'{label}决策.csv').itertuples():
        i,j = dates[x.signal],px.index[x.code]
        items.append(Signal(i,j,x.strategy,x.limit,x.keep,distance(px,i,j,x.limit),x.state=='弱'))
    for i,(origin,j) in repair:
        if origin<a or i>=b-25:
            continue
        price = int(px.close[i,j])
        keep = bool(price<=px.ma5[i,j] and px.volume[i,j]<px.volume[i-5:i,j].mean())
        items.append(Signal(i,int(j),'D1',price,keep,distance(px,i,j,price),bool(px.breadth[i-4:i+1].mean()<.45)))
    return items


def schedule(items):
    book = defaultdict(list)
    for s in sorted(items,key=lambda s:('E1','C2','D1').index(s.key)):
        book[s.i].append(s)
    return book


def stop_price(entry,bp):
    return (entry*(10000-bp)+5000)//10000


def size(cash,allowance,limit,bp,slip):
    stop = stop_price(limit,bp)
    qty = min(cash//limit,allowance//max(1,limit-stop))//100*100
    while qty>0:
        budget = qty*limit+fee(qty*limit,slip)
        risk = budget-qty*stop+fee(qty*stop,slip)
        if budget<=cash and risk<=allowance:
            return qty,budget,risk
        qty -= 100
    return 0,0,0


def correlated(px,i,j,k):
    w = slice(i-19,i+1)
    if i<19 or not px.market[w,[j,k]].all():
        return True
    ret = px.close[w,[j,k]]/px.preclose[w,[j,k]]
    if (np.ptp(ret,axis=0)==0).any():
        return True
    return np.corrcoef(ret.T)[0,1]>=.6


def advance(px,t,p,slip,late):
    """只处理当日持仓，返回现金增量和收盘市值。"""
    row,j = p['row'],p['s'].j
    qty = row['qty']
    age = t-p['start']
    pending = p['pending']
    action = '持有'
    due = age>=row['horizon']
    price = adjustment = 0
    if px.halt[t,j]:
        action = '停牌'
        if due and not pending:
            pending = '到期停牌'
    else:
        op,pre,low,close,down = (int(x[t,j]) for x in (px.open,px.preclose,px.low,px.close,px.ld))
        if not op:
            raise ValueError((row['code'],px.days[t],'持仓缺价'))
        if age and pre!=p['mark']:
            adjustment = qty*(p['mark']-pre)
            row['credit'] += adjustment
            p['entry'] = round(p['entry']*pre/p['mark'])
        p['mark'] = close
        stop = stop_price(p['entry'],row['bp'])
        if pending:
            if op>down:
                price,action,pending = op,pending,''
        elif age and (op<=stop or low<stop):
            if late or op<=down:
                pending = '延迟止损'
            else:
                price,action = min(op,stop),'止损'
        elif due:
            if close>down:
                price,action = close,'到期收盘'
            else:
                pending = '到期跌停'
        elif close<=stop:
            pending = '收盘止损'
        elif px.st[t,j]:
            pending = '转ST'
    p['pending'] = pending
    if price:
        sell = fee(price*qty,slip)
        costs = row['buy_fee']+sell
        pnl = (price-row['entry'])*qty+row['credit']-costs
        row.update(end=px.days[t],sale=price,reason=action,sell_fee=sell,fees=costs,pnl=pnl,
                   excess=max(0,-pnl-row['reserved']))
        return adjustment+price*qty-sell,0,action,adjustment
    return adjustment,p['mark']*qty,action,adjustment


def replay(px,book,a,b,mode,stress='',detail=False):
    slots = 1 if mode in (BASE,'仅改保护','自适应单仓') else 3 if mode.endswith('三仓') else 2
    fixed = mode in (BASE,'固定双仓','固定三仓')
    slip = 30 if stress=='三倍滑点' else 10
    delay = int(stress=='买入晚一天')
    cash = peak = CAP
    pause = issue = ''
    orders,events,active,queue,profit,daily = [],[],[],[],[],[]
    nav = np.full(b-a,CAP,dtype=np.int64)
    market = np.zeros_like(nav)
    counts = Counter()
    longest = streak = fees = multi = triple = together = 0
    for t in range(a,b):
        day = px.days[t]
        for p in queue[:]:
            if p['start']!=t:
                continue
            queue.remove(p)
            s,row = p['s'],p['row']
            qty,price,reason = r.r1.buy(px,s.i,t,s.j,{'E1':'B','C2':'C','D1':'A'}[s.key],row['budget'],stress)
            row.update(day=day,qty=qty,entry=price,reason=reason)
            if reason:
                counts[reason] += 1
                if reason=='缺价':
                    issue = day+reason
                continue
            cost = fee(qty*price,slip)
            cash -= qty*price+cost
            row.update(buy_fee=cost,credit=0,stop=stop_price(price,row['bp']))
            p.update(mark=price,entry=price,pending='',reserved=row['risk'])
            # 半量成交仍逐笔收最低费用，按实际股数重算保留额。
            if qty!=row['planned_qty']:
                stop = stop_price(s.limit,row['size_bp'])
                p['reserved'] = qty*(s.limit-stop)+fee(qty*s.limit,slip)+fee(qty*stop,slip)
            row['reserved'] = p['reserved']
            active.append(p)
        if cash<0:
            raise ValueError((day,'现金透支'))
        closed = value = falling = 0
        for p in active[:]:
            row = p['row']
            gain,mv,action,adj = advance(px,t,p,slip,stress=='止损晚卖')
            cash += gain
            value += mv
            if detail:
                events.append(dict(mode=mode,signal=row['signal'],code=row['code'],day=day,action=action,
                                   pending=p['pending'],value=mv,adjustment=adj,stop=stop_price(p['entry'],row['bp'])))
            if not mv:
                active.remove(p)
                closed += 1
                profit.append(row['pnl'])
                fees += row['fees']
                streak = streak+1 if row['pnl']<0 else 0
                longest = max(longest,streak)
            elif t>p['start'] and not px.halt[t,p['s'].j] and p['mark']<px.preclose[t,p['s'].j]:
                falling += 1
        equity = cash+value
        nav[t-a],market[t-a] = equity,value
        multi += int(len(active)>1)
        triple += int(len(active)>2)
        together += int(falling>=2)
        peak = max(peak,equity)
        if not pause and equity*100<=peak*93:
            pause = day
            for p in queue:
                p['row'].update(reason='暂停撤单',qty=0,entry=0,day=day)
            queue.clear()
        reserved = sum(p['reserved'] for p in active)+sum(p['row']['risk'] for p in queue)
        frozen = sum(p['row']['budget'] for p in queue)
        if reserved>equity//100:
            counts['存量超过当晚预算'] += 1
        for s in (() if pause else book.get(t,())):
            if s.key=='D1' and mode!='超跌修复':
                continue
            if len(active)+len(queue)+closed>=slots:
                counts['席位占用'] += 1
                continue
            held = active+queue
            if any(p['s'].j==s.j for p in held):
                counts['同股'] += 1
                continue
            if mode=='余量调度' and any(correlated(px,t,s.j,p['s'].j) for p in held):
                counts['相关或不可核'] += 1
                continue
            cap = equity//(200 if mode=='环境降险' and s.weak else 100)
            share = cap*(65 if s.key=='E1' else 35)//100 if mode=='余量调度' else cap//slots
            bp = 700 if fixed else s.distance
            size_bp = 700 if mode=='仅改保护' else bp
            qty,budget,risk = size(cash-frozen,min(share,cap-reserved),s.limit,size_bp,slip)
            if not qty:
                counts['单份不足一手' if not size(cash,share,s.limit,size_bp,slip)[0] else '余量不足'] += 1
                continue
            row = dict(mode=mode,key=s.key,signal=day,code=px.codes[s.j],limit=s.limit,planned_qty=qty,
                       equity=equity,budget=budget,risk=risk,prior=reserved,cap=cap,share=share,bp=bp,size_bp=size_bp,
                       horizon=10 if s.key=='E1' else 3)
            orders.append(row)
            queue.append(dict(s=s,row=row,start=t+1+delay))
            reserved += risk
            frozen += budget
        if detail:
            daily.append(dict(mode=mode,day=day,equity=equity,cash=cash,value=value,held=len(active),
                              waiting=len(queue),frozen=frozen,reserved=reserved,falling=falling,
                              shock10=round(value*.10),shock19=round(value*.19)))
    if active or queue:
        issue = issue or '未结'
    path = np.r_[CAP,nav]
    years = (pd.Timestamp(px.days[b-1])-pd.Timestamp(px.days[a])).days/365.2425
    top = sum(sorted((x for x in profit if x>0),reverse=True)[:ceil(len(profit)/20)])
    stats = dict(net=100*(equity/CAP-1),end=equity,cagr=100*((equity/CAP)**(1/years)-1),n=len(profit),
                 frequency=len(profit)/years,active=int((market>0).sum()),usage=float(100*(market/nav).mean()),
                 max_usage=float(100*(market/nav).max()),multi=multi,triple=triple,together=together,
                 trimmed=100*((equity-top)/CAP-1),top=top,drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()),
                 fees=fees,wins=sum(x>0 for x in profit),streak=longest,pause=pause,issue=issue,counts=dict(counts),
                 beyond=sum(x.get('excess',0)>0 for x in orders),worst=min(profit,default=0))
    return stats,nav,orders,events,daily


def paired(px,items,orders,b):
    lookup = {(px.days[s.i],px.codes[s.j],s.key):s for s in items}
    for order in orders:
        if not order['qty']:
            continue
        s = lookup[order['signal'],order['code'],order['key']]
        start = s.i+1
        row = dict(order,bp=s.distance,credit=0)
        p = dict(s=s,start=start,row=row,entry=row['entry'],mark=row['entry'],pending='')
        for t in range(start,b):
            _,mv,_,_ = advance(px,t,p,10,False)
            if not mv:
                break
        else:
            raise ValueError('配对未结')
        yield dict(signal=row['signal'],code=row['code'],key=s.key,qty=row['qty'],day=row['day'],entry=row['entry'],
                   bp=s.distance,original=order['pnl'],pnl=row['pnl'],delta=row['pnl']-order['pnl'],
                   old_end=order['end'],end=row['end'],reason=row['reason'])


def evaluate(px,repair,label,dest):
    prev = pd.read_csv(OLD/f'{label}权益.csv')
    a,b = px.days.index(prev.day.iloc[0]),px.days.index(prev.day.iloc[-1])+1
    if px.days[a:b]!=prev.day.tolist():
        raise ValueError('基准日期不一致')
    items = candidates(px,label,a,b,repair)
    book = schedule(s for s in items if s.keep)
    stats,curves,orders,events,ledger,random = {},{},[],[],[],[]
    for mode in (BASE,*MODES):
        st,nav,rows,log,daily = replay(px,book,a,b,mode,detail=True)
        if st['issue']:
            raise ValueError((label,mode,st['issue']))
        if mode==BASE:
            np.testing.assert_array_equal(nav,prev[BASE])
            ref = pd.read_csv(OLD/f'{label}订单.csv')
            fields = ['signal','key','code','limit','planned_qty','risk','budget','day','qty','entry','end',
                      'sale','fees','reason','pnl']
            pd.testing.assert_frame_equal(pd.DataFrame(rows)[fields],ref[ref['mode']==BASE][fields].reset_index(drop=True),
                                          check_dtype=False,check_exact=True)
            pd.DataFrame(paired(px,items,rows,b)).to_csv(dest/f'{label}同买点.csv',index=False,encoding='utf-8-sig')
        stats[mode],curves[mode] = st,nav
        orders.extend(rows)
        events.extend(log)
        ledger.extend(daily)
        st['annual'] = {}
        last_equity = CAP
        for year,g in prev.groupby(prev.day.str[:4]):
            end = int(nav[g.index[-1]])
            st['annual'][year] = 100*(end/last_equity-1)
            last_equity = end
        st['stress'] = {stress:replay(px,book,a,b,mode,stress)[0] for stress in r.r2.STRESS}
    groups = defaultdict(list)
    for s in items:
        groups[s.key,px.days[s.i][:4]].append(s)
    quotas = [(g,sum(s.keep for s in g)) for g in groups.values()]
    rng = np.random.default_rng(r.r2.SEED)
    for rep in range(100):
        sample = schedule(g[i] for g,n in quotas for i in rng.choice(len(g),n,replace=False))
        for mode in stats:
            st = replay(px,sample,a,b,mode)[0]
            random.append(dict(rep=rep,mode=mode,net=st['net'],issue=st['issue'],pause=st['pause'],n=st['n']))
    table = pd.DataFrame(random)
    tests = []
    for mode in MODES:
        curve = curves[mode].astype(float)
        tests.extend([curve,CAP*curve/curves[BASE]])
    base = stats[BASE]
    for mode,pair in zip(MODES,r.r2.adjusted_p(np.column_stack(tests)).reshape(-1,2)):
        st = stats[mode]
        sample = table[table['mode']==mode]
        st['p90'] = float(sample.net.quantile(.9)) if sample.issue.eq('').all() else None
        st['adjusted'] = pair.tolist()
        st['failed'] = r.failures(st,base,label=='连续')
        if label=='连续':
            if st['usage']<=base['usage']:
                st['failed'].append('利用率未升')
            if st['drawdown']>base['drawdown']:
                st['failed'].append('回撤扩大')
            if st['trimmed']<=0 or st['trimmed']<base['trimmed']:
                st['failed'].append('去极端未过')
    pd.DataFrame(curves,index=prev.day).to_csv(dest/f'{label}权益.csv',encoding='utf-8-sig')
    for name,data in [('信号',[dict(vars(s),signal=px.days[s.i],code=px.codes[s.j]) for s in items]),
                      ('订单',orders),('持仓',events),('资金',ledger),('随机',random)]:
        pd.DataFrame(data).to_csv(dest/f'{label}{name}.csv',index=False,encoding='utf-8-sig')
    return stats


def run():
    reg = ROOT/'registration.json'
    plan = json.loads(reg.read_bytes())
    if (plan['spec']!=r.r1.digest(SPEC) or plan['seed']!=r.r2.SEED or plan['baseline']!=r.r1.digest(OLD/'results.json')
            or plan['lock']!=r.r1.digest(OLD/'lock.json')):
        raise ValueError('第十一轮登记不符')
    sources = json.loads((OLD/'lock.json').read_bytes())
    if any(r.r1.digest(r.r2.paths.ROOT/f)!=v for f,v in sources.items()):
        raise ValueError('基准输入变更')
    dest = ROOT/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    files = [Path(__file__),reg,SPEC,OLD/'lock.json',OLD/'results.json',
             *(OLD/f'{s}{n}.csv' for n in ('权益','订单') for s in LABELS)]
    sources.update({str(f.relative_to(r.r2.paths.ROOT)):r.r1.digest(f) for f in files})
    r.r1.save(dest/'lock.json',sources)
    print(dest,flush=True)
    result = {}
    for source,labels in [(r.r2.history.ROOT,LABELS[:4]),(r.r6.OLD/'holdout',LABELS[4:])]:
        px = r.r1.Panel(*r.r2.history.load_bars(source))
        repair = r.r2.schedules(px)['D1']
        for label in labels:
            result[label] = evaluate(px,repair,label,dest)
            print(label,[round(v['cagr'],3) for v in result[label].values()],flush=True)
        del px
    r.r1.save(dest/'results.json',result)


if __name__=='__main__':
    run()
