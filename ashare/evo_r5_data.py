"""将 quant_project 固定版本的宽表截到 2017 年末。2018 只核验字段。"""
import json
import zipfile

import numpy as np
import pandas as pd

from . import evo_r5 as r
from .archive_identity import _listing


def prepare():
    archive = r.ROOT/'source'/'data.zip'
    dest = r.ROOT/'holdout'
    dest.mkdir()
    fields = {'open':'open','close':'close','low':'low','high':'high','vol':'volume',
              'amount':'amount','adj_factor':'factor','is_st':'isST'}
    blocks = []
    with zipfile.ZipFile(archive) as z:
        (dest/'meta.csv').write_bytes(z.read('sse_stock_basic.csv'))
        listing = _listing(dest/'meta.csv')
        cal = pd.read_csv(z.open('trade_calendar.csv'))
        days = cal.loc[cal.is_trading_day.eq(1)&cal.calendar_date.lt('2019'),'calendar_date'].tolist()
        for ex in ('sh','sz'):
            values = {}
            for field,name in fields.items():
                t = pd.read_csv(z.open(f'{field}_{ex}.csv'),index_col=0,nrows=len(days))
                if t.index.tolist()!=days:
                    raise ValueError((field,ex,'日历不齐'))
                t.columns = [ex+'.'+c[:6] for c in t.columns]
                if not values:
                    codes = sorted(set(t.columns)&listing.keys())
                values[name] = t[codes].to_numpy().ravel()
            frame = pd.DataFrame(values,index=pd.MultiIndex.from_product([days,codes],names=['date','code']))
            blocks.append(frame.dropna(subset=['close']).reset_index())
    t = pd.concat(blocks,ignore_index=True).sort_values(['code','date'])
    first = t.code.map({k:v[0] for k,v in listing.items()})
    last = t.code.map({k:v[1] for k,v in listing.items()})
    t = t.loc[(t.date>=first)&(t.date<last)].copy()
    # 仅用前向可得的相邻因子比例。没有前值的第一条成交不进入样本。
    t['preclose'] = ((t.close*t.factor).groupby(t.code).shift()/t.factor).round(2)
    t['tradestatus'] = ((t.volume>0)&(t.amount>0)).astype(int)
    no_trade = t.tradestatus.eq(0)
    unknown = no_trade & (t.volume.isna()|t.amount.isna())
    bad = (~no_trade & (~t.isST.isin([0,1]) | t[['open','high','low','close','preclose','factor']].isna().any(axis=1)
                        | (t[['open','high','low','close','preclose','factor']]<=0).any(axis=1)
                        | ~((t.amount/t.volume).between(t.low-.011,t.high+.011))
                        | (t.low>t[['open','close']].min(axis=1)) | (t.high<t[['open','close']].max(axis=1))))
    old = pd.read_parquet(r.r2.history.ROOT/'daily_bs.parquet',filters=[('date','>=','2018-01-01'),('date','<','2019-01-01')])
    overlap = t[~(bad|unknown)&t.date.ge('2018')].merge(old,on=['code','date'],suffixes=('','_ref'),validate='one_to_one')
    common = overlap[(overlap.tradestatus==1)&(overlap.tradestatus_ref==1)]
    errors = {k:int((~np.isclose(common[k],common[k+'_ref'],rtol=0,atol=.005)).sum())
              for k in ('open','high','low','close','volume','preclose','isST')}
    early = t.date.lt('2018')
    data = t[early&~(bad|unknown)].drop(columns='factor')
    traded = data[data.tradestatus==1]
    # 撮合矩阵仅包含有成交的日期和代码。保留成交矩阵内全部停牌记录。
    data = data[data.date.isin(traded.date)&data.code.isin(traded.code)]
    expected = {k for k,(a,b) in listing.items() if a<'2018' and b>'2015-01-05'}
    missing = sorted(expected-set(traded.code))
    coverage = dict(archive=r.r1.digest(archive),adapter=r.r1.digest(r.Path(__file__)),
                    revision=json.loads((archive.parent/'source.json').read_bytes())['revision'],
                    checked=len(common),errors=errors,status_diff=int((overlap.tradestatus!=overlap.tradestatus_ref).sum()),
                    days=traded.date.nunique(),stocks=traded.code.nunique(),expected=len(expected),missing=missing,
                    delisted=sum(listing[k][1]!='9999-12-31' for k in set(traded.code)),
                    n=len(traded),st=int(traded.isST.sum()),zero_volume=len(data)-len(traded),
                    unknown=int((early&unknown).sum()),invalid_or_no_previous=int((early&bad).sum()))
    print({k:v if k!='missing' else len(v) for k,v in coverage.items()})
    # 档案首日只有当天行情，给第二日提供昨收，不能单独作为可交易日。
    if sorted(traded.date.unique())!=[d for d in days[1:] if d<'2018'] or common.empty:
        raise ValueError('交易日期或重叠校验缺失')
    data.to_parquet(dest/'daily_bs.parquet',index=False)
    for name in ('daily_bs.parquet','meta.csv'):
        p = dest/name
        r.r1.save(p.with_suffix('.receipt.json'),dict(name=name,digest='sha256:'+r.r1.digest(p)))
    r.r1.save(dest/'coverage.json',coverage)


if __name__=='__main__':
    prepare()
