"""多来源金融中心。默认离线，实时试采只写独立证据库。"""
import argparse
from datetime import date, datetime
import hashlib
import json
from pathlib import Path

from . import board, exchange_calendar, link_router, link_store, paths, run_status


def _inputs(day, extra):
    folder = paths.day_dir(day)
    files = {p.name: p for p in folder.glob('*.csv') if p.stem in (
        'market','auction','midday','dt','zt','zb','yzt')}
    for name in ('source.txt','midday_source.txt','summary.json'):
        if (folder/name).is_file():
            files[name] = folder/name
    prior = link_router.previous(day)
    if prior:
        f = paths.day_dir(prior)/'market.csv'
        if f.is_file():
            files['previous/market.csv'] = f
    supplement = paths.DATA/'supplement-close'/f'{day}-sources'
    for name in ('market.candidate.csv','provenance.json','checks.json','indices.json'):
        if (supplement/name).is_file():
            files['supplement/'+name] = supplement/name
    files.update({k:v for k,v in extra.items() if v is not None})
    result = {}
    for label, f in files.items():
        with f.open('rb') as stream:
            result[label] = hashlib.file_digest(stream, 'sha256').hexdigest()
    return result


def _quality(name, data):
    if name == 'indices':
        return ('ok', '') if data['rows'] else ('missing', '缺同日指数')
    if name.startswith('coverage/'):
        return 'observation', '仅核对代码覆盖，无逐行时标'
    if name == 'bars':
        return data['status'], '' if data['status'] == 'ok' else '分钟数据缺失或不完整'
    if name == 'pools':
        if data['status'] != 'observed':
            return ('partial' if data['status'] == 'partial' else 'missing'), data['status']
        if any(p['price_only'] or p['pool_only'] or p['unverified'] for p in data['pools'].values()):
            return 'partial', '原池与价量存在差异或未核对项'
        if data['yesterday']['count'] is None or data['yesterday']['partial_recovery']:
            return 'partial', '昨日涨停名单不完整'
        return 'ok', ''
    gaps = [k for k in data['gaps'] if k != 'online']
    if name == 'flows':
        if not data['sources']:
            return 'missing', '缺可核对资金'
        if not any(b['day'] for b in data['sources'].values()):
            return 'observation', '仅有无时标榜单'
    elif name == 'auction':
        if not data['count']:
            return 'missing', '没有有效竞价或逐笔样本'
        gaps.extend(k for k in data['issues'] if k != '名称过滤')
    elif name == 'history':
        gaps.extend(data['missing'])
        if data['missing_sessions']:
            gaps.append('日包缺档')
    return ('partial', '、'.join(gaps)[:150]) if gaps else ('ok', '')


def _research(rec, codes, files, online, slot):
    from . import link_auction, link_bars, link_flows, link_history, link_pools, link_quotes
    day = rec.day
    books = []
    if online and codes and not files.get('auction'):
        for start in range(0, len(codes), 60):
            batch = codes[start:start+60]
            books.extend(rec.call('books/tencent', lambda: link_auction.collect_five(day, batch, slot=slot),
                                  requested=len(batch), measure=len, online=True, individual=True) or [])
    tasks = {
        'flows': lambda: link_flows.run(day, online=online, probe=files.get('probe'), recorder=rec),
        'auction': lambda: link_auction.run(day, file=files.get('auction'), books=books),
        'indices': lambda: link_quotes.indices(day, slot=slot if online else None),
        'bars': lambda: link_bars.run(day, codes=codes, online=online, file=files.get('bars')),
        'pools': lambda: link_pools.run(day, file=files.get('pools')),
        'history': lambda: link_history.run(day, file=files.get('history'), online=online),
    }
    for name, fetch in tasks.items():
        rec.call(('collect/' if online else 'replay/')+name, fetch, assess=lambda data: _quality(name, data),
                 online=online and name == 'indices')


def _coverage(rec, universe):
    from . import link_quotes
    listings = {}
    for provider in ('tencent','sina'):
        name = 'coverage/'+provider
        data = rec.call('collect/'+name, lambda: link_quotes.coverage(provider), online=True,
                        measure=lambda x:x['unique'], assess=lambda x:_quality(name,x))
        if data:
            listings[provider] = {c for c in data['codes'] if board.is_main(c)}
    differences = None
    if len(listings) == 2:
        differences = sorted(listings['tencent'] ^ listings['sina'])
    return dict(main_counts={p:len(v) for p,v in listings.items()}, differences=differences,
                absent={p:sorted(set(universe)-v) for p,v in listings.items()})


