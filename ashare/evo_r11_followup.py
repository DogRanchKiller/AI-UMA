"""R11 事后补充分析。保留登记试验的原始输入与输出。"""
from collections import defaultdict
from dataclasses import replace
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r11 as m, evo_r11_audit as audit


def supplement(px,label,dest):
    nav = pd.read_csv(dest/f'{label}权益.csv',index_col='day')
    a,b = px.days.index(nav.index[0]),px.days.index(nav.index[-1])+1
    signals = pd.read_csv(dest/f'{label}信号.csv')
    pool = defaultdict(list)
    diagnostic = []
    for x in signals.itertuples():
        s = m.Signal(x.i,x.j,x.key,x.limit,x.keep,x.distance,x.weak)
        assert px.days[s.i]==x.signal and px.codes[s.j]==x.code
        if s.key=='D1':
            i,j = s.i,s.j
            assert px.close[i,j]>=px.ma5[i,j]
            s = replace(s,keep=bool(px.volume[i,j]<px.volume[i-5:i,j].mean()))
            diagnostic.append(dict(label=label,signal=x.signal,code=x.code,close=px.close[i,j],ma5=px.ma5[i,j],
                                   original=x.keep,corrected=s.keep))
        pool[s.key,x.signal[:4]].append(s)
    items = [s for g in pool.values() for s in g if s.keep]
    book = m.schedule(items)
    mode = '超跌修复'
    st,curve,orders,events,ledger = m.replay(px,book,a,b,mode,detail=True)
    t = pd.DataFrame(orders)
    selected = t[t.key=='D1']
    st['orders_d'] = len(selected)
    st['fills_d'] = int(selected.qty.gt(0).sum())
    st['pnl_d'] = int(selected.pnl.sum())
    st['stress'] = {k:m.replay(px,book,a,b,mode,k)[0] for k in m.r.r2.STRESS}
    st['annual'] = {}
    last = m.CAP
    for year,g in nav.groupby(nav.index.str[:4]):
        value = int(curve[nav.index.get_loc(g.index[-1])])
        st['annual'][year] = 100*(value/last-1)
        last = value
    rng = np.random.default_rng(m.r.r2.SEED)
    quotas = [(g,sum(s.keep for s in g)) for g in pool.values()]
    random = []
    for rep in range(100):
        sample = m.schedule(g[i] for g,n in quotas for i in rng.choice(len(g),n,replace=False))
        v = m.replay(px,sample,a,b,mode)[0]
        random.append(dict(rep=rep,net=v['net'],issue=v['issue'],pause=v['pause']))
    table = pd.DataFrame(random)
    st['p90'] = float(table.net.quantile(.9)) if table.issue.eq('').all() else None
    columns = []
    for c in [*(nav[k].to_numpy(float) for k in m.MODES),curve.astype(float)]:
        columns.extend([c,m.CAP*c/nav[m.BASE].to_numpy()])
    st['adjusted'] = m.r.r2.adjusted_p(np.column_stack(columns))[-2:].tolist()
    codes = [c[:2]+'.'+c[2:] for c in t.code.unique()]
    source = m.r.r6.OLD/'holdout' if label=='旧档' else m.r.r2.history.ROOT
    bars = pd.read_parquet(source/'daily_bs.parquet',columns=['date','code','close','preclose','open','low','isST'],
                           filters=[('code','in',codes),('tradestatus','==',1)])
    prices = {(x.date,x.code.replace('.','')):x for x in bars.itertuples()}
    audit.verify(st,t,pd.DataFrame(events),pd.DataFrame(ledger),pd.Series(curve,index=nav.index),prices)
    folder = dest/'补充'
    for name,data in [('条件',diagnostic),('订单',orders),('资金',ledger),('持仓',events),('随机',random)]:
        pd.DataFrame(data).to_csv(folder/f'{label}{name}.csv',index=False,encoding='utf-8-sig')
    print(label,'D1',len(diagnostic),sum(x['corrected'] for x in diagnostic),st['fills_d'],st['pnl_d'],
          'net',round(st['net'],4),'cagr',round(st['cagr'],4),'drawdown',round(st['drawdown'],4),flush=True)
    return st


def decompose(dest):
    orders = pd.read_csv(dest/'连续订单.csv')
    old = orders[(orders['mode']==m.BASE)&orders.qty.gt(0)]
    new = orders[(orders['mode']=='自适应单仓')&orders.qty.gt(0)]
    paired = pd.read_csv(dest/'连续同买点.csv')
    key = ['signal','code','key']
    t = old[key+['qty','pnl']].merge(paired[key+['pnl']],on=key,validate='one_to_one',suffixes=('_old','_stop'))
    t = t.merge(new[key+['qty','pnl']],on=key,how='outer',validate='one_to_one',indicator=True,suffixes=('_old','_new'))
    both = t['_merge']=='both'
    t['stop_effect'] = (t.pnl_stop-t.pnl_old).fillna(0)
    t['size_effect'] = (t.pnl-t.pnl_stop).where(both,0)
    t['path_effect'] = (t.pnl.fillna(0)-t.pnl_stop.fillna(0)).where(~both,0)
    effects = t[['stop_effect','size_effect','path_effect']].sum()
    assert effects.sum()==new.pnl.sum()-old.pnl.sum()
    print('effect fen',effects.to_dict(),t['_merge'].value_counts().to_dict())
    print(t.nlargest(3,'size_effect')[key+['qty_old','qty_new','size_effect']].to_string(index=False))
    t.to_csv(dest/'补充'/'仓位归因.csv',index=False,encoding='utf-8-sig')


def run(dest):
    folder = dest/'补充'
    folder.mkdir()
    m.r.r1.save(folder/'说明.json',dict(created=m.datetime.now().astimezone().isoformat(),
        code=m.r.r1.digest(Path(__file__)),base=m.r.r1.digest(dest/'results.json'),
        rule='事后移除与 D1 原有确认冲突的收盘不高于五日线，只保留缩量，其他同登记第九组。'))
    decompose(dest)
    stats = {}
    for source,labels in [(m.r.r2.history.ROOT,m.LABELS[:4]),(m.r.r6.OLD/'holdout',m.LABELS[4:])]:
        px = m.r.r1.Panel(*m.r.r2.history.load_bars(source))
        for label in labels:
            stats[label] = supplement(px,label,dest)
        del px
    m.r.r1.save(folder/'results.json',stats)


if __name__=='__main__':
    run(Path(sys.argv[1]))
