"""R2：在锁定的历史截面上先筛选、再做跨期复核。价格及金额均用分。"""
from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime
from itertools import product
from math import ceil, prod
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r1 as r1, evo_history as history, paths, patterns


ROOT = r1.ROOT.parent / 'evo-r2'
SPEC = paths.ROOT / 'docs' / '买卖组合稳定性实验R2.md'
NAMES = dict(r1.NAMES, D='趋势回撤', E='低波趋势')
TIMES = {'0': '次日', '1': '企稳', '2': '再突破'}
EXITS = {'1': '次日收盘', '3': '三日收盘', '5': '五日收盘', 'T': '波段'}
RISK = {'F': '固定', 'V': '动态'}
GRID = [''.join(key) for key in product(NAMES, TIMES, EXITS, RISK)]
STRESS = ('三倍滑点', '买入晚一天', '半量成交', '止损晚卖')
CAPITAL = r1.CAPITAL
SPLIT = '2023-12-21'
SEED = 20261220


def register():
    ROOT.mkdir(parents=True, exist_ok=True)
    file = ROOT/'registration.json'
    sources = [SPEC, Path(r1.__file__), Path(history.__file__), Path(patterns.__file__),
               history.ROOT/'daily_bs.parquet', history.ROOT/'meta.csv',
               r1.ROOT/'20261220-121729-515033'/'ledger.json']
    plan = dict(grid=GRID, split=SPLIT, stress=list(STRESS), seed=SEED,
                inputs={p.name: r1.digest(p) for p in sources})
    if file.exists():
        if json.loads(file.read_bytes())['plan'] != plan:
            raise ValueError('登记后的输入或方案有变化，请另立版本')
    else:
        r1.save(file, dict(time=datetime.now().astimezone().isoformat(), plan=plan))
    return file


def schedules(px):
    picks = dict(px.signals, D={}, E={})
    ret = np.divide(px.close, px.preclose, out=np.ones(px.close.shape), where=px.preclose > 0)
    consecutive = np.zeros(len(px.codes), int)
    for i in range(len(px.days)):
        consecutive = (consecutive+1)*px.market[i]
        eligible = np.flatnonzero((consecutive >= 60) & (px.amount[i] >= 2e8))
        if not len(eligible):
            continue
        # 截至当日向后链乘，单位为相对于 60 日窗口起点的净值。
        daily = ret[i-59:i+1, eligible]
        prices = np.cumprod(daily, axis=0)
        last, ma20, ma60 = prices[-1], prices[-20:].mean(0), prices.mean(0)
        d = eligible[(ma20 > ma60) & (last >= ma60) & (last <= prices[-4]*.96)]
        if len(d):
            picks['D'][i] = int(d[px.amount[i,d].argmax()])
        e = (last > ma20) & (ma20 > ma60) & (last >= prices[-21]*1.05) & (last <= prices[-21]*1.20)
        if e.any():
            picks['E'][i] = int(eligible[e][daily[-20:,e].std(0).argmin()])
    orders = {name+timing: {} for name in NAMES for timing in TIMES}
    for name, rows in picks.items():
        for i, j in sorted(rows.items()):
            orders[name+'0'][i] = (i, j)
            for t in range(i+1, min(i+4, len(px.days))):
                if not px.market[t,j] or px.preclose[t,j] != px.close[t-1,j]:
                    break
                if t == i+1 and px.close[t,j] >= max(px.preclose[t,j], px.ma5[t,j]):
                    orders[name+'1'][t] = (i, j)
                if px.close[t,j] > px.high[i,j]:
                    orders[name+'2'].setdefault(t, (i, j))
                    break
    return {k: sorted(v.items()) for k,v in orders.items()}


