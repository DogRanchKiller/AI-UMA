"""红利低波独立前向：只在月末收盘后锁定当时可见的资料，按月核算每个起点。"""
import hashlib
import inspect
import io
import json
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import requests

from . import (allocation, bars, board, dividend_archive, duel, exchange_calendar,
               lot_study as lots, paths, quality_study as quality, sources, user_picks)
from .lab.archives import industries


BASE = '2026-12-11'
FIRST = '2026-12-14'
METHOD = '红利加低波'
FUNDS = tuple(lots.FUNDS.values())
SPEC = dict(through=BASE, start=FIRST, capital=lots.CAPITAL, funds=lots.FUNDS, stress=[1,2],
            months=[[3,6,9,12],[1,4,7,10],[2,5,8,11]], duration=36, lots=100,
            signal='已观察税前股息率和低波百分位各半，五行业各一只，按代码破同分，次日开盘',
            eligibility='主板非ST，上市满365日，连续121日，60日均额≥5000万，须有可见年报ROE和正派息')


def root():
    return paths.DATA/'income-forward'


def version():
    fn = (choose, month_data, measure, replay, quality.visible, quality.yield_ttm, quality.combine, industries,
          dividend_archive.cash_events, lots.replay, lots.charges, lots.blocked, board.tradable_name)
    return hashlib.sha256((json.dumps(SPEC,sort_keys=True)+''.join(inspect.getsource(f) for f in fn)).encode()).hexdigest()


def register():
    now = datetime.now(user_picks.BJ)
    if not datetime.fromisoformat(BASE+'T15:00+08:00') <= now < datetime.fromisoformat('2026-12-31T15:00+08:00'):
        raise ValueError('首月末已过或尚未到登记起点')
    root().mkdir(parents=True,exist_ok=True)
    duel._freeze(root()/'registration.json',dict(spec=SPEC,version=version(),at=now.isoformat(timespec='seconds')))


def save_funds(day, openings, funds):
    if day < FIRST or not all(c in openings for c in FUNDS):
        return
    path = root()/'funds'/f'{day}.json'
    quotes = {c:dict(openings[c],source=funds[c][day][3]) for c in FUNDS}
    if path.exists():
        if duel._read(path)['quotes']!=quotes:
            raise ValueError('双基准首次存档与本次行情不符')
        return
    path.parent.mkdir(exist_ok=True)
    duel._freeze(path,dict(day=day,quotes=quotes))


def fund_quotes(day):
    data = duel._read(root()/'funds'/f'{day}.json')
    feed = duel._read(paths.DATA/'decision'/f'{day}.json')
    quotes = data['quotes']
    if data['day']!=day or feed['day']!=day or any(
            quotes[c]['close']!=feed['funds'][c][day][0] or
            not all(np.isfinite(quotes[c][k]) and quotes[c][k]>0 for k in ('open','close')) for c in FUNDS):
        raise ValueError(f'{day} 双基准开收盘与决策存档不符')
    return quotes


def choose(day, history, market, listing, sectors, reports, events):
    dates = sorted(history.date.unique())[-121:]
    if len(dates)!=121 or dates[-1]!=day:
        raise ValueError('日线不足 121 天或日期不符')
    x = history[history.date.isin(dates)].sort_values('date')
    if x.duplicated(['date','code']).any():
        raise ValueError('股票日重复')
    x = x[x.close.gt(0) & x.preclose.gt(0)]
    complete = x.groupby('code').size().eq(121)
    recent = x[x.date>=dates[-60]].copy()
    recent['ret'] = recent.close/recent.preclose-1
    info = market.set_index('code')
    names = info.name.dropna().map(board.tradable_name)
    age = (pd.Timestamp(day)-pd.to_datetime(listing.ipoDate)).dt.days
    eligible = complete & names & (age>=365) & recent.groupby('code').amount.count().eq(60) & (
        recent.groupby('code').amount.mean()>=5e7)
    frame = x[x.date==day].set_index('code').loc[:,['close']].rename(columns={'close':'price'})
    frame = frame.loc[frame.index.intersection(eligible[eligible].index)]
    frame = frame[frame.index.map(board.is_main)]
    if not frame.price.eq(info.close.reindex(frame.index)).all():
        raise ValueError('收盘价与存档不符')
    frame['vol60'] = -recent.groupby('code').ret.std()
    frame['sector'] = sectors
    frame['date'] = day
    frame = frame.reset_index().set_index(['date','code'])
    annual = quality.visible(frame,reports[reports.period.str.endswith('-12-31')])
    frame[['period','published','roe']] = annual[['period','published','roe']]
    frame['yield'] = quality.yield_ttm(frame,events)
    frame[['vol60','yield']] = frame[['vol60','yield']].round(12)
    common = frame.dropna(subset=['roe','vol60','yield'])
    ranked = quality.combine(common,['vol60','yield']).reset_index()
    ranked = ranked.dropna(subset=['sector']).sort_values(['combined','code'],ascending=[False,True])
    targets = ranked.drop_duplicates('sector').head(5)
    if len(targets)!=5:
        raise ValueError('可见年报、分红和行业的共同样本不足五行业')
    return dict(eligible=len(frame),annual=int(frame.roe.count()),cash=int(frame['yield'].count()),
                common=len(common),industry=len(ranked),targets=targets.code.tolist(),
                panel=json.loads(frame.reset_index().to_json(orient='records',date_format='iso',double_precision=15)))


