"""每日首页的两个行业合并观察，同日同榜其余有行业的候选为对照。"""
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from . import daily, duel, paths, user_picks
from .income_forward import FIRST, sessions


def snapshot(day):
    folder = paths.day_dir(day)
    summary = duel._read(folder/'summary.json')
    picks = pd.read_csv(folder/'picks.csv')
    if summary['day']!=day or picks.duplicated(['list','code']).any():
        raise ValueError('首页日期或名单不符')
    hot = [item['industry'] for item in summary['hot'][:2]]
    rows = picks[['list','code','industry']].fillna('').to_dict('records')
    return dict(day=day,hot=hot,rows=rows,missing=summary.get('zt') is None or 'zt' in (summary.get('pool_missing') or []))


def results(batches,track):
    keys = ['date','list','code']
    records = [dict(row,date=b['day'],hit=int(row['industry'] in b['hot'])) for b in batches
               if not b['missing'] and b['hot'] for row in b['rows'] if row['industry']]
    if not records:
        return []
    joined = pd.DataFrame(records).merge(track[[*keys,'buy','exit','d2','d3']],on=keys,how='left',validate='1:1')
    blocked = joined.buy.eq(0) & joined.exit.isin(['开盘涨停，买不进','一字/开盘涨停，买不进'])
    rows = []
    for n in (2,3):
        gains = joined[f'd{n}'].where(joined.buy.eq(1)).mask(blocked,0.)
        valid = joined.date.isin([b['day'] for b in batches[:-n]]) & np.isfinite(gains)
        paired = gains[valid].groupby([joined.date,joined['list'],joined.hit]).mean().unstack('hit')
        groups = paired.reindex(columns=[1,0]).dropna().groupby(level='date').mean()
        rows.extend(dict(day=day,horizon=n,focus=a,other=b,diff=a-b) for day,a,b in groups.itertuples(name=None))
    return rows


def check(day, *, update=False, now=None):
    if day<FIRST:
        return True,'12 月 14 日起按首页行业封存，当日不计入前向'
    now = now or datetime.now(user_picks.BJ)
    folder = paths.DATA/'focus-forward'
    try:
        path = folder/f'{day}.json'
        if (update and not path.exists() and datetime.fromisoformat(day+'T15:00+08:00')<=now<user_picks._cutoff(day,[])):
            data = snapshot(day)
            folder.mkdir(exist_ok=True)
            duel._freeze(path,dict(data,at=now.isoformat(timespec='seconds')))
        batches, gaps = [], []
        for stamp in sessions(FIRST,day):
            file = folder/f'{stamp}.json'
            if stamp < day and not file.exists():
                # 错过的封存不能事后补录，仍占一个交易日，不能推迟其他名单的 D2/D3。
                gaps.append(stamp)
                batches.append(dict(day=stamp,missing=True))
                continue
            item = duel._read(file)
            at = datetime.fromisoformat(item.pop('at'))
            if (not datetime.fromisoformat(stamp+'T15:00+08:00')<=at<user_picks._cutoff(stamp,[])
                    or at>now or item!=snapshot(stamp)):
                return False,f'{stamp} 首页方向、名单或时点不符'
            batches.append(item)
        if not batches or batches[-1]['day'] != day:
            return False,'日期不在交易日历内'
        rows = results(batches,pd.read_csv(paths.DATA/'track.csv'))
        pairs = [r for r in rows if r['horizon']==2]
        label = '、'.join(batches[-1]['hot']) or '无集中行业'
        if batches[-1]['missing']:
            label = '涨停池缺数'
        if update:
            daily._write_text(json.dumps(dict(through=day,rows=rows),ensure_ascii=False,allow_nan=False),folder/'paired.json')
        elif duel._read(folder/'paired.json')!=dict(through=day,rows=rows):
            return False,'方向对照未更新'
        detail = f'{label}；第 2、3 天分别有 {len(pairs)}、{len(rows)-len(pairs)} 个配对日'
        if gaps:
            detail += f'；历史缺封存 {len(gaps)} 日（最近 {gaps[-1]}），未计入配对'
        if len(pairs)>=30:
            detail += f'，第 2 天相差 {np.mean([r["diff"] for r in pairs])*100:+.2f} 个百分点'
        return True,detail
    except FileNotFoundError as exc:
        return False,f'缺 {Path(exc.filename).name}'
    except (OSError,ValueError,TypeError,KeyError,AttributeError,IndexError):
        return False,'首页方向或后续结果无法核对'
