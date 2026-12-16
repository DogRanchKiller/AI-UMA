"""三项短线观察：盘后封存当天名单和当日已采的价量，次日以后独立核对。"""
import hashlib
import inspect
import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from . import bars, board, daily, duel, paths, patterns, rules, sources, user_picks
from .income_forward import sessions
from .p0_data import END, auction, order_prices, targets
from .p0_study import interval, matched, paired


FIRST = '2026-12-14'
SPEC = dict(through=END,first=FIRST,cost=[.003,.006],
            first_board='竞价占比≥3%与其余、高开≥5%与其余；09:31 有卖量的卖一报价至第2天；另比提前限价和回落3%与等成交数开盘',
            ladder='同行最高连板含并列对同行其余连板；开盘原卖法，分别含封板现金和仅成交',
            market='回调榜当日主板非ST上涨占比≥50%才参与，与每日参与、现金对比；开盘原卖法')


def quotes(prior,day,market):
    detail = paths.DATA/'minute'/day/'detail.csv'
    if not detail.is_file():
        return [],'缺分钟核对'
    a = auction(prior,day)
    if a.empty or not a.ratio_ok.any():
        return [],'无可核竞价'
    raw = pd.read_csv(detail,dtype={'quote_at':str,'collected_at':str})
    good = raw.day.eq(day) & raw.minute.eq('09:31') & raw.issues.isna() & raw.error.isna()
    good &= (raw.quote_at.str.fullmatch(day.replace('-','')+r'0931[0-5]\d',na=False)
             & raw.collected_at.str.fullmatch(day+r'T09:31:[0-5]\d\+08:00',na=False)
             & raw.quote_at.str[-2:].le(raw.collected_at.str[17:19])
             & raw.ask.gt(0) & raw.ask_volume.gt(0) & raw.ask.le(raw.limit_up))
    q = raw.loc[good,['code','ask','quote_at','collected_at','ask_volume','preclose','limit_up']].merge(
        market[['code','open','preclose']],on='code',suffixes=('_quote',''),validate='1:1')
    # 不能按收盘后才知道的全日最高、最低价筛选早上能看到的报价。
    q = q[q.ask.ge(patterns._limit(q.preclose,.9)) & q.open.gt(0) & q.preclose.eq(q.preclose_quote)
          & q.limit_up.eq(patterns.upper_limit(q.preclose))]
    q = q.merge(a[a.ratio_ok],on='code',validate='1:1')
    return q[['code','bid','bid_gap','open','ask','ask_volume','quote_at','collected_at']].to_dict('records'),('' if len(q) else '无有效卖一')


def snapshot(day,prior,*,sealed_issue=''):
    folder = paths.day_dir(day)
    s = duel._read(folder/'summary.json')
    market = sources.saved_table(folder/'market.csv',require_date=True)
    picks = pd.read_csv(folder/'picks.csv')
    if (s['day']!=day or market is None or market.empty or picks.duplicated(['list','code']).any()
            or (prior and s.get('previous_day')!=prior)):
        raise ValueError('日期、行情或名单不符')
    valid = market.name.fillna('').map(board.tradable_name) & market.volume.gt(0) & market.preclose.gt(0) & market.close.gt(0)
    if not valid.any():
        raise ValueError('缺市场涨跌分布')
    complete = s.get('zt') is not None and 'zt' not in (s.get('pool_missing') or [])
    groups = ['first','ladder','pullback'] if complete else ['pullback']
    p = picks[picks['list'].isin(groups)][['list','code','industry','boards']].copy()
    if not p.code.isin(market.code[valid]).all():
        raise ValueError('名单与当日可用行情不符')
    p['industry'] = p.industry.fillna('')
    p['boards'] = p.boards.fillna(0).astype(int)
    asks,issue = [],'首日无前向名单'
    if sealed_issue:
        issue = sealed_issue
    elif prior:
        try:
            asks,issue = quotes(prior,day,market[valid])
        except (OSError,ValueError,KeyError,TypeError,AttributeError):
            issue = '竞价或分钟资料异常'
    return dict(day=day,complete=complete,up=int((market.close[valid]>market.preclose[valid]).sum()),total=int(valid.sum()),
                rows=p.to_dict('records'),quotes=asks,quote_issue=issue,
                eligible=sorted(market.code[valid].tolist()))


