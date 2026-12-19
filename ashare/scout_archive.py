"""收盘初筛封存、历史重演和逐股盲审。重建网页只读，不调用模型。"""
import argparse
import hashlib
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from . import ai_relay, exchange_calendar, paths, scout

BJ = timezone(timedelta(hours=8))
BAD = (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError)
ROLES = {'study': '独立研究依据、反证和失效条件。', 'review': '独立反方复核，优先寻找资料矛盾和失效情景。'}
FORMAT = ('只研究，不给交易指令。返回对象，复制 day、code、version，finding 写判断，counter 写具体反证，'
          'verify 写待核条件，quote 原样引用一整条 evidence 字符串，verdict 选 继续研究、存疑、否决。')


def _now():
    return datetime.now(BJ)


def _date(day):
    d = date.fromisoformat(day)
    if str(d) != day or not exchange_calendar.is_session(d) or d > _now().date():
        raise ValueError('非已知交易日')
    return d


def _stamp(value):
    at = datetime.fromisoformat(value)
    if at.tzinfo is None or at > _now():
        raise ValueError('记录时间待核')
    return at.astimezone(BJ)


def _check_time(day, at, mode):
    if mode == 'seal' and str(at.date()) == day and '15:00' <= at.strftime('%H:%M') < '21:38':
        return
    if mode == 'replay' and str(at.date()) > day:
        return
    raise ValueError('事前仅限选股日北京时间 15:00 至 21:38 前，往日只能使用 replay 重演')


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()


def _sources(day, target):
    folder = paths.day_dir(day)
    files = [folder / f for f in ('summary.json', 'market.csv', 'midday.csv', 'midday.sha256', 'picks.csv',
                                    'zt.csv', 'zt.empty', 'source.txt', 'midday_source.txt', 'rebuild_snapshot.pending')]
    files.extend([paths.DATA / 'brief' / f'{day}.json', paths.DATA / 'decision/D1/plans' / f'{target}.json'])
    return {p.relative_to(paths.DATA).as_posix(): _digest(p.read_bytes()) for p in files if p.is_file()}


def _company(day, target, at, universe):
    file = paths.DATA / 'decision/D1/plans' / f'{target}.json'
    if not file.is_file():
        return {}, '缺对应 D1 预案'
    try:
        plan = json.loads(file.read_bytes())
        sealed = _stamp(plan['sealed'])
        if (plan['day'] != day or plan['target'] != target or str(sealed.date()) != day
                or sealed.hour < 15 or sealed > at):
            raise ValueError('日期冲突')
        companies = {}
        for row in plan['rows']:
            code = row['code']
            stock = universe.get(code)
            if not stock or not stock['groups']:
                continue
            # 只取业务证据，不带入模拟仓位、决策、数量或账本。
            fields = {k: row[k] for k in ('why', 'against', 'caution', 'missing')}
            if (code in companies or row['name'] != stock['name'] or row['close'] != round(stock['close'] * 100)
                    or (row.get('sector') and stock['industry'] and row['sector'] != stock['industry'])
                    or (row.get('net') is not None and stock['net'] is not None
                        and abs(float(row['net']) - stock['net']) > .01)
                    or not all(isinstance(v, list) and all(type(t) is str and t.strip() for t in v)
                               for v in fields.values()) or not fields['why']):
                companies[code] = {'issue': 'D1 个股资料重复、不完整或与收盘档冲突'}
            else:
                companies[code] = dict(sealed=plan['sealed'], **fields)
        return companies, ''
    except BAD:
        return {}, 'D1 日期或资料冲突'


