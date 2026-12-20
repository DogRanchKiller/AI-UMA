"""R7 事后归因：冻结原交易的买点和数量，另核对原组合的随机对照。"""
import argparse
import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r7 as r


def review(px,label,dest,stats):
    nav = pd.read_csv(dest/f'{label}权益.csv')
    dates = {d:i for i,d in enumerate(px.days)}
    a,b = dates[nav.day.iloc[0]],dates[nav.day.iloc[-1]]+1
    orders = pd.read_csv(dest/f'{label}订单.csv')
    cases = []
    for old,new in [('短一','快退'),('趋十','动态'),('原组合','单仓')]:
        for x in orders[(orders['mode']==old)&orders.sale.gt(0)].itertuples():
            start,j = dates[x.day],px.index[x.code]
            style = '快退' if x.key=='C2' else '动态'
            row = dict(before=0,entry=int(x.entry),qty=int(x.qty),horizon=1 if style=='快退' else 20)
            _,issue = r.r4.hold(px,start,b,j,row,style,10,False,None,r.exit_rule(px,start,j,style))
            cases.append(dict(part=label,base=old,mode=new,style=style,signal=x.signal,code=x.code,
                              day=x.day,qty=x.qty,entry=x.entry,end=x.end,pnl=x.pnl,issue=issue,
                              new_end=row.get('end'),new_pnl=row.get('pnl'),reason=row.get('reason'),
                              delta=None if issue else row['pnl']-x.pnl))
    d = pd.read_csv(r.OLD/f'{label}决策.csv')
    sets = []
    for _,g in d.groupby(['strategy',d.signal.str[:4]],sort=False):
        sets.append(([r.Signal(dates[x.signal],px.index[x.code],x.strategy,x.limit) for x in g.itertuples()],
                     int(g.keep.sum())))
    rng = np.random.default_rng(r.r2.SEED)
    random = []
    for _ in range(100):
        book = r.schedule(v[k] for v,n in sets for k in rng.choice(len(v),n,replace=False))
        s = r.replay(px,book,a,b,'原组合')[0]
        random.append({k:s[k] for k in ('n','net','pause','issue')})
    # 将原组合的三列追加到原十列，避免单列检验在多组比较中夸大证据。
    tests = []
    for mode,ref in r.BASE.items():
        curve = nav[mode].to_numpy(float)
        tests.extend([curve,r.CAPITAL*curve/nav[ref].to_numpy()])
    curve = nav['原组合'].to_numpy(float)
    tests.extend([curve,*(r.CAPITAL*curve/nav[v].to_numpy() for v in ('趋十','短三'))])
    adjusted = r.r2.adjusted_p(np.column_stack(tests))[-3:].tolist()
    if not np.isclose(100*(curve[-1]/r.CAPITAL-1),stats['原组合']['net']):
        raise ValueError('权益与摘要不符')
    return cases,dict(random=random,adjusted=adjusted,p90=float(np.percentile([x['net'] for x in random],90)))


def run(dest):
    lock = json.loads((dest/'lock.json').read_bytes())
    if lock['code']!=r.r1.digest(Path(r.__file__)):
        raise ValueError('回放实现已变')
    stats = json.loads((dest/'results.json').read_bytes())
    cases,extra = [],{}
    for source,labels in [(r.r2.history.ROOT,('早段','前段','后段','连续')),(r.r6.OLD/'holdout',('旧档',))]:
        px = r.r1.Panel(*r.r2.history.load_bars(source))
        for label in labels:
            rows,extra[label] = review(px,label,dest,stats[label])
            cases.extend(rows)
        del px
    r.r1.save(dest/'原组合事后复核.json',extra)
    table = pd.DataFrame(cases)
    table.to_csv(dest/'同买点退出归因.csv',mode='x',index=False,encoding='utf-8-sig')
    print(table.groupby(['part','base']).delta.agg(['size','count','sum']))


if __name__=='__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory',type=Path)
    run(parser.parse_args().directory)
