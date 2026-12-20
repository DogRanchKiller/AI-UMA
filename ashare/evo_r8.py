"""R8 原组合对照与破线识别。金额单位为分。"""
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
import json
from math import ceil

import numpy as np
import pandas as pd

from . import evo_r7 as r, evo_r8_events as ev


BASE = '原组合'
OPTIONS = ('破坏退出','盈利延长','动态持有','限价再试','余量双仓','联合')


def warning(f):
    return f is not None and sum((f['below20'],f['newlow'],f['heavy'],f['relative']<=-2))>=2


def recheck(px,i,j):
    if i<2 or not px.market[i-1:i+1,j].all():
        return '不可核'
    ratio = (px.close[i-1:i+1,j]/px.preclose[i-1:i+1,j]).prod()
    if ratio<=.99+1e-12 and (px.close[i-1:i+1,j]<px.ma5[i-1:i+1,j]).all():
        return '走弱'
    if ratio>=1-1e-12 and px.close[i,j]>=px.ma5[i,j]:
        return '修复'
    return '待定'


def assess(px,label,b):
    cases = []
    for x in ev.events(px,label):
        i,j = px.days.index(x['event']),px.index[x['code']]
        later = recheck(px,i+2,j) if i+2<b else '不可核'
        second,ret = ev.outcome(px,i+2,j,b) if later!='不可核' else ('不可核',None)
        immediate = warning(x if x['available'] else None)
        cases.append(dict(**x,immediate=immediate,recheck=later,combined=immediate or later=='走弱',
                          second=second,second_return=ret))
    return cases


def exit_policy(px,start,j,row,mode):
    below = 0
    first = None
    protect = mode!='盈利延长'
    extend = mode!='破坏退出'

    def decide(age,entry,peak,close):
        nonlocal below,first
        i = start+age
        below = below+1 if close<px.ma5[i,j] else 0
        if protect and first is None and below==2 and age<10:
            first = i
            if warning(ev.snapshot(px,i,j)):
                return '破线多项走弱'
        if first is not None and i==first+2 and recheck(px,i,j)=='走弱':
            return '二日继续走弱'
        # 第九日收盘确定是否撤销第十日到期，不能用第十日收盘决定同日卖出。
        if extend and age==9 and close*100>=entry*103 and close>px.ma5[i,j]:
            f = ev.snapshot(px,i,j)
            if f is not None and px.ma5[i,j]>f['ma20']:
                row['horizon'] = 15
        if age>=10 and (below or close*100<=peak*96):
            return '延长后转弱'
        return ''

    return decide


def available_size(equity,limit,reserved,slip):
    # 按分扣掉已占用的风险，避免换算为整数基点时损失边界上的一手。
    remaining = equity//100-reserved
    if remaining<=0:
        return 0,0
    return r.r2.size(remaining*100,limit,100,slip)


