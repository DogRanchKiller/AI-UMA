"""三项短线对照。历史报告只从校验过的固定输入重算。"""
import hashlib
import json
from statistics import NormalDist

import numpy as np
import pandas as pd

from . import paper, patterns
from .p0_data import END, ENTRIES, FIXED, INPUTS, OUT


EXITS = ('rule', *FIXED)
METHODS = [f'{entry}_{h}' for entry in ENTRIES for h in EXITS]
COST = .003
PERIODS = ('2019–21','2022–23','2024–26')


def load(root=OUT):
    folder = root/INPUTS
    digests = json.loads((folder/'checksums.json').read_bytes())
    for name in ('signals.parquet','auction.csv','market.csv'):
        if hashlib.sha256((folder/name).read_bytes()).hexdigest()!=digests[name]:
            raise ValueError(f'固定输入已变化：{name}')
    x = pd.read_parquet(folder/'signals.parquet')
    if x.date.max()!=END or x.duplicated(['date','code']).any() or patterns.COST!=COST:
        raise ValueError('样本日期、去重或成本不符')
    return x


def interval(s, tests=1):
    # 按日期而非逐只股票估算；少于 30 个日期只给描述值。
    if len(s)<30:
        return np.nan,np.nan
    mean,se,_ = paper._newey_west(s.tolist(),10)
    width = (se or np.nan)*NormalDist().inv_cdf(1-.025/tests)
    return mean-width, mean+width


def periods(frame):
    yield '全期',frame
    years = frame.index.str[:4]
    for label,mask in zip(PERIODS,(years<'2022',(years>='2022') & (years<'2024'),years>='2024')):
        if mask.any():
            yield label,frame[mask]


def matched(x, entry, h):
    base = x['open_'+h]
    if entry=='skip':
        net,fill = base.mask(x.gap.ge(.05),0.),x.open_fill & x.gap.lt(.05)
    else:
        net,fill = x[entry+'_'+h],x[entry+'_fill']
    d = pd.DataFrame(dict(net=net,fill=fill,loss=net.le(-.07),base=base,original=x.open_fill,
                          base_loss=base.le(-.07))).groupby(x.date).mean()
    # 限价单可能买到开盘封板股。逐日把两组随机缩减到较小的成交数，不扩大任一组。
    size = d[['fill','original']].min(axis=1)
    a = size/d['fill'].replace(0,1)
    b = size/d.original.replace(0,1)
    d['matched'] = d.net*a-d.base*b
    d['loss_diff'] = d.loss*a-d.base_loss*b
    d['stress'] = d.net-COST*d['fill']
    return d


def first_board(x):
    all_first = x[x.setup.eq('first')]
    f = all_first.dropna(subset=METHODS).copy()
    scores, details = [],[]
    for h in EXITS:
        for method in ('open','skip','cap','dip'):
            d = matched(f,method,h)
            for label,g in [*periods(d),*d.groupby(f.groupby('date').mood.first())]:
                lo,hi = interval(g.matched)
                scores.append(dict(exit=h,entry=method,period=label,days=len(g),lo=lo,hi=hi,**g.mean().to_dict()))
    for name,mask in [('开盘涨停回落成交',f.blocked_open & f.cap_fill),
                      ('高开未封回落成交',~f.blocked_open & f.gap.ge(.05) & f.cap_fill),
                      ('高开开盘可成交但限价错过',f.gap.ge(.05) & f.open_fill & ~f.cap_fill),
                      *[(k,f.band.eq(k)) for k in f.band.unique()]]:
        g = f.loc[mask]
        for method in ENTRIES:
            traded = g.loc[g[method+'_fill'],method+'_rule']
            details.append(dict(group=name,entry=method,signals=len(g),fills=len(traded),days=g.date.nunique(),
                                net=traded.mean(),loss=traded.le(-.07).mean(),wins=traded.gt(0).sum(),
                                d2=g.loc[traded.index,method+'_d2'].mean(),d3=g.loc[traded.index,method+'_d3'].mean()))
    a = all_first.dropna(subset=['bid','bid_gap']).copy()
    a['strong'] = a.bid.ge(.03)
    a['high'] = a.bid_gap.ge(.05)
    bids = a.groupby(['auction','high','strong']).agg(n=('code','size'),bid=('bid','mean'),
            d2_n=('open_d2','count'),d2=('open_d2','mean'),d3_n=('open_d3','count'),d3=('open_d3','mean'))
    return pd.DataFrame(scores),pd.DataFrame(details),bids.reset_index()


