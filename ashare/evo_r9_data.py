"""第九轮只读历史来源与隔离补档。"""
import argparse
from io import BytesIO
from pathlib import Path
import socket
import time
import requests

import pandas as pd

from . import evo_r7 as r

ROOT = r.ROOT.parent/'evo-r9'
RAW = ROOT/'raw'
OLD = r.ROOT.parent/'evo-r8'/'20261220-163643-381971'
LABELS = ('早段','前段','后段','连续','旧档')


def targets():
    rows = []
    for label in ('连续','旧档'):
        t = pd.read_csv(r.OLD/f'{label}决策.csv')
        dates = pd.Index(pd.read_csv(OLD/f'{label}权益.csv').day)
        for x in t[t.keep].itertuples():
            i = dates.get_loc(x.signal)
            rows.append(dict(code=x.code,signal=x.signal,day=dates[i+1],second=dates[i+2],key=x.strategy))
    return pd.DataFrame(rows).sort_values('signal',ascending=False)


def download_flows():
    dest = RAW/'flow'
    dest.mkdir(parents=True,exist_ok=True)
    url = 'https://market.ft.tech/gateway/api/v1/market/data/eastmoney-stock-flow'
    t = targets()
    last = 0
    with requests.Session() as session:
        session.headers['Connection'] = 'close'
        for code,g in t[t.signal>='2024'].groupby('code',sort=False):
            for year,x in g.groupby(g.signal.str[:4]):
                file = dest/f'{code}-{year}.json'
                if file.exists():
                    continue
                start = pd.Timestamp(x.signal.min())-pd.Timedelta(days=20)
                end = pd.Timestamp(x.signal.max())+pd.Timedelta(days=30)
                params = dict(symbol=code[2:],start_date=start.strftime('%Y%m%d'),
                              end_date=end.strftime('%Y%m%d'),page_size=500,page=1)
                time.sleep(max(0,last+3.2-time.monotonic()))
                last = time.monotonic()
                for attempt in range(3):
                    last = time.monotonic()
                    try:
                        response = session.get(url,params=params,timeout=25)
                    except (requests.ConnectionError,requests.Timeout):
                        if attempt==2:
                            raise
                        time.sleep(15)
                        continue
                    if response.status_code not in (429,503) or attempt==2:
                        break
                    time.sleep(max(65,int(response.headers.get('Retry-After',0))))
                response.raise_for_status()
                data = response.json()['data']
                if data['total']!=len(data['records']) or any(x['code']!=code[2:] for x in data['records']):
                    raise ValueError((code,year,'资金数据不全'))
                r.r1.save(file,dict(query=params,records=data['records']))
    print('flow files',len(list(dest.glob('*.json'))))


def annual(repair=False):
    base = 'https://hf-mirror.com/datasets/yuanbosz/a-share-minute-bars/resolve/main/tables/minute_bars'
    dest = RAW/'annual'
    dest.mkdir(exist_ok=True)
    t = targets()
    if repair:
        m = pd.read_csv(ROOT/'minute.csv')
        t = m[~m.valid & (m.day>='2020') & (m.day<='2026-08-07')]
    else:
        t = t[(t.day>='2018') & (t.day<'2020')]
    for code,g in t.groupby('code'):
        for year,x in g.groupby(g.day.str[:4]):
            symbol = code[:2].upper()+'.'+code[2:]
            file = dest/f'{code}-{year}.parquet'
            if file.exists():
                continue
            prefix = 'public' if year=='2026' else 'archive'
            url = f'{base}/year={year}/{prefix}-{symbol}.parquet'
            try:
                response = requests.get(url,timeout=35)
            except requests.RequestException:
                print('年档断开',code,year)
                continue
            if response.status_code==404:
                print('无年档',code,year)
                continue
            response.raise_for_status()
            frame = pd.read_parquet(BytesIO(response.content))
            if not frame.symbol.eq(symbol).all():
                raise ValueError(symbol)
            file.open('xb').write(response.content)
    print('annual',len(list(dest.glob('*.parquet'))))


def download(kind):
    import baostock as bs
    dest = RAW/kind
    dest.mkdir(parents=True,exist_ok=True)
    if kind=='bao':
        jobs = [(str(d.date()),None) for d in pd.date_range('2015-01-01','2026-12-18',freq='QS')[::-1]]
    else:
        jobs = [(x.code+'-'+x.day,x) for x in targets().drop_duplicates(['code','day']).itertuples()]
    socket.setdefaulttimeout(30)
    if bs.login().error_code!='0':
        raise RuntimeError('BaoStock 登录失败')
    n = empty = 0
    for name,x in jobs:
        file = dest/(name+'.csv')
        if file.exists():
            continue
        if kind=='bao':
            q = bs.query_stock_industry(date=name)
        else:
            q = bs.query_history_k_data_plus(x.code[:2]+'.'+x.code[2:],
                'date,time,code,open,high,low,close,volume,amount',start_date=x.day,end_date=x.second,
                frequency='5',adjustflag='3')
        t = q.get_data()
        if q.error_code!='0':
            raise RuntimeError((kind,name,q.error_code,n,empty))
        if t.empty:
            empty += 1
        t.to_csv(file,index=False,mode='x')
        n += 1
    print(kind,'downloaded',n,'empty',empty,flush=True)
    bs.logout()


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('kind',choices=('bao','minute','flow','annual','repair'))
    kind = parser.parse_args().kind
    if kind=='flow':
        download_flows()
    elif kind in ('annual','repair'):
        annual(kind=='repair')
    else:
        download(kind)