def month_data(day, raw):
    base = paths.DATA/'research'/'factor-study'
    folder = base/'dividends'
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        stamp = date(*archive.getinfo('gbbq').date_time[:3])
        if str(stamp)!=day:
            raise ValueError(f'权息原档日期为 {stamp}，未覆盖月末 {day}')
        rows = dividend_archive.read_gbbq(archive.read('gbbq'),(folder/'gbbq-format.bin').read_bytes())
    listed = pd.read_csv(folder/'baostock-listed.csv',keep_default_na=False)
    listed.code = listed.code.str.replace('.','',regex=False)
    events = dividend_archive.cash_events(rows,listed,end=day)
    reports = pd.read_csv(base/'quality'/'visible.csv.gz',usecols=['code','period','published','roe'])
    if day >= f'{day[:4]}-05-01' and not (reports.period==f'{int(day[:4])-1}-12-31').any():
        raise ValueError('年度财报档案尚未更新')
    sectors = industries(base.parent/'model-lab'/'sources',[day])[day]
    market = sources.saved_table(paths.day_dir(day)/'market.csv',require_date=True)
    if not sectors or market is None:
        raise ValueError('缺有效行业快照或收盘行情')
    chosen = choose(day,bars.load(),market,listed.set_index('code'),
                    sectors.get('BaoStock历史行业',sectors.get('证监会季表')),reports,events)
    etf = rows[rows.symbol.isin([c[2:] for c in FUNDS]) & rows.market.eq(1) & rows.category.eq(1)
               & rows.day.between(int(FIRST.replace('-','')),int(day.replace('-',''))) & rows.cash10.gt(0)]
    dividends = [{'date':str(date.fromisoformat(str(r.day))),'code':'sh'+r.symbol,'cash':round(float(r.cash10)/10,6)}
                 for r in etf.itertuples()]
    return dict(chosen,dividends=dividends,source=hashlib.sha256(raw).hexdigest(),day=day,shift=int(day[5:7])%3)


def sessions(start, end):
    day = date.fromisoformat(start)
    while str(day)<=end:
        status = exchange_calendar.is_session(day)
        if status is None:
            raise ValueError(f'{day} 交易日历未覆盖')
        if status:
            yield str(day)
        day += timedelta(days=1)


def month_ends(day):
    # 已核对的年末可确认是本月最后一日，不必猜下一年开市日。
    result = {}
    for stamp in sessions(FIRST,str((pd.Timestamp(day)+pd.offsets.MonthEnd(0)).date())):
        result[stamp[:7]] = stamp
    return [d for d in result.values() if d<=day]


def replay(months, dates, quotes):
    results = []
    for i,start in enumerate(months[:-1]):
        end = months[min(i+36,len(months)-1)]
        window = dates[dates.index(start['day']):dates.index(end['day'])+1]
        plan = {m['day']:m['targets'] for m in months[i:i+36:3] if m['day']<end['day']}
        for name in (METHOD,*lots.FUNDS):
            etf = name in lots.FUNDS
            schedule = {d:[lots.FUNDS[name]] for d in plan} if etf else plan
            for stress in SPEC['stress']:
                curve,ledger = lots.replay(window,quotes,{},schedule,etf=etf,stress=stress)
                if curve.stale.any() or not np.isfinite(curve.nav).all():
                    raise ValueError(f'{start["day"]} 起点缺持仓报价或权益数据')
                nav = pd.concat([pd.Series([1.]),curve.nav],ignore_index=True)
                results.append(dict(signal=start['day'],shift=start['shift'],first=window[1],last=window[-1],
                                    mature=i+36<len(months),method=name,stress=stress,net=nav.iloc[-1]-1,
                                    drawdown=(nav/nav.cummax()-1).min(),fees=curve.fees.sum(),
                                    unfilled=int((curve.blocked_buys+curve.too_small+curve.short).sum()),
                                    pending=int(curve.pending_sells.iloc[-1]),trades=json.loads(ledger.to_json(orient='records'))))
    return results


