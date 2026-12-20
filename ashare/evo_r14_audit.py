"""从日线、订单和资金流水核验灵活单仓，定位最大回撤与连亏区间。"""
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r14 as v
from .evo_r12_audit import verify


def audit(dest):
    for path,checksum in json.loads((dest/'lock.json').read_bytes()).items():
        assert v.base.digest(v.r.HOME/path)==checksum,path
    stats = json.loads((dest/'results.json').read_bytes())
    summary,paths,years = [],[],[]
    for label,group in stats.items():
        orders,events,ledger,random,nav,annual = [pd.read_csv(dest/f'{label}{n}.csv') for n in
            ('订单','持仓','资金','随机','权益','年度')]
        assert len(random)==1500 and not random.duplicated(['mode','rep']).any()
        assert random.issue.isna().all()
        source = v.m.r.r6.OLD/'holdout' if label=='旧档' else v.study.history.ROOT
        codes = [c[:2]+'.'+c[2:] for c in orders.code.unique()]
        bars = pd.read_parquet(source/'daily_bs.parquet',columns=['date','code','close','preclose','open','low','isST'],
                               filters=[('code','in',codes),('tradestatus','==',1),('date','>=',nav.day.iloc[0]),('date','<=',nav.day.iloc[-1])])
        prices = {(x.date,x.code.replace('.','')):x for x in bars.itertuples()}
        keys = ['mode','case']
        od,ev = orders.groupby(keys),events.groupby(keys)
        annual['label'] = label
        years.append(annual)
        for (name,case),g in ledger.groupby(keys,sort=False):
            g = g.reset_index(drop=True)
            o = od.get_group((name,case))
            st = group[name] if case=='常规' else group[name]['stress'][case]
            e = ev.get_group((name,case))
            verify(st,o,e,g,prices,case,v.prev.MAIN)
            assert (g.held+g.waiting<=1).all() and (o.prior==0).all()
            done = o[o.qty.gt(0)]
            assert done.day.lt(done.end).all() and done.end.is_monotonic_increasing
            if case=='常规':
                np.testing.assert_array_equal(g.equity,nav[name])
                left = od.get_group((v.BASE,case))
                cols = ['signal','key','code','day','end','qty','pnl','fees','reason']
                pair = left.loc[left.qty.gt(0),cols].merge(done[cols],on=cols[:3],how='outer',indicator=True,
                          validate='one_to_one',suffixes=('_base','_new'))
                pair['delta'] = pair.pnl_new.fillna(0)-pair.pnl_base.fillna(0)
                assert pair.delta.sum()==st['end']-group[v.BASE]['end']
                paths.append(pair.assign(label=label,mode=name))
            i = (1-g.equity/g.peak).idxmax()
            j = g.equity.iloc[:i+1].idxmax()
            trough = g.day[i]
            after = g[(g.day>trough)&(g.equity>=g.peak[i])]
            end = g.day[g.streak.idxmax()]
            losses = done[done.end<=end].tail(st['streak'])
            assert losses.pnl.lt(0).all() and len(losses)==st['streak']
            summary.append(dict(label=label,mode=name,case=case,peak_date=g.day[j],trough=trough,
                recovery=after.day.iloc[0] if len(after) else '',losing_start=losses.day.iloc[0] if len(losses) else '',
                losing_end=end,losing_pnl=losses.pnl.sum(),excess=done.excess.sum(),peak_plan=100*(o.risk/o.equity).max(),
                protection=done.reason.eq('利润保护').sum(),weak_exit=done.reason.eq('弱势退出').sum(),
                breakout=done.key.eq('B').sum(),breakout_pnl=done.loc[done.key.eq('B'),'pnl'].sum(),
                failed='、'.join(st.get('failed',[])),**{k:x for k,x in st.items() if not isinstance(x,(list,dict))}))
        print(label,'复算通过',flush=True)
    table = pd.DataFrame(summary)
    assert len(table)==375
    for name,data in [('账户复核',table[table.case=='常规']),('压力复核',table[table.case!='常规']),
                      ('交易归因',pd.concat(paths)),('逐年表现',pd.concat(years))]:
        data.to_csv(dest/f'{name}.csv',index=False,encoding='utf-8-sig')
    print(table.groupby('case').n.agg(['sum','size']))


if __name__=='__main__':
    audit(Path(sys.argv[1]))
