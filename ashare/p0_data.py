"""三项短线研究的固定输入。复用扩样身份和历史交易键，不改正式交易函数。"""
import hashlib
import json

import numpy as np
import pandas as pd

from . import checkup, entry_audit, factor_data, paths, patterns, regime, rules, sources, track
from .lab import archives, flow_events


END = entry_audit.END
OUT = paths.DATA/'research'/'factor-study'/'p0'
KEY = ['date','code']
ENTRIES = ('open','cap','dip')
FIXED = ('d2','d3')
INPUTS = 'inputs-v2'


def order_prices(m):
    _,opening = rules.buy(m,'open')
    _,dip = rules.buy(m,'dip')
    # 低于 5% 的最高整分限价。开盘等价不假设排到；盘中要求穿过限价 0.3%。
    base = m['next_preclose']
    cents = np.rint(np.where(np.isfinite(base),base,0)*100).astype('int64')
    limit = (cents*105-1)//100
    cut = (limit*997+500)//1000
    opened = np.rint(m['next_open']*100)<limit
    touched = np.rint(m['next_low']*100)<=cut
    cap = np.where(opened, m['next_open'],np.where(touched,limit/100,np.nan))*m['next_adj']
    return dict(open=opening,cap=np.where(m['next_day'] & (cents>0),cap,np.nan),dip=dip)


def targets(f, rows, days):
    m = rules.forward(f,rows)
    data = f.loc[rows,['date','code','boards','amount','one_word','market_day']].reset_index(drop=True)
    data['gap'] = rules.gap(m)
    data['band'] = track.gap_labels(data.gap)
    data['next'] = m['next_day']
    data['next_ok'] = (m['next_day'] & (m['next_preclose']>0) & (m['next_low']>0) & (m['next_open']>0)
                       & f.st.eq(0).fillna(False).to_numpy(bool)[np.minimum(rows+1,len(f)-1)])
    data['blocked_open'] = m['next_day'] & m['open_lu'][:,1]
    data['tomorrow_zt'] = np.where(m['next_day'],m['zt'][:,1].astype(float),np.nan)
    for h in (2,3):
        wait = m['close_wait'][:,h]
        done = m['ok'][:,h] & np.isfinite(wait)
        pos = rows+h+np.where(done,wait,0).astype(int)
        data[f'end{h}'] = np.where(done,f.market_day.to_numpy()[np.minimum(pos,len(f)-1)],np.nan)
    # 原账上限为买入后 10 天，最后一天即使涨停也结束；跌停顺延由 close_fill 处理。
    m['zt'][:,patterns.MAX_HOLD+1] = False
    for method,px in order_prices(m).items():
        filled = np.isfinite(px) & data.next_ok.to_numpy()
        data[method+'_fill'] = filled
        for h in (2,3):
            net = m['close_fill'][:,h]/px-1-patterns.COST
            # 无次日行情、未到期、顺延未结算均保持未知；明确未成交才记现金。
            mature = data.next_ok & (data.market_day+h<len(days)) & (~filled | data[f'end{h}'].notna())
            data[f'{method}_d{h}'] = np.where(mature,np.where(filled,net,0.),np.nan)
        value,hold = rules.sell(m,1,px,'weak',patterns.STOP)
        mature = data.next_ok & (data.market_day+2<len(days))
        data[method+'_rule'] = np.where(mature,np.where(filled,value,0.),np.nan)
        pos = rows+1+np.where(np.isfinite(hold),hold,0).astype(int)
        data[method+'_end'] = np.where(filled & np.isfinite(value),f.market_day.to_numpy()[pos],np.nan)
    return data


def auction(day, following):
    folder = paths.day_dir(following)
    raw = sources.saved_table(folder/'auction.csv')
    if raw is None or not (folder/'auction_picks.csv').is_file():
        return pd.DataFrame()
    saved = pd.read_csv(folder/'auction_picks.csv')
    saved = saved[saved['list']=='first']
    opening = sources.saved_table(folder/'market.csv',require_date=True)
    if opening is None or saved.code.duplicated().any():
        return pd.DataFrame()
    base = pd.read_csv(paths.day_dir(day)/'picks.csv')
    base = base[base['list']=='first'][['code','amount']].rename(columns={'amount':'prev_amount'})
    prev = sources.saved_table(paths.day_dir(day)/'market.csv')
    if prev is not None:
        amt = base.code.map(prev.set_index('code').amount)
        base['prev_amount'] = amt.where(amt>0,base.prev_amount)
    x = base.merge(saved[['code','ratio','pct','amount']],how='left',on='code',validate='1:1')
    x = x.merge(raw[['code','close','amount','pct']],how='left',on='code',suffixes=('','_raw'),validate='1:1')
    x = x.merge(opening[['code','open','preclose']],on='code',how='left',validate='1:1')
    x['price_ok'] = (x.close.gt(0) & x.preclose.gt(0) & np.isclose(x.close,x.open,atol=.0001,rtol=0)
                     & np.isclose(x.pct,x.pct_raw,atol=.001) & ((x.close/x.preclose-1)*100-x.pct).abs().le(.011))
    x['ratio_ok'] = (x.price_ok & x.amount.gt(0) & x.prev_amount.gt(0) & np.isclose(x.amount,x.amount_raw)
                     & np.isclose(x.amount/x.prev_amount,x.ratio))
    x['bid'] = x.ratio.where(x.ratio_ok)
    x['bid_gap'] = x.pct.where(x.price_ok)/100
    return x.assign(date=day,auction=following)[['date','code','auction','price_ok','ratio_ok','bid','bid_gap']]


