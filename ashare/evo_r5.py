"""R5 单候选开发复现与一次性早期留出检验。"""
import argparse
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r4 as r4, evo_r2 as r2, evo_r1 as r1

ROOT = r4.ROOT.parent/'evo-r5'
OLD = r4.ROOT/'20261220-143720-310731'
SPEC = r4.SPEC.parent/'第五轮低波趋势稳健性R5.md'
KEY = 'E15F'
MODE = '周期切换'


class Candidate:
    @staticmethod
    def screen(f, balance):
        if f['wide'] < .45:
            return '弱市'
        if f['stretch']>1.05:
            return '偏离五日线'
        if r2.size(balance,f['limit'],100,10)[0]<200:
            return '不足两手'
        return ''

    @staticmethod
    def close_exit(age,entry,peak,close):
        if age==0 and close*100<=entry*98:
            return '首日走弱'
        if peak*100>=entry*106 and close*100<=peak*96:
            return '盈利保护'
        return ''


def decisions(px, seq):
    out = {}
    for i,(_,j) in seq:
        close = int(px.close[i,j])
        ma5 = px.ma5[i,j]
        daily = px.close[i-19:i+1,j]/px.preclose[i-19:i+1,j]
        ma20 = (close/np.cumprod(np.r_[1.,daily[:0:-1]])).mean()
        wide = float(px.breadth[i-4:i+1].mean())
        prior = float(px.breadth[i-9:i-4].mean())
        up = close>ma5>ma20
        old = 1 if wide<.45 or close<ma5 else 20 if wide>=.55 and up else 5
        new = 20 if up and (wide>=.55 or min(prior,wide)>=.50) else 5
        out[i] = dict(signal=px.days[i],code=px.codes[j],wide=wide,prior=prior,stretch=float(close/ma5),
                      limit=(close*101+50)//100,horizon=new,r4=old)
    return out


def evaluate(px, seq, a, b, label, dest):
    seq = [(i,pair) for i,pair in seq if pair[0]>=a and i<b-25]
    data = decisions(px,seq)
    old = {i:dict(f,horizon=f['r4']) for i,f in data.items()}
    nav, stats, rows, logs = {}, {}, [], []
    dates = px.days[a:b]
    bounds = [0]+[i for i in range(1,len(dates)) if dates[i][:4]!=dates[i-1][:4]]+[len(dates)]
    for name,mode,features,policy in [('五日',r4.BASE,old,None),('R4',MODE,old,None),('R5',MODE,data,Candidate)]:
        s,curve,trades,log,excluded = r4.replay(px,KEY,seq,features,mode,a,b,detail=True,policy=policy)
        nav[name],stats[name] = curve,s
        s['annual'] = {dates[i][:4]:float(100*(curve[j-1]/(curve[i-1] if i else r2.CAPITAL)-1))
                       for i,j in zip(bounds,bounds[1:])}
        rows.extend(dict(version=name,**row) for row in trades)
        logs.extend(dict(version=name,**event) for event in log)
    pd.DataFrame(nav,index=dates).to_csv(dest/f'{label}权益.csv',index_label='day',encoding='utf-8-sig')
    pd.DataFrame(rows).to_csv(dest/f'{label}交易.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(logs).to_csv(dest/f'{label}持仓.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(data.values()).to_csv(dest/f'{label}信号.csv',index=False,encoding='utf-8-sig')
    s = stats['R5']
    failed = []
    if any(v['issue'] for v in stats.values()) or s['pause']:
        failed.append('缺档未结或暂停')
    if s['net']<=0:
        failed.append('净收益非正')
    if s['net']<=max(stats['R4']['net'],stats['五日']['net']):
        failed.append('未超两基准')
    s['failed'] = failed
    if label=='连续':
        return stats
    if s['n']<20 or sum(x>0 for x in s['annual'].values())<2:
        failed.append('交易数或盈利年份不足')
    if (s['trimmed'] or 0)<=0:
        failed.append('剔除最佳5%后未盈利')
    stats['stress'] = {}
    for case in r2.STRESS:
        v = r4.replay(px,KEY,seq,data,MODE,a,b,case,policy=Candidate)[0]
        stats['stress'][case] = v
        if v['n']==0 or v['net']<=0 or v['pause'] or v['issue']:
            failed.append(case)
    years = {}
    for i,_ in seq:
        years.setdefault(px.days[i][:4],[]).append(i)
    rng = np.random.default_rng(r2.SEED)
    samples = []
    for _ in range(50):
        remove = {i for v in years.values() for i in rng.choice(v,len(set(v)&excluded),replace=False)}
        samples.append(r4.replay(px,KEY,seq,data,MODE,a,b,random_skip=remove,policy=Candidate)[0])
    stats['random'] = samples
    s['p90'] = float(np.percentile([v['net'] for v in samples],90))
    if s['net']<=s['p90'] or any(v['issue'] for v in samples):
        failed.append('随机对照未过')
    test = np.column_stack([nav['R5'],*(r2.CAPITAL*nav['R5'].astype(float)/nav[k] for k in ('五日','R4'))])
    s['adjusted'] = r2.adjusted_p(test).tolist()
    if max(s['adjusted'])>.05:
        failed.append('多重校正未过')
    return stats


def fingerprints():
    reg = ROOT/'registration.json'
    spec = json.loads(reg.read_bytes())
    if spec['spec']!=r1.digest(SPEC) or spec['r4']!=r1.digest(OLD/'results.json'):
        raise ValueError('登记依据已变')
    sources = [reg,Path(__file__),*(Path(m.__file__) for m in (r4,r2,r1,r2.history,r2.patterns))]
    return {p.name:r1.digest(p) for p in sources}


def develop():
    version = fingerprints()
    px = r1.Panel(*r2.history.load_bars(r2.history.ROOT))
    seq = r2.schedules(px)['E1']
    start,split = [next(i for i,d in enumerate(px.days) if d>=y) for y in ('2021','2024')]
    dest = ROOT/'development'
    dest.mkdir()
    groups = {}
    for label,a,b in [('前段',start,split),('后段',split,len(px.days)),('连续',start,len(px.days))]:
        groups[label] = evaluate(px,seq,a,b,label,dest)
        ref = pd.read_csv(OLD/f'{label}权益.csv')
        current = pd.read_csv(dest/f'{label}权益.csv')
        for source,target in [(MODE,'R4'),(r4.BASE,'五日')]:
            if not current[target].equals(ref[KEY+source]) or not current.day.equals(ref.day):
                raise ValueError((label,target,'基准日权益不一致'))
    r1.save(dest/'results.json',groups)
    r1.save(ROOT/'lock.json',dict(time=datetime.now().astimezone().isoformat(),version=version,
            development=r1.digest(dest/'results.json'),candidate='R5',last=px.days[-1]))
    for k,h in groups.items():
        print(k,h['R5'])


def validate():
    lock = json.loads((ROOT/'lock.json').read_bytes())
    if fingerprints()!=lock['version'] or lock['development']!=r1.digest(ROOT/'development'/'results.json'):
        raise ValueError('候选版或开发回执有变')
    source = ROOT/'holdout'
    px = r1.Panel(*r2.history.load_bars(source))
    if not ('2015-01-01'<=px.days[0]<px.days[-1]<='2017-12-31'):
        raise ValueError('验证期越界')
    seq = r2.schedules(px)['E1']
    dest = ROOT/'validation'
    dest.mkdir()
    r1.save(dest/'run.json',dict(time=datetime.now().astimezone().isoformat(),lock=r1.digest(ROOT/'lock.json'),
            inputs={f:r1.digest(source/f) for f in ('meta.csv','daily_bs.parquet')},
            first=px.days[0],last=px.days[-1],days=len(px.days)))
    result = evaluate(px,seq,0,len(px.days),'留出',dest)
    r1.save(dest/'results.json',result)
    print(result['R5'])


if __name__=='__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('stage',choices=('develop','validate'))
    if cli.parse_args().stage=='develop':
        develop()
    else:
        validate()