def collect(db, day, *, codes=(), online=False, compare=False, files=None, coverage=False,
            quotes_only=False, resume=None):
    when = date.fromisoformat(day)
    if when.isoformat() != day or exchange_calendar.is_session(when) is not True:
        raise ValueError('仅接受日历已确认的交易日 YYYY-MM-DD')
    clock = datetime.now(link_store.BJ)
    if when > clock.date() or online and when != clock.date():
        raise ValueError('实时试采仅限北京时间当天，回放不接受未来日期')
    slot = link_router.slot_at(clock) if online else 'close'
    mode = 'live' if online else 'replay'
    files = files or {}
    inputs = _inputs(day, files)
    rec = link_store.Recorder(db, day)
    prior = None
    if resume:
        old = link_store.read(db, resume)
        if (old['day'], old['slot'], old['mode']) != (day, slot, mode) or slot == 'intraday':
            raise ValueError('补采须为同日同档，盘中滚动报价不能跨批沿用')
        if not online and any(inputs.get(k) != v for k,v in old['inputs'].items()):
            raise ValueError('回放原档已变化，请重建新批次')
        prior = old['snapshot']['quotes']
        universe = sorted(set(prior).union(old['snapshot']['missing']))
        basis = old['basis']
        if codes and set(codes) != set(universe):
            raise ValueError('续采不能更改原批次的股票范围')
        for digest in set(old['evidence'].values()):
            rec.evidence['prior/'+digest] = digest
    else:
        universe, basis = link_router.universe(day, codes, online)
    feeds = link_router.live_feeds(slot) if online else link_router.archived_feeds(day)
    snapshot = link_router.route(rec, universe, feeds, slot=slot, cutoff=clock if online else None,
                                 compare=compare, prior=prior, clock=(lambda: datetime.now(link_store.BJ)) if online else None)
    if resume:
        for conflict in old['snapshot']['conflicts']:
            if conflict not in snapshot['conflicts']:
                snapshot['conflicts'].append(conflict)
    if not quotes_only:
        _research(rec, universe if basis == '指定代码' else [], files, online, slot)
    listings = _coverage(rec, universe) if coverage and online else None
    if inputs != _inputs(day, files):
        raise ValueError('采集期间输入原档发生变化，未发布本批')
    if slot == 'intraday':
        link_router.expire(snapshot, day, datetime.now(link_store.BJ))
    issues = [e['endpoint'] for e in rec.events if e['outcome'] not in ('ok','observation')]
    if resume and online:
        # 补齐股票不代表原来的两个来源都已核齐。
        issues.extend(i for i in old['issues'] if i.startswith('quote/') and i not in issues)
    if snapshot['missing']:
        issues.append('报价缺口')
    if snapshot['conflicts']:
        issues.append('多源差异')
    if listings and (listings['differences'] or any(listings['absent'].values())):
        issues.append('榜单覆盖差异')
    report = dict(day=day, slot=slot, mode=mode, basis=basis, inputs=inputs, resume=resume,
                  started=clock.isoformat(), completed=link_store.now(), snapshot=snapshot,
                  events=rec.events, evidence=rec.evidence, issues=issues, listings=listings,
                  use='隔离试采' if online else '事后核验，不计入事前研究或模拟交易')
    key = link_store.publish(db, report)
    return key, report


def close_check(db, day):
    now = datetime.now(link_store.BJ)
    if str(now.date()) != day or link_router.slot_at(now) != 'close':
        raise ValueError('收盘对照仅限当日收盘后')
    rows = db.execute("SELECT digest FROM reports WHERE day=? AND mode='live' AND slot='close' ORDER BY id DESC",
                      (day,))
    for row in rows:
        key = row['digest']
        prior = link_store.read(db, key)
        if prior['basis'] == '指定代码' or (not prior['resume'] and len(prior['snapshot']['steps']) < 2):
            continue
        if not prior['snapshot']['missing']:
            return key, prior
        return collect(db, day, online=True, quotes_only=True, resume=key)
    return collect(db, day, online=True, quotes_only=True, compare=True)


def summary(key, report):
    snap = report['snapshot']
    return dict(batch=key, day=report['day'], mode=report['mode'], slot=report['slot'],
                use=report['use'], basis=report['basis'], expected=snap['expected'], received=snap['received'],
                missing=len(snap['missing']), conflicts=len(snap['conflicts']), steps=snap['steps'],
                issues=report['issues'], listings=report.get('listings'), sections=list(report['evidence']),
                checks=[{k:e[k] for k in ('endpoint','outcome','reason')} for e in report['events']])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('day', nargs='?')
    parser.add_argument('--online', action='store_true', help='交易日手动试采')
    parser.add_argument('--close-check', action='store_true', help='与 --online 合用，收盘首次全主板多源对照，后续仅补缺口')
    parser.add_argument('--codes', nargs='+', help='例如 sh600000 sz000001')
    parser.add_argument('--compare', action='store_true', help='交叉对照全部备用源')
    parser.add_argument('--coverage', action='store_true', help='另查全市场榜单覆盖')
    parser.add_argument('--quotes-only', action='store_true')
    parser.add_argument('--resume', help='沿用同一交易日同一时段已核验报价')
    parser.add_argument('--read', help='校验并读取已发布的批次摘要或明细')
    parser.add_argument('--section', help='snapshot 或指定证据名称')
    parser.add_argument('--health', action='store_true')
    for name in ('probe','auction','bars','pools','history'):
        parser.add_argument('--'+name, type=Path)
    args = parser.parse_args(argv)
    with link_store.database() as db:
        if args.health:
            out = link_store.health(db)
        elif args.read:
            report = link_store.read(db, args.read)
            if args.section == 'snapshot':
                out = report['snapshot']
            elif args.section:
                out = link_store.get(db, report['evidence'][args.section])
            else:
                out = report
        else:
            if not args.day:
                parser.error('需要指定日期')
            files = {k:getattr(args, k) for k in ('probe','auction','bars','pools','history')}
            if args.close_check:
                if not args.online or args.codes or args.resume or args.coverage or any(files.values()):
                    parser.error('收盘对照需 --online，自动确定股票范围和续采批次')
                key, report = close_check(db, args.day)
            else:
                key, report = collect(db, args.day, codes=args.codes or (), files=files, online=args.online,
                                      compare=args.compare, coverage=args.coverage,
                                      quotes_only=args.quotes_only, resume=args.resume)
            out = summary(key, report)
            if args.online:
                detail = f"{args.day} {report['slot']} 报价 {out['received']}/{out['expected']}，{key[:12]}"
                run_status.record('market-links', 'error' if report['issues'] else 'ok',
                                  detail+' '+'、'.join(report['issues']))
    print(json.dumps(out, ensure_ascii=False, allow_nan=False))
    return 1 if not (args.health or args.read) and not out['received'] else 0


if __name__ == '__main__':
    raise SystemExit(main())
