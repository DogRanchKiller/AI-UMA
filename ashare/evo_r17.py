"""R17 隔离研究。复用 R16 的下单、撮合、费用、止损与停牌处理。"""
from collections import Counter, defaultdict
from datetime import datetime
import json
from math import ceil
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r16 as v, evo_r17_minute as minute
from .evo_r16 import BASE,CAP,m,study,base
from .evo_r17_minute import ROOT,OLD

MODES = {BASE:'','同日择优':'C','普跌修复':'N','择优修复':'CN','双向择优':'D','优质修复':'CNA',
         '快速修复':'CNB','双向择优修复':'DN','优质快速修复':'CNAB','双向优质修复':'DNA',
         '双向快速修复':'DNB','综合优化修复':'DNAB'}
CONTROL = list(MODES)[:4]
NEW = list(MODES)[4:]


def schedule(book,normal,good,rules):
    out = dict(book)
    for i,g in book.items():
        if len(g)>1 and ('C' in rules or 'D' in rules and not any(s.key=='E1' and s.quality for s in g)):
            out[i] = sorted(g,key=lambda s:not (s.key=='C2' and s.quality))
    if 'N' in rules:
        for i,s in (good if 'A' in rules else normal).items():
            out[i] = (*out.get(i,()),s)
    return out


def replay(px,book,a,b,name,case='',detail=True,omit=(),quotes=None):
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
            cost = v.prev.enter(px,queue,t,case,slip,quotes)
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
            gain,mv,action,adj = v.v.advance(px,t,p,slip,case=='止损晚卖')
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
            assert queue is None
        if not pause and not p and not queue:
            for s in book.get(t,()):
                if s in omit or (quotes is not None and s not in quotes):
                    continue
                row,why = v.plan(s,rules,equity,peak,streak,slip)
                if why:
                    counts[why] += 1
                    continue
                if 'B' in rules and s.key=='N':
                    row['horizon'] = 2
                row.update(signal=day,code=px.codes[s.j])
                orders.append(row)
                queue = dict(s=s,original=s,row=row,start=t+1+int(case=='买入晚一天'))
                break
        if detail:
            daily.append(dict(day=day,equity=equity,cash=cash,value=mv,held=int(bool(p)),waiting=int(bool(queue)),
                              frozen=queue['row']['budget'] if queue else 0,peak=peak,level=0,streak=streak,
                              reserved=p['row']['reserved'] if p else queue['row']['risk'] if queue else 0))
    assert queue is None
    if p:
        x.update(reason='未结',pending=p['pending'],last_mark=p['mark'],open_value=mv,
                 floating=mv-x['entry']*x['qty']+x['credit']-x['buy_fee'])
    assert equity==CAP+sum(profit)+(x['floating'] if p else 0)
    st = dict(net=100*(equity/CAP-1),pause=pause,issue='未结' if p else '')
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


def random_books(items,pool,good):
    groups = defaultdict(list)
    for s,year in items:
        groups[s.key,year].append(s)
    quotas = [(g,sum(s.keep for s in g)) for g in groups.values()]
    rng = np.random.default_rng(study.SEED)
    other = np.random.default_rng(np.random.SeedSequence(study.SEED).spawn(1)[0])
    for _ in range(100):
        sample = m.schedule(g[i] for g,n in quotas for i in rng.choice(len(g),n,replace=False))
        normal,selected = {},{}
        for t,g in pool.items():
            used = {s.j for s in sample.get(t,())}
            available = [s for s in g if s.j not in used]
            if available:
                normal[t] = available[rng.integers(len(available))]
                eligible = [s for s in good.get(t,()) if s.j not in used]
                if eligible:
                    selected[t] = normal[t] if normal[t] in eligible else eligible[other.integers(len(eligible))]
        yield sample,normal,selected


def save_csv(dest,name,rows):
    pd.DataFrame(rows).to_csv(dest/f'{name}.csv',encoding='utf-8-sig',index=False)


def evaluate(px,label,dest,prior):
    ref = pd.read_csv(OLD/f'{label}权益.csv')
    a,b = px.days.index(ref.day.iloc[0]),px.days.index(ref.day.iloc[-1])+1
    assert px.days[a:b]==ref.day.tolist()
    items,pool = v.signals(px,label,a,b)
    good = minute.filter_pool(px,pool)
    book = m.schedule(s for s in items if s.keep)
    extra,filtered = ({i:g[0] for i,g in d.items()} for d in (pool,good))
    all_signals = items+[s for g in pool.values() for s in g]
    data = {'信号':[dict(vars(s),signal=px.days[s.i],code=px.codes[s.j],qualified=s in good.get(s.i,()),
                    picked_a=s==filtered.get(s.i)) for s in all_signals],
            '资金':[],'订单':[],'持仓':[],'随机':[],'年度':[]}
    original = pd.read_csv(OLD/f'{label}订单.csv',converters={'rules':str}).groupby(['mode','case'])
    stats,curves = {},{}
    for name,rules in MODES.items():
        choices = schedule(book,extra,filtered,rules)
        for case in ('',*study.STRESS):
            st,nav,orders,events,daily = replay(px,choices,a,b,name,case)
            if name in CONTROL:
                target = prior[name]['stress'][case] if case else prior[name]
                assert all(target[k]==z for k,z in st.items()),(label,name,case)
                old = original.get_group((name,case or '常规')).reset_index(drop=True)
                new = pd.DataFrame(orders)
                pd.testing.assert_frame_equal(new,old[new.columns],check_dtype=False,check_exact=True,check_like=True)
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
    for rep,sample in enumerate(random_books([(s,px.days[s.i][:4]) for s in items],pool,good)):
        for name,rules in MODES.items():
            data['随机'].append(dict(mode=name,rep=rep,**replay(px,schedule(*sample,rules),a,b,name,detail=False)))
    rand = pd.DataFrame(data['随机'])
    orig = pd.read_csv(OLD/f'{label}随机.csv',keep_default_na=False,float_precision='round_trip')
    pair = lambda df: df[df['mode'].isin(CONTROL)].set_index(['mode','rep']).sort_index()
    pd.testing.assert_frame_equal(pair(rand),pair(orig),check_exact=True)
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
    assert spec['groups']==list(MODES.values()) and spec['seed']==study.SEED
    inputs = spec['inputs']
    for f,value in inputs.items():
        if base.digest(v.r.HOME/f)!=value:
            raise ValueError(f)
    dest = ROOT/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    paths = [reg,*sorted(Path(__file__).parent.glob('evo_r17*.py')),v.r.HOME/'tests/test_evo_r17.py',
             *sorted(minute.RAW.glob('*/*'))]
    inputs.update({str(f.relative_to(v.r.HOME)):base.digest(f) for f in paths})
    base.save(dest/'lock.json',inputs)
    print(dest,flush=True)
    prior = json.loads((OLD/'results.json').read_bytes())
    result = {}
    for source,labels in [(study.history.ROOT,m.LABELS[:4]),(m.r.r6.OLD/'holdout',m.LABELS[4:])]:
        px = base.Panel(*study.history.load_bars(source))
        for label in labels:
            result[label] = evaluate(px,label,dest,prior[label])
            print(label,'四对照一致', [round(s['cagr'],4) for s in result[label].values()],flush=True)
        del px
    base.save(dest/'results.json',result)
    return dest


if __name__=='__main__':
    run()
