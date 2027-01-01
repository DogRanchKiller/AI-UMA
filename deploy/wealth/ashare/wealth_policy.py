"""个人风险政策与历史演练。金额为分，报价为厘，比例为基点。"""
from dataclasses import asdict, fields, replace
from datetime import datetime, time
from fractions import Fraction
from hashlib import sha256
import json
from math import ceil, isfinite
from secrets import token_hex

from .exchange_calendar import is_session, next_session
from . import wealth_admission, wealth_book
from .wealth_book import replay
from .wealth_plan import PersonalTrial, Trial, personal_funds, review
from .minute import BJ


_LEVELS = {'first_loss': (50, 100, 150), 'cumulative': (150, 225, 300),
           'portfolio': (200, 350, 500), 'sector': (2000, 3500, 5000)}
_LABELS = {'drawdown': '净值回撤', 'market': '市场环境', 'holdings': '持仓风险', 'validation': '策略验证'}
_FACTORS = {'first_loss': ('drawdown', 'market', 'validation'),
            'cumulative': ('drawdown', 'holdings', 'validation'),
            'portfolio': ('drawdown', 'market', 'holdings', 'validation'),
            'sector': ('drawdown', 'market', 'holdings')}


def _local(stamp):
    dt = datetime.fromisoformat(stamp)
    return dt.astimezone(BJ).replace(tzinfo=None) if dt.tzinfo else dt


def _context(root, trusted, day, head, now):
    path = root/'personal-risk'/f'{day}.json'
    if trusted is None and not path.is_file():
        return {}, '个人风险复核档缺失'
    try:
        data = json.loads(path.read_bytes()) if trusted is None else trusted
        if (head and data['account']=='personal' and data['day']==day and data['head']==head
                and _local(data['at']).date()==now.date() and _local(data['at'])<=now<_local(data['until'])
                and isinstance(data['source'], str) and data['source'].strip()
                and all(isinstance(data.get(k, {}), dict) for k in ('strategies','assets','groups'))):
            return data, data['source']
    except (KeyError, TypeError, ValueError, OSError):
        return {}, '个人风险复核档格式待核'
    return {}, '个人风险复核档账户、账本版本或时点不符'


def _market(root, research, context, source):
    if 'market' in context:
        return context['market'], source, context['at']
    prior = research.get('day')
    if prior and research['packet'].get('day')==prior and research['packet'].get('target')==research['target']:
        try:
            if str(next_session(datetime.fromisoformat(prior).date()))==research['target']:
                summary = json.loads((root/'daily'/prior/'summary.json').read_bytes())
                if summary.get('day')==prior:
                    level = {'偏强':'有利','一般':'中性','偏弱':'偏弱'}.get(summary.get('mood'))
                    return level, prior+' 收盘摘要·涨停情绪（非盘中）', prior
        except (ValueError, OSError, TypeError):
            pass
    return None, source+'；前一交易日收盘情绪待核', None


def _assets(research, context, quotes, state):
    assets = {c:dict(a) for c,a in context.get('assets', {}).items()}
    stocks = research['packet']['stocks']
    for report in research['reports']:
        c, p = report['code'], report['plan']
        stock, q = stocks.get(c, {}), quotes.get(c, {})
        asset = assets.setdefault(c, {})
        # 复核档只提供持仓背景，不能替代打开时的盘口。
        asset.pop('depth', None)
        if q.get('suspended') or q.get('halted'):
            asset['halt'] = True
        asset.setdefault('lot', wealth_book.instrument(c).lot)
        asset.setdefault('name', stock.get('name'))
        if q.get('name') and not wealth_admission.personal_main(c, q['name']):
            asset['name'] = q['name']
        if stock.get('current_industry') is not False:
            asset.setdefault('sector', stock.get('industry'))
        price = q.get('price')
        if type(price) not in (int,float) or not isfinite(price) or price<.001:
            continue
        distance = ceil(max(0, round(price*1000)-p['stop']*10)*10000/round(price*1000))
        asset['loss'] = max(asset.get('loss',0), distance)
        if price==q.get('limit_up') and q.get('ask_volume')==0:
            asset['limit'] = 'up'
        ask, depth = q.get('ask'), q.get('ask_volume')
        if (type(ask) in (int,float) and type(depth) in (int,float) and isfinite(depth)
                and depth>=0 and 0<ask and isfinite(ask)):
            asset['depth'] = int(depth*100) if p['low']*10<=round(ask*1000)<=p['high']*10 else 0
    # 只评估本账户与本次目标，其他模拟候选不参与行业完整性判断。
    held = set(state.get('positions', {})) | {o['code'] for o in state.get('orders', {}).values()
                                             if o['remaining'] and o['side']=='buy'}
    for c in assets:
        item = wealth_book.instrument(c)
        if item.asset.endswith('ETF'):
            assets[c].setdefault('type', item.asset)
            assets[c].setdefault('weights', {})
    return assets, held


