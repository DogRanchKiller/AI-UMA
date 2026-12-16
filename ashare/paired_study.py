"""同日拆分最高板、其余连板及退出结果；存档资金按来源单独配对。"""
import numpy as np
import pandas as pd

from . import checkup, factor_data, factors, paper, paths, patterns, regime
from .factor_panel import END, ROOT


OUT = ROOT / 'paired'
EXITS = {'d2':'第 2 天', 'd3':'第 3 天', 'rule':'原规则'}
NAMES = {'top':'最高板', 'other':'其余连板', 'first':'首板', 'pullback':'回调', 'breakout':'突破', 'all':'随机样本'}
FLOW = ('reverse','strong','pm','both','streak','early_pm','early_steady','flow_turn')


def split(trades):
    keys = ['date','code']
    if trades.duplicated([*keys,'list']).any():
        raise ValueError('同日同榜重复')
    top = trades.loc[trades['list']=='top', keys]
    x = trades[trades['list']!='top'].copy()
    ladder = x['list']=='ladder'
    index = pd.MultiIndex.from_frame(x[keys])
    hit = ladder & index.isin(pd.MultiIndex.from_frame(top))
    if hit.sum() != len(top):
        raise ValueError('最高板未包含在连板内')
    x.loc[ladder,'list'] = 'other'
    x.loc[hit,'list'] = 'top'
    return x


def sample(x):
    # 只把明确开盘封板的未成交记现金；不同退出方式必须用同一组已结算交易。
    blocked = x.buy.eq(0) & x.exit.isin(['开盘涨停，买不进','一字/开盘涨停，买不进'])
    filled = x.buy.eq(1) & np.isfinite(x[list(EXITS)]).all(axis=1)
    out = x.loc[filled | blocked].copy()
    out.loc[blocked,list(EXITS)] = 0.
    out['filled'] = filled.loc[out.index].astype(int)
    out['loss7'] = out.rule.le(-.07)
    return out


def compare(x):
    out, pairs = [], []
    for label, batch in [('含封板现金',x), ('仅成交',x[x.filled==1])]:
        daily = batch.groupby(['date','list'])[[*EXITS,'filled','loss7']].mean()
        for key, rows in daily.groupby(level='list'):
            g = rows.droplevel('list')
            out.append(dict(scope=label,group=key,days=len(g),**g.mean().to_dict(),
                            stress=g.rule.mean()-patterns.COST*g.filled.mean()))
        for k in EXITS:
            same = daily[k].unstack().reindex(columns=['top','other']).dropna()
            diff = same.top-same.other
            _, se, _ = paper._newey_west(diff.tolist(),10)
            fill = daily.filled.unstack().loc[same.index,['top','other']]
            pairs.append(dict(scope=label,method=k,days=len(diff),top=same.top.mean(),other=same.other.mean(),
                              diff=diff.mean(),se=se,trimmed=diff.nsmallest(int(len(diff)*.95)).mean(),
                              top2=(same.top-patterns.COST*fill.top).mean(),
                              other2=(same.other-patterns.COST*fill.other).mean()))
    return pd.DataFrame(out),pd.DataFrame(pairs)


def filter_check(rows):
    # 被筛掉的仓位保留现金，不把这些钱重新分给其他票，筛空的日期也保留。
    x = rows[rows.gap.notna() & rows['list'].ne('all')].copy()
    skip = x.gap.ge(.05)
    x['avoided'] = skip & x.filled.eq(1)
    x['after'] = x.rule.mask(skip,0.)
    x['double'] = (x.rule-x.filled*patterns.COST).mask(skip,0.)
    x['loss_after'] = x.after.le(-.07)
    daily = x.groupby(['date','list'])[['rule','after','double','loss7','loss_after','avoided','filled']].mean()
    # 同日同榜随机少做等量已成交交易的精确期望，排除仅因缩小仓位带来的改善。
    keep = 1-daily.avoided/daily.filled.replace(0,np.nan).fillna(1.)
    daily['matched'] = daily.rule*keep
    daily['matched_loss'] = daily.loss7*keep
    result = []
    for key,group in daily.groupby(level='list'):
        delta = group.after-group.rule
        _,se,_ = paper._newey_west(delta.tolist(),10)
        relative = group.after-group.matched
        _,matched_se,_ = paper._newey_west(relative.tolist(),10)
        result.append(dict(group=key,days=len(group),changed=int(group.avoided.gt(0).sum()),
                           diff=delta.mean(),se=se,relative=relative.mean(),matched_se=matched_se,**group.mean().to_dict()))
    return pd.DataFrame(result)


