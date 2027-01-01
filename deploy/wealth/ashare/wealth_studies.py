"""成绩页按需读取事前研究与事后对照。只向登录页提供摘要。"""
from datetime import date, datetime
import json
from math import isfinite
import re

from . import assets, evo_governance, evo_store, exchange_calendar, finance_packet, sources
from .million_exits import HORIZONS


def _outcomes(root, day, now, stocks, study):
    # 只对照事前范围。逐日核对昨收，停牌、缺档和权息不衔接的路径不计入涨跌。
    chosen = {r['code'] for r in study['ranked']}
    excluded = study['excluded']
    if chosen & excluded.keys() or chosen | excluded.keys() != stocks.keys():
        raise ValueError('研究范围与初筛不一致')
    start = {c:round(s['close']*100) for c,s in stocks.items() if s.get('close') and s['close'] > 0}
    last = start
    day = date.fromisoformat(day)
    rows = []
    gap = ''
    for n in range(1, HORIZONS[-1]+1):
        day = exchange_calendar.next_session(day) if day else None
        if not day:
            gap = '日历待核'
        elif day > now.date() or day == now.date() and now.hour < 15:
            gap = '未到期'
        elif last:
            folder = root/'daily'/str(day)
            meta = folder/'summary.json'
            summary = json.loads(meta.read_bytes()) if meta.is_file() else {}
            frame = sources.saved_table(folder/'market.csv', require_date=True)
            if (frame is None or summary.get('partial_snapshot') or '快照只取到' in str(summary.get('source'))
                    or (folder/'rebuild_snapshot.pending').exists()):
                last, gap = {}, f'{day} 收盘档待核'
            else:
                last = {q.code:round(q.close*100) for q in frame.itertuples()
                        if q.code in last and q.volume > 0 and 0 < q.close and isfinite(q.close)
                        and isfinite(q.preclose) and round(q.preclose*100) == last[q.code]}
                if not last:
                    gap = '无连续可比收盘价'
        if n not in HORIZONS:
            continue
        if gap:
            rows.append(dict(n=n, issue=gap))
            continue
        lost = [c for c in chosen & last.keys() if last[c] < start[c]]
        missed = [c for c in excluded.keys() & last.keys() if last[c] > start[c]]
        cases = []
        for codes, label in ((lost,'入选后下跌'), (missed,'未选后上涨')):
            if codes:
                c = min(codes, key=lambda c:(-abs(last[c]/start[c]-1),c))
                reason = excluded[c] if c in excluded else next(r['reason'] for r in study['ranked'] if r['code']==c)
                cases.append(dict(code=c, name=stocks[c]['name'], kind=label, change=last[c]/start[c]-1,
                                  reason=reason))
        rows.append(dict(n=n, day=str(day), lost=len(lost), missed=len(missed), cases=cases,
                         ranked=len(chosen & last.keys()), rejected=len(excluded.keys() & last.keys()),
                         unknown=len(stocks)-len(last)))
    return rows


def _daily(root, day, now):
    scan = finance_packet.scan_at(root, day, now)
    version = scan.get('finance_version')
    if not re.fullmatch('[0-9a-f]{64}',version or ''):
        return dict(status='初筛时点或资料版本待核')
    path = root/'ai_million/studies'/day/(version+'.json')
    if not path.is_file():
        return dict(status='已有初筛，暂无主动研究回执')
    saved = json.loads(path.read_bytes())
    if saved['model'] != 'decision':
        return dict(status='隔离研究，不计入每日结果')
    if saved['version'] != version or datetime.fromisoformat(saved['at']) > now:
        raise ValueError('研究回执版本或时点待核')
    if 'study' not in saved:
        return dict(status=saved['status'], version=version)
    study = saved['study']
    if (study['day'] != day or study['version'] != version or datetime.fromisoformat(study['cutoff']) > now):
        raise ValueError('研究资料或时点待核')
    if (root.parent/'unified_enabled').is_file():
        from . import close_proof
        if not close_proof.verified_study(saved,scan,study.get('decision',{}),data=root):
            status = study['status'] if study['status'] in ('研究失败','缺资料','缺答降级') else '研究回执待核'
            return dict(status=status+'，不计正式结果',version=version)
    if 'decision' in study:
        proof = dict(saved['panel'], calls=saved['attempts'][-1][-1]['members'])
        if not proof.pop('id') == study['decision']['id'] == evo_store.digest(proof) or proof['version'] != version:
            raise ValueError('联合研究回执待核')
    stocks = scan['universe']
    reasons = study['excluded']
    return dict(status=study['status'], version=version, decision=study.get('decision',{}).get('id'),
                reason=study['reason'], scanned=len(stocks), comparable=study['comparable'],
                ranked=[dict(code=r['code'],name=r['name'],reason=r['reason']) for r in study['ranked']],
                removed=[dict(code=c,name=stocks[c]['name'],reason=reasons[c]) for c in study['profiles'] if c in reasons],
                outcomes=_outcomes(root, day, now, stocks, study))


def _exits(root, now):
    path = root/'research/million-exits/latest.json'
    if not path.is_file():
        return dict(issue='暂无日结退出对照')
    report = json.loads(path.read_bytes())
    if report['version'] != 'exit-v1' or report['day'] > str(now.date()):
        raise ValueError('退出对照版本或日期不符')
    groups = []
    for group in reversed(report['groups']):
        event = group['event']
        if event['model'] == '隔离验证':
            continue
        item = dict(day=event['day'], code=event['code'], issue=group.get('issue'))
        groups.append(item)
        if item['issue']:
            continue
        item.update(route=group['route'], reason=group['route_reason'], gaps=group['gaps'], paths={})
        for k,s in group['strategies'].items():
            if not s['applicable']:
                item['paths'][k] = dict(issue=s['reason'])
                continue
            orders = s['daily'][0]['orders']
            item['paths'][k] = dict(partial=any(o['qty'] < o['requested'] for o in orders),
                values=[None if r is None else [r['net_return'],None if r['vs_hold_fen'] is None else
                                               r['vs_hold_fen']/group['initial_fen']] for r in
                        (s['horizons'][str(n)] for n in HORIZONS)])
    return dict(day=report['day'], groups=groups, issue=report.get('issue'))


def _versions(root, now):
    book = evo_store.Book(data_root=root)
    rows = []
    for v in reversed(book.versions.values()):
        if v['registered'] > str(now.date()):
            continue
        verdict = evo_governance.assess(v, str(now.date()))
        rows.append(dict(name=v['spec']['name'], version=v['version'], reason=verdict['reason'],
                         level=verdict['level'], history=len(v['training']), independent=len(v['independent']),
                         forward=len(v['forward'])))
    return rows


def overview(root, now, selected=None):
    dates = sorted({p.parent.name for p in (root/'automation').glob('????-??-??/20[14]5-scout-local.json')
                    if p.parent.name <= str(now.date())}, reverse=True)
    if selected is not None and selected not in dates:
        raise ValueError('日期不在研究档案中')
    day = selected or next(iter(dates), None)
    result = dict(days=dates, day=day, gates=evo_governance.criteria(), horizons=HORIZONS,
                  archive=json.loads(assets.text('research-rounds.json')))
    for key, read in [('daily', _daily), ('exits', _exits), ('versions', _versions)]:
        try:
            if key == 'daily':
                result[key] = read(root, day, now) if day else dict(status='暂无初筛档案')
            else:
                result[key] = read(root, now)
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            result[key] = None
    return result
