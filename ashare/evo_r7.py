"""第七轮逐日账户。价格、现金、风险和费用均为分。"""
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
import json
from math import ceil
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r1 as r1, evo_r2 as r2, evo_r4 as r4, evo_r6 as r6


ROOT = r6.ROOT.parent/'evo-r7'
OLD = r6.ROOT/'accounts'
SPEC = r6.SPEC.parent/'第七轮动态持有与资金机会R7.md'
CAPITAL = r2.CAPITAL
REF = {'短三':('C2','候选'),'短一':('C2','仅筛选'),'趋十':('E1','候选')}
BASE = {'快退':'短一','动态':'趋十','单仓':'原组合','双仓':'单仓','换股':'单仓'}
MODES = (*REF,'原组合',*BASE)


@dataclass(frozen=True)
class Signal:
    i: int
    j: int
    key: str
    limit: int


def schedule(rows):
    result = defaultdict(list)
    for s in sorted(rows,key=lambda s:(s.i,s.key!='E1')):
        result[s.i].append(s)
    return result


def exit_rule(px,start,j,style):
    below = 0

    def decide(age,entry,peak,close):
        nonlocal below
        if style=='快退':
            return '首收未赚' if age==0 and close<=entry else ''
        weak = close<px.ma5[start+age,j]
        below = below+1 if weak else 0
        if below>=2:
            return '两收破线'
        if peak*100>=entry*106 and close*100<=peak*96:
            return '回吐保护'
        if age>=10 and (close<=entry or close<=px.ma5[start+age,j]):
            return '延续失败'
        return ''

    return decide


def open_position(px,s,start,b,mode,stress,slip,order,budget):
    rule = 'C' if s.key=='C2' else 'B'
    qty,price,reason = r1.buy(px,s.i,start,s.j,rule,budget,stress)
    order.update(day=px.days[start],qty=qty,entry=price,reason=reason)
    if reason:
        return None
    if mode in REF or mode=='原组合':
        style = mode if mode in REF else ('短三' if s.key=='C2' else '趋十')
    else:
        style = '快退' if s.key=='C2' else '动态'
    h = {'短三':3,'短一':1,'趋十':10,'动态':20,'快退':1}[style]
    decide = exit_rule(px,start,s.j,style) if style in ('动态','快退') else None
    # 每笔以零为起点记录独立现金变化，组合逐日只读取当日事件，不预支未来卖款。
    row = dict(order,before=0,horizon=h,style=style)
    log = []
    _,issue = r4.hold(px,start,b,s.j,row,style,slip,stress=='止损晚卖',log,decide)
    order.update(buy_fee=row['buy_fee'],style=style)
    return dict(s=s,start=start,order=order,events=log,sale=row,issue=issue,local=0,credit=0,pending='')


