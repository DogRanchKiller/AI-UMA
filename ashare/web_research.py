"""本机 AI 每日研究。python -m ashare.web_research 只重建研究页和简报外壳。"""
import csv
import hashlib
import json
import math
from datetime import date, datetime, timedelta, timezone

from . import assets, exchange_calendar, paths, scout, scout_archive, scout_review, scout_track, sources, web
from . import overseas, research_context, scout_eligibility, scout_evidence, supplement_close, web_forward

BJ = timezone(timedelta(hours=8))
BAD_RECORD = (OSError, ValueError, KeyError, TypeError, AttributeError)
LISTS = {'ladder': '连板', 'first': '首板', 'pullback': '回调', 'breakout': '突破'}


def _time(value):
    stamp = datetime.fromisoformat(value)
    if stamp.tzinfo is None:
        raise ValueError('缺时区')
    return stamp.astimezone(BJ).strftime('%Y-%m-%d %H:%M:%S')


def _record(file, day, target):
    raw = file.read_bytes()
    record = json.loads(raw)
    packet, answer = record['packet'], record['answer']
    at, prospective = _time(record['at']), record['prospective']
    op, value = answer['invalidate']['op'], answer['invalidate']['value']
    # 原件内另有运行设置。仅投影收盘任务规定的业务字段，禁止透传嵌套对象。
    text = dict(facts=packet['facts'], summary=answer['summary'], counter=answer['counter'], verify=answer['verify'])
    if (packet['date'] != day or answer['date'] != day or type(prospective) is not bool
            or (prospective and (at[:10] != day or not '15:00' <= at[11:16] < '21:38'))
            or not all(isinstance(v, str) and v.strip() for v in text.values())
            or op not in ('<', '>') or type(value) is not int):
        raise ValueError('原件日期或字段待核')
    item = dict(**text, at=at, file=file.name, prospective=prospective, condition=f'{op} {value}',
                status='待复核' if prospective else '仅回顾')
    proof = file.with_suffix('.review')
    if not prospective or not proof.is_file():
        return item
    try:
        r = json.loads(proof.read_bytes())
        up, down, spread = r['up'], r['down'], r['spread']
        checked = _time(r['at'])
        hit = spread < value if op == '<' else spread > value
        if (not target or r['target'] != target or checked < target + ' 15:00:00'
                or r['source'] != hashlib.sha256(raw).hexdigest()
                or any(type(v) is not int for v in (up, down, spread)) or min(up, down) < 0
                or up - down != spread or r['invalidated'] is not hit):
            raise ValueError('复核不符')
        item.update(status='已复核', review=dict(at=checked, up=up, down=down, spread=spread, hit=hit))
    except BAD_RECORD:
        item['status'] = '复核不符，待核'
    return item


def _context(day):
    folder = paths.day_dir(day)
    data = dict(hot=[], picks=[], prices={}, source='来源待核')
    try:
        summary = json.loads((folder / 'summary.json').read_bytes())
        if summary['day'] == day:
            data['hot'] = [f"{r['industry']} {r['zt']} 家" for r in summary['hot'] if type(r['zt']) is int]
    except BAD_RECORD:
        pass
    market = sources.saved_table(folder / 'market.csv', require_date=True)
    if market is None or not {'name', 'close', 'volume'} <= set(market):
        return data
    source = sources.saved_source(folder, market)
    has_flow = sources.source_kind(source) in ('东财', sources.SINA_SOURCE)
    data['source'] = source or '来源待核'
    data['prices'] = {r.code: round(r.close * 100) for r in market.itertuples()
                      if r.volume > 0 and 0 < r.close < math.inf}
    names = dict(zip(market.code, market.name))
    supplement = supplement_close.build(day, {c: dict(name=names[c], close=p / 100) for c, p in data['prices'].items()})
    if supplement:
        data['supplement'] = supplement
    try:
        with (folder / 'picks.csv').open(encoding='utf-8-sig', newline='') as f:
            for row in csv.DictReader(f):
                if row['name'] != names.get(row['code']) or row['list'] not in LISTS:
                    continue
                net = float(row['net_main'] or 'nan')
                data['picks'].append(dict(group=LISTS[row['list']], code=row['code'], name=row['name'],
                                          industry=row['industry'], flow=round(net / 10000, 1)
                                          if has_flow and math.isfinite(net) else None))
    except (*BAD_RECORD, csv.Error):
        data['picks'] = []
    return data


