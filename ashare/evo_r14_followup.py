"""事后检验只在连亏后启用筛选。每次只撤最早的一笔，再从头计算。"""
from pathlib import Path
import sys

import pandas as pd

from . import evo_r14 as v
from .evo_r12_audit import verify


def conditional(px,book,lookup,a,b,rule,case):
    omitted = set()
    while True:
        st,nav,orders,events,daily = v.replay(px,book,{},a,b,v.BASE,case=case,detail=True,omit=omitted)
        for x in orders:
            s = lookup[x['signal'],x['code'],x['key']]
            if daily[s.i-a]['streak']>=3 and set(s.blocked).intersection(rule):
                omitted.add((s.i,s.j,s.key))
                break
        else:
            assert all(daily[t-a]['streak']>=3 for t,_,_ in omitted)
            return st,nav,orders,events,daily,omitted


def run(dest):
    out = dest/'连亏后筛选'
    out.mkdir()
    rules = {'市场':'M','量价':'V','市场及量价':'MV'}
    v.base.save(out/'说明.json',dict(created=v.datetime.now().astimezone().isoformat(),code=v.base.digest(Path(__file__)),
        base=v.base.digest(dest/'results.json'),rules=rules,trigger='已结算连续净亏至少三笔才启用，盈利或持平解除。'))
    results,records,skips = [],[],[]
    for source,labels in [(v.study.history.ROOT,v.m.LABELS[:4]),(v.m.r.r6.OLD/'holdout',v.m.LABELS[4:])]:
        px = v.base.Panel(*v.study.history.load_bars(source))
        for label in labels:
            ref = pd.read_csv(dest/f'{label}权益.csv')
            a,b = px.days.index(ref.day.iloc[0]),px.days.index(ref.day.iloc[-1])+1
            items,_ = v.signals(px,label)
            book = v.m.schedule(s for s in items if s.keep)
            lookup = {(px.days[s.i],px.codes[s.j],s.key):s for s in items if s.keep}
            codes = [c[:2]+'.'+c[2:] for c in {k[1] for k in lookup}]
            bars = pd.read_parquet(source/'daily_bs.parquet',columns=['date','code','close','preclose','open','low','isST'],
                               filters=[('code','in',codes),('tradestatus','==',1),('date','>=',ref.day.iloc[0]),('date','<=',ref.day.iloc[-1])])
            prices = {(x.date,x.code.replace('.','')):x for x in bars.itertuples()}
            for name,rule in rules.items():
                for case in ('',*v.study.STRESS):
                    st,nav,o,e,g,skipped = conditional(px,book,lookup,a,b,rule,case)
                    assert not st['issue']
                    verify(st,pd.DataFrame(o),pd.DataFrame(e),pd.DataFrame(g),prices,case,v.prev.MAIN)
                    if not case:
                        n = min((i-a+1 for i,_,_ in skipped),default=len(nav))
                        assert (ref[v.BASE].iloc[:n].to_numpy()==nav[:n]).all()
                    meta = dict(label=label,rule=name,case=case or '常规')
                    results.append(dict(meta,omitted=len(skipped),**{k:y for k,y in st.items() if k!='counts'}))
                    records.extend(dict(x,**meta) for x in o)
                    skips.extend(dict(meta,signal=px.days[i],code=px.codes[j],key=key,streak=g[i-a]['streak'])
                                 for i,j,key in sorted(skipped))
        del px
    table = pd.DataFrame(results)
    for key,data in [('账户',table),('订单',records),('略过',skips)]:
        pd.DataFrame(data).to_csv(out/f'{key}.csv',index=False,encoding='utf-8-sig')
    print(table[table.label.eq('连续')][['rule','case','omitted','end','cagr','net','drawdown','streak','trimmed','pause']].round(4).to_string(index=False))
    print('复算',len(table),table.n.sum())


if __name__=='__main__':
    run(Path(sys.argv[1]))
