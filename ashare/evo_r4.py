"""R4 机会质量与持仓管理，只读既有历史。价格和金额以分计。"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from math import ceil, prod
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r1 as r1, evo_r2 as r2, evo_r3 as r3


ROOT = r3.ROOT.parent/'evo-r4'
OLD = r3.ROOT/'20261220-124319-291207'
SPEC = r2.paths.ROOT/'docs'/'机会质量与持仓管理R4.md'
BASE = r3.BASE
GATES = ('专属过滤','隔夜预警','成本不足','突破确认','综合警报')
WAIT = ('等待两日','等待确认')
EXITS = ('动态退出','分批保护','全部保护','三日','二十日','周期切换')
ALL = '联合版'
MODES = (*GATES, *WAIT, *EXITS, ALL)
CAPITAL = r2.CAPITAL


def register():
    ROOT.mkdir(parents=True,exist_ok=True)
    file = ROOT/'registration.json'
    sources = [SPEC, r3.ROOT/'registration.json', r2.history.ROOT/'daily_bs.parquet', r2.history.ROOT/'meta.csv',
               *(OLD/n for n in ('盈亏与反例.csv','历史单机会.csv','信号决策.csv','results.json')),
               *(Path(m.__file__) for m in (r1,r2,r3,r2.history,r2.patterns))]
    plan = dict(keys=list(r3.KEYS), modes=list(MODES), stress=list(r2.STRESS), seed=r2.SEED,
                inputs={p.name:r1.digest(p) for p in sources})
    if file.exists():
        if json.loads(file.read_bytes())['plan'] != plan:
            raise ValueError('登记与当前输入不一致')
    else:
        r1.save(file,dict(time=datetime.now().astimezone().isoformat(),plan=plan))
    return file


def overnight(px, day, j):
    t = day+1
    while px.halt[t,j]:
        t += 1
    pre = int(px.preclose[t,j])
    return int(px.open[t,j])/pre-1, bool(px.close[t,j]>=pre)


def features(px, s, i, j, gaps):
    c, h, l = (int(a[i,j]) for a in (px.close, px.high, px.low))
    strong = h>l and (c-l)*3 >= (h-l)*2
    below = c < px.ma5[i,j]
    daily = px.close[i-19:i+1,j]/px.preclose[i-19:i+1,j]
    ma20 = (c/np.cumprod(np.r_[1.,daily[:0:-1]])).mean()
    old = int(px.high[i-5:i,j].max())
    fresh = c>old and bool(np.array_equal(px.preclose[i-4:i+1,j],px.close[i-5:i,j]))
    specific = {'A':s['退潮'] or not strong, 'B':s['短线过热'], 'C':below or s['冲高回落'],
                'D':s['退潮'], 'E':below and s['state']!='强'}[s['key'][0]]
    avg = float(gaps.mean()) if len(gaps) else None
    freq = float((gaps<=-.02+1e-12).mean()) if len(gaps) else None
    warn = len(gaps)>=20 and (avg<=-.005 or freq>=.25)
    costly = len(gaps)<20 or pd.isna(s['cost']) or s['edge']<=s['cost']+.003
    flags = [specific,warn,costly,fresh and not strong]
    flags.append(sum(flags)>=2)
    horizon = 1 if s['state']=='弱' or below else 20 if s['state']=='强' and c>px.ma5[i,j]>ma20 else 5
    return dict(key=s['key'],signal=s['signal'],code=s['code'],state=s['state'],limit=s['limit'],
                origin_index=i,scope=s['scope'],train_n=len(gaps),cutoff=s['cutoff'],last=s['last'],
                gap_mean=avg,gap_freq=freq,cost=s['cost'],edge=s['edge'],old_high=old,新高=fresh,
                强收=strong,放量=s['volume_ratio']>=1.5,过热=s['短线过热'],退潮=s['退潮'],
                远离均线=c>=1.05*px.ma5[i,j],高波动=daily[-5:].std()>=.03,
                confirmed=bool(s['wide']>=.45 and not below),horizon=horizon,**dict(zip(GATES,map(bool,flags))))


def prepare(px, dates, orders):
    past = pd.read_csv(OLD/'历史单机会.csv')
    past['gap'] = [overnight(px,dates[x.day],px.index[x.code])[0] for x in past.itertuples()]
    signals = pd.read_csv(OLD/'信号决策.csv')
    out = {k:{} for k in r3.KEYS}
    for (key,first,cutoff,scope),g in signals.groupby(['key','first','cutoff','scope']):
        sample = past[(past.key==key)&(past.origin>=first)&(past.end<cutoff)]
        if scope!='全部':
            sample = sample[sample.state==scope]
        if not (g.train_n==len(sample)).all() or (len(sample) and not (g['last']==sample.end.max()).all()):
            raise ValueError('训练期截断与 R3 不一致')
        gaps = sample.gap.to_numpy()
        for s in g.to_dict('records'):
            i, j = dates[s['signal']], px.index[s['code']]
            out[key][i] = features(px,s,i,j,gaps)
    for key in r3.KEYS:
        for i,(_,j) in orders[key[:2]]:
            if px.days[i]>='2021' and out[key][i]['code']!=px.codes[j]:
                raise ValueError('原始信号与登记不符')
    return out


def breakout_result(px, i, j, end, f):
    if not f['新高']:
        return '未突破'
    if i+3>=end or not px.market[i+1:i+4,j].all() or not np.array_equal(
            px.preclose[i+1:i+4,j],px.close[i:i+3,j]):
        return '不可核'
    if px.close[i+1:i+4,j].min()<f['old_high']:
        return '失守'
    return '延续' if px.close[i+3,j]*100>=px.close[i,j]*103 else '守住'


def diagnose(px, dates, data, split, dest):
    cases = []
    for x in pd.read_csv(OLD/'盈亏与反例.csv').itertuples():
        i, j, day, end = dates[x.signal], px.index[x.code], dates[x.day], dates[x.end]
        f = data[x.key][i]
        gap, repaired = overnight(px,day,j)
        first = x.first/(x.entry*x.qty)
        peak = 0
        mark = x.entry
        credit = 0
        for t in range(day,end+int(x.reason=='到期收盘')):
            if px.halt[t,j]:
                continue
            if t>day:
                credit += mark-int(px.preclose[t,j])
            mark = int(px.close[t,j])
            peak = max(peak,(mark+credit-x.entry)*x.qty)
        cases.append(dict(**f,part=x.part,band=x.band,day=x.day,end=x.end,pnl=x.pnl,rate=x.rate,
                          first=first,首收盈利=first>0,首收弱=first<=-.02,首收强=first>=.03,
                          gap=gap,低开=gap<=-.02+1e-12,修复=repaired if gap<=-.02+1e-12 else None,
                          gap_amount=x.gap,after_first=x.pnl-x.first,peak=peak,peak_rate=peak/(x.entry*x.qty),
                          giveback=max(0,peak-x.gross),gross=x.gross,
                          result=breakout_result(px,i,j,split if i<split else len(px.days),f)))
    t = pd.DataFrame(cases)
    t.to_csv(dest/'历史个案.csv',index=False,encoding='utf-8-sig')
    rows = []
    for col in ('强收','放量','过热','退潮','远离均线','高波动',*GATES,'首收盈利','首收弱','首收强','低开','result'):
        for (part,key,value),g in t.groupby(['part','key',col]):
            rows.append(dict(part=part,key=key,feature=col,value=value,n=len(g),大赚=(g.band=='大赚').sum(),
                             大亏=(g.band=='大亏').sum(),pnl=g.pnl.sum(),after_first=g.after_first.sum(),
                             gap=g.gap_amount.sum(),giveback=g.giveback.sum()))
    pd.DataFrame(rows).to_csv(dest/'特征分组.csv',index=False,encoding='utf-8-sig')
    return t


def hold(px, start, b, j, row, mode, slip, late, log, close_exit=None):
    qty, entry = row['qty'], row['entry']
    mark = peak = below = credit = 0
    pending = ''
    reduced = False
    fees = r1.fee(qty*entry,slip)
    cash = row['before']-qty*entry-fees
    row['buy_fee'] = fees
    values = []
    for day in range(start,b):
        age = day-start
        due = age>=row['horizon']
        price = sold = fee = adjustment = 0
        action = '持有'
        if px.halt[day,j]:
            if due and pending in ('','减仓'):
                pending = '到期停牌'
            action = '停牌'
        else:
            op,pre,low,close,down = (int(a[day,j]) for a in (px.open,px.preclose,px.low,px.close,px.ld))
            if not op:
                return values,'持仓缺价'
            if age and mark!=pre:
                adjustment = (mark-pre)*qty
                cash += adjustment
                credit += adjustment
                entry = round(entry*pre/mark)
                peak = round(peak*pre/mark)
            stop = (entry*93+50)//100
            # 减仓遇跳空止损时一次卖清。开盘减仓后若盘中再触发止损，另计第二笔费用。
            if pending and op>down and (pending!='减仓' or op>stop):
                if pending=='减仓':
                    sold = qty//200*100
                    reduced = True
                    fee = r1.fee(sold*op,slip)
                    cash += sold*op-fee
                    qty -= sold
                    fees += fee
                    row.update(reduce_day=px.days[day],reduce_qty=sold,reduce_price=op,reduce_fee=fee)
                    action = pending
                else:
                    price,action = op,pending
                pending = ''
            if age and not price and pending in ('','减仓') and (op<=stop or low<stop):
                if late or op<=down:
                    pending = '延迟止损'
                else:
                    price,action = min(op,stop),'止损'
            if not price and pending in ('','减仓'):
                if due:
                    if close>down:
                        price,action = close,'到期收盘'
                        pending = ''
                    else:
                        pending = '到期跌停'
                elif close<=stop:
                    pending = '收盘止损'
                elif px.st[day,j]:
                    pending = '转ST'
                else:
                    peak = max(peak,close)
                    below = below+1 if close<px.ma5[day,j] else 0
                    if close_exit is not None:
                        pending = close_exit(age,entry,peak,close)
                    elif mode in ('动态退出',ALL) and (below>=2 or (
                            close*100<=entry*97 and px.volume[day,j]>=1.5*px.volume[day-5:day,j].mean())):
                        pending = '转弱退出'
                    elif mode in ('分批保护','全部保护',ALL) and peak*100>=entry*103 and close*100<=peak*98:
                        if mode!='分批保护':
                            pending = '回吐清仓'
                        elif not reduced and qty>=200:
                            pending = '减仓'
                        elif not reduced:
                            action = '不足两手'
            mark = close
        if price:
            final_fee = r1.fee(qty*price,slip)
            fees += final_fee
            cash += qty*price-final_fee
            row.update(end=px.days[day],reason=action,sale=price,sell_qty=qty,sell_fee=final_fee,
                       credit=credit,fees=fees,after=cash,pnl=cash-row['before'])
            qty = 0
        values.append(cash+qty*mark)
        if log is not None:
            log.append(dict(key=row['key'],mode=mode,signal=row['signal'],code=row['code'],day=px.days[day],
                            action=action,pending=pending,qty=qty,adjustment=adjustment,cash=cash,equity=values[-1]))
        if not qty:
            return values,''
    return values,'未结'


def gate(mode, f, i, until):
    if mode in GATES:
        return (mode if f[mode] else ''),until
    if mode not in (*WAIT,ALL):
        return '',until
    if until:
        if (mode==WAIT[0] and i<=until) or (mode!=WAIT[0] and not f['confirmed']):
            return '等待',until
        until = 0
    if f['专属过滤']:
        return '专属过滤',i+2
    if mode==ALL and f['综合警报']:
        return '综合警报',until
    return '',until


def replay(px, key, seq, data, mode, a, b, stress='', random_skip=None, detail=False, policy=None):
    cursor, until = a,0
    balance = peak = CAPITAL
    nav = np.full(b-a,CAPITAL,dtype=np.int64)
    streak = longest = fees = 0
    issue = pause = ''
    slip = 30 if stress=='三倍滑点' else 10
    trades, log, skipped, ratios = [], [], set(), []
    for i,(_,j) in seq:
        if pause:
            break
        if i<cursor:
            continue
        f = data[i]
        if policy is not None and random_skip is None:
            reject = policy.screen(f,balance)
        elif random_skip is None:
            reject,until = gate(mode,f,i,until)
        else:
            reject = '随机' if i in random_skip else ''
        horizon = (f['horizon'] if mode in ('周期切换',ALL) else 3 if mode=='三日' else
                   20 if mode in EXITS else int(key[2]))
        row = dict(key=key,mode=mode,signal=px.days[i],code=px.codes[j],before=balance,horizon=horizon)
        if detail:
            trades.append(row)
        if reject:
            skipped.add(i)
            row['reason'] = reject
            continue
        bp = 100
        if key[-1]=='V':
            bp = 50 if balance*100<=peak*95 or streak>=2 else {'强':150,'震荡':100,'弱':50}[f['state']]
        limit = int(f['limit'])
        qty,loss = r2.size(balance,limit,bp,slip)
        budget = qty*limit+r1.fee(qty*limit,slip) if qty else 0
        start = i+1+int(stress=='买入晚一天')
        n,entry,reason = r1.buy(px,i,start,j,{'D':'A','E':'B'}.get(key[0],key[0]),budget,stress)
        nav[cursor-a:start-a] = balance
        cursor = start
        row.update(bp=bp,planned=loss,qty=n,entry=entry,day=px.days[start],reason=reason)
        if reason:
            if reason=='缺价':
                issue = px.days[start]+reason
            continue
        values,error = hold(px,start,b,j,row,mode,slip,stress=='止损晚卖',log if detail else None,
                            policy.close_exit if policy is not None else None)
        for day,v in enumerate(values,start):
            peak = max(peak,v)
            if not pause and v*100<=peak*93:
                pause = px.days[day]
        cursor = start+len(values)
        nav[start-a:cursor-a] = values
        balance = values[-1]
        if error:
            issue = px.days[cursor-1]+error
            row['reason'] = error
            break
        ratios.append(balance/row['before'])
        fees += row['fees']
        streak = streak+1 if row['pnl']<0 else 0
        longest = max(longest,streak)
    nav[cursor-a:] = balance
    path = np.r_[CAPITAL,nav]
    cut = min(ceil(len(ratios)/20),sum(v>1 for v in ratios))
    kept = sorted(ratios)[:len(ratios)-cut]
    s = dict(n=len(ratios),wins=sum(r>1 for r in ratios),net=100*(balance/CAPITAL-1),fees=fees,
             drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()),pause=pause,issue=issue,
             trimmed=100*(prod(kept)-1) if kept else None,streak=longest,skipped=len(skipped))
    return s,nav,trades,log,skipped


def controls(px, key, seq, data, mode, a, b, skipped, rng):
    years = {}
    for i,_ in seq:
        years.setdefault(px.days[i][:4],[]).append(i)
    quotas = [(v,len(set(v)&skipped)) for v in years.values()]
    refs = []
    for _ in range(50):
        remove = {i for v,n in quotas for i in rng.choice(v,n,replace=False)}
        s = replay(px,key,seq,data,mode,a,b,random_skip=remove)[0]
        refs.append({k:s[k] for k in ('net','n','issue','pause')})
    return refs


def compare(base, trades, dates, skipped):
    actual = {dates[r['signal']]:r for r in trades if 'pnl' in r}
    direct = base.keys() & skipped
    common = base.keys() & actual.keys()
    deltas = [100*(actual[i]['pnl']/(actual[i]['qty']*actual[i]['entry'])-
                   base[i]['pnl']/(base[i]['qty']*base[i]['entry'])) for i in common]
    v = r3.bridge({i:r['pnl'] for i,r in base.items()}, {i:r['pnl'] for i,r in actual.items()},skipped)
    v.update(paired=len(common),pair_delta=float(np.mean(deltas)) if deltas else None,
             avoided_big=sum(base[i]['pnl']*100<=-3*base[i]['qty']*base[i]['entry'] for i in direct),
             missed_big=sum(base[i]['pnl']*100>=3*base[i]['qty']*base[i]['entry'] for i in direct),
             reduced=sum('reduce_qty' in r for r in actual.values()))
    v['direct_n'] = v.pop('skipped')
    return v


def failures(s,base,continuous):
    failed = r3.failures(s,base,True)
    if continuous:
        return failed
    if s['n']<20:
        failed.append('不足20笔')
    if sum(v>0 for v in s['annual'].values())<2 or (s['trimmed'] or 0)<=0:
        failed.append('年份或剔除未过')
    if max(s['p_net'],s['p_delta'])>.05:
        failed.append('多重校正未过')
    if s['random'] and (s['net']<=s['p90'] or any(x['issue'] for x in s['random'])):
        failed.append('随机对照未过')
    for name,x in s['stress'].items():
        if not x['n'] or x['net']<=0 or x['pause'] or x['issue']:
            failed.append(name)
    return failed


def period(px,dates,orders,data,a,b,part,dest,rng):
    continuous = part=='连续'
    days = px.days[a:b]
    bounds = [0]+[i for i in range(1,len(days)) if days[i][:4]!=days[i-1][:4]]+[len(days)]
    group,curves,records,log,joint = {},{},{},[],[]
    for key in r3.KEYS:
        seq = [(i,pair) for i,pair in orders[key[:2]] if pair[0]>=a and i<b-25]
        group[key] = {}
        for mode in (BASE,*MODES):
            s,nav,trades,events,skipped = replay(px,key,seq,data[key],mode,a,b,detail=True)
            records[key+mode] = trades
            log.extend(events)
            curves[key+mode] = nav
            group[key][mode] = s
            s['annual'] = {days[i][:4]:float(100*(nav[j-1]/(nav[i-1] if i else CAPITAL)-1))
                           for i,j in zip(bounds,bounds[1:])}
            if mode==BASE:
                base = {dates[r['signal']]:r for r in trades if 'pnl' in r}
                continue
            s.update(compare(base,trades,dates,skipped))
            if not s['issue'] and not group[key][BASE]['issue'] and s['change']!=nav[-1]-curves[key+BASE][-1]:
                raise ValueError((part,key,mode,'净额不符'))
            if continuous:
                continue
            joint.extend([nav,CAPITAL*nav.astype(float)/curves[key+BASE]])
            refs = controls(px,key,seq,data[key],mode,a,b,skipped,rng) if skipped else []
            s['random'] = refs
            s['p90'] = float(np.percentile([x['net'] for x in refs],90)) if refs else None
            s['stress'] = {}
            for case in r2.STRESS:
                v = replay(px,key,seq,data[key],mode,a,b,stress=case)[0]
                s['stress'][case] = {k:v[k] for k in ('net','n','drawdown','pause','issue')}
    if not continuous:
        p = iter(r2.adjusted_p(np.column_stack(joint)))
    for h in group.values():
        for mode in MODES:
            s = h[mode]
            if not continuous:
                s.update(p_net=float(next(p)),p_delta=float(next(p)))
            s['failed'] = failures(s,h[BASE],continuous)
    pd.DataFrame(curves,index=days).to_csv(dest/f'{part}权益.csv',index_label='day',encoding='utf-8-sig')
    pd.DataFrame([x for v in records.values() for x in v]).to_csv(dest/f'{part}成交.csv',index=False,encoding='utf-8-sig')
    pd.DataFrame(log).to_csv(dest/f'{part}持仓.csv',index=False,encoding='utf-8-sig')
    return group, records['E15F周期切换']


def cycle_review(px, dates, trades, end, part):
    """事后固定入场和数量，每笔独立重放。使用单独的随机流以隔离正式对照。"""
    rows = []
    for trade in trades:
        if 'pnl' not in trade:
            continue
        item = dict(part=part, **{k:trade[k] for k in ('signal','day','code','horizon','qty','entry')},
                    actual=trade['pnl'])
        for horizon in (1,5,20):
            row = dict(trade, horizon=horizon)
            _, issue = hold(px,dates[row['day']],end,px.index[row['code']],row,BASE,10,False,None)
            if issue or (horizon==trade['horizon'] and row['pnl']!=trade['pnl']):
                raise ValueError((part,trade['signal'],horizon,issue or '原周期净额不一致'))
            item[f'd{horizon}'] = row['pnl']
            item[f'end{horizon}'] = row['end']
        rows.append(item)
    frame = pd.DataFrame(rows)
    values = frame[['d1','d5','d20']].to_numpy()
    assigned = frame.horizon.map({1:0,5:1,20:2}).to_numpy()
    rng = np.random.default_rng(r2.SEED)
    indices = np.arange(len(frame))
    samples = np.array([values[indices,rng.permutation(assigned)].sum() for _ in range(5000)])
    overlaps = {}
    for h in (1,5,20):
        prior = frame[f'end{h}'].cummax().to_numpy()[:-1]
        overlaps[str(h)] = int((frame.signal.to_numpy()[1:]<=prior).sum())
    stats = dict(n=len(frame),seed=r2.SEED,reps=len(samples),overlaps=overlaps,
                 median=float(np.median(samples)),p90=float(np.percentile(samples,90)),
                 at_least=int((samples>=frame.actual.sum()).sum()),samples=samples.tolist())
    return frame,stats


def cycle_report(groups, review, samples):
    lines = ['## 两段均净盈利的组合', '',
             '|组合|改动|前段|后段|连续|连续回撤|前后段未过原因（合并）|',
             '|---|---|---:|---:|---:|---:|---|']
    whole = groups['连续']
    for key,mode in sorted(((k,m) for k in r3.KEYS for m in MODES),key=lambda pair:-whole[pair[0]][pair[1]]['net']):
        f,b,w = [g[key][mode] for g in groups.values()]
        if min(f['net'],b['net'])>0:
            reasons = '、'.join(dict.fromkeys(f['failed']+b['failed'])) or '无'
            lines.append(f"|{key}|{mode}|{f['net']:+.2f}%|{b['net']:+.2f}%|{w['net']:+.2f}%|{w['drawdown']:.2f}%|{reasons}|")
    t = review[review.part=='连续']
    w = whole['E15F']['周期切换']
    count = ceil(len(t)/20)
    top = t.actual.nlargest(count).sum()
    lines += ['', '## 低波趋势的周期切换', '',
              f"连续账户 {w['n']} 笔中 {w['wins']} 笔盈利，最长连亏 {w['streak']} 笔。费用及滑点 {w['fees']/100:,.2f} 元，净利润 {t.actual.sum()/100:,.2f} 元。",
              f"净额最高的 {count} 笔贡献 {top/100:,.2f} 元，其余交易合计 {(t.actual.sum()-top)/100:,.2f} 元。按单笔账户收益率剔除最佳 5% 后复合收益 {w['trimmed']:+.2f}%。", '',
              '连续账户年度收益为'+'，'.join(f'{y} 年 {v:+.2f}%' for y,v in w['annual'].items())+'。','',
              '|计划交易日数|交易笔数|净额（元）|每笔平均（元）|','|---:|---:|---:|---:|']
    for h,v in t.groupby('horizon'):
        lines.append(f'|{h}|{len(v)}|{v.actual.sum()/100:,.2f}|{v.actual.mean()/100:.2f}|')
    lines += ['', '|区间|正常成交|三倍滑点|晚买一天|半量成交|止损晚卖|剔除最佳 5%|净收益校正 p|相对收益校正 p|',
              '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for part,g in groups.items():
        s = g['E15F']['周期切换']
        if 'stress' in s:
            stress = '|'.join(f"{v['net']:+.2f}%"+('（暂停）' if v['pause'] else '') for v in s['stress'].values())
            lines.append(f"|{part}|{s['net']:+.2f}%|{stress}|{s['trimmed']:+.2f}%|{s['p_net']:.3f}|{s['p_delta']:.3f}|")
    test = samples['连续']
    lines += ['', '### 事后复核同一批买入', '',
              '逐笔固定买入日期、标的、价格与股数。若信号日不晚于此前任一持仓的退出日，该信号计作重叠。独立交易净额允许持仓重叠，单账户另从原始信号按资金约束重放。', '',
              '|持有周期|逐笔独立净额（元）|重叠信号|单账户成交笔数|单账户净收益|','|---|---:|---:|---:|---:|']
    for h,mode in [(1,None),(5,BASE),(20,'二十日')]:
        account = whole['E15F'].get(mode)
        actual = f"{account['n']}|{account['net']:+.2f}%" if account else '—|—'
        lines.append(f"|{h} 日|{t[f'd{h}'].sum()/100:,.2f}|{test['overlaps'][str(h)]}|{actual}|")
    lines += [f"|动态|{t.actual.sum()/100:,.2f}|0|{w['n']}|{w['net']:+.2f}%|", '',
              f"固定每种周期的数量，随机打乱 {test['reps']:,} 次，净额中位数 {test['median']/100:,.2f} 元，P90 为 {test['p90']/100:,.2f} 元。{test['at_least']} 次（{test['at_least']/test['reps']:.2%}）达到或超过原组合。只对已选买点排列，未重新模拟资金占用，不计入正式验收。", '',
              '[逐笔同买点复核](周期同买点复核.csv) · [各段排列样本和重叠数（金额为分）](周期排列复核.json)', '']
    return lines


def export(dest, groups, cases, review, samples):
    old = json.loads((OLD/'results.json').read_bytes())['groups']
    front, back, whole = groups.values()
    ledger, summary, passed = [], [], []
    for key in r3.KEYS:
        for mode in (BASE,*MODES):
            for part,g in groups.items():
                s = g[key][mode]
                flat = {k:v for k,v in s.items() if not isinstance(v,(list,dict))}
                summary.append(dict(part=part,key=key,mode=mode,**flat,**s['annual'],
                                    **{name:v['net'] for name,v in s.get('stress',{}).items()},
                                    failed='、'.join(s.get('failed',[]))))
            if mode==BASE:
                continue
            ok = all(not g[key][mode]['failed'] for g in groups.values())
            if ok:
                passed.append((key,mode))
            follow = ('待独立检验' if ok else '交易不足，复核信号覆盖' if min(front[key][mode]['n'],back[key][mode]['n'])<20
                      else '检查极端赢家依赖和压力' if all(g[key][mode]['change']>0 for g in (front,back))
                      else '追踪失效年份及替换交易')
            ledger.append(dict(key=key,mode=mode,baseline=r2.describe(key),passed=ok,follow=follow,
                               **{p:{c:v for c,v in g[key][mode].items() if c!='random'} for p,g in groups.items()}))
    pd.DataFrame(summary).to_csv(dest/'账户对照.csv',index=False,encoding='utf-8-sig')
    r1.save(dest/'研究反馈.json',ledger)
    r1.save(dest/'results.json',dict(groups=groups,passed=passed))
    review.to_csv(dest/'周期同买点复核.csv',index=False,encoding='utf-8-sig')
    r1.save(dest/'周期排列复核.json',samples)
    lines = ['# 第四轮机会质量与持仓管理', '', f'70 项改动中 {len(passed)} 项通过全部历史门槛。每个账户本金 2 万元，净收益含费用和滑点。', '',
             '前段 2021–2023 年，后段 2024 年至 2026 年 12 月 18 日，分别起算。连续账户另从 2021 年开始。历史已被多轮使用。', '',
             *cycle_report(groups,review,samples),
             '## 基准个案中哪些条件能区分大赚和大亏', '',
             '以净额占买入额 ±3% 分组。前七行及过滤规则用信号收盘数据，首收与低开仅在买入后可见。行间有重叠。', '',
             '|特征|笔数|大赚|大亏|其余|净额（元）|','|---|---:|---:|---:|---:|---:|']
    for col in ('强收','放量','过热','退潮','远离均线','高波动','新高',*GATES,'首收盈利','首收强','首收弱','低开'):
        t = cases[cases[col]]
        win,loss = (t.band=='大赚').sum(),(t.band=='大亏').sum()
        lines.append(f'|{col}|{len(t)}|{win}|{loss}|{len(t)-win-loss}|{t.pnl.sum()/100:+.2f}|')
    gap = cases[cases.低开]
    peak = cases[cases.peak_rate>=.03]
    lines += ['', f'低开至少 2% 的 {len(gap)} 笔中，当天收盘收复昨收 {gap.修复.sum()} 笔。持有期间收盘浮盈曾达 3% 的 {len(peak)} 笔里，最终净亏 {(peak.pnl<0).sum()} 笔。', '',
              '三日跟踪按信号日算起，观察期内跌回旧高下方即失守。即使已经卖出也继续观察行情。', '',
              '|新高后走势|笔数|净额（元）|','|---|---:|---:|']
    for label,t in cases[cases.新高].groupby('result'):
        lines.append(f'|{label}|{len(t)}|{t.pnl.sum()/100:+.2f}|')
    lines += ['', '## 止损成交时点对照', '', '本轮用开盘和盘中穿价模拟止损，取消原来根据同日收盘跌停推迟卖出的条件。下表列出新基准相对旧基准净收益的差额，单位为百分点。', '',
              '|组合|前段|后段|连续|','|---|---:|---:|---:|']
    for key in r3.KEYS:
        diff = '|'.join(f"{g[key][BASE]['net']-old[p][key][BASE]['net']:+.3f}" for p,g in groups.items())
        lines.append(f'|{key}|{diff}|')
    for key in r3.KEYS:
        lines += ['',f'## {key} {r2.describe(key)}','','两段数据按前段 / 后段排列。配对差是共同入场时净额占买入额的变化，单位为百分点。', '',
                  '|改动|交易笔数|净收益 %|相对原账户（元）|配对差|连续净收益 %|连续回撤 %|',
                  '|---|---:|---:|---:|---:|---:|---:|']
        for mode in (BASE,*MODES):
            pair = [g[key][mode] for g in (front,back)]
            w = whole[key][mode]
            cols = [' / '.join(str(x['n']) for x in pair)]
            for col,scale in (('net',1),('change',100),('pair_delta',1)):
                cols.append(' / '.join(f'{x[col]/scale:+.2f}' if x.get(col) is not None else '—' for x in pair))
            lines.append(f"|{mode}|{'|'.join(cols)}|{w['net']:+.2f}|{w['drawdown']:.2f}|")
    lines += ['', '## 数据和复核', '', '金额以分存储。账户表的收益、回撤和压力结果为百分数，特征表的收益和成本率为小数。历史单机会可重叠，不能相加推算账户收益。日线无法核实盘口排队和实际分钟成交。', '',
              '[登记](../registration.json) · [规格](../../../../docs/机会质量与持仓管理R4.md) · [历史个案](历史个案.csv) · [特征分组](特征分组.csv) · [决策](决策.csv) · [账户对照](账户对照.csv) · [研究反馈](研究反馈.json) · [完整结果](results.json)']
    for part in groups:
        lines += ['', ' · '.join(f'[{part}{name}]({part}{name}.csv)' for name in ('成交','持仓','权益'))]
    report = dest/'第四轮验收.md'
    report.write_text('\n'.join(lines)+'\n',encoding='utf8')
    return report


def run():
    if not (ROOT/'registration.json').exists():
        raise ValueError('请先 --register 登记')
    file = register()
    start = datetime.now().astimezone()
    dest = ROOT/start.strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    r1.save(dest/'run.json',dict(start=start.isoformat(),registration=r1.digest(file),source=r1.digest(Path(__file__))))
    px = r1.Panel(*r2.history.load_bars(r2.history.ROOT))
    dates = {day:i for i,day in enumerate(px.days)}
    a,split = [next(i for i,d in enumerate(px.days) if d>=y) for y in ('2021','2024')]
    orders = r2.schedules(px)
    data = prepare(px,dates,orders)
    pd.DataFrame([f for v in data.values() for f in v.values()]).to_csv(dest/'决策.csv',index=False,encoding='utf-8-sig')
    cases = diagnose(px,dates,data,split,dest)
    rng = np.random.default_rng(r2.SEED)
    groups, reviews, samples = {}, [], {}
    for part,i,j in [('前段',a,split),('后段',split,len(px.days)),('连续',a,len(px.days))]:
        groups[part], trades = period(px,dates,orders,data,i,j,part,dest,rng)
        frame,samples[part] = cycle_review(px,dates,trades,j,part)
        reviews.append(frame)
    return export(dest,groups,cases,pd.concat(reviews,ignore_index=True),samples)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--register',action='store_true')
    print(register() if cli.parse_args().register else run())
