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
    if at.tzinfo is None:
        raise ValueError('封存时间缺时区')
    at = at.astimezone(BJ)
    if mode == 'seal' and str(at.date()) == day and '15:00' <= at.strftime('%H:%M') < '21:38':
        return
    if mode == 'replay' and str(at.date()) > day:
        return
    raise ValueError('事前仅限选股日北京时间 15:00 至 21:38 前，往日只能使用 replay 重演')


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode()


def _sources(day, target, *, market=False):
    folder = paths.day_dir(day)
    files = [folder / f for f in ('summary.json', 'market.csv', 'midday.csv', 'midday.sha256', 'picks.csv',
                                    'zt.csv', 'zt.empty', 'source.txt', 'midday_source.txt', 'rebuild_snapshot.pending')]
    files.extend([paths.DATA / 'brief' / f'{day}.json', paths.DATA / 'decision/D1/plans' / f'{target}.json'])
    files.append(paths.DATA / 'decision' / f'{day}.json')
    return {p.relative_to(paths.DATA).as_posix(): _digest(p.read_bytes()) for p in files if p.is_file()}


def _company(day, target, at, universe, *, market=False):
    file = paths.DATA / 'decision/D1/plans' / f'{target}.json'
    if not file.is_file():
        return {}, '缺对应 D1 预案'
    try:
        plan = json.loads(file.read_bytes())
        sealed = _stamp(plan['sealed'])
        if (plan['day'] != day or plan['target'] != target or str(sealed.date()) != day
                or sealed.hour < 15 or sealed > at or market and plan.get('version') not in (1, 2)):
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


def _market_scan(day, scan, discovery, companies, issue):
    """只做市场侧逐股核对。沿用方法、反证和一手情景，不进入账户分配。"""
    from . import decision_auto, decision_feed, evidence

    desk = discovery['desk']
    if day != desk['day'] or day != discovery['dates'][-1]:
        raise ValueError('市场截面日期不符')
    market = discovery['market'][day]
    feed = decision_feed.read(day, previous_funds=False)
    at = decision_feed.batch_time(feed.get('updated'))
    if not at or str(at.date()) != day or at.hour < 15 or at > _now():
        raise ValueError('当日决策补数时间待核')
    feed.update(complete=market['complete'], values={})
    flows = evidence.flows(day)
    stocks = desk['stocks']
    if 'classification' in scan:
        import numpy as np
        from . import horizons
        # 同一批股票重算同行相对收益，避免混用旧行业的同行中位数。
        sectors = [scan['universe'].get(c, {}).get('industry', '') for c in stocks]
        returns = np.array([q.get('r20') for q in stocks.values()], dtype=float)
        peers, _ = horizons._relative(returns, np.array(sectors, dtype=str))
        stocks = {c: dict(q, industry=sector, peer20=float(p) if np.isfinite(p) else None)
                  for (c, q), sector, p in zip(stocks.items(), sectors, peers)}
    context = dict(day=day, stocks=stocks, breadth=desk['breadth'], feed=feed, flows=flows)
    environment = decision_auto._market(context)
    records = {}
    independent = issue == '缺对应 D1 预案'
    for code, stock in scan['universe'].items():
        if not stock['groups']:
            continue
        q = stocks.get(code)
        if not q or q['name'] != stock['name'] or abs(q['close'] - stock['close']) > .0001:
            records[code] = dict(status='待核', eligible=False, reasons=['同日行情不符'])
            continue
        q = dict(q, lists=market['lists'].get(code), series=discovery['price'].get(code, []))
        feed['values'][code] = decision_feed.multiples(q['close'], feed['quotes'].get(code, {}), feed['reports'].get(code, {}))
        row = decision_auto._assess(context, code, q)
        missing, against = row['missing'], list(row['against'])
        if stock['industry'] != q['industry'] or not stock['current_industry']:
            missing.append('当日行业待核')
        if not stock['bar_ok']:
            missing.append('收盘日线待核')
        if not scan['lists_ok'] or not feed['complete']:
            missing.append('四榜完整性待核')
        flow = flows.get(code, {})
        if any(stock[k] is None or flow.get(k) is None or abs(stock[k]-flow[k]) > .01 for k in ('net', 'pm')):
            missing.append('资金口径待核')
        if not missing and not against:
            if row['method'] == '观察':
                against.append('量价或中长期条件未满足')
            elif not environment['limit']:
                against.append(environment['label'])
            else:
                peers = [other['pct'] for c, other in stocks.items() if c != code and other['industry'] == q['industry']]
                decision_auto._compare_entry(row, q, flow, peers, desk['overhead'].get(code))
                if not missing and row.get('reason'):
                    against.append(row['reason'])
        if independent:
            companies[code] = dict(source='同日决策补数', updated=feed['updated'], why=row['why'],
                                   against=against, caution=row['caution'], missing=missing)
        else:
            company = companies.get(code, {'issue': issue or 'D1 未覆盖此股'})
            missing = missing + company.get('missing', []) + ([company['issue']] if 'issue' in company else [])
        reasons = list(dict.fromkeys(missing + against))
        records[code] = dict(status='待核' if missing else '放弃' if against else '程序候选', eligible=not reasons,
                             reasons=reasons, method=row['method'], why=row['why'], caution=row['caution'],
                             entry=row.get('entry'))
    return dict(market=records, market_context=environment, market_version=1, updated=feed['updated'],
                market_program=_digest(Path(decision_auto.__file__).read_bytes()), independent=independent)