def paired(rows, flag, controls, cols):
    keys = ['date',*controls]
    grouped = rows.assign(hit=flag).groupby([*keys,'hit'])[cols].mean()
    both = grouped.unstack('hit').reindex(columns=pd.MultiIndex.from_product([cols,[True,False]])).dropna()
    return both.groupby(level='date').mean()


def ladder(x):
    raw = x[x.setup.eq('ladder')].copy()
    peer = raw.peers.ge(1) & raw.spread.gt(0)
    early = raw.first_seal.lt('10:00').where(raw.first_seal.str.fullmatch(r'\d\d:\d\d',na=False))
    strong = (raw.seal_fund/raw.amount).ge(.1).where(raw.seal_fund.notna() & raw.amount.gt(0))
    flags = {'全市场最高板':(raw.top,[]), '同行最高板':(raw.leader.where(peer),['sector']),
             '同行最高板·同高度跨行业':(raw.leader.where(peer),['boards']),
             '同行另有至少两家涨停':(raw.peers.ge(2).where(raw.peers.notna()),['boards']),
             '一字板':(raw.one_word,['boards'])}
    features = {'早封':early,'封单强':strong,'早封且封单强':(early.eq(True)&strong.eq(True)).where(early.notna()&strong.notna()),
                '开板至多一次':raw.breaks.le(1).where(raw.breaks.notna()),
                '同题材至少五家':raw.breadth.ge(5).where(raw.breadth.notna()),
                '午后流入':raw.pm.gt(0).where(raw.pm.notna()),
                '上下午均流入':((raw.net>raw.pm)&(raw.pm>0)).where(raw.pm.notna()&raw.net.notna())}
    for name,flag in features.items():
        flags[name] = flag,['boards']
        flags[name+'·同行'] = flag,['boards','sector']
    out = []
    for scope,f in [('含现金',raw.dropna(subset=METHODS)),('仅开盘成交',raw[raw.open_fill].dropna(subset=METHODS))]:
        f = f.assign(loss=f.open_rule.le(-.07))
        for name,(flag,controls) in flags.items():
            group = paired(f,flag.reindex(f.index),controls,['open_fill','open_rule','open_d2','open_d3','loss'])
            for label,g in periods(group):
                a,b = (g.xs(v,axis=1,level=1) for v in (True,False))
                diff = a.open_rule-b.open_rule
                lo,hi = interval(diff)
                adj,_ = interval(diff,len(flags)*2)
                out.append(dict(group=name,scope=scope,period=label,days=len(g),coverage=int(flag.notna().sum()),
                                net=a.open_rule.mean(),other=b.open_rule.mean(),diff=diff.mean(),lo=lo,hi=hi,adj_lo=adj,
                                fill=a.open_fill.mean(),other_fill=b.open_fill.mean(),loss_diff=(a.loss-b.loss).mean(),
                                d2=(a.open_d2-b.open_d2).mean(),d3=(a.open_d3-b.open_d3).mean(),
                                stress=(diff-COST*(a.open_fill-b.open_fill)).mean(),
                                trimmed=diff.nsmallest(int(len(g)*.95)).mean()))
    return pd.DataFrame(out)


def environments(x):
    # 信号日已知的固定切分，缺资料不划入弱组。
    states = {'情绪':x.mood.replace('不明',np.nan)}
    for label,col,cut in [('上涨占比','advances',.5),('近五日','index5',0),('二十日线上','above20',0),
                          ('晋级率','promote',.25),('炸板率','broken',.3)]:
        states[label] = pd.Series(np.where(x[col]>=cut,'高','低'),index=x.index).where(x[col].notna())
    return states