def replay(px,book,a,b,mode,stress='',detail=False):
    capacity = 2 if mode=='双仓' else 1
    slip = 30 if stress=='三倍滑点' else 10
    delay = int(stress=='买入晚一天')
    keys = ('C2',) if mode in ('短三','短一','快退') else ('E1',) if mode in ('趋十','动态') else ('C2','E1')
    cash = peak = CAPITAL
    nav = np.full(b-a,CAPITAL,dtype=np.int64)
    pause = issue = ''
    positions,queue,orders,log = [],[],[],[]
    swap = None
    counts = Counter()
    profits = []
    fees = streak = longest = dual_days = 0
    for t in range(a,b):
        day = px.days[t]
        closed = 0
        replacement = None
        for due,s,order,budget in queue[:]:
            if due!=t:
                continue
            queue.remove((due,s,order,budget))
            if pause:
                order['reason'] = '暂停撤单'
                continue
            pos = open_position(px,s,t,b,mode,stress,slip,order,budget)
            if pos is not None:
                positions.append(pos)
            else:
                counts[order['reason']] += 1
                if order['reason']=='缺价':
                    issue = day+'缺价'
        market = 0
        for pos in positions[:]:
            row,s = pos['order'],pos['s']
            j = s.j
            age = t-pos['start']
            if age>=len(pos['events']):
                issue = day+pos['issue']
                break
            event = pos['events'][age]
            action = event['action']
            local = event['cash']
            pos['credit'] += event['adjustment']
            pos['pending'] = event['pending']
            sold = not event['qty']
            if swap is not None:
                if not px.halt[t,j] and px.open[t,j]>px.ld[t,j]:
                    price = int(px.open[t,j])
                    action = '换股卖出'
                    sell_fee = r1.fee(price*row['qty'],slip)
                    local = pos['local']+event['adjustment']+price*row['qty']-sell_fee
                    replacement = swap
                    sold = True
                else:
                    counts['换股卖出失败'] += 1
                swap = None
            cash += local-pos['local']
            pos['local'] = local
            value = 0 if sold else event['equity']-local
            market += value
            if sold:
                if action!='换股卖出':
                    price,sell_fee = pos['sale']['sale'],pos['sale']['sell_fee']
                row.update(end=day,reason=action,sale=price,sell_fee=sell_fee,credit=pos['credit'],
                           pnl=local,fees=row['buy_fee']+sell_fee)
                profits.append(local)
                fees += row['fees']
                streak = streak+1 if local<0 else 0
                longest = max(longest,streak)
                positions.remove(pos)
                closed += 1
            if detail:
                log.append(dict(mode=mode,day=day,signal=row['signal'],code=row['code'],action=action,
                                pending='' if sold else pos['pending'],value=value,adjustment=event['adjustment']))
        equity = cash+market
        nav[t-a] = equity
        if cash<0:
            raise ValueError((day,mode,'现金透支'))
        if issue:
            nav[t-a:] = equity
            break
        dual_days += int(len(positions)==2)
        peak = max(peak,equity)
        if not pause and equity*100<=peak*93:
            pause = day
        candidates = [s for s in book.get(t,()) if s.key in keys]
        if replacement is not None:
            counts['换股卖出'] += 1
            candidates = [replacement]
        if pause:
            counts['暂停'] += len(candidates)
            continue
        for s in candidates:
            if any(p['s'].j==s.j for p in positions) or any(q[1].j==s.j for q in queue):
                counts['同股'] += 1
                continue
            qty,risk = r2.size(equity,s.limit,100//capacity,slip)
            budget = qty*s.limit+r1.fee(qty*s.limit,slip) if qty else 0
            if not qty:
                counts['不足一手'] += 1
                continue
            if replacement is None and len(positions)+len(queue)+closed>=capacity:
                if mode=='换股' and positions and swap is None:
                    p = positions[0]
                    j = p['s'].j
                    if (not p['pending'] and not px.halt[t,j] and px.close[t,j]<px.ma5[t,j]
                            and market+p['local']+p['order']['buy_fee']<0):
                        swap = s
                        counts['换股申请'] += 1
                        continue
                counts['占用'] += 1
                continue
            reserved = sum(q[3] for q in queue)
            prior = sum(p['order']['risk'] for p in positions)+sum(q[2]['risk'] for q in queue)
            if budget+reserved>cash or risk+prior>equity//100:
                counts['资金或风险不足'] += 1
                continue
            order = dict(mode=mode,key=s.key,signal=px.days[s.i],plan_day=day,code=px.codes[s.j],
                         limit=s.limit,planned_qty=qty,budget=budget,risk=risk,total_risk=risk+prior,
                         equity=equity,replacement=replacement is not None)
            orders.append(order)
            queue.append((t+1+delay,s,order,budget))
    if positions and not issue:
        issue = '持仓未结'
    path = np.r_[CAPITAL,nav]
    cut = sum(sorted((x for x in profits if x>0),reverse=True)[:ceil(len(profits)/20)])
    s = dict(n=len(profits),wins=sum(v>0 for v in profits),fees=fees,net=float(100*(nav[-1]/CAPITAL-1)),
             trimmed=float(100*((nav[-1]-cut)/CAPITAL-1)),top=cut,streak=longest,pause=pause,issue=issue,
             drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()),dual_days=dual_days,
             swap_filled=sum(x['replacement'] and 'pnl' in x for x in orders),counts=dict(counts))
    return s,nav,orders,log


def check_reference(label,mode,curve,orders,nav,original):
    key,variant = REF[mode]
    ref = original[(original.strategy==key)&(original.variant==variant)&original.sale.gt(0)]
    cols = ['signal','code','day','qty','entry','end','sale','fees','pnl','reason']
    actual = pd.DataFrame([o for o in orders if 'pnl' in o])
    pd.testing.assert_frame_equal(actual[cols].reset_index(drop=True),ref[cols].reset_index(drop=True),
                                  check_exact=True,check_dtype=False,obj=label+mode)
    if not np.array_equal(curve,nav[key+variant].values):
        raise ValueError((label,mode,'与第六轮权益不一致'))


def failures(s,ref,continuous):
    errors = []
    if s['issue'] or ref['issue']:
        errors.append('缺档未结')
    if s['pause']:
        errors.append('暂停')
    if s['net']<=0:
        errors.append('净收益非正')
    if s['net']<=ref['net']:
        errors.append('未超基准')
    if continuous:
        return errors
    if s['n']<20 or sum(v>0 for v in s['annual'].values())<2:
        errors.append('交易或盈利年份不足')
    if s['trimmed']<=0:
        errors.append('去最佳5%未盈利')
    if s['p90'] is None or s['net']<=s['p90']:
        errors.append('随机对照未过')
    if s['adjusted'] is None or max(s['adjusted'])>.05:
        errors.append('联合校正未过')
    errors.extend(k for k,v in s['stress'].items() if not v['n'] or v['net']<=0 or v['pause'] or v['issue'])
    return errors


