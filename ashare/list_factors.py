"""同日同榜内部按连续因子分三组，复用原存档的成交与结算。"""
import numpy as np
import pandas as pd

from . import factor_data, paths, patterns
from .factor_panel import END, ROOT


ITEMS = {'flow':'主力净额占比','pm':'下午净额占比','seal':'封单占比','turnover':'换手率',
         'vol_x':'相对前五日均量','amount':'成交额'}


def compare(days, x):
    rows = []
    age = {day: len(days)-1-i for i, day in enumerate(days)}
    for (day, name), batch in x.groupby(['date','list']):
        for key in ITEMS:
            if (key=='seal' and name not in factor_data.LIMIT) or (key=='vol_x' and name in factor_data.LIMIT):
                continue
            score = batch[key].dropna()
            source = batch.flow_source.iloc[0] if key in ('flow','pm') else '名单'
            # 先确定分组，再看哪些成员可以买入、哪些已经结算。
            level = np.ceil(score.rank(pct=True)*3).astype(int)
            for h in (2,3):
                record = dict(date=day, setup=name, source=source, factor=key, horizon=h,
                              total=len(batch), known=len(score), mature=age[day]>=h, grouped=level.nunique()==3)
                rows.append(record)
                if not record['mature'] or not record['grouped']:
                    continue
                g = batch.loc[score.index]
                cash = g.buy.eq(0) & g.exit.astype('string').str.contains('涨停',na=False)
                trades = g[f'd{h}'].where(g.buy.eq(1))
                net = trades.mask(cash,0.)
                record.update(filled=trades.count(), cash=int(cash.sum()), missing=int(net.isna().sum()))
                grouped = net.groupby(level).mean().reindex([1,2,3])
                if grouped.isna().any():
                    continue
                realized = trades.groupby(level).mean()
                valid = net.notna()
                ic = score[valid].rank().corr(net[valid].rank()) if net.nunique()>1 else np.nan
                record.update(low=grouped[1], mid=grouped[2], high=grouped[3], spread=grouped[3]-grouped[1],
                              traded_spread=realized.get(3,np.nan)-realized.get(1,np.nan), ic=ic)
    return pd.DataFrame(rows)


def main():
    days, x, errors = factor_data.archive()
    days = [d for d in days if d<=END]
    x = factor_data.settled(x[x.date.isin(days)], pd.read_csv(paths.TRACK))
    amount = x.amount.where(x.amount>0)
    x['flow'], x['pm'] = x.net_main/amount, x.net_pm/amount
    x['seal'] = x.seal_fund.where(x.seal_fund>=0)/amount
    data = compare(days,x)
    folder = ROOT/'lists'
    folder.mkdir(parents=True,exist_ok=True)
    data.to_csv(folder/'daily.csv',index=False,encoding='utf-8-sig')
    lines = ['# 同日同榜内的连续因子', '',
             f'{days[0]} 至 {days[-1]}，{len(days)} 个市场日，名单按股票日去重后 {len(x):,} 条。原存档含补建，不能当作前向结果。', '',
             '先在同一天、同一买点按因子值从低到高分三组，同值同组。次日开盘涨停按未买现金计零，停牌、缺行情或未结算留空。只比较三组都有结果的日期。第 2 天和第 3 天用原跟踪账扣费收益，允许跌停顺延。主力和下午资金沿用相同来源校验，分别列示。', '',
             '下表按可比较日期等权，差为高组减低组，单位为百分点。样本不足 30 个配对日仅展示记录。完整逐日样本数、分组失败、未到期、未成交和仅成交差值见同目录 daily.csv。', *errors]
    for h, frame in data.groupby('horizon'):
        lines += ['',f'## 第 {h} 天', '', '|买点|因子|来源|已知条数/适用|配对日|低组|中组|高组|差|Rank IC|',
                  '|---|---|---|---:|---:|---:|---:|---:|---:|---:|']
        for (name,key,source), g in frame.groupby(['setup','factor','source']):
            if not source or not g.known.sum():
                continue
            cols = [f'{g[k].mean():+.2%}' if g[k].count() else '—' for k in ('low','mid','high')]
            gap = f'{g.spread.mean()*100:+.2f}' if g.spread.count() else '—'
            ic = f'{g.ic.mean():+.3f}' if g.ic.count() else '—'
            lines.append(f'|{patterns.PATTERNS[name]}|{ITEMS[key]}|{source}|{g.known.sum()}/{g.total.sum()}|{g.spread.count()}|'+'|'.join(cols)+f'|{gap}|{ic}|')
    (folder/'报告.md').write_text('\n'.join(lines)+'\n',encoding='utf8')
    print(len(x),len(data),data.spread.count(),len(errors))


if __name__ == '__main__':
    main()