def select(train):
    if len(train)<60:
        return 'cash'
    score = train[METHODS].mean()
    return score.idxmax() if score.max()>0 else 'cash'


def walk(d,states):
    # 年初锁定全年映射。所有方法的全部已知退出日均须早于验证年首个市场日。
    records = []
    for year in range(2022,2027):
        past = d[d.known_year<year]
        test = d[d.index.str[:4]==str(year)]
        fixed = select(past)
        forced = past[METHODS].mean().idxmax()
        for axis,labels in states.items():
            for label,g in test.groupby(labels.reindex(test.index).fillna('缺数')):
                train = past[labels.reindex(past.index).eq(label)]
                choice = select(train)
                active = train[METHODS].mean().idxmax() if len(train)>=60 else forced
                records.append(pd.DataFrame(dict(axis=axis,state=label,year=year,training=len(train),
                    choice=choice,fixed=fixed,net=g[choice],reference=g[fixed],base=g.open_rule,
                    active=active,forced=forced,active_net=g[active],forced_net=g[forced],
                    active_fill=g[active.split('_')[0]+'_fill'],forced_fill=g[forced.split('_')[0]+'_fill'],
                    fill=g[choice.split('_')[0]+'_fill'],ref_fill=g[fixed.split('_')[0]+'_fill'],
                    base_fill=g.open_fill),index=g.index))
    return pd.concat(records).rename_axis('date').reset_index()


def market(x,days):
    f = x.dropna(subset=METHODS).copy()
    # 现金也要等足三日；跌停、停牌和延持按实际退出日截断。
    f['known'] = pd.concat([f.market_day+3, f.end2.where(f.open_fill|f.cap_fill|f.dip_fill),
                           f.end3.where(f.open_fill|f.cap_fill|f.dip_fill),
                           *[f[e+'_end'] for e in ENTRIES]],axis=1).max(axis=1)
    paths,grid = [],[]
    for setup,batch in f.groupby('setup'):
        by = batch.groupby('date')
        d = by[METHODS+[e+'_fill' for e in ENTRIES]].mean()
        d['cash'] = d['cash_fill'] = 0.
        d['known_year'] = by.known.max().map(dict(enumerate(int(t[:4]) for t in days)))
        states = environments(by[['mood','advances','index5','above20','promote','broken']].first())
        paths.append(walk(d,states).assign(setup=setup))
        for axis,labels in states.items():
            for label,group in d.groupby(labels):
                for period,part in periods(group):
                    for method in METHODS:
                        gains = part[method]
                        fill = part[method.split('_')[0]+'_fill']
                        grid.append(dict(setup=setup,axis=axis,state=label,method=method,period=period,days=len(part),
                                         net=gains.mean(),fill=fill.mean(),stress=(gains-COST*fill).mean(),
                                         vs_open=(gains-part.open_rule).mean()))
    rows = pd.concat(paths,ignore_index=True).sort_values(['setup','axis','date'])
    rows['stress'] = rows.net-COST*rows['fill']
    rows['fixed_stress'] = rows.reference-COST*rows.ref_fill
    rows['delta'] = rows.net-rows.reference
    rows['stress_diff'] = rows.stress-rows.fixed_stress
    rows['forced_diff'] = rows.active_net-rows.forced_net
    rows['active_stress'] = rows.active_net-COST*rows.active_fill
    rows['forced_stress'] = rows.forced_net-COST*rows.forced_fill
    scores = []
    families = rows.groupby(['setup','axis'])
    for (setup,axis),g in families:
        for period,b in [('全期',g),*g.groupby('year')]:
            lo,hi = interval(b.delta)
            adj,_ = interval(b.stress_diff,len(families)*4)
            cash_lo,_ = interval(b.stress,len(families)*4)
            active_lo,_ = interval(b.active_stress-b.forced_stress,len(families)*4)
            active_cash,_ = interval(b.active_stress,len(families)*4)
            scores.append(dict(setup=setup,axis=axis,period=period,days=len(b),active=int(b.choice.ne('cash').sum()),
                net=b.net.mean(),fill=b['fill'].mean(),base=b.base.mean(),fixed=b.reference.mean(),diff=b.delta.mean(),
                lo=lo,hi=hi,stress=b.stress.mean(),fixed_stress=b.fixed_stress.mean(),adjusted=adj,cash_lo=cash_lo,
                trimmed=b.stress.nsmallest(int(len(b)*.95)).mean(),forced_net=b.forced_net.mean(),
                active_net=b.active_net.mean(),forced_diff=b.forced_diff.mean(),active_stress=b.active_stress.mean(),
                forced_stress=b.forced_stress.mean(),active_lo=active_lo,active_cash=active_cash))
    return pd.DataFrame(grid),rows,pd.DataFrame(scores)