def _desk_plan(p, code, day):
    action = {'买入':'分批建仓', '卖出':'减仓', '清仓':'退出'}.get(p['action'], p['action'])
    sizes = [k for k in ('qty','buy_pct','sell_pct','target_pct') if p.get(k) is not None]
    valid = (not sizes if action in ('退出','持有') else len(sizes)==1 and sizes[0]!='qty'
             and type(p[sizes[0]]) is int and 0<p[sizes[0]]<=100
             and sizes[0] in ('target_pct', 'sell_pct' if action in ('减仓','止盈') else 'buy_pct'))
    plan = dict(account='personal', id=p['message_id'], day=day, code=code, action=action,
                low=p['low']*10, high=p['high']*10, stop=p['stop']*10, start=day+'T09:30:00',
                until=_local(p['until']).isoformat(timespec='seconds'), check=p['check'],
                evidence=p['new_evidence'].strip() if isinstance(p.get('new_evidence'),str) else '', quantity_pending=not valid)
    if valid and sizes:
        plan[sizes[0]] = p[sizes[0]]
    if type(p.get('objective')) is int:
        plan['objective'] = p['objective']*10
    return plan


def _dynamic_issue(report, research, samples, quote, now, plan, held, sellable):
    """复用事前预案和公开观测，按本人持仓独立验证触发与越界路径。"""
    from . import investment, wealth_market
    c, p = report['code'], report['plan']
    stamp = now.replace(tzinfo=BJ)
    row, errors = wealth_market.quote(quote, stamp.replace(second=0, microsecond=0))
    if errors or _local(row['collected_at']) > now:
        return '本档盘口待核'
    tick = datetime.strptime(row['quote_at'], '%Y%m%d%H%M%S').replace(tzinfo=BJ)
    live = dict(code=c, quote_at=tick.isoformat(), collected_at=row['collected_at'], source='腾讯',
                price_fen=round(row['price']*100), suspended=quote.get('suspended'))
    selling = plan['action'] in ('减仓','退出','止盈')
    if selling:
        bid, depth, lower = (quote.get(k) for k in ('bid','bid_volume','limit_down'))
        if (live['suspended'] is not False or not bid or not lower or not depth or row['price']<=lower
                or not plan['low']<=round(bid*1000)<=plan['high']):
            return '退出盘口待核或价格受限'
        plan['bid_qty'] = int(depth*100)
    elif plan['action']!='持有':
        for key, field in [('ask','ask'), ('ask_volume','ask_qty'), ('limit_up','limit_up')]:
            value = quote.get(key)
            if type(value) in (int,float) and isfinite(value) and value>=0:
                live[field] = round(value*100)
    # 同一档已采过时只保留一次，避免两条相同观测被用作连续破位。
    history = []
    for q in samples:
        if q['code']!=c:
            continue
        observed = investment._observed(q, stamp)
        if not observed:
            continue
        if observed[0]==tick and q['price_fen']!=live['price_fen']:
            return '同一时刻报价冲突'
        if observed[0]>tick:
            return '本档报价时间倒退'
        if observed[0]<tick:
            history.append(q)
    original = dict(p, new_evidence=plan['evidence'])
    original.pop('switch', None)  # 个人换股另核本人回款，不沿用模拟费用。
    review = investment.review(original, [*history, live], stamp, held=held, sellable=sellable)
    if review['status']!='仍有效':
        return '、'.join(review['issues']) or review['status']
    if selling and (p.get('exit_below') is not None or p.get('exit_reason')):
        scan = dict(universe=research['packet']['stocks'], flow_source=research['packet'].get('source'),
                    sealed_at=research.get('at'))
        if not investment._exit_proof(report, scan, review, stamp):
            return '独立退出信号待核'
    return ''


def _digests(day, at, research, monitor, close):
    """只在私站按原时段归并当时的复评，不用当前状态回填早先的摘要。"""
    from .wealth_trial import ROUTINE
    if not is_session(datetime.fromisoformat(day).date()):
        return []
    rows = []
    for hm, title in ROUTINE.items():
        if hm>at[11:16]:
            break
        if title=='盘前':
            ready = research and research.get('reviewed_at') and _local(research['reviewed_at']) <= datetime.fromisoformat(day+'T'+hm)
            text = research['status'] if ready else '盘前研究待核'
        elif title=='收盘':
            ready = close and close['day']==day and close.get('pnl') is not None and not close.get('pending')
            text = '模拟日结已核算' if ready else '模拟日结待核'
        else:
            start = '09:30' if title=='午间' else '13:00'
            seen = {code for t, batch in monitor.get('results', {}).items() if start<=t<=hm
                    for code, row in batch.items() if (row.get('decision') or row.get('status')) not in (None,'资料不足')}
            missing = {r['code'] for r in monitor.get('gaps', []) if start<=r['at']<=hm}
            text = f'已复评 {len(seen)} 只' if seen else '未取到复评记录'
            if missing:
                text += f'，{len(missing)} 只曾缺行情'
        rows.append(dict(at=day+'T'+hm, title=title, text=text))
    return rows