def outcomes(batches,days):
    # 保留真实交易日位置。缺某天的封存不能把再下一天当次日，也不能用未来日线结算旧报告。
    picks = [dict(row,date=d) for d in days[:-2] if d in batches for row in batches[d]['rows']]
    if not picks:
        return pd.DataFrame()
    p = pd.DataFrame(picks)
    b = bars.load()
    b = b[b.date.le(days[-1]) & b.code.isin(p.code)]
    if not b.date.isin(days).any() or b.duplicated(['date','code']).any():
        raise ValueError('缺日线或日线重复')
    # 只保留观察期及判别上市天数所需的前置行情。
    history = sorted(b.date[b.date.lt(days[0])].unique())[-patterns.MIN_BARS:]
    f = rules.prepare(patterns.features(b[b.date.isin([*history,*days])]))
    f['market_day'] = f.date.map(dict(zip(days,range(len(days))))).fillna(-1).astype(int)
    # 仅次日真实在可交易范围内的票才能记成交或封板现金。
    valid = {(d,c) for d,batch in batches.items() for c in batch['eligible']}
    f['st'] = ~(pd.MultiIndex.from_frame(f[['date','code']]).isin(valid) & np.isfinite(f.adj) & f.adj.gt(0))
    ix = f.index[pd.MultiIndex.from_frame(f[['date','code']]).isin(pd.MultiIndex.from_frame(p[['date','code']]))].to_numpy()
    t = targets(f,ix,days)
    # 09:31 可出现开盘封板后才有卖一的票，退出价不可由开盘成交样本反推。
    same = f.code.eq(f.code.shift(-2))
    t['exit2'] = (f.close_fill.shift(-2)/f.adj.shift(-1)).where(same).iloc[ix].to_numpy()
    t['opening'] = f.open.shift(-1).iloc[ix].to_numpy()
    return p.merge(t.drop(columns='boards'),on=['date','code'],how='left',validate='m:1')


def results(batches,days):
    rows,coverage = [],[]
    table = outcomes(batches,days)
    if table.empty:
        return rows,coverage
    following = dict(zip(days,days[1:]))
    for day,x in table.groupby('date'):
        b = batches[day]
        tomorrow = batches.get(following[day],{})
        first = x[x['list'].eq('first')]
        coverage.append(dict(day=day,candidates=len(x),first=len(first),
            missing_next=int(x.next_ok.ne(True).fillna(True).sum()),pending=int((x.next_ok.eq(True)&x.open_rule.isna()).sum()),
            quotes=len(tomorrow.get('quotes',[])),quote_issue=tomorrow.get('quote_issue','缺次日封存')))
        if tomorrow.get('quotes'):
            q = first[first.next_ok.eq(True) & first.exit2.notna()].merge(
                pd.DataFrame(tomorrow['quotes']),on='code',validate='1:1')
            q = q[q.open.eq(q.opening)]
            net = q.exit2/q.ask-1-patterns.COST
            for name,hit in [('竞价金额',q.bid.ge(.03)),('竞价高开',q.bid_gap.ge(.05))]:
                if hit.any() and (~hit).any():
                    a,c = net[hit].mean(),net[~hit].mean()
                    rows.append(dict(day=day,group=name,net=a,other=c,diff=a-c,stress=a-patterns.COST,stress_diff=a-c,
                                     n=int(hit.sum()),other_n=int((~hit).sum())))
        for entry,name in [('cap','提前限价'),('dip','回落3%')]:
            common = first.dropna(subset=['open_rule',entry+'_rule'])
            if len(common):
                r = matched(common,entry,'rule').iloc[0]
                rows.append(dict(day=day,group=name,n=len(common),net=r.net,other=r.base,diff=r.net-r.base,
                    stress=r.stress,stress_diff=r.stress-r.base+patterns.COST*r.original,
                    matched_diff=r.matched,fill=r['fill'],other_fill=r.original))
        g = x[x['list'].eq('ladder') & x.industry.ne('') & x.boards.ge(2)].copy()
        if len(g):
            g['leader'] = g.boards.eq(g.groupby('industry').boards.transform('max'))
            g = g.dropna(subset=['open_rule']).copy()
            g['double'] = g.open_rule-g.open_fill*patterns.COST
            for name,part in [('同行最高板',g),('同行仅成交',g[g.open_fill.eq(True)])]:
                if part.empty:
                    continue
                pair = paired(part,part.leader,['industry'],['open_rule','double'])
                if len(pair):
                    r = pair.iloc[0]
                    a,c = r['open_rule',True],r['open_rule',False]
                    stress = r['double',True]
                    rows.append(dict(day=day,group=name,net=a,other=c,diff=a-c,stress=stress,
                                     stress_diff=stress-r['double',False]))
        pull = x[x['list'].eq('pullback')].dropna(subset=['open_rule'])
        if len(pull):
            active = 2*b['up']>=b['total']
            base = pull.open_rule.mean()
            double = base-patterns.COST*pull.open_fill.mean()
            rows.append(dict(day=day,group='回调与上涨占比',active=active,n=len(pull),net=base*active,other=base,
                             diff=base*active-base,stress=double*active,stress_diff=double*active-double))
    return rows,coverage


def summary(rows):
    if not rows:
        return {}
    stats = {}
    for name,g in pd.DataFrame(rows).groupby('group'):
        item = dict(days=len(g))
        if len(g)>=30:
            # 两个限价对照缩到相同成交数后，双费对两边的增量相同。
            delta = g.matched_diff if name in ('提前限价','回落3%') else g.stress_diff
            lo,hi = interval(delta,7)
            item.update(net=g.net.mean(),stress=g.stress.mean(),diff=g['diff'].mean(),
                        stress_diff=g.stress_diff.mean(),primary_diff=delta.mean(),
                        adjusted_interval=[lo,hi] if np.isfinite(lo) else None)
        stats[name] = item
    return stats