def _market(data):
    """只投影首封的逐股市场依据，情景价由分转元。"""
    rows = {}
    for code, stock in data['scan']['universe'].items():
        if not stock['groups']:
            continue
        record = data['market'][code]
        status, reasons = record['status'], record['reasons']
        if (status not in ('程序候选', '待核', '放弃') or record['eligible'] is not (status == '程序候选')
                or not isinstance(reasons, list) or not all(isinstance(t, str) for t in reasons)):
            raise ValueError('市场核对记录不符')
        row = rows[code] = dict(status=status, reasons=reasons, close=stock['close'], method=record.get('method'))
        if status == '程序候选':
            entry = record['entry']
            if not 0 < stock['close'] <= entry['high']/100 or not all(math.isfinite(entry[k]) for k in ('score', 'ratio')):
                raise ValueError('观察条件待核')
            row.update(high=entry['high']/100, score=entry['score'], ratio=entry['ratio'])
    return rows


def _scans(day, today):
    versions, rejected = [], 0
    for folder in (paths.DATA / 'scout' / day).glob('*'):
        if not folder.is_dir():
            continue
        try:
            data = scout_archive.load(day, folder.name)
            result = scout_archive.results(data, today)
            scan = data['scan']
            if 'market' in data:
                scan['independent'] = data['independent']
                if not data['changed']:
                    scan['market'] = _market(data)
            scan['eligibility'] = scout_eligibility.evaluate(data, result, today)
            scan.update(**result, **{k: data[k] for k in ('mode', 'version', 'at', 'program', 'changed',
                                                          'companies', 'company_issue', 'sources')})
            scan['issues'] = {code: scout_archive.packet(data, code)['gaps']
                              for code, row in scan['universe'].items() if row['groups']}
            scan['tracking'] = scout_track.track(day, scan['universe'], today, scan['missed'],
                                                 archive=data, receipts=result)
            versions.append(scan)
        except scout_archive.BAD:
            rejected += 1
    versions.sort(key=lambda s: (s['mode'] != 'seal', datetime.fromisoformat(s['at']), s['version']))
    if not versions:
        scan = scout.build(day)
        scan.update(mode='preview', states={}, missed={}, invalid=0, changed=[], companies={}, issues={})
        scan['eligibility'] = dict(reasons=['收盘行情待补'] if not scan['candidates'] else [], plans={})
        versions.append(scan)
    for index, scan in enumerate(versions):
        if index or rejected:
            scan.pop('market', None)
        universe = scan.pop('universe', {})
        if universe:
            if 'tracking' not in scan:
                scan['tracking'] = scout_track.track(day, universe, today, scan['missed'])
            scan['evidence'] = scout_evidence.build(scan, universe, today)
            if scan.get('independent'):
                for row in scan['evidence']['stocks'].values():
                    row['need'] = [text.replace('当日 D1', '同日决策补数') for text in row['need']]
    return versions, rejected


