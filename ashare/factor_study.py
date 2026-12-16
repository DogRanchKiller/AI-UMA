"""离线逐月评估因子。python -m ashare.factor_study --rebuild"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import factor_panel as panel
from .factor_panel import FACTORS, ROOT


FEE = .003
STAGES = [('早段','2019','2023'), ('中段','2023','2025'), ('近段','2025','2027')]


def correlations(x, y):
    """各列与共同目标的相关性。常量序列没有相关系数。"""
    a = x - x.mean(axis=0)
    b = y - y.mean()
    denom = np.sqrt((a*a).sum(axis=0) * (b @ b))
    return (b @ a) / np.where(denom > 1e-10, denom, np.nan)


def neutral_ic(frame, factors):
    known = frame.dropna(subset=['sector','size', 'net', *factors])
    if len(known) < 30:
        return np.full(len(factors), np.nan)
    # 行业固定效应先组内去均值，再投影掉流通规模对数，目标也做同一处理。
    ranks = known[[*factors, 'net']].rank(pct=True)
    ranks['log_size'] = np.log(-known['size'])
    residual = (ranks - ranks.groupby(known.sector).transform('mean')).to_numpy()
    z = residual[:, -1]
    r = residual[:, :-1]
    if z @ z > 1e-10:
        r = r - np.outer(z, (z @ r) / (z @ z))
    return correlations(r[:, :-1], r[:, -1])


def evaluate(frame, factors, horizon):
    rows, ties = [], []
    last = {}
    for day, group in frame.groupby('date', sort=True):
        group = group.set_index('code')
        base = group.assign(net=group.gross - group.filled * FEE)
        ranks = base[factors].rank(pct=True)
        ties.append(ranks.corr())
        for key in factors:
            valid = ranks[key].notna()
            if valid.sum() < 30:
                continue
            sample = base.loc[valid]
            signal = ranks.loc[valid, key]
            # 同值同组，避免按代码拆开。顶底组为空则不报告该截面。
            level = np.ceil(signal * 5).clip(1, 5).astype(int)
            if level.min() != 1 or level.max() != 5:
                continue
            means = sample.net.groupby(level).mean().reindex(range(1,6))
            top = sample[level == 5]
            old = last.get(key)
            turnover = np.nan if old is None else 1 - len(old.intersection(top.index))/len(top)
            last[key] = set(top.index)
            net = sample.net
            ic = correlations(signal.to_numpy()[:,None], net.rank().to_numpy())[0]
            stress = net - sample.filled * FEE
            rows.append(dict(date=day, exit=sample.exit.iloc[0], factor=key, horizon=horizon,
                             n=len(sample), coverage=len(sample)/len(base), top_n=len(top), ic=ic,
                             neutral_ic=neutral_ic(sample, [key])[0], turnover=turnover,
                             fill=top.filled.mean(), marked=top.marked.sum(), retired=top.retired.sum(),
                             pool=net.mean(), excess=means[5]-net.mean(), spread=means[5]-means[1],
                             stress=stress[level == 5].mean(), stress_excess=stress[level == 5].mean()-stress.mean(),
                             **{f'q{i}': means[i] for i in means.index}))
    return pd.DataFrame(rows), pd.concat(ties).groupby(level=0).mean().reindex(factors)


def summarize(months):
    rows = []
    for (h, name), data in months.groupby(['horizon','factor']):
        for stage, start, stop in [('全期','2019','2027'), *STAGES]:
            g = data[(data.date >= start) & (data.exit < stop)]
            if g.empty:
                continue
            values = g.select_dtypes('number').mean().to_dict()
            values.pop('horizon')
            rows.append(dict(horizon=h, factor=name, stage=stage, months=len(g),
                             wins=int(g.excess.gt(0).sum()), neutral_months=g.neutral_ic.count(),
                             icir=g.ic.mean()/g.ic.std() if g.ic.std()>0 else np.nan, **values))
    return pd.DataFrame(rows)


def simultaneous(months):
    """同轮所有因子共用连续三个月的区块，保留因子之间的相关性。"""
    table = months.pivot(index='date', columns='factor', values='excess').dropna()
    x = table.to_numpy()
    n = len(table)
    if n < 12:
        return pd.DataFrame()
    gen = np.random.default_rng(20261211)
    starts = gen.integers(0, n, (10000, (n+2)//3))
    ix = ((starts[:,:,None] + np.arange(3)) % n).reshape(10000, -1)[:,:n]
    means = np.stack([x[part].mean(axis=1) for part in np.array_split(ix, 50)])
    means = means.reshape(10000,-1)
    delta = np.abs(means - x.mean(axis=0)).max(axis=1)
    margin = np.quantile(delta,.95)
    return pd.DataFrame(dict(factor=table.columns, paired=n, low=x.mean(axis=0)-margin, high=x.mean(axis=0)+margin))


def write_report(summary, corr, factors, note):
    lines = ['# 主板因子分组检验', '', note, '',
             '月末从低到高分五组。表中净均指最高组每轮平均净收益，超额是最高组减去同日有该因子数据的全部股票。高低差只描述排序效果。每月等权，未做跨月复利。', '',
             'Rank IC 是当月因子与净收益的秩相关，正值表示排名靠前的股票后来收益通常较高。调整后对两组排名同时扣除历史行业和估算流通市值对数的影响。换手列为最高组中上次未入组的比例。', '',
             '同一持有期用共同月份做 10,000 次三个月循环区块重抽，每次取全因子均值偏差绝对值的最大值，以其 95% 分位给出同时区间。该区间只衡量这组因子内的历史敏感性，未涵盖其他试法。']
    for h, part in summary.groupby('horizon'):
        full = part[part.stage=='全期'].sort_values('excess', ascending=False)
        lines += ['', f'## 持有 {h} 个交易日', '',
                  '|因子|月份|Rank IC|调整后|净均|超额（百分点）|同时区间（百分点）|双费净均|换手|',
                  '|---|---:|---:|---:|---:|---:|---:|---:|---:|']
        for r in full.itertuples():
            neutral = f'{r.neutral_ic:+.3f}' if pd.notna(r.neutral_ic) else '—'
            interval = f'{100*r.low:+.2f} 至 {100*r.high:+.2f}' if pd.notna(r.low) else '—'
            lines.append(f'|{factors[r.factor][0]}|{r.months}|{r.ic:+.3f}|{neutral}|{r.q5:+.2%}|{100*r.excess:+.2f}|{interval}|{r.stress:+.2%}|{r.turnover:.0%}|')
        lines += ['', '超额分段以信号和结算都在该段为准，跨界月份只计入全期。各阶段均为已看过的历史。', '',
                  '|因子|2019–22|2023–24|2025 至截止日|领先月数|', '|---|---:|---:|---:|---:|']
        for r in full.itertuples():
            v = part[part.factor==r.factor].set_index('stage').excess
            cols = [f'{v[k]*100:+.2f}' if k in v else '—' for k,_,_ in STAGES]
            lines.append(f"|{factors[r.factor][0]}|{'|'.join(cols)}|{r.wins}/{r.months}|")
    high = [(factors[a][0], factors[b][0], corr.at[a,b]) for i,a in enumerate(corr.columns) for b in corr.columns[:i]
            if abs(corr.at[a,b]) >= .7]
    lines += ['', '## 信息重复程度', '', '下列因子同月排名相关系数的时间均值绝对值达到 0.70。', '']
    lines += [f'- {a} 与 {b} 为 {v:+.3f}' for a,b,v in high] or ['本组没有达到阈值的组合。']
    lines += ['', '## 因子字典', '', '|字段|因子|方向和算法|', '|---|---|---|']
    lines += [f'|`{k}`|{name}|{desc}|' for k,(name,desc) in factors.items()]
    return '\n'.join(lines)+'\n'


def run(signals, factors, folder, note):
    folder.mkdir(parents=True, exist_ok=True)
    monthly, intervals = [], []
    for h in (5,20):
        outcomes = pd.read_parquet(ROOT/'panel'/f'outcomes{h}.parquet')
        joined = signals.join(outcomes, how='inner', validate='1:1').reset_index()
        data, corr = evaluate(joined, list(factors), h)
        monthly.append(data)
        intervals.append(simultaneous(data).assign(horizon=h, stage='全期'))
    months = pd.concat(monthly, ignore_index=True)
    summary = summarize(months).merge(pd.concat(intervals), on=['factor','horizon','stage'], how='left')
    for name, frame in [('monthly', months), ('summary', summary), ('correlations', corr.rename_axis('factor').reset_index())]:
        frame.to_csv(folder/f'{name}.csv', encoding='utf-8-sig', index=False, float_format='%.10g')
    (folder/'报告.md').write_text(write_report(summary, corr, factors, note),encoding='utf8')
    return summary


def main(rebuild=False):
    if rebuild:
        panel.generate()
    source = ROOT/'panel'
    signals = pd.read_parquet(source/'signals.parquet')
    note = (f'数据截至 {panel.END}。GitHub BaoStock 不复权日线从 2018 年预热。2019 年起 {signals.index.get_level_values(0).nunique()} 个月末，'
            f'共 {len(signals):,} 个合格股票月，{signals.sector.notna().mean():.1%} 有可用的历史行业。'
            '主板、上市至少 365 天、连续 121 个市场日有成交、近 60 日均额至少 5,000 万、当日非 ST。行业使用本机存档日之后至多一年内的截面。'
            '信号次日开盘买，停牌、涨停或 ST 留现金。持有期结束开盘估值，跌停或停牌时改用当日或最近收盘估值，摘牌按零。'
            '成交按固定往返 0.30% 计，双费 0.60%。允许碎股，估值未必可变现，部分 20 日窗口有重叠。'
            '最后一个月尚未走满的期限不参与统计。逐月文件保留受限估值、摘牌和各组收益，summary.csv 的 icir 为月度均值除样本标准差。')
    result = run(signals, FACTORS, ROOT/'market', note)
    files = [Path(__file__), Path(panel.__file__), *sorted(source.glob('*.parquet'))]
    hashes = {}
    for file in files:
        with file.open('rb') as f:
            hashes[file.name] = hashlib.file_digest(f,'sha256').hexdigest()
    (ROOT/'market'/'manifest.json').write_text(json.dumps(dict(cutoff=panel.END, source=panel.RELEASE_SHA256,
        hashes=hashes, fee=FEE, factors=FACTORS),ensure_ascii=False,indent=2), encoding='utf8')
    print(len(result), ROOT/'market'/'报告.md')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--rebuild', action='store_true')
    main(parser.parse_args().rebuild)