def version():
    params = [SPEC,patterns.COST,patterns.STOP,patterns.MAX_HOLD,patterns.MIN_BARS,rules.DIP,rules.DIP_THROUGH,str(board.LIMIT)]
    funcs = (snapshot,quotes,auction,outcomes,results,targets,order_prices,matched,paired,patterns.features,
             patterns._limit,patterns.upper_limit,patterns.has_price_limit,patterns.closed_at_limit,
             rules.prepare,rules.forward,rules.buy,rules.dip_levels,rules.sell,board.tradable_name,read_batch,summary,interval)
    text = json.dumps(params,sort_keys=True)+''.join(inspect.getsource(f) for f in funcs)
    return hashlib.sha256(text.encode()).hexdigest()


def register():
    root = paths.DATA/'p0-forward'
    now = datetime.now(user_picks.BJ)
    if not datetime.fromisoformat(END+'T15:00+08:00')<=now<datetime.fromisoformat(FIRST+'T09:15+08:00'):
        raise ValueError('已过首个盘前登记窗口或基线未结束')
    root.mkdir(exist_ok=True)
    duel._freeze(root/'registration.json',dict(spec=SPEC,version=version(),at=now.isoformat(timespec='seconds')))


def read_batch(file,prior,now,expected):
    batch = duel._read(file)
    if batch.pop('digest')!=duel._digest(batch):
        raise ValueError('封存内容已变')
    when = datetime.fromisoformat(batch.pop('at'))
    stamp = file.stem
    if (not datetime.fromisoformat(stamp+'T15:00+08:00')<=when<user_picks._cutoff(stamp,[])
            or when>now or batch.pop('version')!=expected
            or batch!=snapshot(stamp,prior,sealed_issue=batch['quote_issue'])):
        raise ValueError('封存、竞价或时点不符')
    return batch


def check(day, *, update=False, now=None):
    root = paths.DATA/'p0-forward'
    now = now or datetime.now(user_picks.BJ)
    try:
        reg = duel._read(root/'registration.json')
        at = datetime.fromisoformat(reg['at'])
        if (reg['spec']!=SPEC or reg['version']!=version() or patterns.COST!=SPEC['cost'][0] or at>now
                or not datetime.fromisoformat(END+'T15:00+08:00')<=at<datetime.fromisoformat(FIRST+'T09:15+08:00')):
            return False,'三项观察登记、时点或算法不符'
        if day<FIRST:
            return True,f'{reg["version"][:8]}，{FIRST} 起观察，历史不计入'
        days = list(sessions(FIRST,day))
        if not days or days[-1]!=day:
            return False,'日期不在交易日历内'
        path = root/f'{day}.json'
        if not path.exists() and now>=user_picks._cutoff(day,[]):
            return False,f'{day} 已过窗口，禁止事后补录'
        if update and not path.exists() and datetime.fromisoformat(day+'T15:00+08:00')<=now<user_picks._cutoff(day,[]):
            item = snapshot(day,days[-2] if len(days)>1 else None)
            item.update(at=now.isoformat(timespec='seconds'),version=reg['version'])
            duel._freeze(path,dict(item,digest=duel._digest(item)))
        batches,gaps = {},{}
        for i,stamp in enumerate(days):
            file = root/f'{stamp}.json'
            try:
                batches[stamp] = read_batch(file,days[i-1] if i else None,now,reg['version'])
            except (OSError,ValueError,KeyError,TypeError,AttributeError,IndexError):
                issue = '封存或原始资料不符' if file.exists() else '缺封存'
                if stamp==day:
                    return False,f'{stamp} {issue}'
                gaps[stamp] = issue
        rows,coverage = results(batches,days)
        data = dict(through=day,version=reg['version'],gaps=gaps,coverage=coverage,rows=rows,summary=summary(rows))
        result = root/'results'/f'{day}.json'
        if update:
            daily._write_text(json.dumps(data,ensure_ascii=False,allow_nan=False),result)
        elif duel._read(result)!=data:
            return False,'三项结果未更新'
        today = batches[day]
        bid = today['quote_issue'] or f'有效卖一 {len(today["quotes"])} 条'
        labels = [f'{name} {sum(r["group"]==name for r in rows)} 日' for name in ('竞价金额','同行最高板','回调与上涨占比')]
        note = f'，历史缺失或不符 {len(gaps)} 日' if gaps else ''
        if not today['complete']:
            note += '，缺涨停池'
        return True,f'封存 {len(batches)} 日{note}；{bid}；'+ '、'.join(labels)
    except FileNotFoundError as exc:
        return False,f'缺 {Path(exc.filename).name}'
    except (OSError,ValueError,KeyError,TypeError,AttributeError,IndexError):
        return False,'三项短线资料无法核对'
