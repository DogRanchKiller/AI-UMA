"""第十八轮单仓研究。历史输入保持只读，金额和限价均为分。"""
from collections import Counter
from datetime import datetime
import json
from math import ceil
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r17 as prev
from .evo_r17 import BASE, CAP, m, study, base, v, save_csv

ROOT = prev.ROOT.parent/'evo-r18'
OLD = prev.ROOT/'20261220-225433-206494'
MAIN = '优质修复'
MODES = {BASE:'','同日择优':'C',MAIN:'CNA','密集留空':'CNAH','修复站稳':'CNAW',
         '转弱早退':'CNAX','缺口减量':'CNAJ','留空站稳':'CNAHW','留空早退':'CNAHX',
         '站稳早退':'CNAWX','三项组合':'CNAHWX'}
CONTROLS = list(MODES)[:3]
NEW = list(MODES)[3:]
TIMES = ['开盘','0935','0940','0945']
POLICY = ['原执行','不追价','等回落']


def schedule(px,book,selected,rules):
    if 'H' in rules or 'W' in rules:
        keep = {}
        for i,s in selected.items():
            if 'H' in rules and sum(bool(book.get(t)) for t in range(i-5,i))>=2:
                continue
            if 'W' in rules:
                c = px.close[i-9:i+1,s.j]
                if len(c)<10 or 10*int(c[-1])<c.sum() or c[-1]<c[-6]:
                    continue
            keep[i] = s
        selected = keep
    return prev.schedule(book,{},selected,rules)


def advance(px,t,p,slip,late):
    # R14 的 W 会让趋势仓提前卖出。本轮 W 只筛修复，直接沿用基础持仓规则。
    result = m.advance(px,t,p,slip,late)
    x,j = p['row'],p['s'].j
    if ('X' in x['rules'] and x['key']=='N' and t==p['start']+1 and result[1]
            and not p['pending'] and not px.halt[t,j] and p['mark']<min(p['entry'],px.ma5[t,j])):
        x.update(horizon=2,early_signal=px.days[t])
    return result


def delayed(s,q,opening,up,down,policy):
    if not q.eligible or not q.op or q.op>=up:
        return 0
    ceiling = s.limit if policy=='原执行' else min(opening,s.limit)
    if q.op<=ceiling:
        return q.op
    if (s.key=='C2' or policy=='等回落') and down<ceiling and q.low<ceiling:
        return ceiling
    return 0


