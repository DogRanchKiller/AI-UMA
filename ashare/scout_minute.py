"""首采绑定封存，每档按本机复核记录更新市场资格，不调用模型。"""
import json
from datetime import timedelta

from . import board, brief_changes, paths, scout_archive as store, scout_eligibility as gate
from .daily import _write_text


def include(plan, names, batch):
    """固定名单仅用末批空位。已占位的独立候选不重复计数。"""
    gate._require_research()
    gate._original(plan)
    source = next(brief_changes._prior_days(plan['day']), None)
    data = store.first_seal(source) if source else None
    if not data or data['mode'] != 'seal' or data['target'] != plan['day'] or data['changed']:
        return
    fixed = set(plan['codes'])
    entries = {}
    if data.get('independent') is True:
        for code, item in data['market'].items():
            if item['eligible'] is not True or item['status'] != '程序候选' or not item.get('entry'):
                continue
            name = data['scan']['universe'][code]['name']
            if (board.is_main(code) and board.tradable_name(name)
                    and board.clean_name(names.get(code, name)) == board.clean_name(name)
                    and not store.packet(data, code)['gaps']):
                entries[code] = item['entry']
    order = sorted(entries, key=lambda c: (-entries[c]['score'], -entries[c]['ratio'], c))
    extra = [c for c in order if c not in fixed]
    room = -len(plan['codes']) % batch
    plan['scout'] = dict(day=source, version=data['version'], existing=[c for c in order if c in fixed],
                         added=extra[:room], skipped=extra[room:])
    plan['codes'].extend(extra[:room])


def publish(plan, scheduled):
    """只认刚采的固定档。失败和撤回也替换上一档，避免沿用旧结论。"""
    gate._require_research()
    target = str(scheduled.date())
    folder = paths.DATA / 'minute' / target
    ref = plan.get('scout', {})
    doc = dict(schema=1, day=ref.get('day'), version=ref.get('version'), target=target,
               minute=scheduled.isoformat())
    try:
        gate._require(plan['day'] == target and plan['reconstructed'] is False and ref, '缺首采时绑定的事前封存')
        gate._original(plan)
        now = store._now()
        gate._require(now.replace(second=0, microsecond=0) == scheduled, '采集已跨分钟')
        gate._window(now)
        gate._require((folder / 'slots' / f'{scheduled:%H%M}.json').is_file(), '缺本档固定行情')
        has_plan = any(gate._plan_dir(ref).glob('*.json'))
        if not has_plan:
            events = paths.DATA / 'scout' / ref['day'] / ref['version']
            gate._require(any(events.glob('event-*.json')), '缺本机市场计划及研究回执')
        data = store.first_seal(ref['day'])
        gate._require(data and data['mode'] == 'seal' and data['version'] == ref['version'] and data['target'] == target
                      and not data['changed'], '首版封存或原件待核')
        gate._original(data)
        result = store.results(data, scheduled.date())
        if data.get('independent') and not has_plan and any(r['ready'] for r in result['states'].values()):
            from . import scout_pipeline
            approval = paths.HOME/'scout-approvals'/data['version']/f'{scheduled:%Y%m%d-%H%M}.json'
            checks = None
            if approval.is_file():
                checks = json.loads(approval.read_bytes(), object_pairs_hook=gate._unique)
                gate._require(checks.keys() <= set(ref['existing'] + ref['added']), '复核名单与首采不符')
                for check in checks.values():
                    gate._original(check)
            fixed = None
            if checks is None and (paths.HOME/'scout-approvals/market.json').is_file():
                fixed = set(ref['existing'] + ref['added'])
            scout_pipeline.plan(data['day'], checks=checks, fixed=fixed)
        value = gate.evaluate(data, result, scheduled.date())
        if not value['reasons']:
            gate._require(value['minute'] == doc['minute'] and set(value['plans']) <= set(plan['codes']),
                          '本档固定行情或名单不符')
            if data.get('independent'):
                gate._require(set(value['plans']) <= set(ref['existing'] + ref['added']), '计划不在首采独立候选内')
        doc['eligibility'] = value
    except gate.BAD as exc:
        reason = str(exc) if isinstance(exc, gate._Blocked) else '分钟资格原件待核'
        doc['eligibility'] = dict(reasons=[reason], plans={})
    _write_text(store._encode(doc).decode(), folder / 'scout-eligibility.json')