def _sent_digests(root, day, now, routine):
    from . import wechat_brief
    rows = {(r['at'][11:16],r['title']):r for r in routine}
    for path in (root/'session-review'/day/'notices').glob('*.json'):
        entry = json.loads(path.read_bytes())
        at = _local(entry['at'])
        if str(at.date())!=day or at>now:
            continue
        receipt, report = entry['receipt'],entry['report']
        clock = now.replace(tzinfo=BJ)
        state, visible = wechat_brief.channel_state(receipt,'ai-'+path.stem,clock,notice_at=at.replace(tzinfo=BJ))
        received, read = wechat_brief.confirmation(root,visible,clock)
        title = entry['title']
        rows[at.strftime('%H:%M'),title] = dict(at=entry['at'],title=title,version=entry['version'],
            text=report[2][0][1] if report else '本档资料待核',details=report[2] if report else [],
            delivery_state=state,submitted_at=visible.get('time'),finished_at=visible.get('finish'),received=received,read=read)
    return [rows[key] for key in sorted(rows)]


def _reminders(folder, day, reports, trades, monitor, now):
    """按提醒编号核对原回执与模拟流水，不能从受理推断收件人已读。"""
    from .million_jobs import delivery_state
    from .wechat_brief import channel_state, confirmation
    checks = sorted(monitor.get('results', {}).items(), reverse=True)
    messages = []
    for report in reports:
        c, p = report['code'], report['plan']
        mid = p['message_id']
        legacy = None if p.get('supersedes') else mid
        history = [row[c] for hm,row in checks if c in row and row[c].get('message_id', legacy)==mid
                   and _local(row[c].get('at') or day+'T'+hm)<=now
                   and (not row[c].get('finished_at') or _local(row[c]['finished_at'])<=now)]
        # 受理后的缺档属于后续行情覆盖，不能盖掉发出时的复评与报价。
        latest = next((r for r in history if (r.get('decision') or r.get('status'))=='已受理'),
                      history[0] if history else {})
        path = folder/'delivery'/(sha256(mid.encode()).hexdigest()+'.json')
        receipt = json.loads(path.read_bytes()) if path.is_file() else {}
        trade = trades.get(mid)
        frozen = (trade or {}).get('plan')
        plan_file = folder/'plans'/path.name
        if not frozen and plan_file.is_file():
            frozen = json.loads(plan_file.read_bytes())
        if frozen and frozen.get('created') and _local(frozen['created'])>now:
            frozen = None
        if frozen and (frozen['order']['message_id'] != mid or frozen['order']['code'] != c):
            raise ValueError('模拟定量与预案不符')
        if (folder.parent.parent/'unified_enabled').is_file() or 'message_sha256' in receipt:
            notice, receipt = channel_state(receipt,mid,now.replace(tzinfo=BJ))
        else:
            notice = delivery_state(receipt,mid)
        received, read = confirmation(folder.parent,receipt,now.replace(tzinfo=BJ))
        version = monitor.get('session_versions',{}).get(latest.get('at','')[11:16])
        if trade:
            booking = trade.get('booking_state') or ('暂估' if trade.get('provisional') else '已入账' if trade['qty'] else '未成交')
        else:
            booking = '入账待核' if notice=='已受理' else '未入账'
        issues = latest.get('issues', [])
        if trade and booking!='入账待核':
            # 复评记录停在发出当时，账本有结果后不再沿用当时的待核。
            issues = [x for x in issues if x!='入账待核']
        messages.append(dict(day=day, code=c, message_id=mid, action=p['action'], reason=p['reason'],
                             planned_qty=frozen['planned_qty'] if frozen else None,
                             budget=frozen.get('budget') if frozen else None,
                             execution=(trade or {}).get('execution'), fee=(trade or {}).get('fee'),
                             price_fen=(trade or {}).get('price_fen'),
                             verified_risk=bool(p.get('verified_risk')), supersedes=p.get('supersedes'),
                             plan_version=p.get('plan_version', 1), until=p['until'], check=p['check'],
                             decision=latest.get('decision') or latest.get('status') or '待复评',
                             issues=issues, reviewed_at=latest.get('reviewed_at') or p['reviewed_at'],
                             quote_at=latest.get('quote_at'), collected_at=latest.get('collected_at'),
                             delivery_state=notice, submitted_at=receipt.get('time') if notice not in ('未发送','发送前受阻') else None,
                             finished_at=receipt.get('finish'),
                             errcode=receipt.get('errcode'), received=received, read=read, version=version, booking_state=booking,
                             qty=trade['qty'] if trade else None, booking_reason=trade.get('reason') if trade else None))
    return messages


