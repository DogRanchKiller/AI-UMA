"""第二十轮年化稳定性研究，金额以分计。"""
from datetime import datetime
import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r18 as engine, evo_r19 as prior
from .evo_r19 import BASE, W, CAP, base, m, v, study, save_csv

ROOT = prior.ROOT.parent/'evo-r20'
OLD = prior.ROOT/'20261220-233452-409579'
MAIN = '密集择强'
CONTROLS = [BASE,W,'留空站稳',MAIN]
MODES = dict.fromkeys(CONTROLS,'') | {'宽一分':'L','严一分':'S','修复强收':'N',
    '趋势确认':'T','低吸确认':'P','强收趋势':'NT','强收低吸':'NP','三类确认':'NTP'}
NEW = list(MODES)[len(CONTROLS):]
TIMES = [*engine.TIMES,'1000']


def trade_mode(name):
    return name if name in engine.MODES else W


def schedules(px,original,selected):
    plans = {n:engine.schedule(px,original,selected,engine.MODES[n]) for n in CONTROLS[:3]}
    # 以未做 T/P 筛选的原信号簿计算密集度，拒绝同日原信号不影响历史计数。
    restrictions = {}
    for i,group in plans[W].items():
        for s in group:
            j = s.j
            if s.key=='N':
                c = int(px.close[i,j])
                dense = sum(bool(original.get(t)) for t in range(i-5,i))>=2
                diff = c-int(px.close[i-5:i,j].max()) if dense else 1
                if diff < 1 or 4*c < 3*int(px.high[i,j])+int(px.low[i,j]):
                    restrictions[s] = (diff,4*c < 3*int(px.high[i,j])+int(px.low[i,j]))
            elif not s.quality:
                if s.key=='E1' and px.close[i,j]<px.ma5[i,j]:
                    restrictions[s] = 'T'
                elif s.key=='C2' and s.weak:
                    restrictions[s] = 'P'
    for name in (MAIN,*NEW):
        rule = MODES[name]
        bound = {'L':-1,'S':1}.get(rule,0)
        book = plans[W].copy()
        for s,condition in restrictions.items():
            if s.key=='N':
                diff,soft = condition
                remove = diff<bound or ('N' in rule and soft)
            else:
                remove = condition in rule
            if remove:
                remaining = tuple(item for item in book[s.i] if item!=s)
                if remaining:
                    book[s.i] = remaining
                else:
                    del book[s.i]
        plans[name] = book
    return plans


def books(px,label,a,b):
    items,pool = v.signals(px,label,a,b)
    good = engine.prev.minute.filter_pool(px,pool)
    original = m.schedule(s for s in items if s.keep)
    return items,pool,good,schedules(px,original,{i:g[0] for i,g in good.items()})


def evaluate(px,label,dest,reference):
    ref = pd.read_csv(OLD/f'{label}权益.csv')
    a,b = px.days.index(ref.day.iloc[0]),px.days.index(ref.day.iloc[-1])+1
    assert px.days[a:b]==ref.day.tolist()
    items,pool,good,plans = books(px,label,a,b)
    data = {k:[] for k in ('资金','订单','持仓','随机','年度','筛选','原信号')}
    original = pd.read_csv(OLD/f'{label}订单.csv',converters={'rules':str}).groupby(['mode','case'])
    stats,curves = {},{}
    for i,group in good.items():
        s = group[0]
        j = s.j
        close = px.close[i-9:i+1,j]
        recent = [bool(plans[BASE].get(t)) for t in range(i-5,i)]
        for name,book in plans.items():
            data['筛选'].append(dict(mode=name,signal=px.days[i],code=px.codes[j],accepted=s in book.get(i,()),
                recent=sum(recent),last_two=sum(recent[-2:]),close=close[-1],ma10=close.mean(),
                ma5_change=(int(close[-1])-int(close[-6]))/5,prior_peak=close[-6:-1].max(),
                relative_volume=px.volume[i,j]/px.volume[i-5:i,j].mean(),gap=s.gap,
                high=px.high[i,j],low=px.low[i,j],weak=s.weak,quality=s.quality))
    for name,book in plans.items():
        for s in items:
            if s.keep:
                data['原信号'].append(dict(mode=name,signal=px.days[s.i],code=px.codes[s.j],key=s.key,
                    accepted=s in book.get(s.i,()),weak=s.weak,quality=s.quality,
                    close=px.close[s.i,s.j],ma5=px.ma5[s.i,s.j]))
        for case in ('',*study.STRESS):
            st,nav,orders,events,daily = engine.replay(px,book,a,b,trade_mode(name),case)
            if name in CONTROLS:
                target = reference[name]['stress'][case] if case else reference[name]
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
    draws = engine.prev.random_books([(s,px.days[s.i][:4]) for s in items],pool,good)
    for rep,(sample,_,selected) in enumerate(draws):
        for name,book in schedules(px,sample,selected).items():
            st = engine.replay(px,book,a,b,trade_mode(name),random=True)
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


def check(dest):
    for f,h in json.loads((dest/'lock.json').read_bytes()).items():
        if base.digest(v.r.HOME/f)!=h:
            raise ValueError(f)


def run():
    reg = ROOT/'registration.json'
    spec = json.loads(reg.read_bytes())
    assert spec['controls']==CONTROLS and spec['candidates']==[MODES[n] for n in NEW]
    assert spec['seed']==study.SEED and spec['times']==TIMES
    assert spec['capital']==list(range(1500000,2500001,100000))
    inputs = spec['inputs']
    files = [reg,*sorted(Path(__file__).parent.glob('evo_r20*.py')),*sorted((v.r.HOME/'tests').glob('test_evo_r20*.py'))]
    inputs.update({str(f.relative_to(v.r.HOME)):base.digest(f) for f in files})
    dest = ROOT/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    base.save(dest/'lock.json',inputs)
    print(dest,flush=True)
    check(dest)
    prior_stats = json.loads((OLD/'results.json').read_bytes())
    results = {}
    for source,labels in [(study.history.ROOT,m.LABELS[:4]),(m.r.r6.OLD/'holdout',m.LABELS[4:])]:
        px = base.Panel(*study.history.load_bars(source))
        for label in labels:
            results[label] = evaluate(px,label,dest,prior_stats[label])
            print(label,'四对照一致',[round(s['cagr'],4) for s in results[label].values()],flush=True)
        del px
    base.save(dest/'results.json',results)
    return dest


if __name__=='__main__':
    run()