def notice(scheduled):
    """从原始凭证重新核验，只发布当前分钟、首采名单内有效的市场首选。"""
    from . import exchange_calendar
    target = str(scheduled.date())
    now = store._now()
    if (now.replace(second=0, microsecond=0) != scheduled or not exchange_calendar.is_session(now.date())
            or not paths.research_jobs() or not paths.enabled('notify')):
        return None
    folder = paths.DATA/'minute'/target
    plan = json.loads((folder/'plan.json').read_bytes(), object_pairs_hook=gate._unique)
    ref = plan.get('scout')
    if not ref or plan['day'] != target or plan['reconstructed'] is not False:
        return None
    gate._original(plan)
    cached = read(ref['day'], ref['version'])
    if cached.get('minute') != scheduled.isoformat() or cached.get('reasons'):
        return None
    data = store.first_seal(ref['day'])
    if not data or data['version'] != ref['version'] or not data.get('independent'):
        return None
    result = store.results(data, now.date())
    value = gate.evaluate(data, result, now.date())
    if value.get('minute') != cached['minute'] or value.get('reasons') or value['plans'] != cached['plans']:
        return None
    choices = [(p['rank'], c) for c, p in value['plans'].items() if not p['reasons']
               and c in plan['codes'] and c in ref['existing'] + ref['added']]
    if not choices:
        return None
    _, code = min(choices)
    _, digest, batch = gate._latest(gate._plan_dir(data), '市场计划', now)
    p = batch['plans'][code]
    end = min(gate._time(p['until']), scheduled + timedelta(minutes=1))
    name = data['scan']['universe'][code]['name']
    rows = [[f'市场首选 · {name} {code[2:]}', f"{scheduled:%H:%M} 的市场判断，仅本分钟有效。新报价、触及保护价或卖一变化须重核。"],
            ['价格与费用', f"卖一 {p['price']/100:.2f} 元，保护价 {p['stop']/100:.2f} 元，一手预计买入费用含滑点 {p['fee']/100:.2f} 元。"],
            ['选择依据', p['why'][:120]], ['独立研究与反证', p['fit'][:200]],
            ['风险复核', p['risk']['basis'][:160]], ['适用范围', '仅市场比较，未核对个人账户和实际成交条件。']]
    return dict(day=target, minute=scheduled.isoformat(), until=end.isoformat(), digest=digest,
                report=[target, scheduled.strftime('%Y-%m-%d %H:%M'), rows])


def read(day, version):
    """按选股日和封存版本读取今天的 eligibility，供本机页面生成器使用。"""
    try:
        gate._require_research()
        now = store._now()
        target = str(now.date())
        folder = paths.DATA / 'minute' / target
        doc = json.loads((folder / 'scout-eligibility.json').read_bytes(), object_pairs_hook=gate._unique)
        gate._original(doc)
        gate._require(doc['schema'] == 1 and doc['day'] == day and doc['version'] == version
                      and doc['target'] == target, '分钟资格日期或版本不符')
        value = doc['eligibility']
        gate._original(value)
        if value['reasons']:
            return dict(reasons=value['reasons'], plans={})
        slot = gate._time(doc['minute'])
        gate._require(value['accountDay'] == target and value['minute'] == doc['minute']
                      and slot <= gate._time(value['checked']) <= now < gate._time(value['refresh'])
                      and gate._time(value['refresh']) == slot + timedelta(minutes=2)
                      and gate._window(now) == gate._window(slot) and slot == gate._latest_slot(doc, now)
                      and (folder / 'slots' / f'{slot:%H%M}.json').is_file(), '分钟资格过时或新档待核')
        for row in value['plans'].values():
            gate._original(row)
            if not row['reasons'] and now >= gate._time(row['until']):
                row['reasons'].append('市场计划已过期')
        return value
    except gate.BAD as exc:
        return dict(reasons=[str(exc) if isinstance(exc, gate._Blocked) else '分钟资格缺失或无法读取'], plans={})