def desk_review(root, state, now=None, *, trusted=None, snapshot=None):
    """打开账本时核对当天预案。模拟仓位不作为本人的可用余额和持仓。"""
    from . import investment, million_jobs, minute, scorecard, session_review
    now = now or datetime.now(BJ)
    if now.tzinfo:
        now = now.astimezone(BJ).replace(tzinfo=None)
    at = now.isoformat(timespec='seconds')
    day = at[:10]
    if snapshot is None:
        events, head = wealth_book.load(root, 'personal')
        state = replay('personal', events) if events else dict(version=0)
    else:
        events, head = snapshot
    folder = root/'ai_million'
    result = dict(simulation=None, plans=[], opened_at=at, funds=personal_funds(state, at),
                  comparisons=scorecard.comparison_accounts(root), reminders=[])
    pulse = session_review.latest(root, now.replace(tzinfo=BJ))
    if pulse:
        result['pulse'] = pulse
    trades = []
    if (folder/'account.json').is_file():
        book = json.loads((folder/'account.json').read_bytes())
        trades = [t for t in book['trades'] if not t.get('finish') or _local(t['finish'])<=now]
        # 余额与持仓是整账快照，不能只过滤流水再展示含后续成交的余额。
        if len(trades)==len(book['trades']) and (not book['days'] or book['days'][-1]['day']<=day):
            result['simulation'] = dict(close=book['days'][-1] if book['days'] else None,
                                        cash=book.get('cash'), capital=book.get('capital'),
                                        uncertain=book.get('uncertain_delivery', []),
                                        trades=trades[-10:], positions=book['positions'], pending=book['pending'],
                                        max_drawdown=book.get('max_drawdown'), recovery_days=book.get('recovery_days'),
                                        incomplete=book.get('incomplete'), fees=book.get('fees'))
    file = folder/'research'/f'{day}.json'
    history = sorted((p for p in file.parent.glob('????-??-??.json') if p.stem<=day), reverse=True)
    research, today = None, {}
    booked = {t['message_id']:t for t in trades if t.get('message_id')}
    for path in history[:5]:
        record = json.loads(path.read_bytes())
        if record.get('target')!=path.stem or record.get('model')=='隔离验证':
            continue
        unified = path==file and (root.parent/'unified_enabled').is_file()
        if unified:
            from . import close_proof
            issue, reports = close_proof.reviewed_reports(root, record)
            if issue:
                record = dict(record, reason=issue, reports=reports, study=dict(record.get('study',{}),ranked=[],first=None))
                if not reports:
                    research = dict(record, status='缺资料' if record['status'] in ('已有预案','主动空仓') else record['status'])
                    continue
        minute_log = folder/'monitor'/path.name
        monitor = json.loads(minute_log.read_bytes()) if minute_log.is_file() else {}
        current = record['reports'] if unified else million_jobs._current_reports(record, monitor)
        previous = [r for r,new in zip(record.get('reports', []), current) if r is not new]
        messages = _reminders(folder, path.stem, current + previous, booked, monitor, now)
        active_ids = {r['plan']['message_id'] for r in current}
        for message in messages:
            message['current'] = message['message_id'] in active_ids
        if path==file:
            research, today = dict(record, reports=current), monitor
            by_id = {m['message_id']:m for m in messages}
        result['reminders'].extend(sorted(messages, key=lambda m: _local(m['reviewed_at']), reverse=True))
    routine = _digests(day, at, research, today, (result['simulation'] or {}).get('close'))
    result['digests'] = _sent_digests(root,day,now,routine)
    if research is None:
        return dict(result, research_status='缺事前预案', research='没有昨晚封存的当日预案')
    result['research_status'] = research['status']
    result['study_status'] = research.get('study',{}).get('status')
    result['ranked'] = research.get('study',{}).get('ranked',[])
    result['first'] = research.get('study',{}).get('first') if research['status']=='已有预案' else None
    result['research'] = research.get('reason') or research['status']
    if research['status'] != '已有预案' or research['target'] != day:
        return result
    dynamic = any(r['plan'].get('exit_policy')=='dynamic-v1' for r in research['reports'])
    quotes, problem = minute._slot(root/'minute'/day, at[11:16], evidence={} if dynamic else None)
    context, source = _context(root, trusted, day, head, now)
    market, market_source, market_at = _market(root, research, context, source)
    assets, held_codes = _assets(research, context, quotes, state)
    last_sales = {}
    for fill in wealth_book.matched(events).values():
        if fill['side']=='sell':
            last_sales[fill['code']] = max(fill['at'], last_sales.get(fill['code'], ''))
    for report in research['reports']:
        c, p = report['code'], report['plan']
        held = state.get('positions', {}).get(c, 0)
        if p['action'] in ('卖出','减仓','清仓','持有') and events and not held:
            continue
        plan = _desk_plan(p, c, day)
        action = plan['action']
        symbols = held_codes | {c}
        parts = {s for k in symbols for s in assets.get(k, {}).get('weights', {})}
        selected = {k:assets[k] for k in symbols | parts if k in assets}
        receipt = context.get('strategies', {}).get(plan['id'])
        grade = wealth_admission.strategy_grade(receipt, c, action, at, state['version'])
        if grade and receipt.get('plan_id')==plan['id']:
            plan.update(approved_qty=receipt['qty'], approved_budget=receipt['budget'])
        else:
            grade = None
        change = ''
        message = by_id[plan['id']]
        excluded = research.get('ranking', {}).get('excluded', {}).get(c)
        if _local(p['reviewed_at'])>now or p.get('code', c)!=c:
            change = '预案时点或标的待核'
        elif p.get('invalidated') or p.get('material_change') or report.get('invalidated'):
            change = '预案依据已变，需重新复评'
        elif p.get('switch') and p.get('sell_without_replacement') is not True:
            change = '原持仓退出依据不足'
        elif not held and c in last_sales and action in ('首选','分批建仓') and (
                not plan['evidence'] or _local(p['reviewed_at'])<=_local(last_sales[c])):
            change = '再参与需本人上次卖出后复核的新依据'
        elif p.get('exit_policy')=='dynamic-v1':
            free = (result['funds'] or {}).get('sellable', {}).get(c, 0)
            change = _dynamic_issue(report, research, today.get('samples', []), quotes.get(c), now, plan, held, free)
        protective = (p.get('exit_policy')=='dynamic-v1' and action in ('减仓','退出','止盈')
                      and p.get('exit_below') is not None and p.get('exit_reason'))
        if not change and not protective:
            if report.get('conflict') or p.get('conflict'):
                change = '预案依据已变，需重新复评'
            elif investment._business_gaps(p) or investment._business_gaps(report):
                change = '经营依据待核'
        if not change and action in ('首选','分批建仓','加仓'):
            if c in pulse.get('blocked',{}):
                change = '、'.join(pulse['blocked'][c])
            elif excluded:
                change = '、'.join(excluded)
            elif (p.get('exit_policy')!='dynamic-v1' and message['decision'] in ('需重评','已错过')
                  or today.get('revisions', {}).get(c, {}).get('status') in ('请求结果待核','复评失败')):
                change = '预案需重新复评'
        trial = assess(plan, at, events, quotes, selected, change=change, market=market,
                       groups=context.get('groups'), validation=grade, desk=True)
        card = trial['regular']
        sources = dict(market=market_source, holdings='本人账本、在途买单及当档报价', validation=source+'·逐方法准入回执',
                       groups=source+'·行业方向', ledger='本人已确认账本', quote='腾讯分钟档'+problem,
                       plan='封存预案', drawdown='本人单位净值')
        stamps = dict(market=market_at, holdings=at, validation=context.get('at'), groups=context.get('at'),
                      ledger=events[-1]['at'] if events else None, quote=quotes.get(c,{}).get('collected_at'),
                      plan=p['reviewed_at'], drawdown=at)
        labels = {v:k for k,v in _LABELS.items()} | {'行业相关方向映射':'groups', '账本':'ledger',
                   '持仓共同客户或产业链待核':'groups', '个人参与品种资格待核':'groups',
                   '个人账本待对账':'ledger', '账本估值或持仓穿透':'holdings', '个人净资产目标数量待核':'holdings'}
        gaps = []
        for label in trial['gaps']:
            key = labels.get(label, 'quote' if label in card.get('quote_gaps', []) or '卖一' in label else 'plan')
            stamp = stamps[key]
            if label in card.get('quote_gaps', []):
                stamp = quotes.get(label.split(' · ')[0], {}).get('collected_at')
            gaps.append(dict(key=key, label=label, source=sources[key], at=stamp))
        status = 'ready' if card['qty'] else ('pending' if card['research_only'] else 'blocked')
        if not card['qty'] and (card.get('risk_state',{}).get('paused') and action in ('加仓','分批建仓','首选')
                or card['constraint'] in ('已有持仓，加仓需新增依据','没有底仓','已有委托，先核对余单',
                                         '停牌或封板，暂无法执行','本版已过期，需重新复评','非连续交易时段',
                                         '个人参与品种资格待核','价格越界，原计划失效')):
            status = 'blocked'
        try:
            quoted = datetime.strptime(quotes[c]['quote_at'],'%Y%m%d%H%M%S').isoformat()
        except (KeyError, ValueError, TypeError):
            quoted = None
        result['plans'].append(dict(code=c, reason=p['reason'], against=p['against'], invalidation=p['invalidation'],
                                    message_id=p['message_id'], check=plan['check'], plan_version=p.get('plan_version', 1),
                                    intent=action, qty_status=status, name=assets[c].get('name') or c,
                                    sellable=card.get('sellable',{}).get(c,0) if events else None,
                                     gap_details=gaps, sources=sources, sizing=card.get('sizing'),
                                     estimate={k:card[k] for k in ('net','fee','loss','weight') if k in card} if card['qty'] else None,
                                    constraint=card.get('constraint',card['reason']),
                                    reviewed_at=p['reviewed_at'], collected_at=quotes.get(c,{}).get('collected_at'),
                                    quote_at=quoted, until=plan['until'],
                                    action=card['action'], qty=card['qty'], detail=card['reason'], gaps=trial['gaps'],
                                    research_only=card['research_only'], trial_cap_qty=card['trial_cap_qty'],
                                    basis=trial['basis'], risk=card.get('risk_review')))
    return result