def run(root=OUT):
    x = load(root)
    scores,details,bids = first_board(x)
    leaders = ladder(x)
    grid,rows,validation = market(x,pd.read_csv(root/INPUTS/'market.csv').date)
    for name,frame in [('首板',scores),('回落成交',details),('竞价',bids),('连板',leaders),('环境分组',grid),
                       ('逐年选择',rows),('样本外',validation)]:
        frame.to_csv(root/f'{name}.csv',index=False,encoding='utf-8-sig',float_format='%.10g')
    first = scores[(scores.period=='全期') & (scores.exit=='rule')].set_index('entry')
    l = leaders[(leaders.period=='全期') & (leaders.scope=='含现金')].set_index('group')
    traded = leaders[(leaders.group=='同行最高板') & (leaders.scope=='仅开盘成交')].set_index('period')
    annual = validation[validation.period=='全期']
    pull = annual[(annual.setup=='pullback') & (annual.axis=='上涨占比')].iloc[0]
    a = x[x.bid.notna() & x.setup.eq('first')]
    comparisons = []
    for label,hit,control in [('金额占比 ≥3%',a.bid.ge(.03),None),('高开 ≥5%',a.bid_gap.ge(.05),None),
                              ('金额占比 ≥3% · 同高开档',a.bid.ge(.03),a.bid_gap.ge(.05)),
                              ('高开 ≥5% · 同金额档',a.bid_gap.ge(.05),a.bid.ge(.03))]:
        mature = a.dropna(subset=['open_d2']).copy()
        if control is not None:
            mature['band'] = control.loc[mature.index]
        pair = paired(mature,hit.loc[mature.index],['band'] if control is not None else [],['open_d2'])
        for stamp,r in pair.iterrows():
            yes,no = r['open_d2',True],r['open_d2',False]
            comparisons.append(dict(date=stamp,group=label,net=yes,other=no,diff=yes-no))
    contrasts = pd.DataFrame(comparisons,columns=['date','group','net','other','diff'])
    contrasts.to_csv(root/'竞价配对.csv',index=False,encoding='utf-8-sig',float_format='%.10g')
    first_n = x[x.setup=='first'].dropna(subset=METHODS)
    common = x.dropna(subset=METHODS)
    headline = dict(end=END,days=int(first.loc['open','days']),open=first.loc['open','net'],cap=first.loc['cap','net'],
                    bids=a.auction.nunique(),leader_days=int(traded.loc[PERIODS[-1],'days']),
                    leader=traded.loc[PERIODS[-1],'diff'],net=pull.net,stress=pull.stress,
                    groups=len(annual),passed=int(annual.stress.gt(0).sum()))
    report = [f'# 三项短线研究 · 截至 {END}', '',
        '**首板高开过滤不能直接用限价单实现；最高板未显示稳定优势；按环境切换也没有经得住双倍成本的正收益。**', '',
        f'2019-02-19 起，扩样主板四榜共 {len(x):,} 股次，逐日剔除已知 ST 和身份未知，上市满 30 个交易日。'
        f'九种进出结果都齐的 {len(common):,} 股次进入主比较（其中首板 {len(first_n):,}）；'
        f'排除次日缺行情 {sum(~x.next & x.age.gt(0))} 股次，其他未成熟、缺价或未结算 {len(x)-len(common)-sum(~x.next & x.age.gt(0))} 股次。', '',
        '每个信号日先在榜内等额分配，明确未成交留现金，不补仓；再按日等权。数字是每批候选净收益，持仓有重叠，不是账户日收益或年化。'
        '基准费用每笔往返 0.30%，加倍 0.60%，只扣成交。未模拟整手、最低佣金、排队深度和逐笔滑点。', '',
        '## 1. 首板：高开回落会重新成交', '',
        f'{headline["days"]} 个信号日。原卖法为买入次日起触及 −7% 止损、涨停延持、最多 10 天。开盘涨停买不到，收盘封跌停顺延；日线推算的止损价不保证能成交。', '',
        '| 次日方式 | 成交占比 | 原卖法 | 双费 | 净亏至少 7% | 同成交量差值（百分点） | 第 2 天 | 第 3 天 |',
        '|---|---:|---:|---:|---:|---:|---:|---:|']
    for k,label in [('open','开盘'),('skip','事后跳过 ≥5%'),('cap','提前限价 <5%'),('dip','回落 3%')]:
        t = first.loc[k]
        fixed = scores[(scores.period=='全期') & (scores.entry==k)].set_index('exit')
        report.append(f'| {label} | {t["fill"]:.1%} | {t.net:+.3%} | {t.stress:+.3%} | {t.loss:.1%} | {t.matched*100:+.3f} | {fixed.loc["d2","net"]:+.3%} | {fixed.loc["d3","net"]:+.3%} |')
    report += ['', '限价按次日除权参考价的 105% 以下最高整分；低吸按 97% 四舍五入。开盘低于挂价用开盘价，否则最低价须穿过挂价 0.3%（整分取整）。'
               '开盘涨停后回落仍可成交。同成交量差值按当天两组中较少的成交数，随机等比例缩减较大组，比较精确期望。第 2、3 天从信号日后起算，固定收盘退出，不加止损。', '',
               '| 逐笔拆解 | 股次 | 平均净收益 | 净亏至少 7% |','|---|---:|---:|---:|']
    for i in (1,4,6):
        g = details.iloc[i]
        report.append(f'| {g.group}（{"开盘" if g.entry=="open" else "限价"}） | {g.fills:,} | {g.net:+.2%} | {g.loss:.1%} |')
    report += ['', '相对同成交量开盘组，按 2019–21、2022–23、2024–26 分段，单位为百分点：', '']
    for k,label in [('skip','事后跳过'),('cap','提前限价'),('dip','回落 3%')]:
        g = scores[(scores.exit=='rule') & (scores.entry==k)].set_index('period')
        report.append(f'- {label}：'+ ' / '.join(f'{n*100:+.3f}' for n in g.loc[list(PERIODS),'matched'])+
                      f'；全期差值区间 [{first.loc[k,"lo"]*100:+.3f}, {first.loc[k,"hi"]*100:+.3f}]。')
    report += ['',f'真实竞价 {a.auction.nunique()} 天、{len(a)} 条，核对隔日原始价量、开盘价及昨日金额。第 2 天已知结果 {a.open_d2.count()} 条，'
               f'其中高开 ≥5% 且竞价金额占比不足 3% 的有 {int((a.open_d2.notna() & a.bid_gap.ge(.05) & a.bid.lt(.03)).sum())} 条。'
               '两种条件有重叠，同档比较只保留当天两边都有样本的档位。仅描述，不能看到竞价后再假设按开盘价成交。', '',
               '| 竞价条件 | 配对日 | 第 2 天相差（百分点） |','|---|---:|---:|']
    for label,g in contrasts.groupby('group',sort=False):
        report.append(f'| {label} | {len(g)} | {g["diff"].mean()*100:+.2f} |')
    report += ['',
               '## 2. 连板：同行最高与其余连板', '',
               '最高含并列，比较对象不重叠。行业用当时可见的历史行业截面，缺行业或没有同业对照不计入同行配对。同行最高在每个行业内比较，再按日等权；同高度比较只能跨行业。'
               '早封指 10:00 前，强封单指占当日成交额至少 10%；封板、概念和资金先按日、按板数配对，另列同行结果。开板次数空白不算零。', '',
               '| 条件 | 配对日 | 符合 | 其余 | 差值与 95% 区间（百分点） | 双费差值 |','|---|---:|---:|---:|---:|---:|']
    for name,t in l.iterrows():
        ci = f'[{t.lo*100:+.2f}, {t.hi*100:+.2f}]' if pd.notna(t.lo) else '样本少'
        report.append(f'| {name} | {t.days} | {t.net:+.2%} | {t.other:+.2%} | {t["diff"]*100:+.2f} {ci} | {t.stress*100:+.2f} |')
    report += ['', f'仅看开盘可成交组，同行最高全期相差 {traded.loc["全期","diff"]*100:+.2f} 个百分点，2024 年以来 {headline["leader_days"]} 日相差 {headline["leader"]*100:+.2f} 个百分点。'
               f'资金采用 FTShare 11:30 和 15:30 同源差额，只有 {x.pm.dropna().index.size} 股次、{x.loc[x.pm.notna(),"date"].nunique()} 天，连板 {l.loc["午后流入","coverage"]} 股次。封板档从 2025-11-21 起。', '',
               '## 3. 市场环境：每年只读之前已结算的结果', '',
               '2019–21 起步，2022 至 2026 逐年向前。每榜在开盘、提前限价、回落 3% 与原卖法、第 2、3 天退出组成的九种方式中选历史日均最高者。'
               '按信号日收盘情绪、上涨占比 50%、等权指数五日涨幅 0、相对二十日均线 0、晋级率 25%、炸板率 30% 分别切分（等于算高）。'
               '每年初锁定，训练只用跨九种方式均已结束的日期；不足 60 日或最高净均不为正则留现金。对照不分环境，采用同样门槛。另跑必须选择一种方式的对照，样本不足沿用不分环境的方式。双费沿用原选择。', '',
               f'{len(annual)} 组中 {annual.active.gt(0).sum()} 组曾选择交易，其余全程现金。正常成本 {annual.net.gt(0).sum()} 组为正，双费 {headline["passed"]} 组为正。强制选择时，{annual.forced_diff.gt(0).sum()} 组好于不分环境，{annual.active_net.gt(0).sum()} 组净收益为正。', '',
               f'回调榜按上涨占比分组：{pull.days} 个信号日中 {pull.active} 日选择交易，含现金净均 {pull.net:+.3%}，费用加倍 {pull.stress:+.3%}。'
               f'双费再去掉表现最好的 5% 日期后为 {pull.trimmed:+.3%}。相对不分环境的正常费用差值，95% 区间为 [{pull.lo*100:+.3f}, {pull.hi*100:+.3f}] 个百分点。逐年结果如下。', '',
               '| 年份 | 信号日 | 选择交易日 | 含现金净均 | 双费 |','|---|---:|---:|---:|---:|']
    for t in validation[(validation.setup=='pullback') & (validation.axis=='上涨占比') & (validation.period!='全期')].itertuples():
        report.append(f'| {t.period} | {t.days} | {t.active} | {t.net:+.3%} | {t.stress:+.3%} |')
    report += ['', '## 复算与证据边界', '',
               '区间为按日 Newey–West（滞后 10 日）近似 95% 区间，不足 30 日或无波动不报区间。连板表 adj_lo 另校正条件数与两种成交口径；样本外表按 24 组 × 两种现金约束 × 两个基准作 Bonferroni 校正。'
               'trimmed 去掉表现最好的 5% 日期。历史逐年前推仍受规则选择、行情覆盖和退市缺尾影响，不能替代登记后的独立验证。', '',
               f'固定输入 {INPUTS}/，运行 `python -X utf8 -m ashare.p0_study` 重算。首板、连板、环境分组、样本外及逐年选择按日等权；回落成交按股次，竞价按交易日和高开、金额分档。CSV 收益为小数，空值为无结果。']
    (root/'报告.md').write_text('\n'.join(report)+'\n',encoding='utf8')
    (root/'summary.json').write_text(json.dumps(headline,allow_nan=False,indent=2),encoding='utf8')


if __name__=='__main__':
    run()