def archived():
    days, raw, errors = factor_data.archive()
    if errors or days[-1] != END:
        raise ValueError(errors or '存档截止日不符，请用截止日快照复算')
    x = factor_data.settled(factors.flags(raw),pd.read_csv(paths.TRACK))
    return x,days


def coverage(x,days):
    rows = []
    for key in (*FLOW,'early','steady','few','early_seal','theme_few','dry_shallow','surge_trend'):
        eligible = x[x['list'].isin(factors.definitions()[key]['lists'])]
        sources = ('东财','新浪') if key in FLOW else ('名单',)
        for src in (('东财',) if key=='streak' else sources):
            group = eligible if src=='名单' else eligible[eligible.flow_source==src]
            known = group[group[key].isin([1,0])]
            for n in (2,3):
                k = f'd{n}'
                mature = known[known.date.isin(days[:-n])]
                cash = mature.buy.eq(0) & mature.exit.isin(['开盘涨停，买不进','一字/开盘涨停，买不进'])
                gains = mature[k].where(mature.buy.eq(1)).mask(cash,0.)
                daily = gains.groupby([mature.date,mature['list'],mature[key]]).mean().unstack(key)
                paired = daily.reindex(columns=[1,0]).dropna().groupby(level='date').mean()
                rows.append(dict(key=key,source=src,horizon=n,total=len(group),observed=group[key].count(),
                                 known=len(known),pending=len(known)-len(mature),unknown=gains.isna().sum(),
                                 blocked=cash.sum(),days=len(paired),hit=paired[1].mean(),control=paired[0].mean()))
    return pd.DataFrame(rows)