def measure(months):
    end = months[-1]['day']
    dates = list(sessions(months[0]['day'],end))
    codes = {c for m in months for c in m['targets']}
    payouts = {(f['code'],ex):(pay,cash) for f in allocation.build(end)['funds'] for _,ex,pay,cash in f['dividends']}
    observed = {(r['code'],r['date']):r['cash'] for r in months[-1]['dividends'] if r['date']>dates[0]}
    if observed!={k:v[1] for k,v in payouts.items() if dates[0]<k[1]<=end}:
        raise ValueError('ETF 派息与发放日待核，暂停收益比较')
    quotes = {}
    for day in dates:
        frame = sources.saved_table(paths.day_dir(day)/'market.csv',require_date=True)
        if frame is None:
            raise ValueError(f'{day} 缺收盘档案')
        today = {}
        for r in frame[frame.code.isin(codes)].itertuples():
            if r.close>0 and r.open>0 and r.preclose>0 and isinstance(r.name,str):
                today[r.code] = lots.Quote(r.open,r.close,r.preclose,int(not board.tradable_name(r.name)))
        for c,q in fund_quotes(day).items():
            pay,cash = payouts.get((c,day),('',0.))
            prev = quotes[prior][c].close-cash if quotes else 0.
            today[c] = lots.Quote(q['open'],q['close'],prev,0,cash,pay)
        quotes[day] = today
        prior = day
    return replay(months,dates,quotes)


def process(day, *, update=False):
    now = datetime.now(user_picks.BJ)
    reg = duel._read(root()/'registration.json')
    tag = version()
    if (reg['version']!=tag or reg['spec']!=SPEC or not datetime.fromisoformat(BASE+'T15:00+08:00') <=
            datetime.fromisoformat(reg['at']) < datetime.fromisoformat('2026-12-31T15:00+08:00')):
        raise ValueError('长期前向登记版本或时点不符')
    ends = month_ends(day)
    path = root()/'months'/f'{day}.json'
    if update and day in ends and not path.exists():
        if not datetime.fromisoformat(day+'T15:00+08:00')<=now<user_picks._cutoff(day,[]):
            raise ValueError('已错过月末封存窗口')
        with requests.Session() as client:
            client.trust_env = False
            response = client.get('https://www.tdx.com.cn/products/data/data/dbf/gbbq.zip',timeout=20)
            response.raise_for_status()
            data = month_data(day,response.content)
        path.parent.mkdir(exist_ok=True)
        locked = datetime.now(user_picks.BJ)
        if not datetime.fromisoformat(day+'T15:00+08:00')<=locked<user_picks._cutoff(day,[]):
            raise ValueError('月末封存已超时')
        duel._freeze(path,dict(data,at=locked.isoformat(timespec='seconds'),version=tag))
    if day>=FIRST:
        fund_quotes(day)
    months = []
    for stamp in ends:
        data = duel._read(root()/'months'/f'{stamp}.json')
        panel = pd.DataFrame(data['panel']).set_index(['date','code'])
        ranked = quality.combine(panel.dropna(subset=['roe']),['vol60','yield']).reset_index()
        selected = ranked.dropna(subset=['sector']).sort_values(['combined','code'],ascending=[False,True])
        if (data['version']!=tag or data['day']!=stamp or len(data['targets'])!=5 or len(set(data['targets']))!=5
                or not panel.index.is_unique or set(panel.index.get_level_values('date'))!={stamp}
                or selected.drop_duplicates('sector').head(5).code.tolist()!=data['targets']
                or data['shift']!=int(stamp[5:7])%3
                or not datetime.fromisoformat(stamp+'T15:00+08:00')<=datetime.fromisoformat(data['at'])<user_picks._cutoff(stamp,[])):
            raise ValueError(f'{stamp} 月末封存不符')
        months.append(data)
    if len(months)>1:
        result = root()/'results'/f'{ends[-1]}.json'
        if update and not result.exists():
            rows = measure(months)
            result.parent.mkdir(exist_ok=True)
            duel._freeze(result,dict(version=tag,day=ends[-1],rows=rows))
        record = duel._read(result)
        expected = {(d,name,s) for d in ends[:-1] for name in (METHOD,*lots.FUNDS) for s in SPEC['stress']}
        rows = record['rows']
        if (record['version']!=tag or record['day']!=ends[-1] or len(rows)!=len(expected)
                or {(r['signal'],r['method'],r['stress']) for r in rows}!=expected
                or any(r['last']!=ends[min(ends.index(r['signal'])+36,len(ends)-1)]
                       or not all(np.isfinite(r[k]) for k in ('net','fees','drawdown')) for r in rows)):
            raise ValueError('长期起点或基准对照不全')
    status = '双基准开收盘已核' if day>=FIRST else '12 月 14 日起核双基准开收盘'
    return f'{tag[:8]}，{status}，已封存 {len(months)} 个月末，满三年 {max(0,len(months)-36)} 个起点'


def check(day,update=False):
    try:
        return True,process(day,update=update)
    except FileNotFoundError as exc:
        file = Path(exc.filename)
        if file.parent==root()/'funds':
            return False,f'缺双基准开收盘 {file.stem}'
        return False,f'缺 {file.parent.name}/{file.name}'
    except (ValueError,KeyError,OSError,TypeError,AttributeError,IndexError,zipfile.BadZipFile) as exc:
        return False,str(exc)[:100] if isinstance(exc,ValueError) else f'长期前向未核对：{type(exc).__name__}'