def industry_panel(x,days):
    sectors = archives.industries(paths.DATA/'research'/'model-lab'/'sources',days)
    parts = []
    for day,batch in x[x.setup.isin(['first','ladder'])].groupby('date'):
        available = sectors.get(day,{})
        if not available:
            continue
        src = 'BaoStock历史行业' if 'BaoStock历史行业' in available else '证监会季表'
        part = batch[KEY+['boards']].copy()
        part['sector'] = part.code.map(available[src])
        part['sector_src'] = src
        parts.append(part)
    p = pd.concat(parts,ignore_index=True).dropna(subset=['sector'])
    g = p.groupby(['date','sector'])
    p['peers'] = g.code.transform('size')-1
    p['leader'] = p.boards.eq(g.boards.transform('max'))
    p['spread'] = g.boards.transform('max')-g.boards.transform('min')
    return p.drop(columns='boards')


def build():
    ledger = pd.read_csv(entry_audit.OUT/'extended'/'trades.csv.gz',usecols=[*KEY,'setup','gap','rule','exit','exit_date'])
    hist = checkup.history()
    b = entry_audit.enrich(hist[hist.date.between('2019-01-01',END)],'extended')
    del hist
    days = sorted(b.date.unique())
    if days[-1]!=END or ledger.duplicated(KEY).any() or patterns.COST!=.003:
        raise ValueError('历史交易键、费用或截止日不符')
    f = rules.prepare(patterns.signals(patterns.features(b)))
    del b
    ok = regime.eligible(f) & f.st.eq(0).fillna(False)
    states = regime.day_states(f,ok)
    states['mood'] = states.apply(regime._mood,axis=1)
    mask = ok & f[entry_audit.KEYS].any(axis=1)
    ix = np.flatnonzero(mask)
    batches = [targets(f,rows,days) for rows in np.array_split(ix,12)]
    del f
    x = pd.concat(batches,ignore_index=True).merge(ledger,how='outer',on=KEY,suffixes=('','_ref'),validate='1:1')
    if len(x)!=len(ledger) or x.market_day.isna().any() or not np.allclose(x.gap,x.gap_ref,equal_nan=True):
        raise ValueError('与扩样交易账或开盘涨幅不符')
    bought = x.open_fill
    if (not np.allclose(x.open_rule[bought],x.rule[bought],equal_nan=True) or
            not np.allclose(x.open_end[bought],x.exit_date[bought].map(dict(zip(days,range(len(days))))),equal_nan=True)):
        raise ValueError('开盘原卖法或顺延日期不符')
    x['top'] = x.boards.eq(x.boards.where(x.setup=='ladder').groupby(x.date).transform('max'))
    x = x.merge(industry_panel(x,days),how='left',on=KEY,validate='1:1')
    dates = [d for d in days if d>=factor_data.START]
    cols = ['first_seal','seal_fund','breaks','breadth']
    theme = pd.concat({d:factor_data._themes(d).reindex(columns=cols) for d in dates},names=KEY)
    x = x.join(theme,on=KEY,validate='1:1')
    for col in ('seal_fund','breaks','breadth'):
        x[col] = pd.to_numeric(x[col],errors='coerce')
    ft = paths.DATA/'research'/'flow_257'/'ftshare'
    records = []
    for d in dates:
        src,am = flow_events._ft(ft,d,'1130')
        close_src,net = flow_events._ft(ft,d,'1530')
        if src and close_src:
            records.append(pd.DataFrame(dict(net=net,pm=net-am)).rename_axis('code').reset_index().assign(date=d))
    if records:
        x = x.merge(pd.concat(records),on=KEY,how='left',validate='1:1')
    auctions = pd.concat([auction(d,n) for d,n in zip(dates,dates[1:]) if (paths.day_dir(n)/'auction.csv').exists()],ignore_index=True)
    x = x.merge(auctions,on=KEY,how='left',validate='1:1')
    x = x.join(states[['mood','breadth','index5','above20','promote','broken']].rename(columns={'breadth':'advances'}),on='date')
    x['age'] = len(days)-1-x.market_day
    folder = OUT/INPUTS
    folder.mkdir(parents=True,exist_ok=False)
    x.to_parquet(folder/'signals.parquet',index=False)
    states.to_csv(folder/'market.csv')
    auctions.to_csv(folder/'auction.csv',index=False)
    digest = {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
    (folder/'checksums.json').write_text(json.dumps(digest,indent=2),encoding='utf8')
    print('日线、行业、题材、资金、首板竞价',len(x),x.sector.count(),x.first_seal.count(),x.pm.count(),len(auctions))


if __name__=='__main__':
    build()