def replay(px,book,a,b,mode,stress='',detail=False):
    dual = mode in ('余量双仓','联合')
    retry = mode in ('限价再试','联合')
    dynamic = mode in ('破坏退出','盈利延长','动态持有','联合')
    slip = 30 if stress=='三倍滑点' else 10
    delay = int(stress=='买入晚一天')
    cash = peak = r.CAPITAL
    pause = issue = ''
    scheduled,active,orders,log = [],[],[],[]
    nav = np.full(b-a,cash,dtype=np.int64)
    counts = Counter()
    profit = []
    fees = longest = streak = 0
    for t in range(a,b):
        day = px.days[t]
        waiting = []
        for due,s,row in scheduled:
            if due!=t:
                waiting.append((due,s,row))
                continue
            if pause:
                row['reason'] = '暂停撤单'
                continue
            j = s.j
            qty,price,reason = r.r1.buy(px,s.i,t,j,'B' if s.key=='E1' else 'C',row['budget'],stress)
            row.update(day=day,entry=price,qty=qty,reason=reason)
            if reason:
                if (retry and not row['retried'] and reason=='超价或未穿价' and px.close[t,j]>=px.ma5[t,j]
                        and abs(int(px.close[t,j])-int(px.close[s.i,j]))*100<=3*int(px.close[s.i,j])):
                    row.update(retried=True,first_day=day)
                    waiting.append((t+1,s,row))
                    counts['再试'] += 1
                else:
                    counts[reason] += 1
                    if reason=='缺价':
                        issue = day+reason
                continue
            if row['retried']:
                counts['再试成交'] += 1
            events = []
            trade = dict(row,before=0,horizon=10 if s.key=='E1' else 3)
            decide = exit_policy(px,t,j,trade,mode) if dynamic and s.key=='E1' else None
            _,error = r.r4.hold(px,t,b,j,trade,mode,slip,stress=='止损晚卖',events,decide)
            active.append(dict(j=j,start=t,order=row,trade=trade,events=events,local=0,error=error))
        scheduled = waiting
        market = closed = 0
        # 撮合预生成每笔的独立流水，账户只在当日记入该日变化。
        for pos in active[:]:
            age = t-pos['start']
            if age>=len(pos['events']):
                issue = day+pos['error']
                break
            event = pos['events'][age]
            cash += event['cash']-pos['local']
            pos['local'] = event['cash']
            value = event['equity']-event['cash']
            market += value
            if detail:
                log.append(dict(mode=mode,day=day,code=event['code'],signal=event['signal'],value=value,
                                adjustment=event['adjustment'],action=event['action'],pending=event['pending']))
            if not event['qty']:
                trade = pos['trade']
                pos['order'].update({k:trade[k] for k in ('end','sale','fees','buy_fee','sell_fee','reason',
                                                          'pnl','credit','horizon')})
                profit.append(trade['pnl'])
                fees += trade['fees']
                streak = streak+1 if trade['pnl']<0 else 0
                longest = max(longest,streak)
                active.remove(pos)
                closed += 1
        equity = cash+market
        nav[t-a] = equity
        if cash<0:
            raise ValueError((day,mode,'透支'))
        if issue:
            nav[t-a:] = equity
            break
        if len(active)==2:
            counts['双仓日'] += 1
        peak = max(peak,equity)
        if not pause and equity*100<=peak*93:
            pause = day
        if pause:
            continue
        for s in book.get(t,()):
            if len(active)+len(scheduled)+closed>=1+int(dual):
                counts['占用'] += 1
                continue
            if any(x['j']==s.j for x in active) or any(x.j==s.j for _,x,_ in scheduled):
                counts['同股'] += 1
                continue
            reserved = sum(x['order']['risk'] for x in active)+sum(x['risk'] for _,_,x in scheduled)
            qty,risk = available_size(equity,s.limit,reserved,slip)
            if not qty:
                counts['余量不足一手' if reserved else '不足一手'] += 1
                continue
            budget = qty*s.limit+r.r1.fee(qty*s.limit,slip)
            if budget+sum(x['budget'] for _,_,x in scheduled)>cash:
                counts['现金不足'] += 1
                continue
            row = dict(mode=mode,key=s.key,signal=day,code=px.codes[s.j],limit=s.limit,equity=equity,
                       budget=budget,planned_qty=qty,risk=risk,reserved=reserved,retried=False)
            orders.append(row)
            scheduled.append((t+1+delay,s,row))
    if (active or scheduled) and not issue:
        issue = '未结'
    path = np.r_[r.CAPITAL,nav]
    top = sum(sorted((x for x in profit if x>0),reverse=True)[:ceil(len(profit)/20)])
    stats = dict(net=float(100*(nav[-1]/r.CAPITAL-1)),trimmed=float(100*((nav[-1]-top)/r.CAPITAL-1)),
                 drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()),n=len(profit),
                 wins=sum(x>0 for x in profit),top=top,streak=longest,fees=fees,counts=dict(counts),
                 pause=pause,issue=issue)
    return stats,nav,orders,log


