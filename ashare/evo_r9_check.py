"""R9 按日还原申万归属，校验日资金和分时成交。"""
from collections import Counter, defaultdict
import hashlib
from io import BytesIO
import json
import zipfile

import numpy as np
import pandas as pd

from .evo_r9_data import ROOT, RAW, OLD, targets, r


def membership():
    file = RAW/'shenwan_industry.zip'
    if r.r1.digest(file)!='6ffbbb601c3be02fe5e069b4e98dba73196cd2ca6762d71068e3719765c2e8d8':
        raise ValueError('申万包与发布摘要不符')
    state = set()
    with zipfile.ZipFile(file) as z:
        for name in sorted(n for n in z.namelist() if n.startswith('shenwan_industry/20') and n.endswith('/manifest.parquet')):
            tables = {}
            for f in pd.read_parquet(BytesIO(z.read(name))).itertuples():
                raw = z.read(name.rsplit('/',1)[0]+'/'+f.artifact)
                t = pd.read_parquet(BytesIO(raw))
                if hashlib.sha256(raw).hexdigest()!=f.sha256 or len(raw)!=f.size_bytes or len(t)!=f.rows:
                    raise ValueError((name,f.artifact))
                tables[f.artifact.split('.')[0]] = t
            def snapshot(key):
                frame = tables[key]
                if frame.duplicated(['level','symbol','industry_code']).any():
                    raise ValueError((name,key,'重复归属'))
                return {(x.level,x.symbol,x.industry_code) for x in frame.itertuples()}
            start = snapshot('industry_baseline')
            if state and start!=state:
                raise ValueError((name,'跨月不符'))
            state = start
            counts = Counter((level,v) for level,_,v in state)
            changes = defaultdict(list)
            for x in tables['industry_changes'].itertuples():
                changes[x.date].append(x)
            for date,g in tables['crosschecks'].groupby('date'):
                for x in sorted(changes.pop(date,[]),key=lambda x:x.action=='ADD'):
                    k = x.level,x.symbol,x.industry_code
                    if x.action=='REMOVE' and k in state:
                        state.remove(k)
                        counts[x.level,x.industry_code] -= 1
                    elif x.action=='ADD' and k not in state:
                        state.add(k)
                        counts[x.level,x.industry_code] += 1
                    else:
                        raise ValueError((name,x))
                if counts!=Counter({(x.level,x.industry_code):x.members for x in g.itertuples()}):
                    raise ValueError((name,date,'成员数不符'))
                if str(date)[:7]==name.split('/')[1]:
                    yield str(date),state
            if changes or state!=snapshot('industry_latest'):
                raise ValueError((name,'月末不符'))


def daily():
    frames = []
    for source in [r.r6.OLD/'holdout',r.r2.history.ROOT]:
        f = pd.read_parquet(source/'daily_bs.parquet',filters=[('tradestatus','==',1)])
        f['code'] = f.code.map({c:c.replace('.','') for c in f.code.unique()})
        frames.append(f)
    return pd.concat(frames,ignore_index=True).sort_values(['code','date'])


def sectors(bars):
    decisions = pd.concat([pd.read_csv(r.OLD/f'{s}决策.csv') for s in ('连续','旧档')])
    wanted = decisions.groupby('signal').code.unique().to_dict()
    prices = (bars.close/bars.preclose).where(bars.isST.eq(0))
    a = prices.set_axis(pd.MultiIndex.from_frame(bars[['date','code']])).unstack()
    perf = (np.exp(np.log(a).rolling(5).sum())-1)*100
    symbols = [c[2:]+'.'+c[:2].upper() for c in a.columns]
    out = []
    n = 0
    for day,state in membership():
        n += 1
        i = a.index.get_loc(day)+1
        if i>=len(a) or a.index[i] not in wanted:
            continue
        d = a.index[i]
        ret = perf.iloc[i]
        # 过渡期有同时挂两个一级行业的记录，归属明确前不参与同业比较。
        unique = {}
        for level,symbol,sector in state:
            if level==1:
                unique[symbol] = sector if symbol not in unique else None
        groups = pd.Series([unique.get(s) for s in symbols],index=a.columns)
        for code in wanted[d]:
            sector = groups[code]
            if pd.isna(sector) or pd.isna(ret[code]):
                continue
            peers = ret[(groups==sector)&(ret.index!=code)].dropna()
            if len(peers)>=10:
                out.append(dict(signal=d,code=code,asof=day,sector=sector,peers=len(peers),
                                stock5=ret[code],sector5=peers.median(),relative=ret[code]-peers.median()))
    if n!=2622:
        raise ValueError(n)
    return pd.DataFrame(out)