def _observation(batch, days, day, cutoff):
    source = batch['day']
    item = days[source]
    scan = item['scout']
    horizon = batch['horizon']
    if (item['rejected'] or scan['mode'] != 'seal' or scan['changed'] or batch['version'] != scan['version']
            or batch['at'] != scan['at'] or batch['target'] != item['target'] or horizon not in (1, 2, 3)
            or batch['market'] is not ('market' in scan)):
        raise ValueError('跟踪来源待核')
    cursor = date.fromisoformat(source)
    dates = []
    for _ in range(horizon):
        cursor = exchange_calendar.next_session(cursor)
        dates.append(str(cursor))
    if dates[-1] != day:
        raise ValueError('跟踪交易日不符')
    candidates = {c['code']: c for c in scan['candidates']}
    order = list(candidates)
    if 'market' in scan:
        market = scan['market']
        order = [c for c in order if market[c]['status'] == '程序候选']
        order.sort(key=lambda c: (-market[c]['score'], -market[c]['ratio'], c))
    if order != batch['order']:
        raise ValueError('候补范围不符')
    from .minute import SLOTS
    changes = []
    fields = ('observe', 'backup', 'waiting')
    for change in batch['changes']:
        queue = {key: change[key] for key in fields}
        at = change['at']
        if (any(c is not None and c not in order for c in queue.values()) or at > cutoff
                or (at not in SLOTS and at != '收盘')
                or (changes and change['at'] <= changes[-1]['at'])):
            raise ValueError('候补变更待核')
        lost = []
        for code in (changes[-1]['observe'], changes[-1]['backup']) if changes else ():
            if not code or code in queue.values():
                continue
            for event in batch['stocks'][code]['events']:
                if event['at'] == at and event['state'] == '价格失效':
                    if at != '收盘' and (_time(event['collected_at'])[:16] != day+' '+at
                                        or event['quote_at'][:12] != (day+at).replace('-', '').replace(':', '')):
                        raise ValueError('价格变化时点不符')
                    lost.append(dict(code=code, price=event['price'], issue=event['issue']))
        changes.append(dict(at=at, lost=lost, **queue))
    if not changes or any(changes[-1][k] != batch['queue'][k] for k in fields):
        raise ValueError('观察记录不符')
    stocks = {}
    for code in order:
        row = batch['stocks'][code]
        point = row['current']
        base = scan['market'][code]['close'] if 'market' in scan else days[source]['prices'][code]/100
        if (row['name'] != candidates[code]['name'] or row['close'] != base or point['at'] != cutoff
                or point['state'] not in ('等待', '观察', '价格失效')):
            raise ValueError('观察项待核')
        if point['state'] == '等待':
            price = None
        else:
            price = point['price']
            ceiling = scan['market'][code]['high'] if 'market' in scan else math.inf
            if not 0 < price < math.inf or (base <= price <= ceiling) != (point['state'] == '观察'):
                raise ValueError('观察价格与条件不符')
            if cutoff == '收盘':
                if days[day]['prices'].get(code) != round(price*100):
                    raise ValueError('观察收盘价不符')
            elif (point['quote_at'][:12] != (day+cutoff).replace('-', '').replace(':', '')
                  or _time(point['collected_at'])[:16] != day+' '+cutoff):
                raise ValueError('观察报价日期不符')
        results = []
        for n, target in enumerate(dates, 1):
            p = row['results'][n-1]
            if p['day'] != target or p['horizon'] != n:
                raise ValueError('后续表现日期不符')
            pct = None
            if not p['issue']:
                if (target == day and cutoff != '收盘') or days[target]['prices'].get(code) != round(p['price']*100):
                    raise ValueError('后续表现来源不符')
                pct = round((p['price']/base-1)*100, 4)
            results.append(dict(day=target, pct=pct, issue=p['issue']))
        stocks[code] = dict(name=row['name'], price=price, state=point['state'], issue=point['issue'], results=results)
    from .scout_monitor import Monitor
    snapshot = dict(order=order, stocks={c: dict(last=batch['stocks'][c]['current']) for c in order}, changes=[])
    Monitor._queue(snapshot, cutoff)
    if any(snapshot['queue'][k] != changes[-1][k] for k in fields):
        raise ValueError('观察条件不符')
    return dict(source=source, version=scan['version'], horizon=horizon, changes=changes, stocks=stocks)


