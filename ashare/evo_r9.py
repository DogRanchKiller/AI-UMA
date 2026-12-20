"""第九轮单仓回放，复用原撮合与卖出流水，金额单位为分。"""
from collections import defaultdict
from datetime import datetime
import json
from math import ceil
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r9_data as data, evo_r9_check as check
from .evo_r9_data import ROOT, OLD, LABELS, r

BASE = '原组合'
MODES = ('行业相对强弱','资金持续性','量价换手','趋势恢复','盈利回吐','错过再评估')
CAP = r.CAPITAL


def observe(px,source,decisions):
    sectors = pd.read_csv(ROOT/'sector.csv').set_index(['signal','code']).to_dict('index')
    flow = pd.read_csv(ROOT/'flow.csv')
    nets = flow[flow.valid].set_index(['day','code']).net.to_dict()
    minute = pd.read_csv(ROOT/'minute.csv')
    tails = minute[minute.valid].set_index(['signal','code','day'])['tail'].to_dict()
    turns = {}
    if source==r.r2.history.ROOT:
        stock = [c[:2]+'.'+c[2:] for c in decisions.code.unique()]
        raw = pd.read_parquet(source/'daily_bs.parquet',columns=['date','code','turn'],filters=[('code','in',stock)])
        turns = {(x.date,x.code.replace('.','')):x.turn for x in raw.itertuples()}
    facts = {}
    dates = {d:i for i,d in enumerate(px.days)}
    for x in decisions.itertuples():
        code,day = x.code,x.signal
        i,j = dates[day],px.index[code]
        s = r.Signal(i,j,x.strategy,x.limit)
        f = dict(key=s.key,code=code,signal=day,keep=x.keep,sector_case='缺档',flow_case='缺档',volume_case='缺档',
                 tail1=tails.get((day,code,px.days[i+1])),tail2=tails.get((day,code,px.days[i+2])))
        peer = sectors.get((day,code))
        if peer:
            if peer['asof']>=day:
                raise ValueError('行业日期越界')
            f.update(peer,sector_case='落后' if peer['relative']<=-2 else
                     '抗跌' if peer['sector5']<0 and peer['relative']>0 else '其余')
        net = [nets.get((d,code)) for d in px.days[i-2:i+1]]
        if None not in net:
            rising = (px.close[i-2:i+1,j]/px.preclose[i-2:i+1,j]).prod()>1+1e-12
            negative = sum(t<0 for t in net)>=2 and sum(net)<0
            positive = sum(t>0 for t in net)>=2 and sum(net)>0
            f.update(net3=sum(net),flow_case=('价涨流出' if rising else '价弱流出') if negative else
                     ('价涨流入' if rising else '价弱流入') if positive else '分歧')
        turn = np.array([turns.get((d,code),np.nan) for d in px.days[i-5:i+1]])
        if (turn>0).all() and px.market[i-5:i+1,j].all():
            v = px.volume[i,j]/px.volume[i-5:i,j].mean()
            u = turn[-1]/turn[:-1].mean()
            close,pre = int(px.close[i,j]),int(px.preclose[i,j])
            stall = close*100<=pre*101 or close*2<=px.high[i,j]+px.low[i,j]
            f.update(volume_ratio=v,turn_ratio=u,volume_case='放量滞涨' if min(u,v)>=1.5 and stall else
                     '缩量回落' if max(u,v)<=.8 and close<pre else '其余')
        f['block'] = [f['sector_case']=='落后',f['flow_case'].endswith('流出'),f['volume_case']=='放量滞涨']
        f['coverage'] = [f[k]!='缺档' for k in ('sector_case','flow_case','volume_case')]+[True,True,f['tail1'] is not None]
        facts[s] = f
    if len(facts)!=len(decisions):
        raise ValueError('信号重复')
    return facts


def exit_plan(px,start,j,row,mode):
    first = None
    def decide(age,entry,peak,close):
        nonlocal first
        i = start+age
        below = close<px.ma5[i,j]
        if mode==MODES[3]:
            if first is None and below:
                first = i
                row['broken'] = px.days[i]
            if first is not None and i==first+2:
                if not px.market[first:i+1,j].all() or not np.array_equal(px.preclose[first+1:i+1,j],px.close[first:i,j]):
                    row['recovery'] = '不可核'
                elif below and close*100<=int(px.close[first,j])*99:
                    row['recovery'] = '未修复'
                    return '趋势未修复'
                else:
                    row['recovery'] = '再突破' if close>px.high[first,j] else '收复' if not below else '待定'
        elif peak*100>=entry*105 and close*100<=peak*97:
            row.setdefault('giveback',px.days[i])
            if mode=='全退' or mode==MODES[4] and below:
                return '盈利回吐退出'
            if row['qty']>=200 and 'reduce_qty' not in row:
                return '减仓'
        return ''
    return decide


