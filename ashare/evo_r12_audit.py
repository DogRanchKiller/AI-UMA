"""按原始日线和订单独立重建 R12 常规及压力账户，核对后汇总。"""
from itertools import groupby
import json
from math import ceil
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r12 as r
from .evo_r9_audit import round_half_up


def verify(st,orders,events,g,prices,case,mode):
    slip = 30 if case=='三倍滑点' else 10

    def charge(value):
        return max(500,round_half_up(value,15))+round_half_up(value,slip)

    days = g.day.tolist()
    loc = {d:i for i,d in enumerate(days)}
    cash,value,frozen,risk,held,waiting = np.zeros((6,len(days)),dtype=np.int64)
    cash[0] = r.CAP
    periods = set()
    logged = {(x.signal,x.code,x.day):x for x in events.itertuples()}
    trades = []
    for x in orders.itertuples():
        i,t = loc[x.signal],loc[x.day]
        assert i<t<=i+1+int(case=='买入晚一天') and x.planned_qty%100==0 and x.planned_qty>0
        assert x.size_bp>=x.bp and x.planned_qty*x.limit*100<=x.ceiling*x.equity
        stop = x.limit-(x.limit*x.size_bp+4999)//10000
        budget = x.planned_qty*x.limit+charge(x.planned_qty*x.limit)
        planned = budget-x.planned_qty*stop+charge(x.planned_qty*stop)
        assert x.equity==g.equity.iloc[i] and x.prior==risk[i] and x.risk==planned and x.budget==budget
        assert planned<=x.share and x.prior+planned<=x.cap<=x.equity//100
        assert x.cap==x.equity*(4-x.level)//400 and x.level==g.level.iloc[i]
        frozen[i:t] += budget
        risk[i:t] += planned
        waiting[i:t] += 1
        if not x.qty:
            continue
        assert x.qty==(x.planned_qty//200*100 if case=='半量成交' else x.planned_qty)
        assert 0<x.entry<=x.limit and t==i+1+int(case=='买入晚一天')
        reserved = x.qty*(x.limit-stop)+charge(x.qty*x.limit)+charge(x.qty*stop)
        assert reserved==x.reserved<=planned
        end = loc[x.end]
        assert end>t and x.stop==round_half_up(x.entry,10000-x.bp)
        risk[t:end] += reserved
        held[t:end] += 1
        buy,sell = charge(x.qty*x.entry),charge(x.qty*x.sale)
        assert x.fees==buy+sell and buy==x.buy_fee and sell==x.sell_fee
        cash[t] -= x.qty*x.entry+buy
        cash[end] += x.qty*x.sale-sell
        mark = credit = 0
        entry = x.entry
        for k in range(t,end+1):
            assert (x.code,k) not in periods
            periods.add((x.code,k))
            bar = prices.get((days[k],x.code))
            event = logged[x.signal,x.code,days[k]]
            adj = 0
            if bar is not None:
                if k==t:
                    assert bar.isST==0 and (x.entry==round(100*bar.open) or
                        x.key=='C2' and x.entry==x.limit and round(100*bar.low)<x.limit)
                else:
                    pre = round(bar.preclose*100)
                    adj = (mark-pre)*x.qty
                    credit += adj
                    cash[k] += adj
                    entry = round(entry*pre/mark)
                mark = round(bar.close*100)
            else:
                assert event.action=='停牌'
            assert event.adjustment==adj and event.stop==round_half_up(entry,10000-x.bp)
            if k<end:
                assert event.value==mark*x.qty
                value[k] += mark*x.qty
            else:
                op = round(bar.open*100)
                assert event.action==x.reason and event.value==0
                assert x.sale==(mark if x.reason=='到期收盘' else min(op,event.stop) if x.reason=='止损' else op)
        assert x.credit==credit and x.pnl==x.qty*(x.sale-x.entry)+credit-buy-sell
        assert x.excess==max(0,-x.pnl-reserved)
        trades.append((end,x.pnl))
    assert len(events)==len(periods) and len(trades)==st['n']
    cash = cash.cumsum()
    nav = cash+value
    peak = np.maximum.accumulate(nav.clip(min=r.CAP))
    assert (cash>=frozen).all() and cash[-1]==st['end'] and value[-1]==0 and (held+waiting<=2).all()
    for col,v in [('cash',cash),('value',value),('equity',nav),('peak',peak),('reserved',risk),
                  ('held',held),('waiting',waiting),('frozen',frozen)]:
        np.testing.assert_array_equal(g[col],v,err_msg=col)
    losses = level = longest = 0
    by_day = {i:list(rows) for i,rows in groupby(sorted(trades,key=lambda x:x[0]),key=lambda x:x[0])}
    for i,(streak,tier) in enumerate(zip(g.streak,g.level)):
        for _,pnl in by_day.get(i,()):
            losses = losses+1 if pnl<0 else 0
            longest = max(longest,losses)
            if '4' in r.RULES[mode]:
                if losses>=5:
                    level = 2
                elif losses>=3:
                    level = max(level,1)
                elif pnl>0 and level:
                    level -= 1
        assert (streak,tier)==(losses,level)
    assert longest==st['streak'] and orders.fees.sum()==st['fees'] and r.CAP+orders.pnl.sum()==st['end']
    assert orders.excess.gt(0).sum()==st['beyond'] and orders.pnl.gt(0).sum()==st['wins']
    top = orders.pnl.clip(lower=0).nlargest(ceil(len(trades)/20)).sum()
    assert top==st['top'] and abs(st['trimmed']-100*(orders.pnl.sum()-top)/r.CAP)<1e-9
    hit = np.flatnonzero(nav*100<=peak*93)
    assert (days[hit[0]] if len(hit) else '')==st['pause']
    assert not st['pause'] or orders.signal.lt(st['pause']).all()
    years = (pd.Timestamp(days[-1])-pd.Timestamp(days[0])).days/365.2425
    assert abs(100*((nav[-1]/r.CAP)**(1/years)-1)-st['cagr'])<1e-9
    assert abs(100*(1-nav/peak).max()-st['drawdown'])<1e-9 and abs(100*(value/nav).mean()-st['usage'])<1e-9


def attribute(dest,orders):
    key = ['signal','code','key']
    done = orders[(orders.case=='常规')&orders.qty.gt(0)]
    base = done[done['mode']==r.ADAPT][key+['qty','pnl']]
    fixed = pd.read_csv(dest/'连续同买点.csv')[key+['pnl']].rename(columns={'pnl':'exit_pnl'})
    effects = []
    for name,rules in r.MODES.items():
        new = done[done['mode']==name][key+['qty','pnl']]
        t = base.merge(fixed,on=key,validate='one_to_one')
        if '3' not in rules:
            t['exit_pnl'] = t.pnl
        t = t.merge(new,on=key,how='outer',suffixes=('_base','_new'),indicator=True,validate='one_to_one')
        both = t['_merge']=='both'
        t['mode'] = name
        t['exit_effect'] = (t.exit_pnl-t.pnl_base).fillna(0)
        t['size_effect'] = (t.pnl_new-t.exit_pnl).where(both,0)
        t['path_effect'] = (t.pnl_new.fillna(0)-t.exit_pnl.fillna(0)).where(~both,0)
        assert t[['exit_effect','size_effect','path_effect']].sum().sum()==new.pnl.sum()-base.pnl.sum()
        effects.append(t)
    pd.concat(effects).to_csv(dest/'收益归因.csv',index=False,encoding='utf-8-sig')


def audit(dest):
    lock = json.loads((dest/'lock.json').read_bytes())
    assert all(r.m.r.r1.digest(r.HOME/f)==v for f,v in lock.items())
    results = json.loads((dest/'results.json').read_bytes())
    summary,annual,window = [],[],[]
    for label,group in results.items():
        orders,events,ledger,nav,random = [pd.read_csv(dest/f'{label}{n}.csv') for n in ('订单','持仓','资金','权益','随机')]
        source = r.m.r.r6.OLD/'holdout' if label=='旧档' else r.m.r.r2.history.ROOT
        codes = [c[:2]+'.'+c[2:] for c in orders.code.unique()]
        bars = pd.read_parquet(source/'daily_bs.parquet',columns=['date','code','close','preclose','open','low','isST'],
                               filters=[('code','in',codes),('tradestatus','==',1),('date','>=',nav.day.iloc[0]),('date','<=',nav.day.iloc[-1])])
        prices = {(x.date,x.code.replace('.','')):x for x in bars.itertuples()}
        assert len(random)==1100 and not random.duplicated(['mode','rep']).any() and not random.issue.notna().any()
        keys = ['mode','case']
        od,ev = orders.groupby(keys),events.groupby(keys)
        for (mode,case),g in ledger.groupby(keys,sort=False):
            o = od.get_group((mode,case))
            st = group[mode] if case=='常规' else group[mode]['stress'][case]
            verify(st,o,ev.get_group((mode,case)),g,prices,case,mode)
            if case=='常规':
                np.testing.assert_array_equal(nav[mode],g.equity)
                for year,v in st['annual'].items():
                    annual.append(dict(label=label,mode=mode,year=year,net=v))
            if label in ('连续','前段') and case=='三倍滑点':
                i = g.day.tolist().index('2022-12-20')
                window.append(g.iloc[i-10:i+11].assign(label=label))
            extra = o[(o.role=='机会')&o.qty.gt(0)]
            summary.append(dict(label=label,mode=mode,case=case,orders=len(o),extra=len(extra),extra_pnl=extra.pnl.sum(),
                                excess=o.excess.sum(),shock19=g.shock19.max(),peak_plan=100*((o.prior+o.risk)/o.equity).max(),
                                reduced=g.level.gt(0).sum(),failed='、'.join(st.get('failed',[])),
                                **{k:v for k,v in st.items() if not isinstance(v,(list,dict))}))
        if label=='连续':
            attribute(dest,orders)
        print(label,'复核完成',len(group),flush=True)
    table = pd.DataFrame(summary)
    assert len(table)==275
    for name,data in [('账户验收',table[table.case=='常规']),('压力结果',table[table.case!='常规']),
                      ('逐年表现',pd.DataFrame(annual)),('暂停窗口',pd.concat(window))]:
        data.to_csv(dest/f'{name}.csv',index=False,encoding='utf-8-sig')
    print(table.groupby('case').n.agg(['sum','size']))


if __name__=='__main__':
    audit(Path(sys.argv[1]))
