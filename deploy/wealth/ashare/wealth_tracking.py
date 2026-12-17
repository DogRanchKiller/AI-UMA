"""按已封存的同日重点池重放时延试验，分期限复核退出记录。只作观察。"""
from collections import Counter, defaultdict
import csv
from datetime import date, datetime
from decimal import Decimal
import gzip
from hashlib import sha256
import json
from math import isclose, isfinite
from statistics import fmean

from scripts import release
from . import board, exchange_calendar, wealth_admission, wealth_study


LAGS = (0, 5, 10, 15, 'miss')


def _sealed(path, day, stage, until):
    raw = gzip.decompress(path.read_bytes())
    digest = sha256(raw).hexdigest()
    report = json.loads(raw)
    if (path.name!=f'{stage}-{digest}.json.gz' or (report['day'], report['stage'], report['until'])!=(day,stage,until)
            or not report['receipt'] or report['mode'] not in ('live','replay')
            or exchange_calendar.is_session(date.fromisoformat(day)) is not True):
        raise ValueError('交易日、时段或封存摘要不符')
    return report, digest


def _market(root, day, report):
    name = f'daily/{day}/market.csv'
    raw = (root/name).read_bytes()
    if sha256(raw).hexdigest()!=report['inputs'].get(name):
        raise ValueError('晚版行情摘要不符')
    rows = {}
    for row in csv.DictReader(raw.decode('utf-8-sig').splitlines()):
        if row['trade_date']!=day or row['code'] in rows:
            raise ValueError('收盘日期不符或代码重复')
        rows[row['code']] = row
    return rows


def _opening(today, after):
    if not today or not after:
        return None, '缺当日或次日收盘档'
    if (not board.tradable_name(after['name']) or not isfinite(float(after['volume']))
            or float(after['volume'])<1):
        return None, '身份或流动性待核'
    if Decimal(after['preclose'])!=Decimal(today['close']):
        return None, '除权或前收不连续'
    if not isfinite(float(after['open'])) or float(after['open'])<=0:
        return None, '开盘缺价'
    opening = round(float(after['open'])*100)
    if opening-1<=round(100*board.limit_down(float(after['preclose']))):
        return None, '滑点后触及跌停'
    return opening, None


def simulate(day, codes, slots, today, after):
    """每档单独模拟，未成交留现金。卖一缺失保留原登记分类，另外说明涨停封单。"""
    rows, reasons = [], Counter()
    anchor_at = datetime.fromisoformat(day+'T10:59+08:00')
    for code in sorted(codes):
        anchor = wealth_study.snapshot(slots['10:59'],code,anchor_at)
        price = anchor.get('price')
        opening, pending = _opening(today.get(code),after.get(code))
        for lag in LAGS:
            quote = reason = None
            if lag!='miss':
                minute = f'11:{lag:02d}'
                at = datetime.fromisoformat(f'{day}T{minute}+08:00')
                quote = wealth_study.snapshot(slots[minute],code,at)
                raw = slots[minute].get(code,{})
                reason = anchor.get('issue') or quote.get('issue')
                if not reason and ('ask' not in quote or 'lots' not in quote):
                    locked = raw.get('ask')==raw.get('ask_volume')==0 and raw.get('price')==raw.get('limit_up')
                    reason = '涨停无卖一' if locked else '盘口缺失'
                if reason:
                    reasons[reason] += 1
            row = dict(day=day,code=code,lag=lag,anchor=price,quote=quote,opening=opening,issue=reason)
            for name,bp in [('tight',50),('base',200)]:
                trade = wealth_study.trade(price,quote,bp,opening)
                if trade['status']=='退出待核':
                    trade['reason'] = pending
                row[name] = trade
            rows.append(row)
    return dict(cases=rows, issues=dict(reasons), daily=summary(rows))


def summary(rows):
    result = {}
    for lag in LAGS:
        stats = wealth_study.compare(rows,lag)
        paired = [r for r in rows if r['lag']==lag and None not in (r['tight']['net'],r['base']['net'])]
        for name in ('tight','base'):
            fills = [r for r in rows if r['lag']==lag and 'buy' in r[name]]
            stats[name].update(vs_cash=fmean(r[name]['net'] for r in paired) if paired else None,
                               buy_minus_anchor=fmean(r[name]['buy']-r['anchor'] for r in fills) if fills else None)
        stats['worse'] = [r['code'] for r in paired if r['tight']['net']<r['base']['net']]
        result[str(lag)] = stats
    return result


def horizons(exits, through):
    """历史退出按到期日对齐，同日先等权，下一单元必须晚于前一到期日。"""
    groups = {n:defaultdict(list) for n in (1,3,5,20,60)}
    counts = {n:Counter() for n in groups}
    seen = set()
    for row in exits:
        key = row['code'], row['start'], row['end']
        if key in seen or row['end']>through or row['start']>row['end']:
            raise ValueError('重复或未来退出记录')
        seen.add(key)
        end = date.fromisoformat(row['end'])
        for n in range(1,61):
            end = exchange_calendar.next_session(end) if end else None
            if n not in groups:
                continue
            item = row['forward'].get(str(n),{})
            values = [item.get(k) for k in ('stock','benchmark','excess')]
            if not end:
                counts[n]['日历待核'] += 1
            elif end.isoformat()>through:
                counts[n]['未到期'] += 1
            elif not item.get('day') or not all(type(v) in (float,int) and isfinite(v) for v in values):
                counts[n]['缺配对'] += 1
            elif item['day']!=end.isoformat() or not isclose(values[0]-values[1],values[2],abs_tol=1e-10):
                raise ValueError('退出后日期或超额不符')
            else:
                groups[n][row['end'],item['day']].append(values[2])
                counts[n]['已配对'] += 1
    result = {}
    for n,days in groups.items():
        last, units = '', []
        for (start,finish),values in sorted(days.items()):
            if start>last:
                units.append(dict(day=start,exit=finish,n=len(values),excess=fmean(values)))
                last = finish
        pairs = [v for values in days.values() for v in values]
        result[str(n)] = dict(total=len(exits),status=dict(counts[n]),days=len(days),units=units,
                              mean=fmean(pairs) if pairs else None, wins=sum(v>0 for v in pairs),
                              independent=fmean(u['excess'] for u in units) if units else None)
    return result