def hold(px,t,b,j,order,mode,slip,stress):
    log = []
    rule = None
    if mode in (MODES[4],'全退','减半') or mode==MODES[3] and order['key']=='E1':
        rule = exit_plan(px,t,j,order,mode)
    values,error = r.r4.hold(px,t,b,j,order,mode,slip,stress=='止损晚卖',log,rule)
    if error:
        raise ValueError((order,error))
    return values,log


def replay(px,facts,signals,a,b,mode,stress='',detail=False):
    slip = 30 if stress=='三倍滑点' else 10
    delay = int(stress=='买入晚一天')
    idx = MODES.index(mode) if mode!=BASE else -1
    equity = peak = CAP
    pause = ''
    orders,log,profit = [],[],[]
    nav = np.full(b-a,CAP,dtype=np.int64)
    free = a
    fees = longest = streak = 0
    for s in signals:
        if pause:
            break
        if s.i<free or 0<=idx<3 and facts[s]['block'][idx]:
            continue
        qty,risk = r.r2.size(equity,s.limit,100,slip)
        if not qty:
            continue
        budget = qty*s.limit+r.r1.fee(qty*s.limit,slip)
        row = dict(mode=mode,key=s.key,code=px.codes[s.j],signal=px.days[s.i],equity=equity,limit=s.limit,
                   budget=budget,risk=risk,planned_qty=qty,retried=False,before=0,horizon=10 if s.key=='E1' else 3)
        orders.append(row)
        t,j = s.i+1+delay,s.j
        for attempt in (0,1):
            qty,entry,reason = r.r1.buy(px,s.i,t,j,'B' if s.key=='E1' else 'C',budget,stress)
            row.update(day=px.days[t],qty=qty,entry=entry,reason=reason)
            if attempt or idx!=5 or reason!='超价或未穿价':
                break
            tail = facts[s]['tail2' if delay else 'tail1']
            if (tail is None or tail<=0 or px.close[t,j]<px.ma5[t,j] or
                    abs(int(px.close[t,j])-int(px.close[s.i,j]))*100>3*int(px.close[s.i,j])):
                break
            row.update(first_day=px.days[t],retried=True)
            t += 1
        if reason=='缺价':
            raise ValueError(row)
        if reason:
            free = t
            continue
        values,events = hold(px,t,b,j,row,mode,slip,stress)
        if detail:
            log.extend(events)
        # 持仓和卖出当日均不能再发单。持仓中首次触发暂停后，仍继续清算这一笔。
        for offset,value in enumerate(values):
            current = equity+value
            peak = max(peak,current)
            if not pause and current*100<=peak*93:
                pause = px.days[t+offset]
        free = t+len(values)
        nav[t-a:free-a] = np.asarray(values)+equity
        equity += row['pnl']
        nav[free-a:] = equity
        profit.append(row['pnl'])
        fees += row['fees']
        streak = streak+1 if row['pnl']<0 else 0
        longest = max(streak,longest)
    path = np.r_[CAP,nav]
    top = sum(sorted((p for p in profit if p>0),reverse=True)[:ceil(len(profit)/20)])
    stats = dict(net=100*(equity/CAP-1),trimmed=100*((equity-top)/CAP-1),top=top,n=len(profit),
                 drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()),fees=fees,streak=longest,
                 wins=sum(p>0 for p in profit),pause=pause,issue='')
    return stats,nav,orders,log


