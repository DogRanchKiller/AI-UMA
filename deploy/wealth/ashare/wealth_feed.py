"""从已有封存档更新任务输入。网页的计划、行情详情和问答仍引用打开时的同一版。"""
import csv
from collections import Counter
from datetime import datetime
import gzip
from hashlib import sha256
import json
from pathlib import Path
import time


def gap_review(report):
    """一只一档只计一次。停牌即使同时报过期也单列。"""
    summary = report['summary']
    if 'gaps' not in report:
        # 早期摘要仅保留原因计数，不能推断多标签之间的交集。
        return dict(gaps=summary['radar']['reasons'].get('过期报价', 0),
                    alert=bool(report['issues']) or not summary['radar']['expected']
                    or any(v for ch in summary.values() for k, v in ch['reasons'].items() if k!='过期报价'))
    counts, reasons, seen = Counter(), Counter(), set()
    for row in report['gaps']:
        key = row['channel'], row['minute'], row['code']
        if key in seen or key[0] not in ('slots','radar') or not row['issues']:
            raise ValueError('缺档明细无效')
        seen.add(key)
        counts[key[0]] += 1
        reasons.update(row['issues'])
    for channel in ('slots','radar'):
        batch = summary[channel]
        if batch['expected']-batch['valid'] != counts[channel]:
            raise ValueError('缺档明细与分母不符')
    service = report.get('quote_service')
    incomplete = bool(service) and (not report.get('group_snapshot') or any(
        group['unplanned'] or group.get('status') in ('无档','待核') for group in service.values()))
    return dict(gaps=len(seen), alert=bool(report['issues']) or incomplete or any(not summary[k]['expected'] for k in ('slots','radar')),
                gapDetail=dict(focus=counts['slots'], rotation=counts['radar'], reasons=dict(reasons),
                               quoteSource=report.get('source'), quoteService=service,
                               frozenAt=(report.get('group_snapshot') or {}).get('frozen_at'),
                               heldActiveOverlap=report.get('held_active_overlap')))


def inputs(folder, archives=None):
    data = _inputs(folder,archives)
    current = folder/'market.json'
    if current.is_file():
        market = json.loads(current.read_bytes())
        data.update(market)
        data.setdefault('events',{}).setdefault('industry',market['marketDay'])
    return data


def _inputs(folder, archives):
    data = json.loads((folder/'office.json').read_bytes())
    if not archives:
        return data
    events = data['events'] = {'study':data['marketDay'], 'industry':data['marketDay']}
    stages = ('am','noon','close','final')
    seals = list(archives.glob('????-??-??/*.json.gz'))
    if not seals:
        raise ValueError('尚无封存档，请核对 W02 版本目录')
    if seals:
        def order(path):
            return path.parent.name, stages.index(path.name.split('-')[0])
        latest = max(map(order, seals))
        paths = [p for p in seals if order(p)==latest]
        if len(paths)!=1:
            raise ValueError('同一时段存在多份行情封存')
        path = paths[0]
        raw = gzip.decompress(path.read_bytes())
        report = json.loads(raw)
        digest = sha256(raw).hexdigest()
        if (report['day']!=latest[0] or report['stage']!=stages[latest[1]] or report['mode']!='live'
                or path.name!=f"{report['stage']}-{digest}.json.gz" or not report['receipt']):
            raise ValueError('行情封存日期、来源或摘要不符')
        events['gap'] = f"{report['day']} {report['stage']} {digest[:12]}"
        review = gap_review(report)
        # 通用输入也用于非私人页面，只给通道合计；账户统计留在私有封存中。
        if 'gapDetail' in review:
            review['gapDetail'].pop('quoteService')
            review['gapDetail'].pop('heldActiveOverlap')
        data.update(review)

    root = archives.parents[3]
    lab = root/'research/model-lab/latest.json'
    if lab.is_file():
        record = json.loads(lab.read_bytes())
        metrics = record['stages']['7']['metrics']
        data.update(unanswered=metrics['unanswered'], scored=sum(v['n'] for v in metrics['forward'].values()),
                    missingAnswers=metrics['missing_answers'], forwardCounts={k:v['n'] for k,v in metrics['forward'].items()})
        events['model'] = f"{record['day']} 缺答{data['unanswered']} 可评{data['scored']}"
        events['model'] += ' '+sha256(json.dumps(metrics,sort_keys=True).encode()).hexdigest()[:12]
    exits = max((archives.parent.parent/'W05'/archives.name).glob('????-??-??/exits.json'), default=None)
    if exits:
        raw = exits.read_bytes()
        data['exits'] = json.loads(raw)['exits']
        data['exitThrough'] = exits.parent.name
        events['study'] = exits.parent.name+' '+sha256(raw).hexdigest()[:12]

    brief_file = max((root/'brief').glob('????-??-??.json'), default=None)
    if brief_file and brief_file.stem > data['marketDay']:
        from .brief import _stocks
        day = brief_file.stem
        brief = json.loads(brief_file.read_bytes())
        if brief['day']!=day:
            raise ValueError('简报日期不符')
        codes = set().union(*brief['groups'].values())
        page = root.parent/'复盘/个股分析.html'
        stocks, fallback, _ = _stocks(day, page.read_text('utf8') if page.is_file() else '')
        rows = {}
        with (root/'daily'/day/'market.csv').open(encoding='utf-8-sig',newline='') as stream:
            for row in csv.DictReader(stream):
                code = row['code']
                if code not in codes:
                    continue
                if row['trade_date']!=day or code in rows:
                    raise ValueError('收盘名单日期或代码不符')
                sector = stocks.get(code,{}).get('industry') or row['industry']
                rows[code] = [row['name'], sector if sector!='-' else '', float(row['pct'])]
        if rows.keys()!=codes:
            raise ValueError('收盘名单不齐')
        data.update(industry=(day,rows), industryFallback=fallback)
        events['industry'] = day+' '+sha256(json.dumps([rows,fallback],sort_keys=True).encode()).hexdigest()[:12]
    else:
        data['industryFallback'] = True
    return data