def freeze(day, mode, *, discovery=None, once=False):
    if not paths.research_jobs():
        raise ValueError('当前实例未获研究授权')
    target = exchange_calendar.next_session(_date(day))
    if not target:
        raise ValueError('须已知下一交易日')
    _check_time(day, _now(), mode)
    if discovery is not None and mode != 'seal':
        raise ValueError('当日市场评估不可用于历史重演')
    if mode == 'seal':
        saved = first_seal(day)
        # 旧档允许人工追加校订版本。自动入口和已有市场记录始终沿用首版。
        if saved and (once or discovery is not None or 'market' in saved):
            if saved['changed']:
                raise ValueError(f'{day} 已封存扫描原件变动，保留首版待核')
            return saved['version']
    sources = _sources(day, target, market=discovery is not None)
    if discovery is not None and (paths.HOME/'scout-approvals/market.json').is_file():
        scan = scout.build(day, query_industry=True)
    else:
        scan = scout.build(day)
    if scan.get('day') != day or not scan.get('universe'):
        raise ValueError('没有可核收盘初筛，无法封存')
    companies, issue = _company(day, str(target), _now(), scan['universe'], market=discovery is not None)
    market = _market_scan(day, scan, discovery, companies, issue) if discovery is not None else {}
    if sources != _sources(day, target, market=discovery is not None):
        raise ValueError('封存期间资料发生变化')
    at = _now()
    _check_time(day, at, mode)
    from . import finance_packet
    cutoff = min(at, datetime.combine(date.fromisoformat(day), datetime.max.time(), BJ))
    scan = finance_packet.bind(scan, cutoff)
    finance = finance_packet.project(finance_packet.read(scan, cutoff),
                                     [c for c,q in scan['universe'].items() if q.get('groups')])
    data = dict(schema=1, day=day, target=str(target), mode=mode, at=at.isoformat(),
                program=_digest(Path(scout.__file__).read_bytes()), sources=sources, scan=scan, finance=finance,
                companies=companies, company_issue=issue, **market)
    raw = _encode(data)
    version = _digest(raw)
    _check_time(day, _now(), mode)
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
    if 'market' in data and (data.get('market_version') != 1 or data['mode'] != 'seal'):
        raise ValueError('市场扫描版本或模式不符')
    current = _sources(day, data['target'], market='market' in data)
    data['changed'] = sorted(p for p in current.keys() | data['sources'].keys() if current.get(p) != data['sources'].get(p))
    data['version'] = version
    return data