def freeze(day, mode):
    if not paths.research_jobs():
        raise ValueError('当前实例未获研究授权')
    target = exchange_calendar.next_session(_date(day))
    if not target:
        raise ValueError('须已知下一交易日')
    _check_time(day, _now(), mode)
    sources = _sources(day, target)
    scan = scout.build(day)
    if not scan.get('universe'):
        raise ValueError('没有可核收盘初筛，无法封存')
    companies, issue = _company(day, str(target), _now(), scan['universe'])
    if sources != _sources(day, target):
        raise ValueError('封存期间资料发生变化')
    at = _now()
    _check_time(day, at, mode)
    data = dict(schema=1, day=day, target=str(target), mode=mode, at=at.isoformat(),
                program=_digest(Path(scout.__file__).read_bytes()), sources=sources, scan=scan,
                companies=companies, company_issue=issue)
    raw = _encode(data)
    version = _digest(raw)
    folder = paths.DATA / 'scout' / day / version
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / 'scan.json').open('xb') as f:
        f.write(raw)
    return version


def load(day, version):
    d = _date(day)
    if not re.fullmatch('[0-9a-f]{64}', version):
        raise ValueError('版本号无效')
    folder = paths.DATA / 'scout' / day / version
    raw = (folder / 'scan.json').read_bytes()
    data = json.loads(raw)
    if (_digest(raw) != version or data['schema'] != 1 or data['day'] != day or data['scan']['day'] != day
            or data['target'] != str(exchange_calendar.next_session(d))):
        raise ValueError('封存摘要或日期不符')
    _check_time(day, _stamp(data['at']), data['mode'])
    current = _sources(day, data['target'])
    data['changed'] = sorted(p for p in current.keys() | data['sources'].keys() if current.get(p) != data['sources'].get(p))
    data['version'] = version
    return data


def packet(data, code):
    scan = data['scan']
    stock = scan['universe'].get(code)
    if not stock or not stock['groups']:
        raise ValueError('不在此版本候选中')
    company = data['companies'].get(code, {'issue': data['company_issue'] or 'D1 未覆盖此股'})
    gaps = []
    if not stock['bar_ok']:
        gaps.append('日线缺失或收盘价冲突')
    if not scan['lists_ok']:
        gaps.append('四榜核对不完整')
    if stock['net'] is None or stock['pm'] is None:
        gaps.append('资金口径待核')
    if not stock['industry']:
        gaps.append('行业待核')
    elif not stock['current_industry']:
        gaps.append('沿用往日行业，分类变动待核')
    if 'issue' in company:
        gaps.append(company['issue'])
    gaps.extend(company.get('missing', []))
    evidence = []
    for row in scan['candidates']:
        if row['code'] == code:
            evidence.extend([row['group'] + ' · ' + row['reason'], row['risk']])
    evidence.extend(i['detail'] for i in scan['industries'] if i['name'] == stock['industry'])
    for field in ('why', 'against', 'caution'):
        evidence.extend(company.get(field, []))
    return dict(day=data['day'], target=data['target'], code=code, version=data['version'], mode=data['mode'],
                at=data['at'], stock=stock, flow_source=scan['flow_source'], evidence=list(dict.fromkeys(evidence)),
                company=company, gaps=gaps, coverage=scan['gaps'])


def _valid(answer, payload):
    return (isinstance(answer, dict) and all(answer.get(k) == payload[k] for k in ('day', 'code', 'version'))
            and all(isinstance(answer.get(k), str) and answer[k].strip() for k in ('finding', 'counter', 'verify'))
            and answer.get('quote') in payload['evidence'] and answer.get('verdict') in ('继续研究', '存疑', '否决'))


def _append(data, record):
    raw = _encode(record)
    file = paths.DATA / 'scout' / data['day'] / data['version'] / f'event-{_digest(raw)}.json'
    with file.open('xb') as f:
        f.write(raw)