def render(summary,pairs,signals,counts,filters):
    main = pairs[(pairs.period=='全期') & (pairs.scope=='含封板现金') & (pairs.method=='rule')].iloc[0]
    lines = ['# 短线同榜对照', '',
             f'2019 年至 {END}，按原规则退出、开盘封板留现金，同日可比 {main.days} 天。最高板净均 **{main.top:+.2%}**，其余连板 **{main.other:+.2%}**，相差 {main["diff"]*100:+.2f} 个百分点。', '',
             '## 最高板与其余连板', '',
             '|范围|退出|配对日|最高板|其余|差值（百分点）|差值近似 95% 区间|去掉最好 5% 日期后差值|双费最高板|双费其余|',
             '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for r in pairs[pairs.period=='全期'].itertuples():
        d,err = r.diff*100,1.96*r.se*100
        lines.append(f'|{r.scope}|{EXITS[r.method]}|{r.days}|{r.top:+.2%}|{r.other:+.2%}|{d:+.2f}|{d-err:+.2f} 至 {d+err:+.2f}|{r.trimmed*100:+.2f}|{r.top2:+.2%}|{r.other2:+.2%}|')
    lines += ['', '只在当天两边都有可计结果时比较。最高板含并列，从连板对照中完整移除。差值按日期等权，区间用 10 阶 Newey–West 估算，未修正多重比较。', '',
              '## 跳过大幅高开，能否减少大亏', '',
              '按体检原分档，次日开盘相对信号日收盘高开至少 5% 的份额留现金，其余按原规则。对比同一批信号，开盘封板本来就不成交。大亏指单笔净亏至少 7%，分母含现金。', '',
              '|组别|改变成交的天数 / 总天数|原净均|过滤后|双费过滤后|比随机少做等量交易（百分点）|原大亏占比|随机少做|过滤后占比|',
              '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
    for r in filters[filters.period=='全期'].itertuples():
        lines.append(f'|{NAMES[r.group]}|{r.changed} / {r.days}|{r.rule:+.2%}|{r.after:+.2%}|{r.double:+.2%}|{r.relative*100:+.3f}|{r.loss7:.1%}|{r.matched_loss:.1%}|{r.loss_after:.1%}|')
    lines += ['', '随机少做取每天同榜内随机略去相同数量已成交交易的期望值。全空或只有一笔的日子，过滤相对随机没有优势。开盘结果在盘后未知，看到价格后未必能按同一价成交。', '',
              '## 同一批成交，退出方式和市场环境', '',
              '|盘面或区间|组别|有成交的天数|第 2 天|第 3 天|原规则|双费原规则|原规则净亏 ≥7% 占比|','|---|---|---:|---:|---:|---:|---:|---:|']
    for r in summary[summary.scope=='仅成交'].itertuples():
        lines.append(f'|{r.period}|{NAMES[r.group]}|{r.days}|{r.d2:+.2%}|{r.d3:+.2%}|{r.rule:+.2%}|{r.stress:+.2%}|{r.loss7:.1%}|')
    lines += ['', '各组独立按日等权，跨组日期可能不同。随机样本为体检抽样。收盘情绪沿用昨日涨停表现与炸板率，按日线重建。', '',
              '## 名单存档：同日同榜、同源资金', '',
              '|条件|来源|可分组 / 有记录 / 适用|第 2 天配对日|符合|对照|第 3 天配对日|符合|对照|','|---|---|---:|---:|---:|---:|---:|---:|---:|']
    for (key,src),g in signals.groupby(['key','source'],sort=False):
        a,b = g.itertuples()
        def pct(v):
            return '—' if pd.isna(v) else f'{v:+.2%}'
        lines.append(f'|{factors.definitions()[key]["name"]}|{src}|{a.known} / {a.observed} / {a.total}|{a.days}|{pct(a.hit)}|{pct(a.control)}|{b.days}|{pct(b.hit)}|{pct(b.control)}|')
    lines += ['', f'存档含补建，最多 {signals.days.max()} 个配对日，项目观察门槛 {factors.MIN_DAYS} 天。按来源仅计来源已知行；下午反向只比较一正一负。先同榜配对，再按榜和日期等权。', '',
              '## 口径和缺数', '',
              f'体检四榜及随机样本，去掉重复最高板标签后 {counts[0]:,} 条；三种退出均已结算 {counts[1]:,} 条，封板未成交 {counts[2]:,} 条，停牌或缺价 {counts[3]:,} 条，其他待结算或未满 3 天 {counts[4]:,} 条。', '',
              '信号次日开盘尝试成交，每笔扣 0.30%，双费扣 0.60%。原规则含 −7% 止损、涨停延持，跌停顺延；收盘确认后按同一收盘价成交偏理想。未知不计零。历史库存在退市覆盖和身份缺失，非扩样回调库。单笔统计，不是资金账户收益。', '',
              '[分期及盘面](summary.csv) · [最高板分期](pairs.csv) · [大幅高开分期](filters.csv) · [存档缺数和配对](signals.csv)']
    return '\n'.join(lines)+'\n'


def main():
    # 体检和日账会滚动更新；固定本次研究的输入，避免日后按信号日期截取却混入未来结算。
    frozen = OUT/'inputs'
    if not frozen.exists():
        raw = pd.read_csv(paths.DATA/'checkup_trades.csv.gz')
        flags,days = archived()
        states = regime.day_states(checkup.load()).apply(regime._mood,axis=1)
        if states.index.max()!=END or raw.date.max()!=END:
            raise ValueError('体检或日线截止日不符')
        frozen.mkdir(parents=True)
        raw.to_parquet(frozen/'trades.parquet',index=False)
        flags.to_parquet(frozen/'flags.parquet',index=False)
        states.rename('mood').to_frame().assign(archive=states.index.isin(days)).to_csv(frozen/'days.csv')
    raw = pd.read_parquet(frozen/'trades.parquet')
    states = pd.read_csv(frozen/'days.csv',index_col='date')
    if raw.date.max()!=END or patterns.COST!=.003:
        raise ValueError('请用原截止日和成本的体检快照复算')
    x = split(raw)
    picked = sample(x[x.date.isin(states.index[:-3])])
    filled = int(picked.filled.sum())
    absent = int((x.exit.eq('次日停牌，买不进') & x.date.isin(states.index[:-3])).sum())
    counts = len(x),filled,len(picked)-filled,absent,len(x)-len(picked)-absent
    signals = coverage(pd.read_parquet(frozen/'flags.parquet'),states.index[states.archive].tolist())
    mood = picked.date.map(states.mood)
    if mood.isna().any():
        raise ValueError('信号日缺盘面')
    periods = {'全期':picked,'2019–21':picked[picked.year<=2021], '2022–23':picked[picked.year.between(2022,2023)],
               '2024–26':picked[picked.year>=2024], **{k:picked[mood==k] for k in factors.MOODS if (mood==k).any()}}
    summaries, pairs, filters = [], [], []
    for name,rows in periods.items():
        s,p = compare(rows)
        summaries.append(s.assign(period=name))
        pairs.append(p.assign(period=name))
        filters.append(filter_check(rows).assign(period=name))
    summary, pairs, filters = pd.concat(summaries),pd.concat(pairs),pd.concat(filters)
    OUT.mkdir(exist_ok=True,parents=True)
    for name,frame in [('summary',summary),('pairs',pairs),('signals',signals),('filters',filters)]:
        frame.to_csv(OUT/f'{name}.csv',index=False,encoding='utf-8-sig')
    (OUT/'报告.md').write_text(render(summary,pairs,signals,counts,filters),encoding='utf-8')
    print(OUT,counts,signals.days.max())


if __name__=='__main__':
    main()