def first_seal(day):
    """按封存时点取首份事前版本。原件有变动时保留 changed，不以新版覆盖。"""
    _date(day)
    records = (load(day, p.parent.name) for p in (paths.DATA / 'scout' / day).glob('*/scan.json'))
    return min((r for r in records if r['mode'] == 'seal'), default=None,
               key=lambda r: (datetime.fromisoformat(r['at']), r['version']))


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
    if data.get('independent'):
        gaps = list(dict.fromkeys([*gaps, *data['market'][code]['reasons']]))
    evidence = []
    if 'classification' in scan and code in scan['classification']['updated']:
        evidence.append(f"{scan['classification']['source']} · {stock['industry']}，查询日 {data['day']}，"
                        f"分类更新日 {scan['classification']['updated'][code]}")
    for row in scan['candidates']:
        if row['code'] == code:
            evidence.extend([row['group'] + ' · ' + row['reason'], row['risk']])
    evidence.extend(i['detail'] for i in scan['industries'] if i['name'] == stock['industry'])
    for field in ('why', 'against', 'caution'):
        evidence.extend(company.get(field, []))
    payload = dict(day=data['day'], target=data['target'], code=code, version=data['version'], mode=data['mode'],
                   at=data['at'], stock=stock, flow_source=scan['flow_source'], evidence=list(dict.fromkeys(evidence)),
                   company=company, gaps=gaps, coverage=scan['gaps'])
    if 'finance' in data:
        from . import finance_packet
        payload['finance'] = finance_packet.project(data['finance'], [code])
        if payload['finance']['stocks'].get(code, {}).get('conflict'):
            gaps.append('跨源行情冲突')
    return payload


def preopen_observations(day, target):
    """只投影首封市场依据和观察价格，不带入账户或交易计划。"""
    from . import board
    try:
        data = first_seal(day)
        if not data or data['changed'] or not data.get('independent') or data['target'] != target:
            return []
        folder = paths.day_dir(day)
        summary = json.loads((folder/'summary.json').read_bytes())
        if summary['day'] != day or summary.get('partial_snapshot') or (folder/'rebuild_snapshot.pending').exists():
            return []
        rows = []
        for code, item in data['market'].items():
            if item['eligible'] is not True:
                continue
            payload = packet(data, code)
            stock, entry = payload['stock'], item['entry']
            if (payload['gaps'] or not board.is_main(code) or not board.tradable_name(stock['name'])
                    or not 0 < stock['close'] <= entry['high']/100):
                continue
            rows.append(dict(code=code[2:], name=stock['name'], close=stock['close'], level=None,
                             trend=entry['stage'], sector=stock['industry'], high=entry['high']/100,
                             low=stock['close'], evidence=payload['evidence'], risks=item['caution'],
                             method=item['method'], flow_source=payload['flow_source']))
        return rows
    except BAD:
        return []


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
    if data.get('independent'):
        raise ValueError('独立扫描须经 scout_pipeline.review 核对策略与双模型授权')
    return _request(data, payload, record)


def _request(data, payload, record, *, reviewer=None):
    role, day = record['role'], data['day']
    instruction = ROLES[role] + FORMAT
    record.update(instruction=instruction, packet=payload, model='', answer=None)
    try:
        if reviewer is None:
            record['model'] = ai_relay.settings()['model']
            record['answer'] = ai_relay.ask(instruction, payload)
            if ai_relay.settings()['model'] != record['model']:
                raise ValueError('模型发生变化')
        else:
            record['model'] = record['grant'][role]
            record['receipt'] = dict(model=record['model'], reviewer=reviewer)
            if record['grant'].get('policy'):
                record['receipt']['scope'] = 'scout'
            record['answer'] = ai_relay._ask(instruction, payload, timeout=240, reviewer=reviewer,
                                             receipt=record['receipt'])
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
        if data.get('independent'):
            from . import scout_pipeline
            issue = scout_pipeline.pair_issue(data, code, history)
            if issue:
                independent = False
                reasons.append(issue)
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