def evaluate(px,label,dest):
    nav = pd.read_csv(OLD/f'{label}权益.csv')
    original = pd.read_csv(OLD/f'{label}交易.csv')
    decisions = pd.read_csv(OLD/f'{label}决策.csv')
    dates = {day:i for i,day in enumerate(px.days)}
    a,b = dates[nav.day.iloc[0]],dates[nav.day.iloc[-1]]+1
    if px.days[a:b]!=nav.day.tolist():
        raise ValueError('日历不一致')
    pool = defaultdict(list)
    selected = []
    for x in decisions.itertuples():
        i,j = dates[x.signal],px.index[x.code]
        s = Signal(i,j,x.strategy,x.limit)
        if not (a<=dates[x.origin]<=i<b-25 and px.market[i,j]):
            raise ValueError((label,s,'越界或不合格'))
        pool[x.strategy,x.signal[:4]].append((s,x.keep))
        if x.keep:
            selected.append(s)
    book = schedule(selected)
    stats,curves,orders,logs = {},{},{},[]
    for mode in MODES:
        s,curve,rows,log = replay(px,book,a,b,mode,detail=True)
        if mode in REF:
            check_reference(label,mode,curve,rows,nav,original)
        prev = CAPITAL
        s['annual'] = {}
        for year,g in nav.groupby(nav.day.str[:4]):
            last = int(curve[g.index[-1]])
            s['annual'][year] = 100*(last/prev-1)
            prev = last
        stats[mode],curves[mode],orders[mode] = s,curve,rows
        logs.extend(log)
        s['stress'] = {case:replay(px,book,a,b,mode,case)[0] for case in r2.STRESS}
    rng = np.random.default_rng(r2.SEED)
    quotas = [(v,sum(keep for _,keep in v)) for v in pool.values()]
    random_rows = []
    for rep in range(100):
        sample = schedule(v[k][0] for v,n in quotas for k in rng.choice(len(v),n,replace=False))
        for mode in BASE:
            s = replay(px,sample,a,b,mode)[0]
            random_rows.append(dict(rep=rep,mode=mode,net=s['net'],n=s['n'],pause=s['pause'],issue=s['issue']))
    random = pd.DataFrame(random_rows)
    tests = []
    for mode,ref in BASE.items():
        curve = curves[mode].astype(float)
        tests.extend([curve,CAPITAL*curve/curves[ref]])
    adjusted = r2.adjusted_p(np.column_stack(tests)).reshape(len(BASE),2)
    complete = all(not s['issue'] for s in stats.values())
    for (mode,ref),p in zip(BASE.items(),adjusted):
        s = stats[mode]
        s['adjusted'] = p.tolist() if complete else None
        peers = random[random['mode']==mode]
        s['p90'] = float(peers.net.quantile(.9)) if not peers.issue.ne('').any() else None
        s['failed'] = failures(s,stats[ref],label=='连续')
    pd.DataFrame(curves,index=nav.day).to_csv(dest/f'{label}权益.csv',encoding='utf-8-sig')
    for suffix,table in [('订单',pd.DataFrame([x for rows in orders.values() for x in rows])),
                         ('持仓',pd.DataFrame(logs)),('随机',random)]:
        table.to_csv(dest/f'{label}{suffix}.csv',index=False,encoding='utf-8-sig')
    return stats


def run():
    reg = ROOT/'registration.json'
    plan = json.loads(reg.read_bytes())
    external = r6.OLD/'holdout'
    if (plan['inputs']!=r6.signals.fingerprints() or plan['spec']!=r1.digest(SPEC) or
            any(r1.digest(OLD/f)!=v for f,v in plan['baseline'].items()) or
            any(r1.digest(external/f)!=v for f,v in plan['external'].items())):
        raise ValueError('登记输入变更')
    now = datetime.now().astimezone()
    dest = ROOT/now.strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    r1.save(dest/'lock.json',dict(time=now.isoformat(),registration=r1.digest(reg),code=r1.digest(Path(__file__))))
    print(dest,flush=True)
    results = {}
    for source,labels in [(r2.history.ROOT,('早段','前段','后段','连续')),(external,('旧档',))]:
        px = r1.Panel(*r2.history.load_bars(source))
        for label in labels:
            group = results[label] = evaluate(px,label,dest)
            print(label,[(k,round(group[k]['net'],3),group[k]['issue']) for k in BASE],flush=True)
        del px
    r1.save(dest/'results.json',results)


if __name__=='__main__':
    run()
