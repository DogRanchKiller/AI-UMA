"""R17 证据表。事后价格、替代路径和经验标签均不进入信号。"""
from collections import defaultdict
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r17 as r
from .evo_r9_check import membership


def features(px,signals):
    flow = pd.read_csv(r.v.v.AUX/'flow.csv')
    nets = flow[flow.valid].set_index(['day','code']).net.to_dict()
    symbols = {s[2:]+'.'+s[:2].upper():j for j,s in enumerate(px.codes)}
    desired = {px.days[i-1]:i for i in signals.i.unique()}
    sectors = {}
    for day,state in membership():
        if day not in desired:
            continue
        i = desired[day]
        industry = {}
        for level,sym,sector in state:
            if level==1 and sym in symbols:
                j = symbols[sym]
                industry[j] = sector if j not in industry else None
        sectors[i] = industry
    rows = []
    turnover = (px.amount*px.market).sum(1)
    for i,g in signals.groupby('i'):
        _,n,total = r.minute.trend(px,i)
        _,prev,den = r.minute.trend(px,i-1)
        groups = sectors.get(i,{})
        ratios = np.divide(px.close[i-4:i+1],px.preclose[i-4:i+1],out=np.ones((5,len(px.codes))),where=px.preclose[i-4:i+1]>0)
        perf = 100*(ratios.prod(0)-1)
        valid = px.market[i-4:i+1].all(0)
        peers = defaultdict(list)
        for j,key in groups.items():
            if key and valid[j]:
                peers[key].append(j)
        weak = 0
        while i>=weak and px.breadth[i-weak]<.45:
            weak += 1
        market = '普跌修复' if px.breadth[i-1]<.25 and px.breadth[i]>=.55 else '普跌' if px.breadth[i]<.25 else '上涨' if px.breadth[i]>=.55 else '震荡'
        for s in g.itertuples():
            j = s.j
            sector = groups.get(j)
            other = [k for k in peers[sector] if k!=j]
            h,l,c,o = [int(x[i,j]) for x in (px.high,px.low,px.close,px.open)]
            w = slice(i-19,i+1)
            high,low,pre = [x[w,j].astype(float) for x in (px.high,px.low,px.preclose)]
            volume = px.volume[w,j]
            recent = [nets.get((d,s.code)) for d in px.days[i-2:i+1]]
            complete = bool(i>=19 and px.market[w,j].all() and (pre[1:]==px.close[i-19:i,j]).all())
            rising = 0
            while i>=rising and px.close[i-rising,j]>px.preclose[i-rising,j]:
                rising += 1
            rows.append(dict(signal=s.signal,code=s.code,key=s.key,market=market,breadth=px.breadth[i],
                prior_breadth=px.breadth[i-1],above20=n/total if total else None,prior_above20=prev/den if den else None,
                market_amount=turnover[i],amount_ratio=turnover[i]/turnover[i-5:i].mean(),weak_days=weak,
                down_count=int(((px.close[i]<=px.ld[i])&px.market[i]).sum()),sector=sector,peers=len(other),
                sector_relative=perf[j]-np.median(perf[other]) if valid[j] and len(other)>=10 else None,
                market_relative=perf[j]-np.median(perf[valid]) if valid[j] else None,return5=perf[j] if valid[j] else None,
                amount=px.amount[i,j],median_amount=np.median(px.amount[w,j]) if complete else None,
                volume_ratio=volume[-1]/volume[-6:-1].mean() if volume[-6:-1].mean() else None,
                volume_cv=volume.std()/volume.mean() if complete else None,volume_up3=bool(volume[-1]>volume[-2]>volume[-3]),
                upper=(h-max(c,o))/c,range=(h-l)/c,location=(c-l)/(h-l) if h>l else None,up_days=rising,
                atr20=np.mean(np.maximum(high,pre)-np.minimum(low,pre))/c if complete else None,
                gap20=max(0,(1-px.open[w,j]/pre).max()) if complete else None,complete20=complete,
                **{f'ma{k}':px.close[i-k+1:i+1,j].mean() if complete else None for k in (5,10,20)},close=c,
                reclaim20=bool(px.close[i-1,j]<px.close[i-20:i,j].mean() and c>=px.close[w,j].mean()) if complete and i>=20 and px.market[i-20,j] else None,
                flow=recent[-1],inflow3=all(x>0 for x in recent) if None not in recent else None,
                qualified=s.qualified,original=s.keep,picked_a=s.picked_a))
    return pd.DataFrame(rows)


