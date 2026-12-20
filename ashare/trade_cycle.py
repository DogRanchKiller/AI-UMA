"""交易时段的本机决策。市场证据与账户分开，模型只接收公开市场候选。"""
from datetime import date, datetime, timedelta
from pathlib import Path
import re
from unicodedata import normalize

from . import (ai_relay, board, evo_governance, evo_store, evo_trials, exchange_calendar,
               paths, scout_archive, scout_eligibility, trade_risk)
from .trading import FINAL, _digest, _load


def _versions(book, now):
    day = str(now.date())
    engine = evo_store.digest(Path(evo_trials.__file__).read_text('utf8'))
    rows = []
    for v in book.versions.values():
        if v['level'] != 6 or v['engine'] != engine or not v.get('pending'):
            continue
        pending = v['pending']
        signal = date.fromisoformat(pending['day'])
        if (pending['stage'] != 'forward' or pending['codes'] != v['signals'] or v['signal_day'] != str(signal)
                or exchange_calendar.next_session(signal) != now.date() or datetime.fromisoformat(pending['at']) > now
                or evo_governance.assess(v, day)['level'] != 6):
            continue
        rows.append(v)
    if not rows:
        return []
    report = book.reports[rows[0]['signal_day']]
    if report['close'] != report['day'] or report['blocked'] or datetime.fromisoformat(book.log[-1]['at']) > now:
        return []
    if day in book.reports and any(book.tasks[k]['priority'] == 0 and book.tasks[k]['area'] != 8
                                    for k in book.reports[day]['tasks']):
        return []
    selected = evo_governance.select(rows, report['tags'], False)
    return [book.versions[key] for key in selected if key in report['selected']]


def readiness(journal):
    now = journal.now
    reasons = journal.blockers()
    if not (journal.root/'policy.json').is_file():
        reasons.append('未设置本机风控限额')
    else:
        policy = _load(journal.root/'policy.json')
        if policy.keys() != trade_risk._POLICY or any(type(n) is not int or n < 0 for n in policy.values()):
            reasons.append('本机风控限额格式待核')
    if not paths.research_jobs():
        reasons.append('未启用本机研究')
    if exchange_calendar.is_session(now.date()) is not True:
        reasons.append('当前非已核交易日')
    else:
        try:
            scout_eligibility._window(now)
        except ValueError:
            reasons.append('当前不在连续竞价时段')
    book = evo_store.Book()
    eligible = _versions(book, now)
    if not eligible:
        reasons.append('缺少有效的次日 L6 研究候选')
    return dict(mode='offline', reasons=reasons, eligible=len(eligible), versions=len(book.versions),
                close=book.reports[max(book.reports)]['close'] if book.reports else None,
                pending=len(journal.pending), broker_connected=False)


def _market(day, version, now):
    if not paths.research_jobs():
        raise ValueError('未启用本机研究')
    data = scout_archive.load(day, version)
    result = scout_archive.results(data, now.date())
    gate = scout_eligibility
    gate._eligible(data, result, now.date(), now)
    gate._window(now)
    checked = gate.evaluate(data, result, now.date())
    if checked['reasons']:
        return {}
    batch = gate._latest(gate._plan_dir(data), '市场计划', now)[1]
    book = evo_store.Book()
    eligible = _versions(book, now)
    slot = gate._latest_slot(data, now)
    rows = {}
    for v in eligible:
        for code in v['signals']:
            plan = checked['plans'].get(code)
            if (code in rows or code not in result['states'] or not plan or plan['reasons']
                    or plan['monitor'] or not plan['why'].strip()):
                continue
            try:
                refs = gate._receipts(data, result, code)
                digest, ask, last = gate._quote(data, code, slot, now)
            except gate.BAD:
                continue
            stock = data['scan']['universe'][code]
            if (not board.is_main(code) or not board.tradable_name(normalize('NFKC', stock['name']))
                    or ask != plan['price'] or last <= plan['stop']):
                continue
            history = result['states'][code]['history']
            latest = {role: max((r for r in history if r['role'] == role), key=lambda r:r['ended'])
                      for role in ('study', 'review')}
            if len({normalize('NFKC', r['model']).strip().casefold() for r in latest.values()}) != 2:
                continue
            rows[code] = dict(code=code, price=ask, last=last, prev=round(stock['close']*100),
                              name=stock['name'], strategy=v['version'], rule=v['spec']['name'], refs=refs,
                              finding=latest['study']['answer']['finding'], counter=latest['review']['answer']['counter'],
                              models=[latest[role]['model'] for role in ('study', 'review')],
                              quote=digest, minute=slot.isoformat(), evidence=evo_governance.evidence(v),
                              batch=batch, rank=plan['rank'], stop=plan['stop'], until=plan['until'], why=plan['why'])
    return rows