def _minutes(root, day, early, noon):
    folder = root/'minute'/day
    raw = (folder/'plan.json').read_bytes()
    plan = json.loads(raw)
    digest = sha256(raw).hexdigest()
    if (noon['chain'].get('am')!=early['receipt'] or early['mode']!=noon['mode']
            or any(r['files'].get('plan.json')!=digest for r in (early,noon))
            or plan['day']!=day or plan['reconstructed'] or len(set(plan['codes']))!=len(plan['codes'])):
        raise ValueError('重点池或早午回执不符')
    slots = {}
    for hm in ('10:59','11:00','11:05','11:10','11:15'):
        name = 'slots/'+hm.replace(':','')+'.json'
        expected = noon['files'].get(name)
        if not expected:
            slots[hm] = {}
            continue
        raw = (folder/name).read_bytes()
        batch = json.loads(raw)
        if (sha256(raw).hexdigest()!=expected or noon['inputs'].get(f'minute/{day}/{name}')!=expected
                or (batch['day'],batch['minute'],batch['source'])!=(day,hm,'腾讯')):
            raise ValueError('分钟摘要、时点或来源不符')
        slots[hm] = batch['rows']
    return plan['codes'], slots


def track(folder, archives):
    """在样例目录锁内调用。原预约成败由原任务判定，独立计算不签发前向资格。"""
    root = archives.parents[3]
    batches, sources = {}, {}
    for stage,until in [('am','0939'),('noon','1130'),('final','1500')]:
        for path in sorted(archives.glob(f'????-??-??/{stage}-*.json.gz')):
            day = path.parent.name
            key = day+'/'+stage
            if key in sources:
                raise ValueError('同一时段多份封存')
            report, sources[key] = _sealed(path,day,stage,until)
            batches.setdefault(day,{})[stage] = report
    finals = {d:_market(root,d,b['final']) for d,b in batches.items() if 'final' in b}
    days, waiting, samples = {}, {}, []
    rule = next(r for r in wealth_admission.catalog() if r['version']=='delay-cap-v1')
    for day,batch in sorted(batches.items()):
        if 'am' not in batch or 'noon' not in batch:
            waiting[day] = '等待早档及午档'
            continue
        early, noon = batch['am'], batch['noon']
        codes, slots = _minutes(root,day,early,noon)
        tomorrow = exchange_calendar.next_session(date.fromisoformat(day))
        target = tomorrow.isoformat() if tomorrow else None
        if 'final' in batch and batch['final']['chain'].get('noon')!=noon['receipt']:
            raise ValueError('午间与晚版回执不符')
        result = simulate(day,codes,slots,finals.get(day,{}),finals.get(target,{}))
        reasons = ['独立观察，未获新的事前登记与批准']
        if not target:
            reasons.append('交易日历待核')
        elif day not in finals or target not in finals:
            reasons.append('等待当日及下一交易日晚版')
        inputs = [early,noon]+[batches[d]['final'] for d in (day,target) if d in finals]
        if any(r['mode']!='live' or r['issues'] or not r['forward_eligible'] for r in inputs):
            reasons.append('含回放、报警或未获前向资格的封存')
        if day>=rule['expiry'][:10]:
            reasons.append('已过原试验截止时间')
        main = result['daily']['15']
        sample = dict(day=day,exit=target,eligible=False,method=rule['method'],version=rule['version'],
                      net=main['net'],stress=main['stress'])
        samples.append(sample)
        days[day] = dict(result,mode=noon['mode'],receipt=noon['receipt'],reasons=reasons,sample=sample)
    exits = max((archives.parents[1]/'W05'/archives.name).glob('????-??-??/exits.json'),default=None)
    follow = None
    if exits:
        raw = exits.read_bytes()
        record = json.loads(raw)
        sources[exits.parent.name+'/exits'] = sha256(raw).hexdigest()
        if (record['count']!=len(record['exits']) or not record['benchmark'].startswith('H00300 ')
                or any(p.get('benchmark') is not None and (p.get('day') or '')>record['benchmark_end']
                       for r in record['exits'] for p in r['forward'].values())):
            raise ValueError('退出分母或全收益基准不符')
        follow = dict(through=exits.parent.name,benchmark=record['benchmark'],benchmark_end=record['benchmark_end'],
                      mode=record['mode'],horizons=horizons(record['exits'],exits.parent.name))
    review = wealth_study.review(samples,rule['attempts'],rule['minimum'])
    output = dict(version='R09-v1',sources=sources,days=days,waiting=waiting,review=review,follow=follow,
                  scope='每次独立两万元，一手，单价和损益单位分。零息现金为不操作对照。缺同档 ETF 盘口和真实费用。')
    store = folder/'reports'/'strategy'
    store.mkdir(parents=True,exist_ok=True)
    dest = store/(release.key(output)+'.json')
    if not dest.exists():
        release.write(dest,output)
    elif release.key(release.read(dest))!=dest.stem:
        raise ValueError('研究记录摘要不符')
    return dict(file=dest.relative_to(folder).as_posix(),days=len(days),waiting=waiting,review=review,
                exits={n:len(r['units']) for n,r in follow['horizons'].items()} if follow else None)