def _monitor(day, days):
    file = paths.DATA / 'minute' / day / 'scout-monitor.json'
    if not file.is_file():
        return None
    from .minute import SLOTS
    result = dict(batches=[], rejected=0)
    try:
        doc = json.loads(file.read_bytes())
        if doc['day'] != day or type(doc['closed']) is not bool or (not doc['closed'] and doc['through'] not in SLOTS):
            raise ValueError('跟踪日期或截止档不符')
        result['cutoff'] = '收盘' if doc['closed'] else doc['through']
        for batch in doc['batches']:
            try:
                result['batches'].append(_observation(batch, days, day, result['cutoff']))
            except scout_archive.BAD:
                result['rejected'] += 1
    except BAD_RECORD:
        result['rejected'] += 1
    return result if result['rejected'] or result['batches'] else None


def _observations(day, names, quotes, net, kind):
    """逐日对照原始快照。不同来源不相减，也不回写当日的十项核对。"""
    from itertools import islice
    from .brief_changes import _prior_days
    from . import research_evidence, research_flow, research_market
    from .web_decision import _tracking

    folder = paths.day_dir(day)
    tracking = _tracking([day], set(names))[0]
    auction = sources.saved_table(folder / 'auction.csv')
    if auction is not None and {'name','close','pct','amount'} <= set(auction):
        for a in auction[auction.code.isin(names)].itertuples():
            q = quotes.get(a.code)
            if (q and a.name == names[a.code] and q['preclose'] > 0 and a.close == q['open'] > 0
                    and 0 < a.amount <= q['amount'] and abs((a.close/q['preclose']-1)*100-a.pct) <= .011):
                tracking['auction'][a.code] = a.close
            else:
                tracking['auction'][a.code] = None

    history = []
    for prior in reversed(list(islice(_prior_days(day), 2))):
        root = paths.day_dir(prior)
        snap = sources.saved_table(root / 'market.csv', require_date=True)
        values = {}
        if snap is not None and {'name','net_main','amount'} <= set(snap) and kind in sources.FLOW_NAMES:
            if sources.source_kind(sources.saved_source(root, snap)) == kind:
                values = {r.code: r.net_main for r in snap[snap.code.isin(names)].itertuples()
                          if r.name == names[r.code] and 0 < r.amount < math.inf and abs(r.net_main) <= r.amount}
        history.append((prior, values))
    history.append((day, net))
    noon, noon_issues = {}, {}
    mid = sources.saved_table(folder / 'midday.csv')
    if (mid is not None and {'name','net_main','amount'} <= set(mid) and kind in sources.FLOW_NAMES
            and sources.source_kind(sources.saved_source(folder, mid, midday=True)) == kind):
        for r in mid[mid.code.isin(names)].itertuples():
            if r.name != names[r.code] or r.code not in quotes or not 0 < r.amount <= quotes[r.code]['amount']:
                continue
            if abs(r.net_main) <= r.amount:
                noon[r.code] = r.net_main
            elif math.isfinite(r.net_main):
                noon_issues[r.code] = (f'原午间净额 {r.net_main/1e4:+,.2f} 万元，绝对值超过同期成交额 '
                                       f'{r.amount/1e4:,.2f} 万元，未采用。')
    rows = {}
    for code, q in quotes.items():
        if code not in names:
            continue
        rows[code] = dict(auction=tracking['auction'].get(code), sample=tracking['samples'].get(code),
                          noon=noon.get(code), flows=[v.get(code) for _, v in history], close=q['close'])
        if code in noon_issues:
            rows[code]['noonIssue'] = noon_issues[code]
    research_market.attach(day, names, quotes, rows)
    research_evidence.attach_minutes(day, quotes, rows)
    research_flow.attach(day, quotes, rows)
    return dict(provider=sources.FLOW_NAMES.get(kind), dates=[d for d, _ in history],
                through=tracking.get('through'), rows=rows)