def replay(px,book,a,b,name,case='',capital=CAP,quotes=None,omit=(),random=False):
    rules = MODES[name]
    slip = 30 if case=='三倍滑点' else 10
    cash = peak = capital
    streak = longest = 0
    pause = ''
    p = pending = None
    orders,events,daily,profit = [],[],[],[]
    counts = Counter()
    nav = np.empty(b-a,dtype=np.int64)
    for t in range(a,b):
        day = px.days[t]
        if pending and t==pending['start']:
            cost = v.v.enter(px,pending,t,case,slip,quotes)
            if cost:
                cash -= cost
                p = pending
            else:
                reason = pending['row']['reason']
                if reason=='缺价':
                    raise ValueError((day,name,reason))
                counts[reason] += 1
            pending = None
        mv = 0
        if p:
            x = p['row']
            gain,mv,action,adj = advance(px,t,p,slip,case=='止损晚卖')
            cash += gain
            if not random:
                events.append(dict(signal=x['signal'],code=x['code'],day=day,action=action,pending=p['pending'],
                                   value=mv,adjustment=adj,stop=m.stop_price(p['entry'],x['bp'])))
            if not mv:
                profit.append(x['pnl'])
                streak = streak+1 if x['pnl']<0 else 0
                longest = max(longest,streak)
                p = None
        equity = cash+mv
        nav[t-a] = equity
        peak = max(peak,equity)
        if not pause and equity*100<=peak*93:
            pause = day
            assert not pending
        if not pause and not p and not pending:
            for s in book.get(t,()):
                if s in omit or (quotes is not None and s not in quotes):
                    continue
                active = rules.replace('J','') if s.gap<200 else rules
                row,why = v.plan(s,active,equity,peak,streak,slip)
                if why:
                    counts[why] += 1
                    continue
                row.update(signal=day,code=px.codes[s.j])
                orders.append(row)
                pending = dict(s=s,row=row,start=t+1+int(case=='买入晚一天'))
                break
        if not random:
            daily.append(dict(day=day,equity=equity,cash=cash,value=mv,held=int(bool(p)),waiting=int(bool(pending)),
                              frozen=pending['row']['budget'] if pending else 0,peak=peak,level=0,streak=streak,
                              reserved=p['row']['reserved'] if p else pending['row']['risk'] if pending else 0))
    assert not pending
    if p:
        x.update(reason='未结',pending=p['pending'],last_mark=p['mark'],open_value=mv,
                 floating=mv-x['entry']*x['qty']+x['credit']-x['buy_fee'])
    assert equity==capital+sum(profit)+(x['floating'] if p else 0)
    st = dict(net=100*(equity/capital-1),pause=pause,issue='未结' if p else '')
    if random:
        return st
    span = (pd.Timestamp(px.days[b-1])-pd.Timestamp(px.days[a])).days/365.2425
    path = np.r_[capital,nav]
    top = sum(sorted((x for x in profit if x>0),reverse=True)[:ceil(len(profit)/20)])
    usage = np.array([d['value'] for d in daily])/nav
    st.update(end=equity,cagr=100*((equity/capital)**(1/span)-1),n=len(profit),usage=float(100*usage.mean()),
              max_usage=float(100*usage.max()),trimmed=100*((equity-top)/capital-1),top=top,
              drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()),fees=sum(x.get('fees',x.get('buy_fee',0)) for x in orders),
              wins=sum(x>0 for x in profit),streak=longest,counts=dict(counts),
              beyond=sum(x.get('excess',0)>0 for x in orders),worst=min(profit,default=0))
    return st,nav,orders,events,daily


