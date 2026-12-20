"""R3：信号日放弃条件与交易后归因。内部价格和金额单位均为分。"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r2 as r2, evo_r1 as r1


ROOT = r2.ROOT.parent/'evo-r3'
SPEC = r2.paths.ROOT/'docs'/'盈亏归因与主动空仓R3.md'
PREVIOUS = r2.ROOT/'20261220-122729-559919'
KEYS = ('A01F', 'B15V', 'C21V', 'D01F', 'E15F')
RULES = ('成本高', '退潮', '冲高回落', '短线过热', '滚动不足', '双重警报')
BASE = '原账户'
REPS = 50


def register():
    ROOT.mkdir(parents=True, exist_ok=True)
    file = ROOT/'registration.json'
    sources = [SPEC, PREVIOUS/'results.json', r2.ROOT/'registration.json',
               r2.history.ROOT/'daily_bs.parquet', r2.history.ROOT/'meta.csv',
               *(Path(m.__file__) for m in (r1, r2, r2.history, r2.patterns))]
    plan = dict(keys=list(KEYS), rules=list(RULES), reps=REPS, seed=r2.SEED,
                stress=list(r2.STRESS), inputs={p.name:r1.digest(p) for p in sources})
    if file.exists():
        if json.loads(file.read_bytes())['plan'] != plan:
            raise ValueError('输入或规则与 R3 登记不一致，须另立版本')
    else:
        r1.save(file, dict(time=datetime.now().astimezone().isoformat(), plan=plan))
    return file


def shadow_trades(px, key, seq):
    # 每次只回放一个信号；不把研究账户的暂停或资金占用传播到下一笔。
    rows = []
    for i, (origin, j) in seq:
        if px.days[i][:4] >= '2026':
            break
        stats, ledger, _ = r2.replay(px, [(i, (origin, j))], key, origin, len(px.days))
        if stats['issue']:
            raise ValueError((key, px.days[i], stats['issue']))
        if stats['n']:
            row = ledger[0]
            row['gross_rate'] = stats['gross']/(row['qty']*row['entry'])
            rows.append(row)
    return rows


def training(rows, first, cutoff, state):
    past = [r for r in rows if r['origin'] >= first and r['end'] < cutoff]
    same = [r for r in past if r['state'] == state]
    sample = same if len(same) >= 20 else past
    edge = float(np.mean(np.clip([r['gross_rate'] for r in sample], -.1, .1))) if sample else None
    return dict(scope=state if len(same) >= 20 else '全部', train_n=len(sample), edge=edge,
                last=max((r['end'] for r in sample), default=''), first=first, cutoff=cutoff)


def decision(px, key, i, j, models):
    wide = px.breadth[i-4:i+1].mean()
    prev = px.breadth[i-9:i-4].mean()
    state = '强' if wide >= .55 else '弱' if wide < .45 else '震荡'
    phase = {'强': '强分歧' if wide < prev else '强扩张', '震荡': '震荡',
             '弱': '退潮' if wide < prev else '弱修复'}[state]
    bp = {'强':150, '震荡':100, '弱':50}[state] if key[-1] == 'V' else 100
    close = int(px.close[i,j])
    limit = (close*{'A':100, 'B':101, 'C':97, 'D':100, 'E':101}[key[0]]+50)//100
    qty, _ = r2.size(r2.CAPITAL, limit, bp, 10)
    cost = 2*r1.fee(qty*limit, 10)/(qty*limit) if qty else None
    high, low = px.high[i,j], px.low[i,j]
    volume_ratio = px.volume[i,j]/px.volume[i-5:i,j].mean()
    gain = float(np.prod(px.close[i-4:i+1,j]/px.preclose[i-4:i+1,j])-1)
    model = models[state]
    flags = [cost is not None and cost > .008, phase == '退潮',
             high > low and 3*(close-low) <= high-low and volume_ratio >= 1.5,
             gain >= .10-1e-12, model['train_n'] < 20 or (cost is not None and model['edge'] <= cost)]
    flags.append(sum(flags) >= 2)
    return dict(key=key, signal=px.days[i], code=px.codes[j], phase=phase, state=state,
                wide=wide, prev=prev, limit=limit, ref_qty=qty, cost=cost, gain=gain,
                volume_ratio=volume_ratio, **model, **dict(zip(RULES, map(bool, flags))))


def prepare(px, key, seq, years, shadows):
    models = {}
    for year in range(2021, 2027):
        models[year] = {s:training(shadows, px.days[years[year-3]], px.days[years[year]-5], s)
                        for s in ('强','震荡','弱')}
    return {i:decision(px, key, i, j, models[int(px.days[i][:4])])
            for i, (_, j) in seq if i >= years[2021]}


def attribute(px, row, day, j):
    """成交后的路径只用于解释；首个可报价日跨停牌时按昨收折现。"""
    n = row['qty']
    purchase = n*row['entry']
    proceeds = n*row['sale']
    pnl = row['after']-row['before']
    gross = proceeds-purchase+row['credit']
    first = n*int(px.close[day,j])-purchase
    t = day+1
    while px.halt[t,j]:
        t += 1
    gap = n*int(px.open[t,j]-px.preclose[t,j])
    variable = sum((v*15+5000)//10000 for v in (purchase, proceeds))
    slip = sum((v*10+5000)//10000 for v in (purchase, proceeds))
    extra = row['buy_fee']+row['sell_fee']-variable-slip
    if gross-variable-slip-extra != pnl or extra < 0:
        raise ValueError('净额与费用分解不符')
    band = ('大赚' if pnl*100 >= purchase*3 else '大亏' if pnl*100 <= -purchase*3
            else '小赚' if pnl>0 else '小亏' if pnl<0 else '持平')
    return dict(pnl=pnl, gross=gross, first=first, gap=gap, rest=gross-first-gap, variable=variable,
                slip=slip, extra=extra, flipped=gross>0 and pnl<0, band=band, rate=pnl/purchase)


def bridge(base, actual, skipped):
    """按信号匹配净额，分开原持仓被过滤和释放资金后的路径变化。"""
    lost = base.keys() - actual.keys()
    direct = lost & skipped
    added = actual.keys() - base.keys()
    avoided = sum(max(0,-base[i]) for i in direct)
    missed = sum(max(0,base[i]) for i in direct)
    new = sum(actual[i] for i in added)
    displaced = sum(base[i] for i in lost-direct)
    resized = sum(actual[i]-base[i] for i in base.keys() & actual.keys())
    change = avoided-missed+new-displaced+resized
    return dict(skipped=len(direct), avoided_n=sum(base[i]<0 for i in direct),
                missed_n=sum(base[i]>0 for i in direct), avoided=avoided, missed=missed,
                direct=avoided-missed, added_n=len(added), new=new, displaced=displaced,
                resized=resized, change=change)


def random_control(px, key, a, b, seq, kept, rng):
    groups = {}
    for i, _ in seq:
        groups.setdefault(px.days[i][:4], []).append(i)
    quotas = [(items, sum(i in kept for i in items)) for items in groups.values()]
    samples = []
    for _ in range(REPS):
        chosen = {i for items, n in quotas for i in rng.choice(items, n, replace=False)}
        orders = [pair for pair in seq if pair[0] in chosen]
        s = r2.replay(px, orders, key, a, b, detail=False)[0]
        samples.append({k:s[k] for k in ('net','n','pause','issue')})
    return samples


def failures(s, base, continuous):
    errors = []
    if s['issue'] or base['issue']:
        errors.append('缺档或未结')
    if s['pause']:
        errors.append('暂停')
    if s['net'] <= 0:
        errors.append('净收益非正')
    if s['net'] <= base['net']:
        errors.append('未超原账户')
    if continuous:
        return errors
    if s['n'] < 20 or s['skipped'] < 5:
        errors.append('样本不足')
    if s['direct'] <= 0:
        errors.append('避损未超漏赚')
    if s['net'] <= s['p90'] or any(r['issue'] for r in s['random']):
        errors.append('随机对照未过')
    if sum(v>0 for v in s['annual'].values()) < 2 or (s['trimmed'] or 0) <= 0:
        errors.append('年份或剔除未过')
    if max(s['p_net'], s['p_delta']) > .05:
        errors.append('多重校正未过')
    for label, v in s['stress'].items():
        if not v['n'] or v['issue'] or v['pause'] or v['net'] <= 0:
            errors.append(label)
    return errors


def period(px, part, a, b, orders, decisions, dest, rng):
    continuous = part == '连续'
    days = px.days[a:b]
    dates = {d:i for i,d in enumerate(px.days)}
    bounds = [0]+[i for i in range(1,len(days)) if days[i][:4]!=days[i-1][:4]]+[len(days)]
    group, curves, records, joint = {}, {}, [], []
    for key in KEYS:
        seq = [(i, pair) for i,pair in orders[key[:2]] if pair[0]>=a and i<b-25]
        group[key] = {}
        for rule in (BASE, *RULES):
            skipped = {i for i,_ in seq if rule != BASE and decisions[key][i][rule]}
            keep = [pair for pair in seq if pair[0] not in skipped]
            s, ledger, nav = r2.replay(px, keep, key, a, b)
            group[key][rule] = s
            s.update(signals=len(seq), excluded=len(skipped))
            s['annual'] = {days[i][:4]:float(100*(nav[j-1]/(nav[i-1] if i else r2.CAPITAL)-1))
                           for i,j in zip(bounds,bounds[1:])}
            curves[key+rule] = nav
            pnl = {}
            for row in ledger:
                i = dates[row['signal']]
                row.update(part=part, rule=rule, phase=decisions[key][i]['phase'])
                if row.get('sale'):
                    row.update(attribute(px, row, dates[row['day']], px.index[row['code']]))
                    pnl[i] = row['pnl']
                records.append(row)
            if rule == BASE:
                base = pnl
                continue
            s.update(bridge(base, pnl, skipped))
            if not s['issue'] and not group[key][BASE]['issue'] and s['change'] != nav[-1]-curves[key+BASE][-1]:
                raise ValueError((part,key,rule,'账户差额无法对账'))
            if continuous:
                continue
            joint.extend([nav, r2.CAPITAL*nav.astype(float)/curves[key+BASE]])
            s['random'] = random_control(px,key,a,b,seq,{i for i,_ in keep},rng)
            s['p90'] = float(np.percentile([r['net'] for r in s['random']],90))
            s['stress'] = {}
            for label in r2.STRESS:
                v = r2.replay(px,keep,key,a,b,label,detail=False)[0]
                s['stress'][label] = {k:v[k] for k in ('net','n','drawdown','pause','issue')}
    if not continuous:
        p = iter(r2.adjusted_p(np.column_stack(joint)))
    for variants in group.values():
        for rule in RULES:
            s = variants[rule]
            if not continuous:
                s.update(p_net=float(next(p)), p_delta=float(next(p)))
            s['failed'] = failures(s, variants[BASE], continuous)
    pd.DataFrame(curves,index=days).to_csv(dest/f'{part}权益.csv', index_label='day', encoding='utf-8-sig')
    pd.DataFrame(records).to_csv(dest/f'{part}明细.csv',index=False,encoding='utf-8-sig')
    return group, [r for r in records if r['rule']==BASE and r.get('sale')]


def export(dest, groups, trades, signals):
    summary = []
    for part, group in groups.items():
        for key, variants in group.items():
            for rule, s in variants.items():
                summary.append(dict(part=part, key=key, rule=rule,
                                    **{k:v for k,v in s.items() if not isinstance(v,(dict,list))},
                                    **s['annual'], **{k:v['net'] for k,v in s.get('stress',{}).items()},
                                    failed='、'.join(s.get('failed',[]))))
    pd.DataFrame(summary).to_csv(dest/'放弃对照.csv',index=False,encoding='utf-8-sig')
    tagged = pd.DataFrame(trades).merge(signals.drop(columns=['state','phase','limit','first']),
                                      on=['key','signal','code'],validate='one_to_one',how='left')
    tagged.to_csv(dest/'盈亏与反例.csv',index=False,encoding='utf-8-sig')
    summaries = []
    for col in ('band','phase','reason'):
        table = tagged.groupby(['part','key',col]).agg(
            n=('pnl','size'), wins=('pnl',lambda v:(v>0).sum()), flipped=('flipped','sum'),
            **{k:(k,'sum') for k in ('first','gap','rest','gross','variable','extra','slip','pnl')})
        summaries.append(table.reset_index().rename(columns={col:'value'}).assign(dimension=col))
    pd.concat(summaries).to_csv(dest/'分组归因.csv',index=False,encoding='utf-8-sig')
    return tagged


def report(dest, groups, tagged, passed):
    front, back, whole = groups.values()
    trials = [(key,rule) for key in KEYS for rule in RULES]
    both = [(k,r) for k,r in trials if all(g[k][r]['change']>0 for g in (front,back))]
    direct = [(k,r) for k,r in both if all(g[k][r]['direct']>0 for g in (front,back))]
    lines = ['# R3｜放弃哪些交易有帮助？', '',
             f'**30 组中 {len(passed)} 组通过历史门槛。** 两段重放均改善 {len(both)} 组，其中两段避损也都超过漏赚的有 {len(direct)} 组。', '',
             '每账户 2 万元。前段 2021–2023，后段 2024–2026-12-18，分别起算；另从 2021 年连续运行。净收益为累计值。每年只用此前三年已结算记录估计收益空间。历史已在前两轮使用，不是独立样本。', '',
             '## 基准交易的盈亏来源（元）', '',
             '首日是买价至当日收盘，隔夜为首收至下一有报价日开盘，其余为此后至卖出。三项合计毛利润，再扣比例费、最低费补差和滑点。毛正转负只计严格正转负。', '',
             '|组合|段|笔数|首日|隔夜|其余|毛利润|比例费|最低补差|滑点|净利润|毛正转负笔数|',
             '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for (key,part), t in tagged.groupby(['key','part']):
        amounts = '|'.join(f'{t[c].sum()/100:.2f}' for c in ('first','gap','rest','gross','variable','extra','slip','pnl'))
        lines.append(f'|{key}|{part}|{len(t)}|{amounts}|{t.flipped.sum()}|')
    lines += ['', '## 放弃条件是否真能改善原账户', '',
              '每行按前段 / 后段。直接差额 = 避开的亏损 − 错过的盈利。重放另外计入新成交、原有成交消失和仓位变化。随机账户逐年保留同样多的信号，各重放 50 次。', '',
              '|组合|放弃条件|跳过已成交笔数|直接差额（元）|重放改善（元）|净收益 %|随机 P90 %|连续净收益 %|',
              '|---|---|---:|---:|---:|---:|---:|---:|']
    for key in KEYS:
        for rule in (BASE, *RULES):
            pair = [g[key][rule] for g in (front,back)]
            cols = [' / '.join(str(s['skipped']) for s in pair) if rule!=BASE else '—']
            for col in ('direct','change','net','p90'):
                scale = 100 if col in ('direct','change') else 1
                cols.append(' / '.join(f'{s[col]/scale:+.2f}' for s in pair) if col in pair[0] else '—')
            lines.append(f"|{key}|{rule}|{'|'.join(cols)}|{whole[key][rule]['net']:+.2f}|")
    lines += ['', '## 解释与取证', '']
    lines.extend(f'- {k}：{r2.describe(k)}。' for k in KEYS)
    lines += ['', '退潮指近五日主板上涨占比均值低于 45% 且继续下降；滚动不足含历史样本不足；双重警报为五项至少两项。放弃条件可重叠，不能相加。成交数量受整手、持仓占用及 7% 回撤暂停影响，未成交不能计入避损。', '',
              '信号当晚可见信息和事后路径分表；盈亏分解是记账关系，环境和形态是相关性，不能证明消息或资金因果。日线不能还原分钟顺序、排队与实际成交。各账户可重复交易同一标的，不能把账户笔数视为独立样本。', '',
              '[事前规格](../../../../docs/盈亏归因与主动空仓R3.md) · [登记](../registration.json) · [放弃对照](放弃对照.csv) · [逐笔及反例](盈亏与反例.csv) · [分组归因](分组归因.csv) · [信号决策](信号决策.csv) · [历史单机会](历史单机会.csv) · [完整指标与随机对照](results.json)', '',
              'CSV 金额为分，net、drawdown、trimmed、p90 为百分数，cost、gain、edge、rate 为小数。盈亏表 first/gap/rest 为路径三段，extra 为最低费补差。放弃表 avoided/missed 为避损/漏赚，new/displaced/resized 为新增净额/其他消失净额/共同成交净额变化。']
    for part in groups:
        lines += ['', f'[{part}明细]({part}明细.csv) · [{part}权益]({part}权益.csv)']
    file = dest/'主动空仓验收.md'
    file.write_text('\n'.join(lines)+'\n', encoding='utf8')
    return file


def run():
    file = ROOT/'registration.json'
    if not file.exists():
        raise ValueError('请先 --register 登记')
    register()
    start = datetime.now().astimezone()
    dest = ROOT/start.strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    r1.save(dest/'run.json',dict(start=start.isoformat(), registration=r1.digest(file), source=r1.digest(Path(__file__))))
    px = r1.Panel(*r2.history.load_bars(r2.history.ROOT))
    years = {}
    for i, day in enumerate(px.days):
        years.setdefault(int(day[:4]), i)
    orders = r2.schedules(px)
    decisions, shadow = {}, []
    for key in KEYS:
        seq = orders[key[:2]]
        rows = shadow_trades(px,key,seq)
        shadow.extend(rows)
        decisions[key] = prepare(px,key,seq,years,rows)
    signals = pd.DataFrame([s for data in decisions.values() for s in data.values()])
    signals.to_csv(dest/'信号决策.csv', index=False, encoding='utf-8-sig')
    pd.DataFrame(shadow).to_csv(dest/'历史单机会.csv', index=False, encoding='utf-8-sig')
    rng = np.random.default_rng(r2.SEED)
    groups, trades = {}, []
    for part,a,b in [('前段',years[2021],years[2024]), ('后段',years[2024],len(px.days)),
                     ('连续',years[2021],len(px.days))]:
        groups[part], base = period(px,part,a,b,orders,decisions,dest,rng)
        if part != '连续':
            trades.extend(base)
    passed = [(k,r) for k in KEYS for r in RULES if all(not g[k][r]['failed'] for g in groups.values())]
    r1.save(dest/'results.json',dict(groups=groups,passed=passed))
    tagged = export(dest,groups,trades,signals)
    return report(dest,groups,tagged,passed)


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--register',action='store_true')
    print(register() if cli.parse_args().register else run())