def _shortlist(day, item):
    """只读四榜观察顺序，保留排序原值和每项核对结果，不参与首选资格判断。"""
    from . import board, recommend, recovered_recap, research_evidence, research_exchange, research_flow, research_market, trend

    archive = paths.DATA / 'recs' / f'{day}.json'
    replay = not archive.is_file()
    if replay and not item.get('recovered'):
        return None
    try:
        if not replay:
            record = json.loads(archive.read_bytes())
            if record['day'] != day or record['target'] != item['target'] or record['forward'] is not True:
                raise ValueError('候选批次不符')
            rows = record['items']
            count = record['count']['all']
            names = {p['code']: p['name'] for p in item['picks']}
            if count != len(names) or len(rows) != record['count']['top']:
                raise ValueError('候选范围不符')
            source = f"{record['made']} 留档 · {record['source']}，涨停池取自{record['zt_source']}"
        else:
            result, history, packets, _ = recovered_recap.build(day)
            lists = result['lists']
            names = {code: p['name'] for code, p in packets.items()}
            cards = trend.cards(history, set(names), date.fromisoformat(day))
            # 新浪单日净额不能拼进东财三日累计。
            net = {r.code: r.net_main for frame in lists.values() for r in frame.itertuples() if math.isfinite(r.net_main)}
            ranked = recommend._ranked(lists, cards, ('新浪', net), {})
            count = len(ranked)
            rows = [r for r in ranked if r['pass_n']][:recommend.CFG['top']]
            source = '腾讯收盘、同花顺涨停池及新浪匹配净额。新浪原快照无日期，另查历史记录比对，尾盘竞价覆盖见各股。'
        if len({r['code'] for r in rows}) != len(rows):
            raise ValueError('候选重复')
        fields = ('code', 'name', 'close', 'list_label', 'reason', 'net_main', 'net_ratio', 'seal_fund',
                  'pass_n', 'risk_n', 'none_n', 'checks', 'risks')
        result = []
        for r in rows:
            if (not board.is_main(r['code']) or not board.tradable_name(r['name']) or names.get(r['code']) != r['name']
                    or (not replay and item['prices'].get(r['code']) != round(r['close'] * 100))
                    or len(r['checks']) != 10 or r['pass_n'] != sum(c['ok'] is True for c in r['checks'])
                    or r['none_n'] != sum(c['ok'] is None for c in r['checks'])
                    or r['risk_n'] != sum(bool(c['hit']) for c in r['risks'])):
                raise ValueError('候选与核对明细不符')
            result.append({k: r[k] for k in fields})
        shortlist = dict(count=count, rows=result, source=source, replay=replay)
    except BAD_RECORD:
        return dict(issue='当天的名单、行情或核对明细无法匹配，观察排名暂停。')
    try:
        if replay:
            snap, _, _ = recovered_recap.snapshot(day)
            quotes = snap[snap.code.isin(names)].set_index('code').to_dict('index')
            kind = sources.SINA_SOURCE
        else:
            snap = sources.saved_table(paths.day_dir(day) / 'market.csv', require_date=True)
            frame = snap[snap.code.isin(names)].set_index('code')
            quotes = frame.to_dict('index')
            kind = sources.source_kind(item['source'])
            net = sources.flow_values(frame, kind).dropna().to_dict()
        obs = shortlist['observations'] = _observations(day, names, quotes, net, kind)
        # 初筛和 D1 另有四榜以外的研究记录。补证可共用，但覆盖率分母只算四榜。
        extra = {r['code']: r['name'] for r in item['reviews'] + item['scout']['candidates'] if r['code'] not in names}
        if extra and (paths.DATA / 'research-evidence' / day).is_dir():
            more = snap[snap.code.isin(extra)].set_index('code')
            extra = {c:n for c,n in extra.items() if c in more.index and more.at[c,'name'] == n}
            obs['extra'] = _observations(day, extra, more.to_dict('index'),
                                         sources.flow_values(more, kind).dropna().to_dict(), kind)['rows']
        combined = obs['rows'] | obs.get('extra', {})
        if replay or (paths.DATA / 'research-evidence' / day).is_dir():
            research_evidence.companies(day, snap, combined)
            obs['exchangeGaps'] = research_exchange.attach(day, names | extra, combined)
        if replay:
            incomplete = snap[snap.net_main.isna() & snap.name.map(board.tradable_name)].set_index('code').to_dict('index')
            checks = {c: {} for c in incomplete if board.is_main(c)}
            research_flow.attach(day, incomplete, checks)
            obs['outside'] = [dict(code=c, name=incomplete[c]['name'], notes=r['flowCheck'])
                              for c,r in checks.items() if r.get('flowCheck') and c not in names]
        research_evidence.notices(day, names | extra, combined)
        if item.get('supplement') and (paths.REPORTS / f"{item['target']}-事后复盘.html").is_file():
            research_market.follow(item['target'], combined, names | extra, item['supplement'])
    except BAD_RECORD:
        shortlist['observationIssue'] = '当日补充快照无法核对。'
    return shortlist