def exits(px,orders,nets,original):
    loc = {day:i for i,day in enumerate(px.days)}
    rows = []
    next_dates = {name:sorted(g.signal) for name,g in orders.groupby('mode')}
    for x in orders.itertuples():
        if pd.isna(x.pnl) or (x.key!='E1' and x.pnl<.1*x.qty*x.entry):
            continue
        j = px.index[x.code]
        t,end = loc[x.day],loc[x.end]
        # 仅按持仓期间可获得的收盘与真实卖价，避免把开盘退出后的日内高点算进浮盈。
        gains = []
        credit = 0
        last = x.entry
        for k in range(t,end+1):
            if k>t and not px.halt[k,j]:
                credit += last-int(px.preclose[k,j])
            if not px.halt[k,j]:
                last = int(px.close[k,j])
            mark = last if k<end else int(x.sale)
            gains.append((mark+credit-x.entry)*x.qty-x.buy_fee-r.m.fee(int(mark*x.qty),10))
        assert gains[-1]==x.pnl
        h,l,c,o = [int(y[end,j]) for y in (px.high,px.low,px.close,px.open)]
        row = dict(mode=x.mode,signal=x.signal,code=x.code,key=x.key,reason=x.reason,day=x.day,end=x.end,
                   net=x.pnl,peak=max(0,max(gains)),peak_age=int(np.argmax(gains)) if max(gains)>0 else None,
                   giveback=max(0,max(gains))-x.pnl,giveback_rate=1-x.pnl/max(gains) if max(gains)>0 else None,
                   exit_volume=px.volume[end,j]/px.volume[end-5:end,j].mean() if px.volume[end-5:end,j].mean() else None,
                   exit_upper=(h-max(c,o))/c,exit_ma5=px.ma5[end,j],exit_close=c,exit_flow=nets.get((x.end,x.code)),
                   large=10*x.pnl>=x.qty*x.entry,original_pnl=original.get((x.signal,x.code)))
        for threshold in (3,5,8,10):
            hit = next((i for i,p in enumerate(gains) if p*100>=threshold*x.entry*x.qty),None)
            row[f'hit{threshold}'] = hit
            row[f'after{threshold}'] = x.pnl-gains[hit] if hit is not None else None
        factor = c/x.sale
        for age in range(1,11):
            i = end+age
            if i>=len(px.days):
                break
            if not px.halt[i,j] and px.preclose[i,j]>0:
                factor *= px.close[i,j]/px.preclose[i,j]
            if age in (1,3,5,10):
                row[f'post{age}'] = 100*(factor-1) if px.market[i,j] else None
                row[f'blocked{age}'] = sum(x.end<=d<px.days[i] for d in next_dates[x.mode])
        rows.append(row)
    return pd.DataFrame(rows)


def cases(dest):
    px = r.base.Panel(*r.study.history.load_bars(r.study.history.ROOT))
    signals = pd.read_csv(dest/'连续信号.csv')
    features_all = features(px,signals[signals.keep|signals.key.eq('N')])
    r.save_csv(dest,'确认日特征',features_all)
    factors = ['signal','code','key']
    risk = []
    for label in r.m.LABELS[:4]:
        t = pd.read_csv(dest/f'{label}订单.csv')
        risk.append(t.assign(label=label))
    trades = pd.concat(risk,ignore_index=True).merge(features_all,on=factors,how='left',validate='many_to_one')
    loc = {day:i for i,day in enumerate(px.days)}
    trades['days'] = trades.end.map(loc)-trades.day.map(loc)
    trades['quarter'] = pd.to_datetime(trades.signal).dt.to_period('Q').astype(str)
    trades['year'] = trades.signal.str[:4]
    trades['over'] = -100*trades.pnl>trades.equity
    trades['beyond'] = trades.excess.gt(0)
    trades['large'] = 10*trades.pnl>=trades.entry*trades.qty
    trades['capital_days'] = trades.days*trades.entry*trades.qty
    filled = trades[trades.pnl.notna()].copy()
    filled['loss_gap'] = [max(0,x.stop-px.open[loc[x.end],px.index[x.code]])*x.qty if '止损' in x.reason else 0 for x in filled.itertuples()]
    r.save_csv(dest,'超损与压力',filled[filled.beyond|filled.case.eq('止损晚卖')])
    risk_groups = []
    focus = filled[filled.case.isin(['常规','止损晚卖'])].copy()
    for k,levels in [('market',None),('key',None),('amount',[2e8,5e8]),('median_amount',[2e8,5e8]),
                     ('gap20',[.02,.04]),('range',[.04,.08]),('atr20',[.02,.04]),('up_days',[1,3]),('volume_ratio',[1,1.5])]:
        bucket = focus[k] if levels is None else pd.cut(focus[k],[-np.inf,*levels,np.inf],right=False).astype(str)
        g = focus.groupby(['label','mode','case',bucket.fillna('缺记录').rename('bucket')],dropna=False)
        risk_groups.append(g.agg(n=('pnl','size'),beyond=('beyond','sum'),over=('over','sum'),excess=('excess','sum'),
                                 pnl=('pnl','sum')).reset_index().assign(factor=k))
    r.save_csv(dest,'风险分组',pd.concat(risk_groups,ignore_index=True))
    ordinary = filled[filled.case.eq('常规')]
    continuous = ordinary[ordinary.label.eq('连续')]
    r.save_csv(dest,'后段明细',ordinary[ordinary.label.eq('后段')])
    r.save_csv(dest,'修复成交',ordinary[ordinary.key.eq('N')])
    r.save_csv(dest,'大盈利档案',continuous[continuous.large])
    for suffix,cols in [('资金效率',['label','mode','key']),('分季归因',['label','mode','quarter','market','key']),
                        ('环境统计',['label','mode','year','market','key'])]:
        group = ordinary.groupby(cols).agg(n=('pnl','size'),pnl=('pnl','sum'),days=('days','sum'),
                capital_days=('capital_days','sum'),over=('over','sum'),large=('large','sum')).reset_index()
        group['per_day'] = group.pnl/group.days
        group['per_capital_day'] = group.pnl/group.capital_days
        r.save_csv(dest,suffix,group)
    old = pd.read_csv(r.OLD/'连续订单.csv')
    early = old[old['mode'].eq('趋势退出')&old.case.eq('常规')]
    original = continuous[continuous['mode'].eq(r.BASE)].set_index(['signal','code']).pnl.to_dict()
    flow = pd.read_csv(r.v.v.AUX/'flow.csv')
    nets = flow[flow.valid].set_index(['day','code']).net.to_dict()
    account = trades[trades.label.eq('连续')&trades.case.eq('常规')]
    trend = exits(px,pd.concat([account,early],ignore_index=True),nets,original)
    assert trend.reason.eq('趋势退出').sum()==12
    r.save_csv(dest,'趋势回吐',trend)
    # 相同交易日双方均下单时，逐笔保留未成交的委托，避免只比较已成交的赢家。
    conflicts = []
    keys = ['label','signal']
    regular = trades[trades.case.eq('常规')]
    for right,left in [('双向择优','同日择优'),('双向择优修复','择优修复'),('双向优质修复','优质修复'),
                       ('双向快速修复','快速修复'),('综合优化修复','优质快速修复')]:
        x = regular[regular['mode'].eq(right)].merge(regular[regular['mode'].eq(left)],on=keys,suffixes=('','_old'),validate='one_to_one')
        conflicts.append(x[x.code.ne(x.code_old)])
    conflict = pd.concat(conflicts,ignore_index=True)
    r.save_csv(dest,'同日改选',conflict)
    archive(dest,regular,conflict,trend,filled)