def evaluate(px,source,label,dest):
    old = pd.read_csv(OLD/f'{label}权益.csv')
    a,b = px.days.index(old.day.iloc[0]),px.days.index(old.day.iloc[-1])+1
    if px.days[a:b]!=old.day.tolist():
        raise ValueError('日历不一致')
    facts = observe(px,source,pd.read_csv(r.OLD/f'{label}决策.csv'))
    def sequence(items):
        return sorted(items,key=lambda s:(s.i,s.key!='E1'))
    chosen = sequence(s for s,f in facts.items() if f['keep'])
    stats,curves,orders,events,random,paired = {},{},[],[],[],[]
    for mode in (BASE,*MODES):
        st,nav,rows,log = replay(px,facts,chosen,a,b,mode,detail=True)
        if mode==BASE:
            prev = pd.read_csv(OLD/f'{label}订单.csv')
            cols = ['signal','code','key','limit','risk','budget','day','qty','entry','end','sale','reason','fees','pnl']
            pd.testing.assert_frame_equal(pd.DataFrame(rows)[cols],prev[prev['mode']==BASE][cols].reset_index(drop=True),
                                          check_dtype=False,check_exact=True)
            np.testing.assert_array_equal(nav,old[BASE])
            for order in rows:
                if not order['qty']:
                    continue
                result = dict(signal=order['signal'],code=order['code'],key=order['key'],original=order['pnl'])
                for policy in (MODES[3],MODES[4],'全退','减半'):
                    copy = {k:order[k] for k in ('key','qty','entry','before','code','signal','horizon')}
                    hold(px,px.days.index(order['day']),b,px.index[order['code']],copy,policy,10,'')
                    result[policy] = copy['pnl']
                    result[policy+'原因'] = copy['reason']
                    if policy==MODES[3]:
                        result['recovery'] = copy.get('recovery')
                    if policy==MODES[4]:
                        result['reduce'] = copy.get('reduce_qty',0)
                        result['giveback'] = copy.get('giveback')
                paired.append(result)
        st['annual'] = {}
        last = CAP
        for year,g in old.groupby(old.day.str[:4]):
            end = int(nav[g.index[-1]])
            st['annual'][year] = 100*(end/last-1)
            last = end
        st['stress'] = {k:replay(px,facts,chosen,a,b,mode,k)[0] for k in r.r2.STRESS}
        stats[mode],curves[mode] = st,nav
        orders.extend(rows)
        events.extend(log)
        idx = MODES.index(mode) if mode!=BASE else -1
        if idx in (0,1,2,5):
            same = [s for s in chosen if facts[s]['coverage'][idx]]
            st['covered'] = dict(count=len(same),base=replay(px,facts,same,a,b,BASE)[0],test=replay(px,facts,same,a,b,mode)[0])
        if idx==5:
            audit = pd.read_csv(ROOT/'minute-audit.csv')
            signs = audit[audit.valid].assign(up=lambda t:t['tail']>0).groupby(['signal','code','day']).up.nunique()
            conflicts = set(signs[signs>1].index)
            strict = {s:dict(f,tail1=None) if (f['signal'],f['code'],px.days[s.i+1]) in conflicts else f
                      for s,f in facts.items()}
            st['minute_sensitivity'] = replay(px,strict,chosen,a,b,mode)[0]
            st['disagree'] = sum(strict[s] is not facts[s] for s in chosen)
        pool = defaultdict(list)
        for s,f in facts.items():
            group = f['coverage'][idx] if idx in (1,5) else True
            pool[s.key,f['signal'][:4],group].append(s)
        quotas = [(v,sum(facts[s]['keep'] for s in v)) for v in pool.values()]
        st['locked'] = sum(n for v,n in quotas if len(v)==n)
        rng = np.random.default_rng(r.r2.SEED)
        for rep in range(100):
            picks = sequence(v[i] for v,n in quotas for i in rng.choice(len(v),n,replace=False))
            sim = replay(px,facts,picks,a,b,mode)[0]
            random.append(dict(mode=mode,rep=rep,net=sim['net'],n=sim['n'],pause=sim['pause']))
        st['p90'] = float(np.quantile([x['net'] for x in random[-100:]],.9))
    tests = []
    for mode in MODES:
        c = curves[mode].astype(float)
        tests.extend([c,CAP*c/curves[BASE]])
    for mode,pair in zip(MODES,r.r2.adjusted_p(np.column_stack(tests)).reshape(-1,2)):
        st = stats[mode]
        st['adjusted'] = pair.tolist()
        st['failed'] = r.failures(st,stats[BASE],label=='连续')
    pd.DataFrame(curves,index=old.day).to_csv(dest/f'{label}权益.csv',encoding='utf-8-sig')
    for name,rows in [('订单',orders),('持仓',events),('随机',random),('同买点',paired),('特征',list(facts.values()))]:
        pd.DataFrame(rows).to_csv(dest/f'{label}{name}.csv',index=False,encoding='utf-8-sig')
    return stats


def run():
    spec = r.r2.paths.ROOT/'docs'/'第九轮行业资金与分钟复核R9.md'
    plan = json.loads((ROOT/'registration.json').read_bytes())
    if plan['spec']!=r.r1.digest(spec) or plan['base']!=r.r1.digest(OLD/'results.json') or plan['seed']!=r.r2.SEED:
        raise ValueError('登记与输入不符')
    dest = ROOT/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    files = [spec,Path(__file__),ROOT/'registration.json',*ROOT.glob('*.csv'),
             *(Path(m.__file__) for m in (data,check,r,r.r1,r.r2,r.r4,r.r2.history,r.r2.patterns)),
             *(s/f for s in (r.r2.history.ROOT,r.r6.OLD/'holdout') for f in ('daily_bs.parquet','meta.csv')),
             *(r.OLD/f'{s}决策.csv' for s in LABELS),*(OLD/f'{s}{kind}.csv' for s in LABELS for kind in ('订单','权益')),
             *(f for f in data.RAW.rglob('*') if f.is_file())]
    r.r1.save(dest/'lock.json',{str(f.relative_to(r.r2.paths.ROOT)):r.r1.digest(f) for f in files})
    print(dest,flush=True)
    results = {}
    for source,labels in [(r.r2.history.ROOT,LABELS[:4]),(r.r6.OLD/'holdout',LABELS[4:])]:
        px = r.r1.Panel(*r.r2.history.load_bars(source))
        for label in labels:
            results[label] = evaluate(px,source,label,dest)
            print(label,[round(s['net'],3) for s in results[label].values()],flush=True)
        del px
    r.r1.save(dest/'results.json',results)


if __name__=='__main__':
    run()