def personal_review(root, plan, at, quotes, assets, **context):
    """复用已确认账本。计划和打开时的复评本身均不写成交。"""
    events, _ = wealth_book.load(root, 'personal')
    return assess(dict(plan, account='personal'), at, events, quotes, assets, **context)


def assess(plan, at, events, quotes, assets, *, market=None, holdings=None, validation=None,
           groups=None, recovery=None, previous=None, change='', defer='', exception=None, desk=False):
    """三项外部研判用“偏弱/中性/有利”，个人新增风险缺项时仅按最低档试算上限。

    exception 可含 pause=True 和逐层申请的基点上限，返回申请情景，常规结果保存在 regular。
    previous 应传上次返回的 regular，调用方使用同一条样例估值链。
    """
    opts = dict(previous=previous, change=change, defer=defer)
    floor = PersonalTrial(**{k:v[0] for k, v in _LEVELS.items()}, recovery=recovery)
    current = plan['account'] == 'personal'
    if not events:
        card = dict(account=plan['account'], at=at, action='等待', qty=0, equity=None, reason='没有已确认样例流水')
        if current:
            card.update(action='仅研究', research_only=True, trial_cap_qty=None, constraint='账本待核',
                        reason='余额和持仓待确认，个人股数待核')
        return dict(regular=card, basis={}, gaps=['账本'], assumptions=asdict(floor), exception=None)
    increasing = plan['action'] in ('首选', '分批建仓', '加仓')
    code = plan['code']
    asset = assets.get(code, {})
    if current and increasing and not wealth_admission.personal_eligible(code, asset):
        opts['change'] = '个人参与品种资格待核'
    directions = groups or {}
    sectors = {a.get('sector') for a in assets.values() if 'weights' not in a}
    mapped = bool(sectors) and all(s and s not in ('-', '行业待核') and isinstance(directions.get(s), str)
                                   and directions[s].strip() for s in sectors)
    grouped = {k: dict(a, sector=directions[a['sector']] if mapped and a.get('sector') in sectors
                       else '合并压力') for k, a in assets.items()}
    if current:
        # 缺失的成分保留为未知敞口，已持有份额仍可按本人可卖量减仓或退出。
        for symbol, item in grouped.items():
            item['industry'] = assets[symbol].get('sector') or '行业待核'
            if 'weights' in item or item.get('type', '').endswith('ETF'):
                item['weights'] = {k:w for k,w in item.get('weights', {}).items() if k in grouped and 'weights' not in grouped[k]}
    # 未披露成分或成分在清单中缺失时，不让 review 按普通股票计算。
    target = grouped.get(plan['code'], {})
    missing_parts = any(k not in grouped for k in target.get('weights', {}))
    review_assets = {} if missing_parts else grouped
    seed = review(plan, at, events, quotes, review_assets, floor, **opts)
    state = seed.get('risk_state', {})
    dd = seed.get('drawdown')
    before = seed.get('before')
    if current and desk and before and not before['unknown'] and not state.get('history_gap'):
        pressure = max(before['locked'], before['gap'], before['industry'], before['planned'])
        risk = seed['risk_review']
        if not before['planned']:
            holdings = '有利'
        elif (pressure >= risk['room'] or before['planned']+risk['waiting_fees'] >= state['budgets']['组合风险']
              or any(not a['sellable'] for a in risk['adjustments'])):
            holdings = '偏弱'
        else:
            holdings = '中性'
    factors = dict(market=market, holdings=holdings, validation=validation)
    factors['drawdown'] = (None if dd is None else '偏弱' if state.get('breach_at') or dd >= .03
                           else '中性' if dd > 0 else '有利')
    ranks = {'偏弱':0, '中性':1, '有利':2}
    gaps = [_LABELS[k] for k, value in factors.items() if not isinstance(value, str) or value not in ranks]
    if not mapped:
        gaps.append('行业相关方向映射')
    if 'before' not in seed or seed['before']['unknown'] or state.get('history_gap'):
        gaps.append('账本估值或持仓穿透')
    if current:
        gaps.extend(seed.get('quote_gaps', []))
        if desk and increasing and 'depth' not in asset:
            gaps.append('卖一价量待核')
        if desk and increasing and seed.get('reconciliation')!='已核对':
            gaps.append('个人账本待对账')
        if desk and before and before['names']:
            related = set(before['names'])
            if increasing:
                related.update(asset.get('weights', {code:10000}))
            if any(not isinstance(grouped.get(c, {}).get(key), list) for c in related for key in ('customers','chains')):
                gaps.append('持仓共同客户或产业链待核')
        if 'target_pct' in plan and not seed.get('sizing'):
            gaps.append('个人净资产目标数量待核')
    if current and opts['change']:
        gaps.append(opts['change'])
    if current and plan.get('quantity_pending'):
        gaps.append('仅有模拟固定股数，个人股数待核')
    caps, rationale = {}, {}
    for k, names in _FACTORS.items():
        level = 0 if gaps else min(ranks[factors[name]] for name in names)
        caps[k] = _LEVELS[k][level]
        rationale[k] = dict(bp=caps[k], factors={_LABELS[n]:factors[n] for n in names},
                            reason='资料待核，取下沿' if gaps else '按所列因素中最谨慎的一档')
    cfg = replace(floor, **caps)
    regular = seed if cfg == floor else review(plan, at, events, quotes, review_assets, cfg, **opts)
    result = dict(regular=regular, basis=rationale, gaps=gaps, assumptions=asdict(cfg), exception=None,
                  tiers_bp=_LEVELS.copy(), drawdown_caution_bp=300,
                  note='仅样例。回撤分档、各层取档与行业上限待定。相关方向合并后穿透计算。')
    if current:
        result['note'] = '按已确认流水试算。费率、压力情景和行业分档为估算，10% 为回撤管理目标。'
        regular.update(research_only=False, trial_cap_qty=None, constraint=regular['reason'])
        incomplete = (regular.get('quote_gaps') and not regular.get('price') or
                      'target_pct' in plan and not regular.get('sizing') or
                      regular['reason'] in ('账本差异待核','先核对跨日余单','交易单位待核','风险参数待核','下一交易日待核'))
        if gaps and (increasing or plan.get('quantity_pending') or change or incomplete):
            reason = '仅研究，' + '、'.join(gaps)
            if regular['qty']:
                regular['trial_cap_qty'] = regular['qty']
                reason += f"。试算上限 {regular['qty']} 股（{regular['reason']}），不作为建议股数"
                regular['after'] = regular['before']
                for key in ('net', 'fee', 'loss', 'weight', 'requested_risk'):
                    regular.pop(key, None)
            elif regular['reason'] not in gaps and not (plan.get('quantity_pending') and not increasing):
                reason += '。' + regular['reason']
            regular.update(action='仅研究', research_only=True, qty=0, reason=reason)
            return result
        return result
    if not exception:
        return result
    scope = dict(exception)
    pause = scope.pop('pause', False)
    if type(pause) is not bool or scope.keys() - caps.keys():
        raise ValueError('特例范围待核')
    if any(type(v) is not int or v <= caps[k] for k, v in scope.items()):
        raise ValueError('须明确本次放宽的层和上限')
    trial = replace(cfg, **scope)
    if (not plan.get('id') or gaps or plan['action'] not in ('首选', '加仓', '分批建仓')
            or not state or state['target_hit'] or state['paused'] != pause or (pause and scope)):
        return dict(result, reason='计划编号、申请范围、资料或回撤条件不符')
    if pause:
        # 此分支只生成申请。Trial 仍检查费用后净资产的全部预算；历史最大回撤到过 10% 也会拦下。
        trial = Trial(**{f.name:getattr(cfg, f.name) for f in fields(Trial)})
        result['pause_assumptions'] = '保持本次全部预算，按扣待付费用后净资产复算；历史最大回撤达10%也不生成样例。'
    candidate = review(plan, at, events, quotes, grouped, trial, **opts)
    if candidate['qty'] <= regular['qty']:
        return dict(result, reason=candidate['reason'])
    detail = {k:candidate[k] for k in ('qty', 'net', 'fee', 'loss', 'after')}
    detail.update(account=plan['account'], plan_id=plan['id'], at=at, code=plan['code'], action=plan['action'],
                  scope=dict(exception), regular_qty=regular['qty'], regular_paused=state['paused'])
    inputs = [plan, at, events, quotes, grouped, factors, opts, asdict(cfg), detail]
    digest = sha256(json.dumps(inputs, sort_keys=True, allow_nan=False).encode()).hexdigest()
    return dict(result, exception=dict(detail, digest=digest))


