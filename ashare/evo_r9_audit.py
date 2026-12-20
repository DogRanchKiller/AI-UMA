"""用 R9 封存的订单和每日流水重算账户，导出可追溯的比较表。"""
import json
from math import ceil
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from .evo_r9 import ROOT, BASE, CAP, MODES, LABELS, r


def charge(amount):
    return max(500,round_half_up(amount,15))+round_half_up(amount,10)


def round_half_up(amount,bp):
    return int(amount*bp+5000)//10000


def verify(orders,events,curve,s):
    done = orders[orders.qty>0]
    assert len(done)==s['n'] and orders.risk.le(orders.equity//100).all()
    assert (orders.qty%100==0).all() and orders.qty.le(orders.planned_qty).all()
    equity = CAP
    daily = pd.Series(np.nan,index=curve.index)
    groups = {(day,code):g for (day,code),g in events.groupby(['signal','code'])}
    assert len(groups)==len(done)
    for x in done.itertuples():
        assert x.signal<x.day<x.end and x.entry<=x.limit and x.equity==equity
        g = groups[x.signal,x.code]
        assert g.day.tolist()==curve.loc[x.day:x.end].index.tolist() and g.qty.iloc[-1]==0
        reduced = int(x.qty-x.sell_qty)
        cost = charge(x.entry*x.qty)+charge(x.sale*x.sell_qty)
        gross = x.sale*x.sell_qty-x.entry*x.qty+int(g.adjustment.sum())
        if reduced:
            assert x.day<x.reduce_day<=x.end and x.reduce_qty==reduced and reduced%100==0
            gross += x.reduce_price*reduced
            cost += charge(x.reduce_price*reduced)
        assert g.adjustment.sum()==x.credit and cost==x.fees and gross-cost==x.pnl
        assert (g.cash+equity>=0).all() and g.equity.iloc[-1]==x.pnl
        daily.loc[g.day] = equity+g.equity.to_numpy()
        equity += int(x.pnl)
    np.testing.assert_array_equal(daily.ffill().fillna(CAP),curve)
    assert abs(100*(equity/CAP-1)-s['net'])<1e-9 and done.fees.sum()==s['fees']
    assert done.pnl.clip(lower=0).nlargest(ceil(len(done)/20)).sum()==s['top']
    assert abs(100*(1-curve/curve.cummax().clip(lower=CAP)).max()-s['drawdown'])<1e-9


def audit(dest):
    stats = json.loads((dest/'results.json').read_bytes())
    lock = json.loads((dest/'lock.json').read_bytes())
    assert all(r.r1.digest(r.r2.paths.ROOT/f)==v for f,v in lock.items())
    all_rows,summary,cases,retries,coverage = [],[],[],[],[]
    minute = pd.read_csv(ROOT/'minute.csv')
    minute = minute[minute.valid].set_index(['signal','code','day']).to_dict('index')
    for label in LABELS:
        orders = pd.read_csv(dest/f'{label}订单.csv')
        events = pd.read_csv(dest/f'{label}持仓.csv')
        values = pd.read_csv(dest/f'{label}权益.csv',index_col='day')
        signals = pd.read_csv(dest/f'{label}特征.csv')
        if label=='旧档':
            signals['net3'] = signals['turn_ratio'] = np.nan
        base = orders[(orders['mode']==BASE)&(orders.qty>0)]
        picked = signals[signals.keep].merge(base[['signal','code','pnl']],on=['signal','code'],how='left',validate='1:1')
        if label in ('连续','旧档'):
            for year,g in picked.groupby(picked.signal.str[:4]):
                for scope,t in [('入选',g),('成交',g[g.pnl.notna()])]:
                    coverage.append(dict(year=year,scope=scope,n=len(t),sector=t.relative.notna().sum(),
                        flow=t.net3.notna().sum(),turn=t.turn_ratio.notna().sum(),first=t.tail1.notna().sum(),
                        second=t.tail2.notna().sum(),both=(t.tail1.notna()&t.tail2.notna()).sum(),
                        joint=t[['relative','net3','tail1']].notna().all(axis=1).sum()))
        for idx,mode in enumerate((BASE,*MODES)):
            s = stats[label][mode]
            o = orders[orders['mode']==mode]
            verify(o,events[events['mode']==mode],values[mode],s)
            summary.append(dict(label=label,mode=mode,delta=s['net']-stats[label][BASE]['net'],
                **{k:s[k] for k in ('n','wins','fees','net','trimmed','drawdown','streak','pause','p90','locked')},
                p_net=s.get('adjusted',[None,None])[0],p_delta=s.get('adjusted',[None,None])[1],
                failed='、'.join(s.get('failed',[]))))
            for case,v in s['stress'].items():
                all_rows.append(dict(label=label,mode=mode,case=case,**v))
            if 1<=idx<=3:
                key = ['sector_case','flow_case','volume_case'][idx-1]
                for group,t in picked.groupby(key):
                    cases.append(dict(label=label,mode=mode,group=group,n=len(t),traded=t.pnl.count(),
                                      wins=t.pnl.gt(0).sum(),pnl=t.pnl.sum()/100))
            if idx==6:
                for x in o[o.retried].itertuples():
                    m = minute.get((x.signal,x.code,x.day))
                    if m and x.qty:
                        assert round(m['opening']*100)==x.entry or (x.key=='C2' and x.entry==x.limit and round(m['lowest']*100)<x.limit)
                    retries.append(dict(label=label,code=x.code,signal=x.signal,day=x.day,qty=x.qty,reason=x.reason,
                                        minute=m is not None,pnl=x.pnl/100))
    for name,rows in [('逐项验收',summary),('执行压力',all_rows),('原成交分组',cases),('再试核对',retries),('年度覆盖',coverage)]:
        pd.DataFrame(rows).to_csv(dest/f'{name}.csv',index=False,encoding='utf-8-sig')
    print('通过',len(summary),'账户',sum(x['n'] for x in summary),'笔，压力',len(all_rows))
    print(pd.DataFrame(summary).pivot(index='mode',columns='label',values='net').round(3))


if __name__=='__main__':
    audit(Path(sys.argv[1]))