def archive(dest,regular,conflict,trend,filled):
    rows = []
    def add(data,kind,proposal,source,alternative,limitation):
        cols = [c for c in ('label','mode','case','signal','code','key','day','end','market','reason','quality','weak',
            'pnl','net','contribution','dd_change','blocked','other','status','excess','code_old','pnl_old','giveback','post5',
            'share','removed','cut','quarter','year','n','category','buffer','issue','alt_issue','original_pnl') if c in data]
        rows.append(data[cols].assign(kind=kind,source=source,alternative=alternative,uncertainty=limitation,hypothesis=proposal,
            prior='R16 统一预留降低收益，R17 缩短修复持有期需与原到期配对核查'))
    missed = pd.read_csv(dest/'遗漏重排.csv')
    repair = missed[missed.kind.eq('修复')]
    block = pd.read_csv(dest/'占仓阻挡.csv')
    add(block,'错过机会','检验占仓前原信号密度','占仓阻挡','逐一略过该修复后重排','未下单不等于不可成交')
    add(repair[repair.contribution.lt(0)],'无效占仓','检验事前机会成本','遗漏重排','略过该修复','各路径有重叠，未结含市值')
    add(repair[repair.contribution.ge(0)],'保留反例','检查优质修复能否跨年复现','遗漏重排','略过该修复','单笔贡献不可相加')
    add(conflict[conflict.pnl.fillna(0)<conflict.pnl_old.fillna(0)],'错选交易','复核双方均强时优先级','同日改选','原同日择优','上下文资金差异可能影响股数')
    add(regular[regular.key.eq('N')&regular.pnl.lt(0)],'修复失败','比较量能与中期趋势','修复成交','按配对归因对比同日择优','市场及个股因素混合')
    add(regular[regular.qty.eq(0)],'成交失败','检查限价及可执行性','订单','查分时与其他方案订单','不推断排队成交')
    add(filled[filled.beyond],'预算超损','检验跳空与延迟的影响','超损与压力','同信号常规与晚卖','日线无法还原逐笔顺序')
    trend = trend.assign(label='连续',case='常规')
    add(trend[trend.post5.gt(3)],'提前退出','观察退出后五日延续','趋势回吐','卖价至第五日收盘','未扣继续持有的机会成本')
    add(trend[(trend.giveback>0)&(trend.peak>0)&(trend.net<trend.peak/2)],'退出过晚','观察浮盈回吐','趋势回吐','持有期收盘峰值','峰值只在事后可知')
    add(pd.read_csv(dest/'集中度.csv'),'收益集中','检验去极端后贡献','集中度','直接扣减与遗漏重排','账户级统计，逐笔见原表')
    env = pd.read_csv(dest/'环境统计.csv')
    bad = env[env.pnl.lt(0)].groupby(['label','mode','market','key']).filter(lambda g:len(g)>=2)
    add(bad,'环境失效','复核多年度重复亏损','环境统计','对照同环境盈利年度','至少两个年度亏损，样本可能较小')
    table = pd.concat(rows,ignore_index=True)
    r.save_csv(dest,'研究经验',table)
    print(table.kind.value_counts().to_dict())


if __name__=='__main__':
    cases(Path(sys.argv[1]))
