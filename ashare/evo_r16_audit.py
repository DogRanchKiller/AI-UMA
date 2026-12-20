"""R16 从日线复算结算交易、停牌余额、整手影响和资金恢复期。"""
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r16 as v
from .evo_r12_audit import verify


def verify_open(st,o,e,g,prices,case):
    # 末笔停牌的旧档，先独立核至其下单前，再按真实可核收盘价逐日计值。
    x = o.iloc[-1]
    assert x.reason=='未结' and x.pending=='到期停牌' and pd.isna(x.sale) and pd.isna(x.pnl)
    prior = g[g.day<=x.signal].copy()
    prior.loc[prior.index[-1],['waiting','reserved','frozen']] = 0
    closed = o.iloc[:-1]
    equity = prior.equity.iloc[-1]
    span = (pd.Timestamp(x.signal)-pd.Timestamp(g.day.iloc[0])).days/365.2425
    prefix = dict(st,end=equity,fees=st['fees']-x.buy_fee,cagr=100*((equity/v.CAP)**(1/span)-1),
                  usage=100*(prior.value/prior.equity).mean(),drawdown=100*(1-prior.equity/prior.peak).max(),
                  trimmed=100*((equity-st['top'])/v.CAP-1),pause=st['pause'] if st['pause']<=x.signal else '')
    verify(prefix,closed,e[e.day<=x.signal],prior,prices,case,v.v.prev.MAIN)
    slip = 30 if case=='三倍滑点' else 10
    assert x.qty==(x.planned_qty//200*100 if case=='半量成交' else x.planned_qty)
    assert x.credit==0 and x.entry==round(prices[x.day,x.code].open*100)<=x.limit
    assert x.buy_fee==v.m.fee(int(x.qty*x.entry),slip) and x.equity==equity
    cash = equity-x.qty*x.entry-x.buy_fee
    mark = None
    for d in g[g.day>=x.day].itertuples():
        bar = prices.get((d.day,x.code))
        if bar is not None:
            assert bar.isST==0 and (mark is None or mark==round(bar.preclose*100))
            mark = round(bar.close*100)
        assert d.cash==cash and d.value==mark*x.qty and d.equity==cash+d.value and d.held==1
    assert mark==x.last_mark and x.open_value==mark*x.qty and st['end']==equity+x.floating
    assert g.equity.iloc[-1]==st['end'] and st['n']==closed.qty.gt(0).sum()


def split_pnl(left,right):
    key = ['signal','code','key']
    cols = key+['qty','pnl','entry','sale','credit','end']
    pair = left[cols].merge(right[cols],on=key,how='outer',indicator=True,validate='one_to_one',suffixes=('_base','_new'))
    pair['delta'] = pair.pnl_new.fillna(0)-pair.pnl_base.fillna(0)
    pair['same_lot'] = pair['lot_change'] = 0
    for x in pair[pair._merge.eq('both')].itertuples():
        q = int(min(x.qty_base,x.qty_new))
        profits = []
        for side in ('base','new'):
            entry,sale,credit,qty = [int(getattr(x,k+'_'+side)) for k in ('entry','sale','credit','qty')]
            assert credit%qty==0
            profits.append(q*(sale-entry+credit//qty)-v.m.fee(q*entry,10)-v.m.fee(q*sale,10))
        change = profits[1]-profits[0]
        pair.loc[x.Index,['same_lot','lot_change']] = change,int(x.delta)-change
    assert pair.delta.sum()==right.pnl.sum()-left.pnl.sum()
    return pair


def repair_omissions(orders,group,nav):
    """事后逐笔略过已成交的修复信号，每次从期初重排整个连续账户。"""
    name = '择优修复'
    assert v.MODES[name]=='CN'  # 不含资金流退出条件
    px = v.base.Panel(*v.study.history.load_bars(v.study.history.ROOT))
    a,b = 0,len(px.days)
    items,pool = v.signals(px,'连续',a,b)
    book = v.m.schedule(s for s in items if s.keep)
    extra = {i:g[0] for i,g in pool.items()}
    original,curve,_,_,_ = v.replay(px,book,extra,a,b,name,{},detail=True)
    np.testing.assert_array_equal(curve,nav[name])
    assert not original['issue'] and original['end']==group[name]['end']
    trades = orders[orders.key.eq('N') & orders.qty.gt(0)]
    assert len(trades)==65 and trades.signal.is_unique
    rows = []
    for x in trades.itertuples():
        s = extra[px.days.index(x.signal)]
        assert px.codes[s.j]==x.code
        st,_,updated,_,_ = v.replay(px,book,extra,a,b,name,{},detail=True,omit={s})
        assert not st['issue'] and not any(y['signal']==x.signal and y['key']=='N' for y in updated)
        rows.append(dict(signal=x.signal,code=x.code,removed_pnl=x.pnl,delta=st['end']-original['end'],
                         vs_base=st['end']-group[v.BASE]['end'],
                         **{k:st[k] for k in ('n','end','cagr','drawdown','streak','pause')}))
    return pd.DataFrame(rows)


def audit(dest):
    for path,digest in json.loads((dest/'lock.json').read_bytes()).items():
        assert v.base.digest(v.r.HOME/path)==digest,path
    stats = json.loads((dest/'results.json').read_bytes())
    summary,attribution = [],[]
    for label,group in stats.items():
        orders,events,ledger,random,nav,signals = [pd.read_csv(dest/f'{label}{n}.csv') for n in
            ('订单','持仓','资金','随机','权益','信号')]
        assert len(random)==1500 and not random.duplicated(['mode','rep']).any() and random.issue.isna().all()
        source = v.m.r.r6.OLD/'holdout' if label=='旧档' else v.study.history.ROOT
        codes = [c[:2]+'.'+c[2:] for c in orders.code.unique()]
        bars = pd.read_parquet(source/'daily_bs.parquet',columns=['date','code','close','preclose','open','low','isST'],
                filters=[('code','in',codes),('tradestatus','==',1),('date','>=',nav.day.iloc[0]),('date','<=',nav.day.iloc[-1])])
        prices = {(x.date,x.code.replace('.','')):x for x in bars.itertuples()}
        keys = ['mode','case']
        od,ev = orders.groupby(keys),events.groupby(keys)
        selected = signals[signals.keep].set_index(['signal','code','key'])
        for (name,case),g in ledger.groupby(keys,sort=False):
            g = g.reset_index(drop=True)
            o,e = od.get_group((name,case)),ev.get_group((name,case))
            st = group[name] if case=='常规' else group[name]['stress'][case]
            if st['issue']:
                assert label=='旧档'
                verify_open(st,o,e,g,prices,case)
            else:
                verify(st,o,e,g,prices,case,v.v.prev.MAIN)
            assert (g.held+g.waiting<=1).all() and (o.prior==0).all()
            assert (g.equity==g.cash+g.value).all() and np.array_equal(g.peak,g.equity.clip(lower=v.CAP).cummax())
            assert abs(100*(1-g.equity/g.peak).max()-st['drawdown'])<1e-9
            days = g.set_index('day')
            rules = v.MODES[name]
            s = selected.loc[pd.MultiIndex.from_frame(o[['signal','code','key']])].reset_index(drop=True)
            for k in ('quality','weak','falling','gap','limit'):
                np.testing.assert_array_equal(o[k],s[k])
            assert not (o.key.eq('N').any() and 'N' not in rules)
            assert not ((('Q' in rules) | (('M' in rules) & o.weak)) & ~o.quality).any()
            assert o.streak_before.eq(o.signal.map(days.streak)).all()
            risk = o.equity//100
            if 'F' in rules:
                risk = risk.clip(upper=v.CAP//100)
            if 'R' in rules:
                lower = o.falling & (o.streak_before.ge(3) | (100*o.equity<=97*o.signal.map(days.peak)))
                risk = risk.mask(lower,3*o.equity//400)
            cushion = np.ceil(o.limit*o.gap/10000)*o.planned_qty if 'J' in rules else 0
            assert o.cushion.eq(cushion).all() and o.share.eq(risk).all() and (o.risk+o.cushion<=risk).all()
            assert (o.qty<=o.planned_qty).all() and (o.planned_qty%100==0).all()
            done = o[o.pnl.notna()]
            assert done.day.lt(done.end).all() and done.end.is_monotonic_increasing
            if case=='常规':
                np.testing.assert_array_equal(g.equity,nav[name])
                if label=='连续':
                    left = od.get_group((v.BASE,case))
                    pair = split_pnl(left[left.pnl.notna()],done)
                    attribution.append(pair.assign(mode=name))
            i = (1-g.equity/g.peak).idxmax()
            j = g.equity.iloc[:i+1].idxmax()
            after = g[(g.index>i)&(g.equity>=g.peak[i])]
            end = g.day[g.streak.idxmax()]
            losses = done[done.end<=end].tail(st['streak'])
            assert losses.pnl.lt(0).all() and len(losses)==st['streak']
            new = done[done.key=='N']
            large = done[10*done.pnl>=done.qty*done.entry]
            summary.append(dict(label=label,mode=name,case=case,orders=len(o),peak_date=g.day[j],trough=g.day[i],
                recovery=after.day.iloc[0] if len(after) else '',recovery_days=after.index[0]-i if len(after) else None,
                losing_start=losses.day.iloc[0] if len(losses) else '',losing_end=end,losing_pnl=losses.pnl.sum(),
                peak_plan=100*((o.risk+o.cushion)/o.equity).max(),reduced=(o.share<o.cap).sum(),
                over_1pct=(-100*done.pnl>done.equity).sum(),trend_exit=done.reason.eq('趋势退出').sum(),
                large=len(large),quality_large=large.quality.sum(),new_n=len(new),new_pnl=new.pnl.sum(),
                failed='、'.join(st.get('failed',[])),**{k:x for k,x in st.items() if not isinstance(x,(list,dict))}))
        if label=='连续':
            omissions = repair_omissions(od.get_group(('择优修复','常规')),group,nav)
            omissions.to_csv(dest/'事后修复逐笔遗漏.csv',index=False,encoding='utf-8-sig')
            print('事后修复逐笔遗漏',len(omissions),'次',flush=True)
        print(label,'复核通过',flush=True)
    table = pd.DataFrame(summary)
    assert len(table)==375
    for name,data in [('账户复核',table[table.case=='常规']),('压力复核',table[table.case!='常规']),
                      ('整手归因',pd.concat(attribution))]:
        data.to_csv(dest/f'{name}.csv',index=False,encoding='utf-8-sig')
    print(table.groupby('case')[['orders','n','over_1pct']].sum())
    print('未结',table.issue.ne('').sum(),'最大计划风险',table.peak_plan.max())


if __name__=='__main__':
    audit(Path(sys.argv[1]))