class SampleApplications:
    """同一离线演练复用此实例。重启后旧申请失效。"""

    def __init__(self):
        self._pending = {}
        self._used = set()

    def request(self, *args, **kwargs):
        result = assess(*args, **kwargs)
        case = result['exception']
        if case:
            key = case['account'], case['plan_id'], case['at']
            if key in self._used:
                return dict(result, exception=None, reason='本次特例已使用')
            token = token_hex(16)
            self._pending[key] = (token, case['digest'])
            result['token'] = token
        return result

    def confirm(self, token, *args, confirmed=False, **kwargs):
        """显式同意后按相同当时资料重算。返回一次样例回执，常规卡不变。"""
        if confirmed is not True:
            raise ValueError('须本人明确确认金额、压力损失和申请范围')
        result = assess(*args, **kwargs)
        case = result['exception']
        if not case:
            raise ValueError('本次申请不可行，须重新复评')
        key = case['account'], case['plan_id'], case['at']
        if self._pending.get(key) != (token, case['digest']):
            raise ValueError('申请已使用、已替换或复评资料已变')
        del self._pending[key]
        self._used.add(key)
        return dict(result, receipt=dict(case, status='仅本次样例确认'))


def close_protection(account, at, events, *, gain_gate_bp=None, proposed_drawdown_bp=None,
                     risk_checked=False, strategy_checked=False):
    """交易日收盘简报调用。自选门槛和回撤幅度只用来比较两组金额。"""
    now = datetime.fromisoformat(at)
    if now.tzinfo or any(datetime.fromisoformat(e['at']) > now for e in events):
        raise ValueError('只用北京时间该时点已知的账务记录')
    result = dict(account=account, day=now.date().isoformat(), active_drawdown_bp=1000,
                  gain_gate_bp=gain_gate_bp, proposed_drawdown_bp=proposed_drawdown_bp, proposal=None)
    if is_session(now.date()) is not True or now.time() < time(15):
        return dict(result, reason='等待已核交易日收盘')
    if not events:
        return dict(result, reason='缺当日收盘估值')
    book = replay(account, events)
    close = book['curve'][-1]
    if (book['disputes'] or close['equity'] is None or close['at'] != events[-1]['at']
            or events[-1]['kind'] != 'mark' or close['observation'] != '收盘'
            or close['at'][:10] != result['day'] or datetime.fromisoformat(close['at']).time() < time(15)):
        return dict(result, reason='收盘估值或账本待核')
    nav = Fraction(close['equity'], 100) / Fraction(close['units'])
    result.update(equity=close['equity'], profit=close['profit'], gain_bp=int((nav-1)*10000),
                  drawdown=close['drawdown'], current_room=close['room'])
    if any(p['equity'] is None for p in book['curve']):
        return dict(result, reason='历史净值资料有缺口')
    if nav <= 1 or close['profit'] <= 0:
        return dict(result, reason='扣除出入金后尚无净盈利')
    if risk_checked is not True or strategy_checked is not True:
        return dict(result, reason='持仓风险或策略验证资料待核，维持现有限制')
    if gain_gate_bp is not None:
        if type(gain_gate_bp) is not int or gain_gate_bp <= 0:
            raise ValueError('样例盈利门槛无效')
        if (nav-1)*10000 < gain_gate_bp:
            return dict(result, reason='样例盈利条件未满足')
    if proposed_drawdown_bp is None:
        return dict(result, reason='已有净盈利，等待具体放宽幅度和依据')
    if type(proposed_drawdown_bp) is not int or not 1000 < proposed_drawdown_bp < 10000:
        raise ValueError('样例放宽幅度无效')
    peak = max(Fraction(p['equity']) / Fraction(p['units']) for p in book['curve'])
    floor = ceil(peak * Fraction(close['units']) * (10000-proposed_drawdown_bp) / 10000)
    room = close['equity'] - floor
    return dict(result, proposal=dict(floor=floor, room=room, extra_room=room-close['room'],
                                      profit_at_floor=close['profit']-room),
                reason='收盘对照供本人逐次决定，继续沿用当前限制')
