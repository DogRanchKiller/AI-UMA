"""第十九轮。只筛修复首位，交易与核算沿用 R18，金额为分。"""
from datetime import datetime
import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r18 as prev
from .evo_r18 import BASE, MAIN, CAP, base, m, v, study, save_csv

ROOT = prev.ROOT.parent/'evo-r19'
OLD = prev.ROOT/'20261220-231439-774347'
W = '修复站稳'
CONTROLS = [BASE,MAIN,W,'留空站稳']
MODES = dict.fromkeys(CONTROLS,'') | {'密集择强':'A','放量确认':'B','缺口回避':'C','近期留空':'D',
    '择强放量':'AB','择强避缺':'AC','放量避缺':'BC','三重确认':'ABC'}
NEW = list(MODES)[len(CONTROLS):]


def schedules(px,original,selected):
    result = {n:prev.schedule(px,original,selected,prev.MODES[n]) for n in CONTROLS}
    # 只从已通过 W 的首位中删去信号。原策略同日的优先级、未成交信号和日期都保留。
    blocked = {}
    for i,s in selected.items():
        if s not in result[W].get(i,()):
            continue
        j = s.j
        recent = [bool(original.get(t)) for t in range(i-5,i)]
        failed = ''
        if sum(recent)>=2 and px.close[i,j]<px.close[i-5:i,j].max():
            failed += 'A'
        # 日线面板以手记量，保留不足一手的股数。
        shares = np.rint(px.volume[i-5:i+1,j]*100).astype('int64')
        if 10*shares[-1]<3*shares[:-1].sum():
            failed += 'B'
        if s.gap>=200:
            failed += 'C'
        if any(recent[-2:]):
            failed += 'D'
        if failed:
            blocked[i] = failed
    for name in NEW:
        book = result[W].copy()
        for i,failed in blocked.items():
            if any(c in failed for c in MODES[name]):
                if len(book[i])==1:
                    del book[i]
                else:
                    book[i] = book[i][:-1]
        result[name] = book
    return result


def books(px,label,a,b):
    items,pool = v.signals(px,label,a,b)
    good = prev.prev.minute.filter_pool(px,pool)
    original = m.schedule(s for s in items if s.keep)
    return items,pool,good,schedules(px,original,{i:g[0] for i,g in good.items()})


def evaluate(px,label,dest,prior):
    ref = pd.read_csv(OLD/f'{label}权益.csv')
    a,b = px.days.index(ref.day.iloc[0]),px.days.index(ref.day.iloc[-1])+1
    assert px.days[a:b]==ref.day.tolist()
    items,pool,good,plans = books(px,label,a,b)
    data = {k:[] for k in ('资金','订单','持仓','随机','年度','筛选')}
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
                relative_volume=px.volume[i,j]/px.volume[i-5:i,j].mean(),gap=s.gap))
    for name,book in plans.items():
        for case in ('',*study.STRESS):
            st,nav,orders,events,daily = prev.replay(px,book,a,b,name if name in CONTROLS else W,case)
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
    draws = prev.prev.random_books([(s,px.days[s.i][:4]) for s in items],pool,good)
    for rep,(sample,_,selected) in enumerate(draws):
        for name,book in schedules(px,sample,selected).items():
            st = prev.replay(px,book,a,b,name if name in CONTROLS else W,random=True)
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
    assert spec['seed']==study.SEED and spec['times']==prev.TIMES
    assert spec['capital']==list(range(1500000,2500001,100000))
    inputs = spec['inputs']
    files = [reg,*sorted(Path(__file__).parent.glob('evo_r19*.py')),*sorted((v.r.HOME/'tests').glob('test_evo_r19*.py'))]
    inputs.update({str(f.relative_to(v.r.HOME)):base.digest(f) for f in files})
    dest = ROOT/datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    base.save(dest/'lock.json',inputs)
    print(dest,flush=True)
    check(dest)
    prior = json.loads((OLD/'results.json').read_bytes())
    results = {}
    for source,labels in [(study.history.ROOT,m.LABELS[:4]),(m.r.r6.OLD/'holdout',m.LABELS[4:])]:
        px = base.Panel(*study.history.load_bars(source))
        for label in labels:
            results[label] = evaluate(px,label,dest,prior[label])
            print(label,'四对照一致',[round(s['cagr'],4) for s in results[label].values()],flush=True)
        del px
    base.save(dest/'results.json',results)
    return dest


if __name__=='__main__':
    run()