def size(balance, limit, bp, slip):
    # 只持一只且无加仓，单笔、单股和组合使用同一笔风险。
    budget = balance*min(bp, 150, 200)//10000
    stop = (limit*93+50)//100
    qty = min(balance//limit, budget//max(1, limit-stop))//100*100
    while qty:
        cost = r1.fee(qty*limit, slip)
        loss = (limit-stop)*qty + cost + r1.fee(qty*stop, slip)
        if loss <= budget and limit*qty+cost <= balance:
            return qty, loss
        qty -= 100
    return 0, 0


def exit_path(px, start, end, j, entry, method, late):
    """返回每股逐日估值（含除权折现金额）及退出记录。"""
    values = []
    mark = peak = below = credit = 0
    pending = ''
    horizon = 19 if method == 'T' else int(method)
    for i in range(start, end):
        age = i-start
        if px.halt[i,j]:
            values.append(mark+credit)
            if age >= horizon and not pending:
                pending = '到期停牌'
            continue
        op, pre, low, close, down = (int(a[i,j]) for a in (px.open, px.preclose, px.low, px.close, px.ld))
        if not op:
            return values, 0, '持仓缺价', credit
        if age and mark != pre:
            credit += mark-pre
            entry = round(entry*pre/mark)
            peak = round(peak*pre/mark)
        mark = close
        peak = max(peak, close)
        stop = (entry*93+50)//100
        below = below+1 if close < px.ma5[i,j] else 0
        if pending:
            if op > down:
                return values+[op+credit], op, pending, credit
        elif age and (op <= stop or low < stop):
            if late or op <= down or close <= down:
                pending = '延迟止损'
            else:
                price = min(op, stop)
                return values+[price+credit], price, '止损', credit
        elif method != 'T' and age >= horizon:
            if close > down:
                return values+[close+credit], close, '到期收盘', credit
            pending = '到期跌停'
        elif close <= stop:
            pending = '收盘止损'
        elif px.st[i,j]:
            pending = '转ST'
        elif method == 'T':
            if below >= 2:
                pending = '双收盘破线'
            elif close*100 <= peak*93:
                pending = '峰值回撤'
            elif age >= horizon:
                pending = '波段到期'
        values.append(close+credit)
    return values, 0, '未结', credit


def follow(px, j, last, end, price):
    if last+3 >= end:
        return None, None
    factor = px.close[last,j]/price
    for i in range(last+1, last+4):
        if not px.market[i,j] and not px.st[i,j]:
            return None, None
        factor *= px.close[i,j]/px.preclose[i,j]
    regain = None
    if px.close[last,j] < px.ma5[last,j]:
        regain = bool(any(px.close[t,j] >= px.ma5[t,j] for t in range(last+1, last+4)))
    return float(100*(factor-1)), regain


def replay(px, orders, key, a, b, stress='', detail=True):
    cash = peak = CAPITAL
    cursor = a
    pause = issue = ''
    nav = np.full(b-a, CAPITAL, dtype=np.int64)
    slip = 30 if stress == '三倍滑点' else 10
    rule = {'D':'A','E':'B'}.get(key[0],key[0])
    ratios, ledger = [], []
    streak = longest = fees = exposure = 0
    counts = Counter()
    env = {state: [0,0] for state in ('强','震荡','弱')}
    for i, (origin, j) in orders:
        if origin < a or i >= b-25:
            continue
        if pause:
            counts['暂停'] += 1
            continue
        if i < cursor:
            counts['占用'] += 1
            continue
        t = i+1+int(stress == '买入晚一天')
        wide = px.breadth[i-4:i+1].mean()
        state = '强' if wide >= .55 else '弱' if wide < .45 else '震荡'
        bp = 100
        if key[-1] == 'V':
            bp = 50 if cash*100 <= peak*95 or streak >= 2 else {'强':150, '震荡':100, '弱':50}[state]
        limit = (int(px.close[i,j])*{'A':100,'B':101,'C':97}[rule]+50)//100
        qty, loss = size(cash, limit, bp, slip)
        budget = qty*limit+r1.fee(qty*limit, slip) if qty else 0
        n, price, reject = r1.buy(px, i, t, j, rule, budget, stress)
        row = dict(key=key, origin=px.days[origin], signal=px.days[i], day=px.days[t], code=px.codes[j],
                   state=state, before=cash, bp=bp, limit=limit, planned=loss, qty=n, entry=price, reason=reject)
        if detail:
            ledger.append(row)
        nav[cursor-a:t-a] = cash
        cursor = t
        if reject:
            counts[reject] += 1
            if reject == '缺价':
                issue = px.days[t]+reject
            continue
        path, sale, reason, credit = exit_path(px, t, b, j, price, key[2], stress=='止损晚卖')
        buy_fee = r1.fee(n*price, slip)
        sell_fee = r1.fee(n*sale, slip) if sale else 0
        fees += buy_fee+sell_fee
        base = cash-n*price-buy_fee
        for day, value in enumerate(path, t):
            equity = base+n*value-(sell_fee if day == t+len(path)-1 else 0)
            nav[day-a] = equity
            peak = max(peak, equity)
            if not pause and equity*100 <= peak*93:
                pause = px.days[day]
        exposure += len(path)
        cursor = t+len(path)
        cash = int(nav[cursor-a-1])
        counts[reason] += 1
        row.update(end=px.days[cursor-1], sale=sale, reason=reason, credit=credit*n, buy_fee=buy_fee,
                   sell_fee=sell_fee, after=cash)
        if not sale:
            issue = px.days[cursor-1]+reason
            break
        if detail:
            row['next3'], row['regain'] = follow(px, j, cursor-1, b, sale)
        pnl = cash-row['before']
        env[state][0] += 1
        env[state][1] += pnl
        ratios.append(cash/row['before'])
        streak = streak+1 if pnl < 0 else 0
        longest = max(longest, streak)
    nav[cursor-a:] = cash
    path = np.r_[CAPITAL, nav]
    cut = min(ceil(len(ratios)/20), sum(x>1 for x in ratios))
    kept = sorted(ratios)[:len(ratios)-cut]
    stats = dict(n=len(ratios), wins=sum(x>1 for x in ratios), net=100*(cash/CAPITAL-1), fees=fees,
                 gross=cash-CAPITAL+fees, streak=longest, days=exposure, pause=pause, issue=issue,
                 drawdown=float(100*(1-path/np.maximum.accumulate(path)).max()),
                 trimmed=100*(prod(kept)-1) if kept else None, counts=dict(counts), environment=env)
    return stats, ledger, nav


def adjusted_p(curves):
    """各列共用相同日历区块，保留策略间相关性，按整组最大值校正。"""
    n, m = curves.shape
    returns = np.diff(np.log(np.vstack([np.full(m, CAPITAL), curves])), axis=0)
    observed = returns.sum(0)
    centered = returns-returns.mean(0)
    sums = np.vstack([np.zeros(m), np.cumsum(np.vstack([centered, centered[:20]]),axis=0)])
    rng = np.random.default_rng(SEED)
    starts = rng.integers(0,n,(2000,ceil(n/20)))
    null = np.zeros((len(starts),m))
    for i, ix in enumerate(starts.T):
        null += sums[ix+min(20,n-i*20)]-sums[ix]
    return (1+(null.max(1)[:,None] >= observed).sum(0))/(len(null)+1)


def failures(stats, train):
    errors = []
    if stats['n'] < (60 if train else 20):
        errors.append('样本不足')
    if stats['net'] <= 0:
        errors.append('净收益非正')
    if stats['issue']:
        errors.append('缺价或未结')
    if stats['pause']:
        errors.append('回撤暂停')
    if (stats['trimmed'] or 0) <= 0:
        errors.append('剔除后未过')
    if stats['p'] > .05:
        errors.append('多重校正未过')
    if sum(v>0 for y,v in stats['annual'].items() if train or y>='2024') < (4 if train else 2):
        errors.append('盈利年份不足')
    for name, s in stats['stress'].items():
        if not s['n'] or s['net'] <= 0 or s['issue'] or s['pause']:
            errors.append(name)
    return errors


def compare(px, seq, key, a, b):
    rng = np.random.default_rng(SEED)
    refs = {}
    for label, pool in [('主板',px.market), ('四榜',px.picks)]:
        chosen = [(i,rng.choice(np.flatnonzero(pool[i]),20) if pool[i].any() else None)
                  for i,(origin,_) in seq if origin >= a and i < b-25]
        samples = []
        for j in range(20):
            alt = [(i,(i,int(row[j]))) for i,row in chosen if row is not None]
            s = replay(px, alt, key, a, b, detail=False)[0]
            samples.append({k:s[k] for k in ('n','net','issue','pause')})
        refs[label] = dict(p90=float(np.percentile([s['net'] for s in samples],90)), samples=samples,
                           missing=sum(row is None for _,row in chosen)+sum(bool(s['issue']) for s in samples))
    return refs


def period(px, orders, a, b, part, dest, locked=None):
    train = part == '前段'
    rows, curves, group = [], {}, {}
    dates = px.days[a:b]
    bounds = [0]+[i for i in range(1,len(dates)) if dates[i][:4]!=dates[i-1][:4]]+[len(dates)]
    for key in GRID:
        seq = orders[key[:2]]
        stats, ledger, nav = replay(px, seq, key, a, b)
        group[key] = stats
        rows.extend(ledger)
        curves[key] = nav
        stats['annual'] = {dates[i][:4]:float(100*(nav[j-1]/(nav[i-1] if i else CAPITAL)-1))
                           for i,j in zip(bounds,bounds[1:])}
        if part != '全程':
            stats['stress'] = {}
            for case in STRESS:
                s = replay(px, seq, key, a, b, case, detail=False)[0]
                stats['stress'][case] = {k:s[k] for k in ('n','net','issue','pause','drawdown')}
    daily = pd.DataFrame(curves,index=dates)
    daily.to_csv(dest/f'{part}权益.csv',index_label='day',encoding='utf-8-sig')
    pd.DataFrame(rows).to_csv(dest/f'{part}明细.csv',index=False,encoding='utf-8-sig',float_format='%.8g')
    if part == '全程':
        return group
    for k,p in zip(GRID,adjusted_p(daily.to_numpy())):
        group[k]['p'] = float(p)
        group[k]['failed'] = failures(group[k],train)
    if train:
        full = [k for k,s in group.items() if s['n']>=60 and not s['issue']]
        best = max(full,key=lambda k: group[k]['net'],default=None)
        bench = [k for k,s in group.items() if not s['failed'] or k==best]
    else:
        bench = locked['bench']
    for k in bench:
        s = group[k]
        s['refs'] = compare(px,orders[k[:2]],k,a,b)
        for label,ref in s['refs'].items():
            if ref['missing'] or s['net'] <= ref['p90']:
                s['failed'].append(label+'缺档' if ref['missing'] else '未超'+label+'P90')
    if train:
        locked = dict(time=datetime.now().astimezone().isoformat(), best=best, bench=bench,
                      selected=[k for k,s in group.items() if not s['failed']])
        r1.save(dest/'lock.json',locked)
    return group,locked


def attribution(dest,part):
    rows = pd.read_csv(dest/f'{part}明细.csv')
    filled = rows[rows.sale.gt(0)].copy()
    filled['value'] = 100*(filled.after-filled.before)/(filled.qty*filled.entry)
    filled['family'] = filled.key.str[:2]+filled.key.str[-1]
    filled['method'] = filled.key.str[2]
    pair = filled.pivot(index=['family','day','code','entry'],columns='method',values='value')
    paired = []
    for family, g in pair.groupby(level=0):
        for exit_ in ('3','5','T'):
            common = g[['1',exit_]].dropna()
            paired.append(dict(family=family, exit=exit_, n=len(common), fixed=common['1'].mean(),
                               alternative=common[exit_].mean(), delta=(common[exit_]-common['1']).mean()))
    pd.DataFrame(paired).to_csv(dest/f'{part}卖法配对.csv',index=False,encoding='utf-8-sig')
    return filled.groupby('key').agg(follow_n=('next3','count'),follow_mean=('next3','mean'),
                                     below=('regain','count'),regain=('regain','sum')).to_dict('index')


def describe(k):
    return ' · '.join([NAMES[k[0]],TIMES[k[1]],EXITS[k[2]],RISK[k[3]]])


def report(dest, groups, lock, passed):
    front, back, all_ = groups.values()
    both = [k for k in GRID if front[k]['net']>0 and back[k]['net']>0]
    enough = [k for k in both if front[k]['n']>=60 and back[k]['n']>=20]
    lines = ['# 第二轮买卖组合验收', '',
             f'**{len(GRID)} 种组合中，{len(passed)} 种通过全部历史门槛。** 前后段均净盈利 {len(both)} 种，其中样本达到 60/20 笔的 {len(enough)} 种。前段锁定入围 {len(lock["selected"])} 种。', '',
             '前段 2018-01-02 至 2023-12-20，后段 2023-12-21 至 2026-12-18，各用 2 万元研究本金；全程另从头连续运行。收益为扣费后的累计账户收益。R1 已看过这段历史，不是新独立样本。', '',
             '## 前段锁定的比较对象', '',
             '仅前段足量净收益最高者和初筛通过者跑抽样基准。未入围者仅供归因，不以事后后段赢家替换。', '']
    for k in lock['bench']:
        lines.extend([f'### {k} {describe(k)}', '',
                      '|区间|结算|盈利笔|毛盈亏（元）|成本（元）|净收益|最大回撤|连亏|暂停日|',
                      '|---|---:|---:|---:|---:|---:|---:|---:|---|'])
        for part,g in groups.items():
            s = g[k]
            lines.append(f"|{part}|{s['n']}|{s['wins']}|{s['gross']/100:.2f}|{s['fees']/100:.2f}|{s['net']:+.2f}%|{s['drawdown']:.2f}%|{s['streak']}|{s['pause'] or '—'}|")
        for part,g in [('前段',front),('后段',back)]:
            s = g[k]
            lines += ['', f"- {part}：{'、'.join(s['failed']) or '分段通过'}，校正 p={s['p']:.4f}。",
                      '- '+'，'.join(f"{name} {v['net']:+.2f}%" for name,v in s['stress'].items())+'；剔除最佳 5% 后 '+(f"{s['trimmed']:+.2f}%" if s['trimmed'] is not None else '无样本')+'。',
                      '- '+ '，'.join(f"{label} P90 {v['p90']:+.2f}%（待核 {v['missing']}）" for label,v in s['refs'].items())+'。',
                      '- '+ '，'.join(f'{state} {n} 笔净额 {v/100:+.2f} 元' for state,(n,v) in s['environment'].items())+'。',
                      '- '+ '，'.join(f'{year} {v:+.2f}%' for year,v in s['annual'].items())+'。']
        lines.append('')
    lines += ['## 各环节对照', '', '下表给出对应组合的账户收益中位数。各自占用资金、可能停仓，不能将差额直接当作因果效应。', '',
              '|环节|组合数|前段中位|后段中位|全程中位|全程触发暂停|', '|---|---:|---:|---:|---:|---:|']
    for pos,labels in enumerate((NAMES,TIMES,EXITS,RISK)):
        for val,label in labels.items():
            keys = [k for k in GRID if k[pos]==val]
            values = '|'.join(f"{np.median([g[k]['net'] for k in keys]):+.2f}%" for g in groups.values())
            lines.append(f"|{label}|{len(keys)}|{values}|{sum(bool(all_[k]['pause']) for k in keys)}|")
    lines += ['', '## 证据与限制', '', 'A/B/C/D/E 分别为连板冷却、突破回踩、缩量低吸、趋势回撤、低波趋势；0/1/2 为次日、企稳、再突破；1/3/5/T 为退出方式；F/V 为固定或动态风险。', '',
              '每边费用 0.15% 最低 5 元、滑点 0.10%。单股保护 7%，账户按收盘权益回撤 7% 暂停至段末。跳空和跌停可使实际损失高于计划。日线无法验证盘口、分钟延迟和部分成交概率。压力情景单独模拟。', '',
              '20 日同步区块重抽 2,000 次，以 120 列最大值校正。历史数据重复使用、暂停后现金期和非平稳性限制统计解释。仅为探索，不能用于正式晋级。', '',
              '[完整规格](../../../../docs/买卖组合稳定性实验R2.md) · [事前登记](../registration.json) · [前段锁定](lock.json) · [组合汇总](组合汇总.csv) · [全量结果](results.json)', '',
              '明细金额单位为分。卖法配对按共同入场日、股票、买价，列示净收益占买入金额的百分比。next3 是卖价至第三个市场日收盘的价格变化百分比；regain 仅对卖出日收盘在线下且后续可核的样本统计。']
    for part in groups:
        lines += ['', ' · '.join(f'[{part}{tag}]({part}{tag}.csv)' for tag in ('明细','权益','卖法配对'))]
    out = dest/'组合验收.md'
    out.write_text('\n'.join(lines)+'\n',encoding='utf8')
    return out


def run():
    file = register()
    now = datetime.now().astimezone()
    dest = ROOT/now.strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    r1.save(dest/'run.json',dict(start=now.isoformat(), registration=r1.digest(file), source=r1.digest(Path(__file__))))
    px = r1.Panel(*history.load_bars(history.ROOT))
    orders = schedules(px)
    split, end = px.days.index(SPLIT), len(px.days)
    front, lock = period(px,orders,0,split,'前段',dest)
    back, _ = period(px,orders,split,end,'后段',dest,lock)
    whole = period(px,orders,0,end,'全程',dest)
    groups = {'前段':front,'后段':back,'全程':whole}
    passed = [k for k in lock['selected'] if not back[k]['failed'] and whole[k]['net']>0
              and not whole[k]['pause'] and not whole[k]['issue']]
    r1.save(dest/'results.json',dict(groups=groups,passed=passed))
    summary = []
    for part,g in groups.items():
        after = attribution(dest,part)
        for k,s in g.items():
            flat = {field:v for field,v in s.items() if not isinstance(v,(dict,list))}
            summary.append(dict(part=part,key=k,name=describe(k),**flat,**after.get(k,{}),
                                **{tag:v['net'] for tag,v in s.get('stress',{}).items()},
                                failed='、'.join(s.get('failed',[])),passed=k in passed))
    pd.DataFrame(summary).to_csv(dest/'组合汇总.csv',index=False,encoding='utf-8-sig')
    return report(dest,groups,lock,passed)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--register',action='store_true')
    print(register() if cli.parse_args().register else run())