def build(today):
    files = {}
    for file in sorted((paths.DATA / 'ai-runs').glob('????-??-??/close-*.json')):
        try:
            day = date.fromisoformat(file.parent.name)
        except ValueError:
            continue
        if day <= today:
            files.setdefault(day, []).append(file)
    days = {}
    forward = web_forward.read(paths.DATA, today)
    history = {date.fromisoformat(day) for day in forward or {}}
    for root in ('scout-reviews', 'scout'):
        for folder in (paths.DATA / root).glob('????-??-??'):
            try:
                d = date.fromisoformat(folder.name)
            except ValueError:
                continue
            if d <= today:
                history.add(d)
    current = min([*files, *history], default=today)
    while current <= today:
        if current in files or current in history or exchange_calendar.is_session(current) is True or (current == today and not days):
            day = str(current)
            target = exchange_calendar.next_session(current)
            item = dict(target=str(target) if target else '', runs=[], invalid=0, **_context(day))
            if day >= web_forward.START:
                item['forward'] = forward.get(day) if forward is not None else {'invalid': True}
            versions, item['rejected'] = _scans(day, today)
            item['scout'], item['older'] = versions[0], versions[1:]
            item['reviews'], item['unverified'] = scout_review.records(day)
            if (paths.REPORTS / f'{day}-事后复盘.html').is_file():
                item['recovered'] = True
            item['shortlist'] = _shortlist(day, item)
            if target and (item['prices'] or (item['shortlist'] or {}).get('replay')):
                item['world'] = overseas.build(day)
            item['context'] = research_context.read(day)
            for file in files.get(current, []):
                try:
                    item['runs'].append(_record(file, day, item['target']))
                except BAD_RECORD:
                    item['invalid'] += 1
            days[day] = item
            item['monitor'] = _monitor(day, days)
        current += timedelta(days=1)
    scout_track.environment_history(days)
    from .web_decision import _tracking
    for item in days.values():
        target = item['target']
        codes = {r['code'] for r in item['picks'] + item['reviews']}
        if codes and target and target <= str(today):
            item['nextTracking'] = _tracking([target], codes)[0]
    return days