def evaluate(px,label,dest,prior):
    ref = pd.read_csv(OLD/f'{label}权益.csv')
    a,b = px.days.index(ref.day.iloc[0]),px.days.index(ref.day.iloc[-1])+1
    assert px.days[a:b]==ref.day.tolist()
    items,pool = v.signals(px,label,a,b)
    good = prev.minute.filter_pool(px,pool)
    book = m.schedule(s for s in items if s.keep)
    selected = {i:g[0] for i,g in good.items()}
    data = {'资金':[],'订单':[],'持仓':[],'随机':[],'年度':[],'筛选':[]}
    original = pd.read_csv(OLD/f'{label}订单.csv',converters={'rules':str}).groupby(['mode','case'])
    stats,curves = {},{}
    for name,rules in MODES.items():
        choices = schedule(px,book,selected,rules)
        for i,s in selected.items():
            c = px.close[i-9:i+1,s.j]
            data['筛选'].append(dict(mode=name,signal=px.days[i],code=px.codes[s.j],accepted=s in choices.get(i,()),
                recent=sum(bool(book.get(t)) for t in range(i-5,i)),close=c[-1],ma10=c.mean(),ma5_change=(int(c[-1])-int(c[-6]))/5))
        for case in ('',*study.STRESS):
            st,nav,orders,events,daily = replay(px,choices,a,b,name,case)
            if name in CONTROLS:
                target = prior[name]['stress'][case] if case else prior[name]
                assert all(target[k]==z for k,z in st.items()),(label,name,case)
                old = original.get_group((name,case or '常规')).reset_index(drop=True)
                new = pd.DataFrame(orders)
                pd.testing.assert_frame_equal(new,old[new.columns],check_dtype=False,check_exact=True)
                if not case:
                    np.testing.assert_array_equal(nav,ref[name])
            if not case:
                stats[name],curves[name] = st,nav
                annual = v.v.annual_stats(ref.day,nav,orders)
                data['年度'].extend(dict(mode=name,year=y,**row) for y,row in annual.items())
                st.update(annual={y:x['net'] for y,x in annual.items()},stress={})
            else:
                stats[name]['stress'][case] = st
            for k,rows in [('资金',daily),('订单',orders),('持仓',events)]:
                data[k].extend(dict(x,mode=name,case=case or '常规') for x in rows)
    for rep,(sample,_,filtered) in enumerate(prev.random_books([(s,px.days[s.i][:4]) for s in items],pool,good)):
        for name,rules in MODES.items():
            st = replay(px,schedule(px,sample,filtered,rules),a,b,name,random=True)
            data['随机'].append(dict(mode=name,rep=rep,**st))
    rand = pd.DataFrame(data['随机'])
    orig = pd.read_csv(OLD/f'{label}随机.csv',keep_default_na=False,float_precision='round_trip')
    def controls(df):
        return df[df['mode'].isin(CONTROLS)].set_index(['mode','rep']).sort_index()
    pd.testing.assert_frame_equal(controls(rand),controls(orig),check_exact=True)
    tests = []
    for name in NEW:
        nav = curves[name].astype(float)
        tests.extend((nav,CAP*nav/curves[BASE]))
    for name,p in zip(NEW,study.adjusted_p(np.column_stack(tests)).reshape(-1,2),strict=True):
        st = stats[name]
        group = rand[rand['mode']==name]
        st['p90'] = float(group.net.quantile(.9)) if group.issue.eq('').all() else None
        st['adjusted'] = p.tolist()
        st['failed'] = m.r.failures(st,stats[BASE],label=='连续')
        if label=='连续':
            high = st['stress']['三倍滑点']
            criteria = {'年化':st['cagr']>5,'回撤':st['drawdown']<=5.25,'连亏':st['streak']<=8,
                        '利用率':st['usage']>8,'去极端':st['trimmed']>=stats[BASE]['trimmed'] and st['trimmed']>0,
                        '三倍滑点':high['net']>0 and not high['issue'] and not high['pause']}
            st['failed'].extend(k for k,ok in criteria.items() if not ok)
    pd.DataFrame(curves,index=ref.day).to_csv(dest/f'{label}权益.csv',encoding='utf-8-sig')
    for k,rows in data.items():
        save_csv(dest,label+k,rows)
    return stats


def run():
    reg = ROOT/'registration.json'
    spec = json.loads(reg.read_bytes())
    assert spec['candidates']==[MODES[n][3:] for n in NEW] and spec['seed']==study.SEED
    assert spec['times']==TIMES and spec['policy']==POLICY
    inputs = spec['inputs']
    for f,value in inputs.items():
        if base.digest(v.r.HOME/f)!=value:
            raise ValueError(f)
    dest = ROOT/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    paths = [reg,Path(__file__),Path(__file__).with_name('evo_r18_paths.py'),
             Path(__file__).with_name('evo_r18_audit.py'),v.r.HOME/'tests/test_evo_r18.py']
    inputs.update({str(f.relative_to(v.r.HOME)):base.digest(f) for f in paths})
    base.save(dest/'lock.json',inputs)
    print(dest,flush=True)
    prior = json.loads((OLD/'results.json').read_bytes())
    result = {}
    for source,labels in [(study.history.ROOT,m.LABELS[:4]),(m.r.r6.OLD/'holdout',m.LABELS[4:])]:
        px = base.Panel(*study.history.load_bars(source))
        for label in labels:
            result[label] = evaluate(px,label,dest,prior[label])
            print(label,'三对照一致',[round(s['cagr'],4) for s in result[label].values()],flush=True)
        del px
    base.save(dest/'results.json',result)
    return dest


if __name__=='__main__':
    run()