def flows(ref):
    data = {}
    for file in sorted((RAW/'flow').glob('*.json')):
        raw = json.loads(file.read_bytes())
        q = raw['query']
        for x in raw['records']:
            code = {'0':'sz','1':'sh'}[x['market']]+x['code']
            day = x['trade_date']
            k = day,code
            if (code!=file.stem[:8] or x['code']!=q['symbol'] or
                    not q['start_date']<=day.replace('-','')<=q['end_date'] or k in data and x!=data[k]):
                raise ValueError((file,k))
            data[k] = x
    rows = []
    for (day,code),x in data.items():
        net,pct,close,large,extra = (float(x[k]) for k in ('main_net','main_pct','close_price','large_net','super_large_net'))
        p = ref.get((day,code))
        ok = (p is not None and abs(net)<=p.amount and abs(p.close-close)<.005 and abs(net-large-extra)<=.01
              and abs(100*net/p.amount-pct)<=.011)
        rows.append(dict(day=day,code=code,net=net,pct=pct,valid=ok,net_gap=net-large-extra,
                         close_gap=close-p.close if p else None,pct_gap=100*net/p.amount-pct if p else None))
    return pd.DataFrame(rows)


def clock(step):
    return [f'{t//60:02}{t%60:02}' for start in (570,780) for t in range(start+step,start+121,step)]


def minutes(ref,alternate=False):
    results = []
    for x in targets().itertuples():
        file = RAW/'minute'/f'{x.code}-{x.day}.csv'
        frame = pd.DataFrame()
        if not alternate and file.stat().st_size>50:
            frame = pd.read_csv(file,dtype={'time':str})
            if (not frame.code.eq(x.code[:2]+'.'+x.code[2:]).all() or not frame.date.isin([x.day,x.second]).all()
                    or not frame.time.str.fullmatch(r'\d{12}00000').all() or not frame.time.str[:8].eq(frame.date.str.replace('-','')).all()):
                raise ValueError(file)
            frame['minute'] = frame.time.str[8:12]
            expected = clock(5)
        for day in (x.day,x.second):
            if alternate:
                annual = RAW/'annual'/f'{x.code}-{day[:4]}.parquet'
                if not annual.exists():
                    continue
                frame = pd.read_parquet(annual,filters=[('trade_date','==',pd.Timestamp(day).date())])
                if not frame.symbol.eq(x.code[:2].upper()+'.'+x.code[2:]).all():
                    raise ValueError(annual)
                frame['date'] = frame.trade_date.astype(str)
                frame['volume'] = frame.volume_source.astype(float)*(1 if day>='2026' else 100)
                frame['amount'] = frame.amount_source.astype(float)
                expected = ['0930']+clock(1)
            row = dict(code=x.code,signal=x.signal,day=day,valid=False,reason='无分时',source='年档' if alternate else 'BaoStock')
            results.append(row)
            if frame.empty:
                continue
            t = frame[frame.date==day]
            p = ref.get((day,x.code))
            if p is None or t.minute.tolist()!=expected:
                row.update(reason='无成交日线' if p is None else '时点不全')
                continue
            o,h,l,c,v,m = t[['open','high','low','close','volume','amount']].to_numpy(float).T
            diff = max(abs(o[0]-p.open),abs(h.max()-p.high),abs(l.min()-p.low),abs(c[-1]-p.close))
            dv,dm = abs(v.sum()/p.volume-1),abs(m.sum()/p.amount-1)
            ok = (np.isfinite([o,h,l,c,v,m]).all() and (l>0).all() and (v>=0).all() and (m>=0).all()
                  and (h>=np.maximum(o,c)).all() and (l<=np.minimum(o,c)).all()
                  and diff<.005 and dv<=.001 and dm<=.001)
            row.update(valid=bool(ok),reason='通过' if ok else '价量不符',bars=len(t),price_gap=diff,
                       volume_gap=dv,amount_gap=dm,opening=round(o[0],2),lowest=round(l.min(),2),
                       tail=float(100*(round(c[-1],2)/round(c[expected.index('1430')],2)-1)) if ok else None)
    return pd.DataFrame(results)


if __name__=='__main__':
    bars = daily()
    sector = sectors(bars)
    sector.to_csv(ROOT/'sector.csv',index=False)
    print('行业',len(sector),flush=True)
    codes = set(targets().code)
    ref = {(x.date,x.code):x for x in bars[(bars.date>='2018')&bars.code.isin(codes)].itertuples()}
    checks = pd.concat([minutes(ref),minutes(ref,True)],ignore_index=True)
    checks.to_csv(ROOT/'minute-audit.csv',index=False)
    selected = checks.sort_values(['valid','source'],ascending=[False,True]).drop_duplicates(['code','signal','day'])
    if len(selected)!=2*len(targets()):
        raise ValueError('分钟日期缺失')
    for name,frame in [('minute',selected),('flow',flows(ref))]:
        frame.to_csv(ROOT/f'{name}.csv',index=False)
        print(name,frame.valid.value_counts().to_dict())
