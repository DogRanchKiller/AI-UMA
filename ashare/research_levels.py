"""逐股研究进度和事前资格。只有 L4、L5 可交给账户评估新增风险。"""
from datetime import date, datetime
import json
import re

from . import board, evo_store, exchange_calendar, paths


STRATEGY_CHANGED = '事前策略已撤回、换版或失效，停止新增仓位'
UNPROVEN = '正式资格或原始资料待核'


def _strategies(scan, until, *, data=None, replay=False):
    from . import scout_eligibility as gate
    data = paths.DATA if data is None else data
    cutoff = datetime.fromisoformat(scan['at'])
    result = {}
    for folder in sorted((data/'scout-eligibility/strategies').glob('*')):
        try:
            at, digest, row = gate._latest(folder, '策略准入凭证', cutoff, replay=replay)
            gate._validate_strategy(row, at, data=data, as_of=cutoff if replay else None)
            if (row['id'] == folder.name and row['status'] == 'active' and gate._time(row['expires']) > until):
                result.setdefault(row['group'], []).append(dict(id=row['id'], digest=digest))
        except gate.BAD:
            continue
    return result


def _gaps(stock, refs, day):
    gaps = []
    quote = stock.get('quote', {})
    other = stock.get('independent', {})
    if stock.get('conflict') or not quote.get('value', {}).get('amount'):
        gaps.append('正式收盘量价额待核')
    if not stock.get('paired') or not other.get('source') or other['source']==quote.get('source'):
        gaps.append('独立行情交叉待核')
    if not stock.get('industry'):
        gaps.append('当日行业待核')
    flow = stock.get('flow', {})
    if flow.get('value', {}).get('net') is None or not flow.get('published'):
        gaps.append('全天净额或发布时间待核')
    if 'quote' not in refs or not {'flow','financial'}.intersection(refs):
        gaps.append('缺价格与资金或经营联合依据')
    required = {'quote','flow','industry','independent'} | {'financial','titles','valuation'}.intersection(refs)
    for key in required:
        if key in stock and (stock[key].get('received') or '')[:10] != day:
            gaps.append(key+' 非当日核查')
    if 'notices' in refs:
        gaps.append('原件正文待核')
    if 'titles' in refs:
        gaps.append('仅公告标题待核')
    return sorted(gaps)


def classify(scan, finance, study, saved, until, *, data=None, replay=False):
    panel = saved.get('panel', {})
    screened = {c for batch in study['rounds'] for c in batch['codes']}
    levels = {c:'L1' if c in screened else 'L0' for c in scan['universe']}
    issues = list(panel.get('issues', []))
    if not panel:
        issues.append('缺三方深研回执')
    elif (panel['digest'] != study['digest'] or panel['version'] != finance['version']
          or panel['cutoff'] != finance['cutoff'] or panel['decisions'].keys() != study['profiles'].keys()):
        raise ValueError('深研资料或时点不符')
    screens = [c for attempt in saved['attempts'] for c in attempt if c['stage']=='发现']
    costs = [panel.get('cost_fen'), *(c.get('cost_fen') for c in screens)]
    total = sum(costs) if all(type(v) is int and v>=0 for v in costs) else None
    verified = panel.get('verified') is True and not issues and saved['model']=='decision'
    for code, verdict in panel.get('decisions', {}).items():
        if verdict['opinions']:
            levels[code] = 'L3' if verified else 'L2'
    strategies = _strategies(scan, until, data=data, replay=replay) if verified and study['ranked'] else {}
    formal, blocked, certificates = [], {}, {}
    for row in study['ranked']:
        code = row['code']
        q = scan['universe'][code]
        problems = _gaps(finance['stocks'][code], row['refs'], scan['day'])
        if not verified:
            problems.append('独立复核待核')
        if not board.is_main(code) or not board.tradable_name(q['name']):
            problems.append('不在可选主板范围')
        certs = [cert for group in q.get('groups', ()) for cert in strategies.get(group, ())]
        if not certs:
            problems.append('缺匹配的事前策略准入凭证')
        if problems:
            blocked[code] = problems
        else:
            levels[code] = 'L4'
            certificates[code] = certs
            formal.append(row)
    leaders = [r['code'] for r in formal if r['rank_sum']==formal[0]['rank_sum']]
    first = leaders[0] if len(leaders)==1 else None
    if first:
        levels[first] = 'L5'
    return dict(levels=levels, counts={f'L{i}':sum(v>=f'L{i}' for v in levels.values()) for i in range(6)},
                verified=verified, issues=issues, cost_fen=total, blocked=blocked, certificates=certificates,
                formal=[r['code'] for r in formal], first=first, tied=leaders if not first else [])


def issue(data, saved, scan):
    """在用时按原金融包重算，撤回、替换、证据丢失均不能沿用原 L4/L5。"""
    study = saved['study']
    q = study['qualification']
    if not q.get('formal'):
        return '' if (q.get('formal') == [] and q.get('certificates') == {} and q.get('first') is None
                      and not any(level in ('L4','L5') for level in q['levels'].values())) else UNPROVEN
    try:
        version = scan['finance_version']
        day = date.fromisoformat(scan['day'])
        until = datetime.fromisoformat(f'{exchange_calendar.next_session(day)}T15:00:00+08:00')
        if not re.fullmatch('[0-9a-f]{64}', version) or study['decision']['until'] != until.isoformat():
            return UNPROVEN
        packet = json.loads((data/'finance-packets'/str(day)/(version+'.json')).read_bytes())
        if (evo_store.digest(packet) != version or packet['day'] != str(day)
                or packet['market_sha256'] != scan.get('market_sha256')
                or datetime.fromisoformat(packet['cutoff']) > datetime.fromisoformat(scan['at'])
                or packet['scan_digest'] != evo_store.digest({k:scan.get(k) for k in
                    ('universe','research','flow_source','quote_source')})):
            return UNPROVEN
        finance = dict(packet, version=version)
        if classify(scan, finance, study, saved, until, data=data) == q:
            return ''
        # 只为区分事后失效与原件缺失重放封存时点，不将旧资格交还新增入口。
        if classify(scan, finance, study, saved, until, data=data, replay=True) == q:
            return STRATEGY_CHANGED
        return UNPROVEN
    except (KeyError, TypeError, ValueError, OSError, AttributeError, OverflowError):
        return UNPROVEN