def page(days):
    body = '''<main class="wrap research">
<header class="top"><h1>AI 每日研究</h1><button id="jump-plan" type="button">我的计划</button><a href="盘中.html">返回简报</a></header>
<div id="dates" role="group" aria-label="收盘日期"></div>
<section class="panel" id="selected-study" hidden></section>
<div id="report" aria-live="polite"></div>
<section class="panel personal" tabindex="-1"><h2>我的计划 <small>本人账本 · 本机规则</small></h2>
<div id="plan" role="status"></div>
<div id="allocation" role="status"></div>
<details id="execution"><summary>本人成交与计划核对</summary><div id="execution-lines"></div></details>
<details id="commitments"><summary>核对委托、预留和操作时间</summary>
<p class="sub">按上方账本日期核对买单，成交部分先记入账本。待卖数量从账本读取，未成交卖款不计入现金。切换日期或关闭页面后需重新填写。</p>
<form id="availability" autocomplete="off">
<div id="held-stops"></div><div id="orders"></div>
<button type="button" id="add-order">＋ 添加买单或预留</button>
<div class="pair"><label>可操作时间<select name="available"><option value="">待确认</option><option value="watch">可持续盯盘</option><option value="brief">只能短时查看</option><option value="busy">暂无法操作</option></select></label>
<label>预计延迟（分钟）<input name="delay" type="number" min="0" step="1" value="15"></label></div>
<details><summary>本次风险预算</summary><p>填净资产百分比，初始按各档下限试算。保护价应有独立依据。</p>
<label>单笔（0.5%～1.5%）<input name="single" type="number" min="0.5" max="1.5" step="0.01" value="0.5"></label>
<label>单股累计（1.5%～3%）<input name="stock" type="number" min="1.5" max="3" step="0.01" value="1.5"></label>
<label>组合（2%～5%）<input name="portfolio" type="number" min="2" max="5" step="0.01" value="2"></label></details>
<label class="checked"><input name="confirmed" type="checkbox">已核实该日账本、全部委托及预留</label>
<button type="submit">按当前记录重算</button></form><div id="allocation-result" role="status"></div></details>
<details><summary>核对资金和持仓</summary>
<p>按选股日重放「我的账本」。有次日盘中计划时，计入交易日流水并使用对应分钟估值。浏览器可能隔离不同本机网页的存储。可从账本导出 JSON，在这里临时读取，关页即清除。</p>
<a href="决策.html#journal">打开我的账本</a>
<label>读取本机账本副本<input id="book-file" type="file" accept=".json,application/json"></label>
<button id="reset-book" type="button" hidden>退出临时副本</button></details>
<p class="sub">实际入金以流水为准。D1 是程序预案，模拟资金与交易均不计入本人账本。</p></section>
</main>'''
    if (paths.REPORTS / '专项研究.html').is_file():
        body = body.replace('<div id="report"', '<a id="study-link" href="专项研究.html">专项研究 · 个股、行业与本机问答 ›</a><div id="report"')
    body += f'<script type="application/json" id="records">{web._json(days)}</script>'
    start = date(min(exchange_calendar.HOLIDAYS), 1, 1)
    end = date(max(exchange_calendar.HOLIDAYS), 12, 31)
    sessions = [str(d) for n in range((end-start).days+1)
                if exchange_calendar.is_session(d := start + timedelta(days=n))]
    js = ('window.desk = {readOnlyJournal:true, read:(_, fallback)=>fallback, bookDates:'
          + web._json(sessions) + '};\n' + assets.text('journal.js'))
    js += ''.join('\n;' + assets.text(name) for name in ('daily-change.js', 'pick-list.js', 'trade-cost.js', 'scout-account.js', 'research.js'))
    return web._doc('AI 每日研究', web.nav('') + body, js, assets.text('research.css'))


def write(*, studies=False, refresh_home=True):
    from .daily import _live_payload, _write_text, reports_only, write_history_page, write_local_live

    if not paths.enabled('research_pages') or not paths.private_jobs():
        raise ValueError('未启用研究栏目')
    days = build(datetime.now(BJ).date())
    study_error = None
    if studies:
        try:
            from . import web_study, web_evolution
            from .evo_store import Book
            web_evolution.write(Book())
            _write_text(web_study.page(days), paths.REPORTS / '专项研究.html')
        except Exception as exc:
            study_error = exc
    content = page(days)
    target = paths.REPORTS / 'AI研究.html'
    if (not reports_only.get() and paths.PUSH_ENABLED and paths.SITE_KEY.is_file()
            and (not target.exists() or target.read_text('utf8') != content)):
        (paths.DATA/'online_repack.pending').touch()
    _write_text(content, target)
    if study_error is not None:
        raise RuntimeError(f'专项研究更新失败：{type(study_error).__name__}: {study_error}') from study_error
    # 联动流程统一打包。单独运行时也按完整栏目重算版本号。
    if not refresh_home:
        return
    write_history_page(local_only=True)
    payload, _ = _live_payload()
    write_local_live(payload, record=False)
    for day, item in days.items():
        print(day, [r['status'] for r in item['runs']], item['invalid'], len(item['picks']))


if __name__ == '__main__':
    write()