def _portfolio(journal, quotes):
    """影子链从上次提交基准和累计成交延续。真实快照单独核对，避免重复计算资金。"""
    state = journal.state
    account = state['account']
    order = state['order']
    if not order or not state.get('source'):
        if order and order['filled']:
            raise ValueError('独立预演持仓待核')
        positions = [dict(p, mark=quotes[p['code']]['last']) for p in account['positions']]
        equity = account['cash'] + sum(p['mark']*p['qty'] for p in positions)
        return dict(account, positions=positions, equity=equity,
                    pnl=account['pnl']+min(0, equity-account['equity'])), {}, {}
    if order['status'] not in FINAL or state['report_error']:
        raise ValueError('委托待核')
    source = state['source']
    if _baseline(account) != source['baseline']:
        raise ValueError('账户基准变化，影子链待核')
    base, shadow = state['base'], state['shadow']
    positions = {p['code']:dict(p) for p in base['positions']}
    stops = dict(source['stops'])
    basis = dict(source['basis'])
    code = order['code']
    if order['filled']:
        if order['side'] == 'buy':
            basis[code] = shadow['gross'] + shadow['fees']
            cost = (basis[code] + order['filled']//2)//order['filled']
            positions[code] = dict(code=code, name=source['name'], cost=cost, qty=shadow['qty'],
                                   mark=cost, sellable=0)
            stops[code] = order['stop']
        elif shadow['qty']:
            if code in basis:
                basis[code] -= trade_risk.sold_cost(basis[code], positions[code]['qty'], order['filled'])
            positions[code].update(qty=shadow['qty'], sellable=shadow['sellable'])
        else:
            positions.pop(code)
            stops.pop(code, None)
            basis.pop(code, None)
    actual = {p['code']:p for p in account['positions']}
    for c, p in positions.items():
        q = quotes[c]
        if board.clean_name(q['name']) != board.clean_name(p['name']):
            raise ValueError('跨日持仓名称冲突')
        sellable = min(p['qty'], actual[c]['sellable']) if c in actual else p['qty']
        if c == code and order['side'] == 'buy' and order['created_at'][:10] == str(journal.now.date()):
            sellable = 0
        p.update(mark=q['last'], sellable=sellable)
    gross = sum(p['mark']*p['qty'] for p in positions.values())
    pnl = sum((p['mark']-quotes[c]['prev'])*p['qty'] for c,p in positions.items())
    available = min(shadow['available'], shadow['cash'] - (account['cash'] - account['available']))
    if available < 0:
        raise ValueError('可用资金冲突')
    return dict(account, positions=list(positions.values()), cash=shadow['cash'], available=available,
                equity=shadow['cash']+gross, pnl=min(account['pnl'], pnl)), stops, basis


def _baseline(account):
    return _digest([account['account'], account['cash'], sorted((p['code'],p['qty'],p['cost'])
                                                             for p in account['positions'])])


def _check_quotes(quotes, now):
    if not isinstance(quotes, dict):
        raise ValueError('行情格式不符')
    for code, q in quotes.items():
        if (not isinstance(q, dict) or set(q) != trade_risk._QUOTE or q['code'] != code or not code.isascii()
                or not board.is_main(code) or not board.tradable_name(normalize('NFKC',q['name']))
                or any(type(q[k]) is not bool for k in ('tradable','flow_ok','conflict'))
                or any(type(q[k]) is not int or q[k] <= 0 for k in ('prev','last'))
                or not (q['prev']*9+5)//10 <= q['last'] <= (q['prev']*11+5)//10
                or not timedelta() <= now-trade_risk._timestamp(q['asof']) <= timedelta(seconds=60)):
            raise ValueError('行情无效或过期')


def _pick(request, rows, now, ai):
    if ai:
        packet = dict(day=request['day'], target=str(now.date()), version=request['version'],
                      candidates=[{k:r[k] for k in ('code','rule','price','last','prev','finding','counter','stop')}
                                  for r in rows.values()])
        model = ai_relay.settings()['model']
        reply = ai_relay.ask('只依据候选与反证比较。可全部放弃。仅返回 JSON，字段 code 为候选代码或 null，'
                             'stop 沿用候选保护价或收紧（整数分，放弃时为 0），why 为比较理由，invalid 为具体失效条件。',
                             packet, timeout=35)
        if (ai_relay.settings()['model'] != model or not isinstance(reply,dict)
                or set(reply) != {'code','stop','why','invalid'} or type(reply['stop']) is not int
                or not all(type(reply[k]) is str and reply[k].strip() and len(reply[k]) <= 300 for k in ('why','invalid'))):
            raise ValueError('决策回执无效')
        if reply['code'] is None and reply['stop'] == 0:
            return None, dict(model=model, reply=reply, packet=_digest(packet))
        row = rows[reply['code']]
        if not row['stop'] <= reply['stop'] < min(row['price'],row['last']):
            raise ValueError('保护价不符')
        return row, dict(model=model, reply=reply, packet=_digest(packet))
    code = min(rows, key=lambda c: rows[c]['rank'])
    p = rows[code]
    return rows[code], dict(model='封存双回执与市场顺位', reply=dict(code=code, stop=p['stop'],
                            why=p['why'], invalid='卖一变化、触及保护价或研究失效'))


def verify(journal, sealed):
    proof = sealed['proof']
    code = sealed['plan']['code']
    if proof['side'] == 'sell':
        if 'exit' in proof:
            from . import trade_position
            exits = trade_position.close_signals({code:sealed['quote']}, [code], journal.now)
            if exits.get(code) != proof['exit']:
                raise ValueError('持仓退出依据已变化')
        return
    rows = _market(proof['day'], proof['version'], journal.now)
    if rows.get(code) != proof['row'] or _digest(rows) != proof['comparison']:
        raise ValueError('市场候选已变化')


def cycle(journal, request, *, ai=False, submit=False):
    from . import trade_position
    if journal.state['plan']:
        journal.record('旧计划失效', plan=None)
    if journal.blockers():
        return '账户或委托待核'
    now = journal.now
    if not isinstance(request, dict) or set(request) != {'day','version','quotes'}:
        raise ValueError('交易输入格式不符')
    quotes = request['quotes']
    _check_quotes(quotes, now)
    account, stops, basis = _portfolio(journal, quotes)
    if any(p['code'] in quotes and board.clean_name(p['name']) != board.clean_name(quotes[p['code']]['name'])
           for p in account['positions']):
        return _wait(journal, '持仓与行情名称冲突')
    held = trade_position.inspect_positions(account, quotes, now)
    policy = _load(journal.root/'policy.json')
    proof = dict(baseline=_baseline(journal.state['account']), stops=stops, basis=basis)
    urgent = [r for r in held if r['urgent'] or r['code'] in stops and r['code'] in quotes
              and quotes[r['code']]['last'] <= stops[r['code']]]
    exits = {}
    if held and not urgent:
        exits = trade_position.close_signals(quotes, [r['code'] for r in held], now)
    if urgent or exits:
        candidates = urgent or [r for r in held if r['code'] in exits]
        r = next((p for p in candidates if p['sellable']), candidates[0])
        code = r['code']
        if not r['sellable'] or code not in quotes:
            return _wait(journal, '持仓风险待核或当日不可卖')
        q = quotes[code]
        side, price, stop, qty = 'sell', q['last'], 0, r['sellable']
        evidence = '触及保护价或成本回撤达到 7%'
        if code in exits:
            proof['exit'] = exits[code]
            evidence = exits[code]['day'] + ' 收盘出现' + '、'.join(exits[code]['signals'])
            qty = min(qty, 100)
        d = dict(action=side, market_choice=None, evidence=evidence,
                 counter='盘口可能无法成交', invalid='行情失效或可卖余额变化', missing=[])
    else:
        if any(p['code'] not in quotes or not quotes[p['code']]['tradable'] or quotes[p['code']]['conflict']
               for p in account['positions']):
            return _wait(journal, '持仓报价待核')
        if not request['version']:
            return _wait(journal, '缺正式选股封存')
        rows = _market(request['day'], request['version'], now)
        if not rows:
            return _wait(journal, '无匹配的正式策略及双模型证据')
        row, choice = _pick(request, rows, now, ai)
        if ai:
            journal.now = scout_archive._now()
            if journal.now < now:
                raise ValueError('时钟异常')
            choice.update(started=now.isoformat(), ended=journal.now.isoformat(), fee=None)
            journal.record('模型市场比较', choice=choice)
            if journal.blockers():
                return _wait(journal, '模型返回时账户已失效')
            if row and _market(request['day'], request['version'], journal.now) != rows:
                return _wait(journal, '模型返回时市场证据已变化')
            _check_quotes(quotes, journal.now)
            if _load(journal.root/'policy.json') != policy:
                return _wait(journal, '模型返回时限额已变化')
        if not row:
            return _wait(journal, '本次放弃全部候选')
        code = row['code']
        q = quotes.get(code)
        if (not q or board.clean_name(q['name']) != board.clean_name(row['name']) or not q['flow_ok']
                or q['prev'] != row['prev'] or q['last'] != row['last']
                or trade_risk._timestamp(q['asof']).replace(second=0,microsecond=0).isoformat() != row['minute']):
            return _wait(journal, '市场首选与独立行情或资金不符')
        reply = choice['reply']
        side, price, stop, qty = 'buy',row['price'],reply['stop'],policy['max_order']//row['price']
        proof.update(day=request['day'],version=request['version'],row=row,choice=choice,comparison=_digest(rows))
        d = dict(action=side, market_choice=code, evidence=reply['why'], counter=row['counter'][:300],
                 invalid=reply['invalid'], missing=[])
    proof.update(name=q['name'], side=side)
    plan = trade_position.size_plan(account, q, policy, journal.now, side=side, price=price, stop=stop, qty_limit=qty)
    if not plan:
        return _wait(journal, '当前风控和可用资金下无法形成合规计划')
    if side == 'buy':
        plan['valid_until'] = min(datetime.fromisoformat(row['until']), datetime.fromisoformat(plan['valid_until'])).isoformat()
    journal._prepare(dict(plan=plan, decision=d, quote=q), proof=proof, account=account)
    if not journal.state['plan']:
        return '风控拦截'
    if submit:
        journal.shadow()
        return '已进入影子回读' if journal.state['order'] and journal.state['order']['status']=='submitted' else '风控拦截'
    return '已封存影子计划'


def _wait(journal, reason):
    d = dict(action='wait', market_choice=None, evidence=reason, counter='未达到执行条件',
             invalid='以新一批有效证据重新核对', missing=[reason])
    if journal.state.get('decision') != d:
        journal.record('等待新证据', decision=d, plan=None)
    return reason


def _sina_quotes(text, watch, flows, now):
    """新浪盘口数量为股。只从同一条报价取昨收、现价、买卖一档和报价时点。"""
    quotes, ticks = {}, {}
    for line in text.split(';'):
        if not line.strip():
            continue
        match = re.fullmatch(r'var\s+hq_str_((?:sh|sz)[0-9]{6})="([^"]*)"', line.strip())
        if not match or match[1] not in watch or match[1] in quotes:
            raise ValueError('独立报价代码冲突')
        code, raw = match.groups()
        v = raw.split(',')
        if (len(v) < 33 or v[32] != '00' or not re.fullmatch('[0-9]+', v[8]) or int(v[8]) <= 0
                or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)?', v[9]) or float(v[9]) <= 0):
            raise ValueError('独立报价缺失或交易状态待核')
        stamp = f'{v[30]}T{v[31]}+08:00'
        at = trade_risk._timestamp(stamp)
        if at.date() != now.date() or scout_eligibility._window(at) != scout_eligibility._window(now):
            raise ValueError('报价不在当前连续竞价时段')
        prices = []
        for i in (2, 3, 6, 7, 11, 21):
            if not re.fullmatch(r'[0-9]+(?:\.[0-9]{1,2}0*)?', v[i]):
                raise ValueError('报价不是整分')
            whole, _, fraction = v[i].partition('.')
            prices.append(int(whole)*100 + int((fraction+'00')[:2]))
        prev, last, bid, ask, bid1, ask1 = prices
        if (bid != bid1 or ask != ask1 or not all(re.fullmatch('[0-9]+', v[i]) for i in (10,20))
                or bool(bid) != bool(int(v[10])) or bool(ask) != bool(int(v[20]))
                or bid and ask and bid >= ask
                or any(p and not (prev*9+5)//10 <= p <= (prev*11+5)//10 for p in (bid,ask))):
            raise ValueError('一档盘口不符')
        flow_ok = False
        if code in flows:
            flow = flows[code]
            if type(flow) is not dict or flow.keys() != {'asof','ok'} or type(flow['ok']) is not bool:
                raise ValueError('资金核对格式不符')
            flow_at = trade_risk._timestamp(flow['asof'])
            flow_ok = flow['ok'] and timedelta() <= now-flow_at <= timedelta(seconds=60) and flow_at >= at.replace(second=0, microsecond=0)
        quotes[code] = dict(code=code, name=board.clean_name(v[0]), asof=stamp, prev=prev, last=last,
                            tradable=True, flow_ok=flow_ok, conflict=False)
        ticks[code] = dict(code=code, asof=stamp, bid=bid or None, ask=ask or None,
                           bid_qty=int(v[10]), ask_qty=int(v[20]))
    if quotes.keys() != set(watch):
        raise ValueError('公开观察名单行情不完整')
    _check_quotes(quotes, now)
    return quotes, ticks


def sina_frame(journal, batch):
    """每次仅向新浪发送显式给出的公开名单，不从账户或影子组合补充代码。"""
    from . import link_quotes, trading
    if batch.keys() != {'day','version','watch','flows'}:
        raise ValueError('观察名单字段不符')
    watch, flows = batch['watch'], batch['flows']
    if (not isinstance(watch, list) or not 1 <= len(watch) <= 100
            or any(type(c) is not str or not c.isascii() or not board.is_main(c) for c in watch)
            or len(set(watch)) != len(watch) or type(flows) is not dict or not flows.keys() <= set(watch)):
        raise ValueError('公开观察名单不符')
    now, order = journal.now, journal.state['order']
    empty = dict(request=None, tick=None)
    opened = order and order['status'] not in FINAL
    if (exchange_calendar.is_session(now.date()) is not True or journal.state['report_error']
            or opened and (order['status'] == 'unknown' or now >= trade_risk._timestamp(order['valid_until']))):
        return empty
    try:
        scout_eligibility._window(now)
    except ValueError:
        return empty
    if not opened and any(r != '当日已预演一笔' for r in journal.blockers()):
        return empty
    response = link_quotes._get('sina', link_quotes._QUOTE + ','.join(watch))
    journal.now = trading.datetime.now(trading.BJ)
    if journal.now < now:
        raise ValueError('接收行情时时钟异常')
    if opened and journal.now >= trade_risk._timestamp(order['valid_until']):
        return empty
    quotes, ticks = _sina_quotes(response.content.decode('gbk'), watch, flows, journal.now)
    if opened:
        code = order['code']
        tick = ticks[code]
        if trade_risk._timestamp(tick['asof']) <= trade_risk._timestamp(order['asof']):
            return empty
        proof = journal.state.get('source')
        if proof and (quotes[code]['prev'] != journal.state['prev'] or
                      board.clean_name(proof['name']) != quotes[code]['name']):
            raise ValueError('持仓或委托与独立行情不符')
    else:
        tick = None
    return dict(request=dict(day=batch['day'], version=batch['version'], quotes=quotes), tick=tick)


def manage(journal, frame, *, ai=False, submit=False, sina=False):
    """消费一帧。已有委托先处理回报，一帧只推进一次，不用提交前的盘口充当成交。"""
    from . import trade_position, trade_review
    if sina:
        frame = sina_frame(journal, frame)
    if set(frame) != {'request', 'tick'}:
        raise ValueError('缺少盘中输入')
    now, state = journal.now, journal.state
    order = state['order']
    if state['report_error'] or order and order['status'] == 'unknown':
        return '回报待核，保留占用'
    if order and order['status'] not in FINAL:
        if now >= trade_risk._timestamp(order['valid_until']):
            journal.match()
            return '余单已到期'
        if frame['tick'] is None:
            return '等待有效盘口'
        cancel = False
        if sina and order['side'] == 'buy':
            q = frame['request']['quotes'][order['code']]
            cancel = not q['flow_ok'] or q['last'] <= order['stop'] or frame['tick']['ask'] != order['price']
        journal.match(frame['tick'], cancel=cancel)
        return '已处理影子回报'
    if exchange_calendar.is_session(now.date()) is not True:
        return _wait(journal, '当前非已核交易日')
    if now.hour >= 15:
        if state.get('review_day') != str(now.date()):
            journal.record('收盘影子复盘', plan=None, review_day=str(now.date()),
                           review=trade_review.summarize(journal)['scores'])
        return '已核对收盘影子结果'
    try:
        scout_eligibility._window(now)
    except ValueError:
        return _wait(journal, '等待连续竞价')
    request = frame['request']
    if journal.blockers() == ['当日已预演一笔'] and state.get('source'):
        quotes = request['quotes']
        _check_quotes(quotes, now)
        account, stops, _ = _portfolio(journal, quotes)
        risky = [p for p in trade_position.inspect_positions(account, quotes, now)
                 if p['urgent'] or quotes[p['code']]['last'] <= stops.get(p['code'], 0)]
        if risky:
            return _wait(journal, '持仓风险待核，受当日预演上限或 T+1 限制')
        return '持仓已核对，当日已预演一笔'
    return cycle(journal, request, ai=ai, submit=submit)
