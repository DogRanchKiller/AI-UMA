"""第六轮短线和趋势的筛选、期限双因素账户对照。"""
import json
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r1 as r1, evo_r2 as r2, evo_r4 as r4, evo_r6_signals as signals


ROOT = signals.ROOT
OLD = ROOT.parent/'evo-r5'
SPEC = r2.paths.ROOT/'docs'/'第六轮买点与双策略R6.md'
VARIANTS = ('原组','仅筛选','仅改期','候选')


def lock():
    reg = ROOT/'registration.json'
    plan = json.loads(reg.read_bytes())
    diag = ROOT/'signals'
    if (plan['spec']!=r1.digest(SPEC) or plan['seed']!=r2.SEED or
            any(r1.digest(diag/f)!=v for f,v in plan['diagnosis'].items()) or
            json.loads((diag/'run.json').read_bytes())['inputs']!=signals.fingerprints()):
        raise ValueError('诊断资料或登记已变化')
    external = json.loads((OLD/'validation'/'run.json').read_bytes())['inputs']
    if any(r1.digest(OLD/'holdout'/f)!=v for f,v in external.items()):
        raise ValueError('外部旧档有变化')
    dest = ROOT/'accounts'
    dest.mkdir()
    r1.save(dest/'lock.json',dict(time=datetime.now().astimezone().isoformat(),code=r1.digest(Path(__file__)),
                                  registration=r1.digest(reg),external=external))
    return plan['rules'],dest


def decisions(px,key,seq,field):
    data = {}
    for i,(_,j) in seq:
        f = signals.features(px,key,i,j)
        f['keep'] = f[field]=='震荡' if field=='state' else f[field]
        data[i] = f
    return data


def random_sets(days,seq,data):
    years = defaultdict(list)
    for i,_ in seq:
        years[days[i][:4]].append(i)
    quotas = [(v,sum(data[i]['keep'] for i in v)) for v in years.values()]
    rng = np.random.default_rng(r2.SEED)
    for _ in range(100):
        selected = {i for v,n in quotas for i in rng.choice(v,n,replace=False)}
        yield [x for x in seq if x[0] in selected]


def failures(group,continuous):
    s = group['候选']
    errors = []
    if s['net']<=0:
        errors.append('净收益非正')
    if s['pause'] or any(group[v]['issue'] for v in VARIANTS):
        errors.append('暂停或对照存在缺档未结')
    if s['net']<=max(group[v]['net'] for v in VARIANTS[:-1]):
        errors.append('未超过全部对照')
    if continuous:
        return errors
    if s['n']<20:
        errors.append('不足20笔')
    if sum(v>0 for v in s['annual'].values())<2:
        errors.append('盈利年份不足')
    if (s['trimmed'] or 0)<=0:
        errors.append('去掉最佳5%未盈利')
    if s['net']<=s['p90'] or any(x['issue'] for x in group['random']):
        errors.append('随机对照未过')
    if max(s['adjusted'])>.05:
        errors.append('联合校正未过')
    errors.extend(k for k,x in group['stress'].items()
                  if not x['n'] or x['net']<=0 or x['pause'] or x['issue'])
    return errors


def evaluate(px,orders,rules,a,b,label,dest):
    dates = px.days[a:b]
    bounds = [0]+[i for i in range(1,len(dates)) if dates[i][:4]!=dates[i-1][:4]]+[len(dates)]
    groups,curves = {},{}
    trades,holds,decisions_log,tests = [],[],[],[]
    for key,(old,new,field) in rules.items():
        seq = [(i,pair) for i,pair in orders[key] if pair[0]>=a and i<b-25]
        data = decisions(px,key,seq,field)
        keep = [row for row in seq if data[row[0]]['keep']]
        decisions_log.extend(dict(strategy=key,origin=px.days[origin],signal=px.days[i],code=px.codes[j],**data[i])
                             for i,(origin,j) in seq)
        g = groups[key] = {}
        # 期限由每次回放前写入，四个账户只改变入选集合与退出期限。
        def replay(items,horizon,stress='',detail=False):
            features = {i:dict(data[i],horizon=horizon) for i,_ in items}
            return r4.replay(px,key+str(horizon)+'F',items,features,'周期切换',a,b,stress,detail=detail)

        for variant,items,h in zip(VARIANTS,(seq,keep,seq,keep),(old,old,new,new)):
            s,curve,rows,log,_ = replay(items,h,detail=True)
            g[variant] = s
            curves[key+variant] = curve
            s['signals'] = len(items)
            s['annual'] = {dates[i][:4]:float(100*(curve[j-1]/(curve[i-1] if i else r2.CAPITAL)-1))
                           for i,j in zip(bounds,bounds[1:])}
            trades.extend(dict(strategy=key,variant=variant,**row) for row in rows)
            holds.extend(dict(strategy=key,variant=variant,**row) for row in log)
        g['stress'] = {case:replay(keep,new,case)[0] for case in r2.STRESS}
        g['random'] = [replay(sample,new)[0] for sample in random_sets(px.days,seq,data)]
        g['候选']['p90'] = float(np.percentile([s['net'] for s in g['random']],90))
        candidate = curves[key+'候选'].astype(float)
        tests.extend([candidate,*(r2.CAPITAL*candidate/curves[key+v] for v in ('原组','仅改期'))])
    adjusted = r2.adjusted_p(np.column_stack(tests)).reshape(len(groups),3)
    for g,p in zip(groups.values(),adjusted):
        g['候选']['adjusted'] = p.tolist()
        g['候选']['failed'] = failures(g,label=='连续')
    pd.DataFrame(curves,index=dates).to_csv(dest/f'{label}权益.csv',index_label='day',encoding='utf-8-sig')
    for name,rows in [('交易',trades),('持仓',holds),('决策',decisions_log)]:
        pd.DataFrame(rows).to_csv(dest/f'{label}{name}.csv',index=False,encoding='utf-8-sig')
    return groups


def run():
    rules,dest = lock()
    groups = {}
    for source in (r2.history.ROOT,OLD/'holdout'):
        px = r1.Panel(*r2.history.load_bars(source))
        orders = r2.schedules(px)
        end = len(px.days)
        if source==r2.history.ROOT:
            first,second = [next(i for i,d in enumerate(px.days) if d>=year) for year in ('2021','2024')]
            parts = [('早段',0,first),('前段',first,second),('后段',second,end),('连续',0,end)]
        else:
            parts = [('旧档',0,end)]
        for label,a,b in parts:
            groups[label] = evaluate(px,orders,rules,a,b,label,dest)
            print(label,[(k,g['候选']['n'],round(g['候选']['net'],3),g['候选']['failed'])
                         for k,g in groups[label].items()])
        del px
    r1.save(dest/'results.json',groups)


if __name__=='__main__':
    run()