def evaluate(px,label,dest):
    previous = pd.read_csv(ev.OLD/f'{label}权益.csv')
    baseline = pd.read_csv(ev.OLD/f'{label}订单.csv')
    decisions = pd.read_csv(r.OLD/f'{label}决策.csv')
    dates = {d:i for i,d in enumerate(px.days)}
    a,b = dates[previous.day.iloc[0]],dates[previous.day.iloc[-1]]+1
    if px.days[a:b]!=previous.day.tolist():
        raise ValueError('基准交易日不一致')
    pool = defaultdict(list)
    selected = []
    for x in decisions.itertuples():
        s = r.Signal(dates[x.signal],px.index[x.code],x.strategy,x.limit)
        pool[x.strategy,x.signal[:4]].append((s,x.keep))
        if x.keep:
            selected.append(s)
    book = r.schedule(selected)
    stats,curves,orders,log = {},{},[],[]
    for mode in (BASE,*OPTIONS):
        s,curve,rows,events = replay(px,book,a,b,mode,detail=True)
        if mode==BASE:
            cols = ['signal','key','code','day','qty','entry','end','sale','fees','reason','pnl']
            pd.testing.assert_frame_equal(pd.DataFrame(rows)[cols],
                baseline[baseline['mode']==mode][cols].reset_index(drop=True),check_dtype=False,check_exact=True)
            if not np.array_equal(curve,previous[BASE].to_numpy()):
                raise ValueError(label+'原组合权益不一致')
        s['annual'] = {}
        last = r.CAPITAL
        for year,g in previous.groupby(previous.day.str[:4]):
            v = int(curve[g.index[-1]])
            s['annual'][year] = 100*(v/last-1)
            last = v
        s['stress'] = {case:replay(px,book,a,b,mode,case)[0] for case in r.r2.STRESS}
        stats[mode],curves[mode] = s,curve
        orders.extend(rows)
        log.extend(events)
    rng = np.random.default_rng(r.r2.SEED)
    quotas = [(v,sum(keep for _,keep in v)) for v in pool.values()]
    samples = []
    for rep in range(100):
        sample = r.schedule(v[i][0] for v,n in quotas for i in rng.choice(len(v),n,replace=False))
        for mode in stats:
            s = replay(px,sample,a,b,mode)[0]
            samples.append(dict(rep=rep,mode=mode,net=s['net'],n=s['n'],pause=s['pause'],issue=s['issue']))
    random = pd.DataFrame(samples)
    tests = []
    for mode in OPTIONS:
        c = curves[mode].astype(float)
        tests.extend([c,r.CAPITAL*c/curves[BASE]])
    adjusted = r.r2.adjusted_p(np.column_stack(tests)).reshape(len(OPTIONS),2)
    for mode,p in zip(OPTIONS,adjusted):
        s = stats[mode]
        peers = random[random['mode']==mode]
        s['p90'] = float(peers.net.quantile(.9)) if peers.issue.eq('').all() else None
        s['adjusted'] = p.tolist() if not any(v['issue'] for v in stats.values()) else None
        s['failed'] = r.failures(s,stats[BASE],label=='连续')
    pd.DataFrame(curves,index=previous.day).to_csv(dest/f'{label}权益.csv',encoding='utf-8-sig')
    for suffix,table in [('订单',pd.DataFrame(orders)),('持仓',pd.DataFrame(log)),('随机',random)]:
        table.to_csv(dest/f'{label}{suffix}.csv',index=False,encoding='utf-8-sig')
    return stats,assess(px,label,b)


def recognition(rows):
    result = []
    for part,g in rows.groupby('part'):
        for name,flag,target in [('全部破线',g.available,'result'),('当晚',g.immediate,'result'),
                                 ('累计',g.combined,'result'),('复核后五日',g.recheck.eq('走弱'),'second'),
                                 ('修复后五日',g.recheck.eq('修复'),'second')]:
            valid = g[target].ne('不可核') & g.available
            hit = g[target].eq('修复' if name=='修复后五日' else '走弱')
            correct = int((flag&hit&valid).sum())
            alerted = int((flag&valid).sum())
            actual = int((hit&valid).sum())
            repaired = int((g[target].eq('修复')&valid).sum())
            flagged_repaired = int((flag&g[target].eq('修复')&valid).sum())
            passed = (actual>=5 and correct*2>=actual and correct*2>=alerted and
                      repaired>0 and flagged_repaired*5<=repaired) if name=='累计' else None
            result.append(dict(part=part,method=name,n=int(valid.sum()),actual=actual,alerted=alerted,
                               correct=correct,miss=actual-correct,false=alerted-correct,repaired=repaired,
                               flagged_repaired=flagged_repaired,passed=passed))
    return pd.DataFrame(result)


def run():
    reg = ev.ROOT/'registration.json'
    plan = json.loads(reg.read_bytes())
    external = r.r6.OLD/'holdout'
    if (plan['inputs']!=r.r6.signals.fingerprints() or
            any(r.r1.digest(r.r2.paths.ROOT/f)!=v for f,v in plan['sources'].items()) or
            any(r.r1.digest(external/f)!=v for f,v in plan['external'].items())):
        raise ValueError('登记资料变化')
    now = datetime.now().astimezone()
    dest = ev.ROOT/now.strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    r.r1.save(dest/'lock.json',dict(time=now.isoformat(),code=r.r1.digest(Path(__file__)),registration=r.r1.digest(reg)))
    print(dest,flush=True)
    stats,rows = {},[]
    for source,labels in [(r.r2.history.ROOT,('早段','前段','后段','连续')),(external,('旧档',))]:
        px = r.r1.Panel(*r.r2.history.load_bars(source))
        for label in labels:
            s,cases = evaluate(px,label,dest)
            stats[label] = s
            rows.extend(cases)
            print(label,len(cases),[(k,round(v['net'],3),v['issue']) for k,v in s.items()],flush=True)
        del px
    cases = pd.DataFrame(rows)
    cases.to_csv(dest/'破线个案.csv',index=False,encoding='utf-8-sig')
    recognition(cases).to_csv(dest/'识别验收.csv',index=False,encoding='utf-8-sig')
    r.r1.save(dest/'results.json',stats)


if __name__=='__main__':
    run()
