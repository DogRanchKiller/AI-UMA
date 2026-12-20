"""复核原始日线、滚动样本、健康观察和延迟路径。"""
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r13 as v
from . import evo_r12_audit as prior


def check_learning(examples):
    for _,g in examples.groupby(['key','group']):
        done = g[g.qty.gt(0)].sort_values('end',kind='stable')
        rewards = (done.pnl/done.risk).clip(-2,2).to_numpy()
        dates = done.end.to_numpy()
        for x in g.itertuples():
            i = dates.searchsorted(x.signal,side='right')
            assert x.n_prior==min(i,40)
            if i:
                assert x.latest==dates[i-1] and abs(rewards[max(0,i-40):i].mean()-x.mean_prior)<1e-10
            else:
                assert pd.isna(x.latest) and x.mean_prior==0


def check_observation(g,o,h,samples):
    assert not set(o.signal).intersection(g.loc[g.watch,'day'])
    for trigger,series in h.groupby('trigger'):
        last = trigger
        wins = 0
        for x in series.itertuples():
            assert trigger<x.signal<x.day<x.end and last<x.day
            assert (x.end,x.pnl) in samples[x.signal,x.code]
            last = x.end
            wins = wins+1 if x.pnl>0 else 0
            assert x.resume==(wins==2)


def audit(dest):
    for f,digest in json.loads((dest/'lock.json').read_bytes()).items():
        assert v.base.digest(v.r.HOME/f)==digest,f
    results = json.loads((dest/'results.json').read_bytes())
    summary,delay,annual,compat,paths = [],[],[],[],[]
    for label,group in results.items():
        orders,events,ledger,nav,random,examples,h,check = [pd.read_csv(dest/f'{label}{k}.csv') for k in
            ('订单','持仓','资金','权益','随机','学习','观察','兼容')]
        assert len(random)==1300 and not random.duplicated(['mode','rep']).any() and random.issue.isna().all()
        check_learning(examples)
        samples = {}
        for x in examples[examples.keep&examples.qty.gt(0)].itertuples():
            samples.setdefault((x.signal,x.code),set()).add((x.end,x.pnl))
        for percent,part in check.groupby('percent'):
            compat.append(dict(label=label,percent=percent,n=len(part),**{k:part[k].eq('可行').sum() for k in ('old','cost','joint')}))
        source = v.m.r.r6.OLD/'holdout' if label=='旧档' else v.study.history.ROOT
        codes = [c[:2]+'.'+c[2:] for c in orders.code.unique()]
        bars = pd.read_parquet(source/'daily_bs.parquet',columns=['date','code','close','preclose','open','low','isST'],
                               filters=[('code','in',codes),('tradestatus','==',1),('date','>=',nav.day.iloc[0]),('date','<=',nav.day.iloc[-1])])
        prices = {(x.date,x.code.replace('.','')):x for x in bars.itertuples()}
        keys = ['mode','case']
        od,ev = orders.groupby(keys),events.groupby(keys)
        for (name,case),g in ledger.groupby(keys,sort=False):
            o = od.get_group((name,case))
            st = group[name] if case=='常规' else group[name]['stress'][case]
            # 账户均按 R12 主仓优先的预算核算，无分级降仓。观察状态另验。
            prior.verify(st,o,ev.get_group((name,case)),g,prices,case,v.MAIN)
            assert (o.latest.isna()|o.latest.fillna('').le(o.signal)).all()
            assert o.loc[o.retry,'origin'].lt(o.loc[o.retry,'signal']).all()
            assert not o[o.qty.gt(0)].duplicated(['origin','key','code']).any()
            observations = h[(h['mode']==name)&(h.case==case)]
            check_observation(g,o,observations,samples)
            if case=='常规':
                np.testing.assert_array_equal(nav[name],g.equity)
                main = od.get_group((v.MAIN,case))
                cols = ['signal','key','code','role','qty','pnl','fees']
                change = main.loc[main.qty.gt(0),cols].merge(o.loc[o.qty.gt(0),cols],on=cols[:3],how='outer',
                              suffixes=('_main','_new'),indicator=True,validate='one_to_one')
                change['delta'] = change.pnl_new.fillna(0)-change.pnl_main.fillna(0)
                assert change.delta.sum()==st['end']-group[v.MAIN]['end']
                paths.append(change.assign(label=label,mode=name))
                for year,net in st['annual'].items():
                    annual.append(dict(label=label,mode=name,year=year,net=net))
                cols = ['origin','key','code','day','entry','qty','pnl']
                late = od.get_group((name,'买入晚一天'))
                pair = o.loc[o.qty.gt(0),cols].merge(late.loc[late.qty.gt(0),cols],on=cols[:3],how='outer',
                        suffixes=('_normal','_late'),indicator=True,validate='one_to_one')
                delta = pair.pnl_late.fillna(0)-pair.pnl_normal.fillna(0)
                assert delta.sum()==st['stress']['买入晚一天']['end']-st['end']
                delay.append(pair.assign(label=label,mode=name,delta=delta))
            done = o[o.qty.gt(0)]
            extra = done[done.role=='机会']
            assert len(extra)==st['extra'] and extra.pnl.sum()==st['extra_pnl']
            summary.append(dict(label=label,mode=name,case=case,orders=len(o),retries=o.retry.sum(),
                retry_n=done.retry.sum(),retry_pnl=done.loc[done.retry,'pnl'].sum(),extended=done.horizon.eq(15).sum(),
                observed=len(observations),resumes=observations.resume.sum(),watch_days=g.watch.sum(),
                peak_plan=100*((o.prior+o.risk)/o.equity).max(),excess=done.excess.sum(),extra_fee=extra.fees.sum(),
                failed='、'.join(st.get('failed',[])),**{k:x for k,x in st.items() if not isinstance(x,(list,dict))}))
        print(label,len(examples),'学习样本核对完成')
    table = pd.DataFrame(summary)
    assert len(table)==325
    for name,data in [('账户验收',table[table.case=='常规']),('压力结果',table[table.case!='常规']),
                      ('延迟归因',pd.concat(delay)),('主仓对照',pd.concat(paths)),
                      ('年度表现',pd.DataFrame(annual)),('兼容汇总',pd.DataFrame(compat))]:
        data.to_csv(dest/f'{name}.csv',index=False,encoding='utf-8-sig')
    print(table.groupby('case').n.agg(['size','sum']))


if __name__=='__main__':
    audit(Path(sys.argv[1]))