def run(day, version, code, role):
    if not paths.research_jobs():
        raise ValueError('当前实例未获研究授权')
    if role in ROLES and not paths.enabled('relay'):
        raise ValueError('当前实例未启用外部模型')
    data = load(day, version)
    payload = packet(data, code)
    start = _now()
    if start < _stamp(data['at']):
        raise ValueError('研究时间早于封存')
    record = dict(day=day, version=version, code=code, role=role, started=start.isoformat())
    if role == 'missed':
        if start.date() <= date.fromisoformat(day):
            raise ValueError('仅在选股日之后登记本人明确错过的候选')
        _append(data, record)
        return '已登记错过'
    _check_time(day, start, data['mode'])
    if data['changed']:
        raise ValueError('原始资料有变动，请核对后另存新版本')
    instruction = ROLES[role] + FORMAT
    record.update(instruction=instruction, packet=payload, model='', answer=None)
    try:
        record['model'] = ai_relay.settings()['model']
        record['answer'] = ai_relay.ask(instruction, payload)
        if ai_relay.settings()['model'] != record['model']:
            raise ValueError('模型发生变化')
        record['status'] = '已返回' if _valid(record['answer'], payload) else '回执字段或引用不符'
        _encode(record['answer'])
    except BAD:
        record['answer'] = None
        record['status'] = '模型调用失败'
    record['ended'] = _now().isoformat()
    try:
        _check_time(day, _stamp(record['ended']), data['mode'])
    except ValueError:
        record['status'] = '过时返回'
    _append(data, record)
    return record['status']


def results(data, through):
    folder = paths.DATA / 'scout' / data['day'] / data['version']
    runs, missed, invalid = {}, {}, 0
    for file in folder.glob('event-*.json'):
        try:
            raw = file.read_bytes()
            r = json.loads(raw)
            start = _stamp(r['started'])
            code, role = r['code'], r['role']
            if (file.stem != 'event-' + _digest(raw) or r['version'] != data['version']
                    or r['day'] != data['day'] or start < _stamp(data['at'])):
                raise ValueError('记录与封存不符')
            if start.date() > through:
                continue
            expected = packet(data, code)
            if role == 'missed' and str(start.date()) > data['day']:
                missed[code] = r['started']
                continue
            end = _stamp(r['ended'])
            if end.date() > through:
                continue
            if (end < start or r['packet'] != expected or r['instruction'] != ROLES[role] + FORMAT):
                raise ValueError('输入或时点不符')
            _check_time(data['day'], start, data['mode'])
            try:
                _check_time(data['day'], end, data['mode'])
            except ValueError:
                r['status'] = '过时返回'
            if r['status'] == '已返回' and (not r['model'].strip() or not _valid(r['answer'], expected)):
                raise ValueError('答卷无法核实')
            runs.setdefault(code, []).append(r)
        except BAD:
            invalid += 1
    states = {}
    for code, history in runs.items():
        history.sort(key=lambda r: r['ended'])
        valid = [r for r in history if r['status'] == '已返回']
        study = [r for r in valid if r['role'] == 'study']
        review = [r for r in valid if r['role'] == 'review']
        independent = any(s['model'].strip().casefold() != r['model'].strip().casefold()
                          for s in study for r in review)
        reasons = list(packet(data, code)['gaps'])
        if data['mode'] != 'seal':
            reasons.append('历史重演')
        if data['changed'] or invalid:
            reasons.append('原件或回执待核')
        if not study:
            reasons.append('待研究')
        if not independent:
            reasons.append('缺不同模型的有效复核')
        if any(r['answer']['verdict'] != '继续研究' for r in valid):
            reasons.append('存在疑点或否决')
        states[code] = dict(history=history, studied=bool(study), reviewed=bool(review), independent=independent,
                            reasons=reasons, ready=not reasons)
    return dict(states=states, missed=missed, invalid=invalid)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    for action in ('seal', 'replay', 'pack', 'study', 'review', 'missed'):
        cmd = actions.add_parser(action)
        cmd.add_argument('day')
        if action not in ('seal', 'replay'):
            cmd.add_argument('version')
            cmd.add_argument('code')
    args = parser.parse_args()
    if args.action in ('seal', 'replay'):
        print(freeze(args.day, args.action))
    elif args.action == 'pack':
        print(json.dumps(packet(load(args.day, args.version), args.code), ensure_ascii=False))
    else:
        print(run(args.day, args.version, args.code, args.action))