def record_close(folder, archives, *, day=None):
    """只在晚版封存后追加同日研究。正式目录只读，重跑保留原件。"""
    from scripts import release
    from .wealth_research import review_archive
    root = archives.parents[3]
    latest = root/'brief'/f'{day}.json' if day else max((root/'brief').glob('????-??-??.json'), default=None)
    if day and not latest.is_file():
        raise ValueError('缺当日收盘简报 '+day)
    if not latest:
        return None
    store = folder/'close-research'
    dest = store/latest.name
    if day is None and dest.exists():
        return '已记录 '+latest.stem
    day = latest.stem
    seals = list((archives/day).glob('final-*.json.gz'))
    if len(seals)!=1:
        return '等待唯一晚版 '+day
    raw = gzip.decompress(seals[0].read_bytes())
    report = json.loads(raw)
    digest = sha256(raw).hexdigest()
    if (seals[0].name!=f'final-{digest}.json.gz' or report['day']!=day or report['stage']!='final'
            or report['until']!='1500' or not report['receipt'] or release.read(latest)['day']!=day):
        raise ValueError('收盘研究原档不符')
    for key,value in report['inputs'].items():
        if key.startswith(f'daily/{day}/') and sha256((root/key).read_bytes()).hexdigest()!=value:
            raise ValueError('收盘档已修订，待复核')
    page = root.parent/'复盘/个股分析.html'
    if not page.is_file():
        return '等待个股页 '+day
    text = page.read_text('utf8')
    market = release.read(folder/'market.json') if (folder/'market.json').is_file() else {}
    if market and market.get('marketDay') != day:
        raise ValueError('财富行情与研究日期不符')
    binding = dict(final=digest, page=sha256(text.encode()).hexdigest(), brief=sha256(latest.read_bytes()).hexdigest(),
                   quoteVersion=market.get('quoteVersion'), decisionUpdated=market.get('decisionUpdated'),
                   financeVersion=market.get('financeVersion'), decisionId=market.get('decisionId'))
    if dest.exists():
        old = release.read(dest)
        if old['day'] != day or old['final'] != digest or old['mode'] != report['mode']:
            raise ValueError('原研究与晚版封存不符')
        if all(old.get(k) == v for k,v in binding.items()):
            return '已记录 '+day
        prior_version = store/'versions'/day/(sha256(dest.read_bytes()).hexdigest()+'.json')
        prior_version.parent.mkdir(parents=True, exist_ok=True)
        if not prior_version.exists():
            prior_version.write_bytes(dest.read_bytes())
    previous = max((p for p in store.glob('????-??-??.json') if p.stem<day),default=None)
    prior = release.read(previous)['history'] if previous else {}
    result = review_archive(root/'daily'/day,text,prior)
    result.update(**binding, mode=report['mode'],
                  issues=report['issues'], forward_eligible=False, previous=previous.stem if previous else None)
    store.mkdir(exist_ok=True)
    release.write(dest,result)
    return '新增研究 '+day


def run_once(folder, archives, *, strategy=False, assets=None):
    from scripts import release
    from .wealth_tasks import Office, stamp
    release.isolated(folder)
    state = folder/'trial-state.json'
    # 调度按整分钟启动，复评可精确到秒。等到本分钟的预约点再加锁，锁内重读确认。
    if state.exists():
        review = release.read(state)['tasks'].get('review')
        if review and review['state']=='排队':
            due = datetime.fromisoformat(review['deadline'])
            now = datetime.fromisoformat(stamp())
            if now < due and now.replace(second=0,microsecond=0)==due.replace(second=0,microsecond=0):
                time.sleep((due-now).total_seconds())
    with release.exclusive(folder):
        data = inputs(folder, archives)
        app = Office(state, data, history=True)
        count = 0
        while app.step():
            count += 1
        result = dict(events=data.get('events',{}), steps=count, tasks={k:v['state'] for k,v in app.tasks.items()},
                      research=record_close(folder,archives) if archives else None)
        if strategy:
            from .wealth_tracking import track
            result['strategy'] = track(folder,archives)
        if assets:
            from .wealth_assets import study
            result['assets'] = study(folder,assets)
        return result


if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('folder',type=Path)
    parser.add_argument('--archives',type=Path,required=True,help='W02 版本目录')
    parser.add_argument('--strategy',action='store_true',help='核对时延模拟与退出后各期限的独立样本')
    parser.add_argument('--assets',type=Path,help='按摘要封存的场内基金和全收益指数资料包')
    args = parser.parse_args()
    print(json.dumps(run_once(args.folder.resolve(),args.archives.resolve(),strategy=args.strategy,assets=args.assets),ensure_ascii=False))
