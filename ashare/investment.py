"""私人研究与推送模拟。价格、金额为分，时刻带时区。"""
from datetime import date, datetime, timedelta
from unicodedata import normalize

from . import ai_million as ledger, board, exchange_calendar


def _instant(value):
    """仅有日期或无时区的记录不能证明资料在判断时已经可见。"""
    try:
        stamp = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return stamp if stamp.tzinfo is not None else None


def _evidence_visible(e, day, cutoff):
    if not cutoff or e.get('conflict') or e.get('issues') or e.get('stale'):
        return False
    collected = _instant(e.get('collected_at'))
    if 'collected_at' in e and (not collected or collected > cutoff):
        return False
    if e.get('visible'):
        stamp = _instant(e['visible'])
        return stamp is not None and stamp <= (collected or cutoff)
    # 复评仍以原研究日判断，不能让当日未核时刻的公告隔夜自动变成可见。
    if e.get('kind') not in ('经营', '归母利润非正') or e.get('time_basis') != '公告日早于研究日':
        return False
    try:
        published = date.fromisoformat(e.get('visible_date'))
    except (TypeError, ValueError):
        return False
    return (published.isoformat() == e['visible_date'] and published.isoformat() < day
            and published < cutoff.astimezone(ledger.BJ).date())


def _business_gaps(item):
    if not item.get('order_based'):
        return []
    business = item.get('business')
    return [k for k in ('合同','交付','单价','毛利','回款')
            if not isinstance(business, dict) or business.get(k) in (None, '', '未知', '待核')]


def _exit_proof(report, scan, review, now):
    """只认事前计划和实际观测。两分钟的连续破位是一项信号，不能算两票。"""
    plan = report['plan']
    stock = scan['universe'].get(report['code'], {})
    line = plan.get('exit_below')
    reason = plan.get('exit_reason')
    close = stock.get('close')
    if not (type(line) is int and plan['low'] <= line <= plan['high'] and close
            and line < round(close * 100) and isinstance(reason, str) and reason.strip()):
        return None
    at = _instant(plan.get('at'))
    if not at or at.astimezone(ledger.BJ).date().isoformat() != report['day'] or at.date() >= now.date():
        return None
    rows = review['phases'].get('开盘后', [])[-2:]
    if len(rows) != 2:
        return None
    for i, q in enumerate(rows):
        stamp = _instant(q['quote_at']).replace(second=0, microsecond=0)
        if (stamp != now.replace(second=0, microsecond=0) - timedelta(minutes=1-i)
                or not plan['low'] <= q['price_fen'] <= line or q.get('suspended') is not False or q.get('halted')
                or q.get('limit_locked') or q.get('source') != '腾讯'):
            return None
    proof = dict(reason=reason, below=line, prices=[q['price_fen'] for q in rows],
                 stamps=[q['quote_at'] for q in rows], source='腾讯', missing=_business_gaps(report),
                 entry_invalidated=bool(plan.get('entry_invalidated') or report.get('entry_invalidated')))
    if report.get('conflict') or plan.get('conflict'):
        # 封包只证明研究时已见该股净额，不把封包时刻补成资金供应商时刻。
        net, source, sealed = stock.get('net'), scan.get('flow_source'), _instant(scan.get('sealed_at'))
        if (source not in ('东财','新浪') or type(net) not in (int,float) or not net < 0
                or not sealed or sealed > at or sealed.astimezone(ledger.BJ).date().isoformat()!=report['day']):
            return None
        proof['flow'] = dict(kind='全天净额',source=source,fact=net,sealed_at=scan['sealed_at'])
    return proof


def source_counts(facts):
    """按来源和原件合并转载、派生指标。反向证据保留，不能拆成新的支持票。"""
    groups = []
    for e in facts:
        if e.get('fact') is None or not e.get('source'):
            continue
        keys = {('source', e.get('source_id') or e['source'])}
        for field, kind in (('origin', 'doc'), ('document_id', 'doc'),
                            ('market_sha256', 'digest'), ('original_sha256', 'digest')):
            if e.get(field):
                keys.add((kind, e[field]))
        stances = {e.get('stance', '支持')}
        for group in groups.copy():
            if keys & group[0]:
                keys.update(group[0])
                stances.update(group[1])
                groups.remove(group)
        groups.append((keys, stances))
    return (len(groups), sum('支持' in s for _, s in groups), sum('反对' in s for _, s in groups))


def rank(scan, reports, now, *, personal=False, reviewed_exits=(), independent_exits=()):
    """开放研究允许独立提名，复核当前资料、反证和资格后再选首位。"""
    covered = scan.get('universe', {})
    funds = scan.get('research', {}).get('funds', {})
    choices, excluded, gaps = [], {}, {}
    disputed_docs = {e[k] for r in reports for e in r.get('evidence', []) if e.get('conflict')
                     for k in ('origin', 'document_id', 'original_sha256') if e.get(k)}
    for item in reports:
        c = item['code']
        if c in excluded or any(r['code'] == c for r in choices):
            raise ValueError('同一股票需合并研究证据')
        stock = covered.get(c, {})
        name = stock.get('name')
        main = board.is_main(c) and isinstance(name, str) and board.tradable_name(normalize('NFKC', name))
        # 行情覆盖和研究答卷均不能授予个人 ETF 资格，具体名单另行核准。
        reasons = []
        if personal and not main:
            reasons.append('仅研究')
        if not (stock or c in funds or (ledger.CODE.fullmatch(c) and item.get('source') and item.get('price_fen', 0) > 0)):
            reasons.append('无对应行情')
        reviewed = _instant(item.get('reviewed_at'))
        if item.get('day') != scan['day'] or not reviewed or reviewed > now:
            reasons.append('日期或复核时刻不符')
        # 盘后答卷和后续复评将标记保存在计划内，独立研究也可在报告上标记。
        plan = item.get('plan') or {}
        independent = not personal and c in independent_exits and plan.get('action') in ledger.SELL
        disputed = any(obj.get(k) for obj in (item, plan) for k in ('conflict','entry_invalidated'))
        if item.get('invalidated') or plan.get('invalidated') or (disputed and not independent):
            reasons.append('依据失效或分歧待核')
        if not all(isinstance(item.get(k), str) and item[k].strip() for k in ('against', 'invalidation')):
            reasons.append('缺反证或失效条件')
        entry = plan.get('action') in (None, '买入', '加仓')
        facts, missing, untimed = [], set(), set()
        for e in item.get('evidence', []):
            fact = e.get('fact')
            visible = _evidence_visible(e, scan['day'], reviewed)
            if (visible and e.get('source') and e.get('kind')
                    and (fact or (type(fact) in (int, float) and fact == 0))):
                facts.append(e)
            else:
                kind = e.get('kind') or '未知资料'
                gaps.setdefault(c, []).append(kind + ('证据待核' if visible else '可见时刻待核'))
                # 已按当分钟行情复核的持仓退出，盘后缺时刻只留缺口，不算作支持证据。
                if (c in reviewed_exits and item['plan']['action'] in ledger.SELL and kind in ('行情', '经营')
                        and not (e.get('conflict') or e.get('stale') or e.get('issues'))
                        and e.get('visible') in (None, '') and not e.get('visible_date')):
                    untimed.add(kind)
                elif e.get('required'):
                    missing.add(kind)
        missing.update(set(item.get('required', ())) - {e['kind'] for e in facts} - untimed)
        if independent and missing:
            gaps.setdefault(c, []).extend(k + '待核' for k in sorted(missing))
        if not independent and (not (facts or untimed) or missing):
            reasons.append('必要证据待核 ' + '、'.join(sorted(missing)))
        absent = _business_gaps(item)
        if absent and not independent:
            reasons.append('经营链待核 ' + '、'.join(absent))
        sources, support, opposition = source_counts(facts)
        if entry:
            if any(e.get('conflict') or any(e.get(k) in disputed_docs for k in ('origin','document_id','original_sha256'))
                   for e in item.get('evidence', [])):
                reasons.append('关联原件存在分歧待核')
            if any(e.get('stance') == '反对' and e.get('material') for e in facts):
                reasons.append('重大反证待核')
            if facts and not support:
                reasons.append('缺少支持证据')
            if '逆势强股' in item.get('themes', ()) and not (
                    any(e['kind']=='经营' and e.get('stance')!='反对' for e in facts)
                    and isinstance(plan.get('sector_check'), str) and plan['sector_check'].strip()):
                reasons.append('逆势经营依据或补跌风险待核')
        if reasons:
            excluded[c] = reasons
        else:
            choices.append(dict(code=c, independent_sources=sources, supporting_sources=support, evidence=facts,
                                opposing_sources=opposition, entry=entry, themes=item.get('themes', []),
                                against=item['against'], invalidation=item['invalidation'], personal=main,
                                simulated=bool(ledger.CODE.fullmatch(c)), tradable=item.get('tradable'),
                                reviewed_at=item['reviewed_at']))
    def priority(r):
        return -r['supporting_sources'], r['opposing_sources']
    choices.sort(key=lambda r: (r['tradable'] is not True, priority(r)))
    entries = [i for i in choices if i['entry'] and i['simulated'] and i['supporting_sources']]
    eligible = [i for i in entries if i['tradable'] is True]
    leaders = [i['code'] for i in eligible if priority(i) == priority(eligible[0])]
    first = leaders[0] if len(leaders) == 1 else None
    tied = leaders if len(leaders) > 1 else []
    by_theme = {}
    for row in eligible:
        for theme in row['themes']:
            best, codes = by_theme.setdefault(theme, (priority(row), []))
            if best == priority(row):
                codes.append(row['code'])
    return dict(choices=choices, excluded=excluded, gaps=gaps, first=first, tied=tied,
                by_theme={k:codes for k, (_,codes) in by_theme.items()},
                reserves=[i['code'] for i in eligible if i['code'] not in leaders],
                status='已复核' if first else '并列待比较' if tied else
                '任务失败' if scan.get('failed') else '等待条件' if entries else
                '数据缺失' if (not covered and not reports) or any('无对应行情' in r for r in excluded.values()) else
                '研究未完成' if not reports or any('待核' in str(r) for r in excluded.values()) else '无合适机会')


def _observed(row, now):
    quoted, collected = _instant(row.get('quote_at')), _instant(row.get('collected_at'))
    price = row.get('price_fen')
    if (quoted and collected and quoted <= collected <= now and type(price) is int and price > 0
            and not (row.get('conflict') or row.get('issues') or row.get('stale'))):
        return quoted, collected


def review(plan, observations, now, *, held=0, sellable=0, pending=0, next_open=None):
    """每次按原计划以来的观测重算，不据最终价推断中间过程。"""
    start = datetime.fromisoformat(plan['at'])
    end = datetime.fromisoformat(plan['until'])
    timeline = []
    for row in observations:
        if row['code'] != plan['code']:
            continue
        times = _observed(row, now)
        if times and start <= times[0]:
            timeline.append((*times, row))
    timeline.sort(key=lambda entry: entry[:2])
    phases = {}
    for quoted, _, r in timeline:
        t = quoted.astimezone(ledger.BJ).strftime('%H:%M:%S')
        phase = ('盘前' if t < '09:15:00' else '可撤竞价' if t < '09:20:00' else '不可撤竞价' if t < '09:25:00'
                 else '撮合' if t < '09:30:00' else '开盘后')
        phases.setdefault(phase, []).append(r)
    result = dict(original=plan, phases=phases, displayed_at=now.isoformat(), held=held, sellable=sellable,
                  pending=pending, next_open=next_open, status='资料不足', issues=[])
    if not timeline:
        return dict(result, issues=['缺少可核报价或采集时刻'])
    quoted, _, q = timeline[-1]
    if any(stamp == quoted and row['price_fen'] != q['price_fen'] for stamp, _, row in timeline):
        return dict(result, issues=['同一时刻报价冲突'])
    checked = _instant(plan.get('reviewed_at'))
    price = q['price_fen']
    issues = result['issues']
    result.update(price_fen=price, quote_at=q['quote_at'], collected_at=q['collected_at'], reviewed_at=plan.get('reviewed_at'),
                  remaining=plan['objective'] - price, invalidation_distance=price - plan['stop'])
    if now >= end or (next_open and datetime.fromisoformat(next_open) >= end):
        return dict(result, status='已错过')
    if not checked or checked > now or checked < start or (now-quoted).total_seconds() > plan['max_age'] or not exchange_calendar.is_session(now.astimezone(ledger.BJ).date()):
        return dict(result, issues=['行情或复核时间待核'])
    if pending:
        issues.append('已有在途委托，核对余单')
    if plan['action'] in ledger.SELL and not sellable:
        issues.append('暂无可卖量')
    if q.get('halted') or q.get('suspended') or q.get('limit_locked'):
        issues.append('停牌或封板')
    elif (plan['action'] in ('买入','加仓') and q.get('limit_up') and price>=q['limit_up']
          and (not q.get('ask') or not q.get('ask_qty'))):
        issues.append('涨停无可核卖盘')
    independent = plan.get('new_evidence')
    if plan['action'] in ledger.SELL:
        if not plan['low'] <= price <= plan['high']:
            issues.append('未进入卖出区间')
        if plan.get('signal_only') and not (plan.get('sustained') or plan.get('verified_risk')):
            issues.append('单次波动待复核')
    elif plan['action'] != '持有':
        if plan.get('exit_policy') == 'dynamic-v1':
            ask = q.get('ask')
            if q.get('suspended') is not False or not ask or not q.get('limit_up') or q.get('ask_qty') is None:
                issues.append('买入盘口待核')
            elif not plan['low'] <= ask <= plan['high'] or ask >= min(q['limit_up'], plan['objective']) or price >= q['limit_up']:
                issues.append('卖一价格受限或超出计划')
            elif q['ask_qty'] < (200 if plan['code'].startswith('sh68') else 100):
                issues.append('卖量不足一个交易单位')
        crossed = [stamp for stamp, _, r in timeline if not plan['low'] <= r['price_fen'] <= plan['high']]
        if price <= plan['stop'] or price >= plan['objective'] or not plan['low'] <= price <= plan['high']:
            issues.append('价格越界')
        elif crossed and (checked <= crossed[-1] or not any(crossed[-1] < t <= checked and received <= checked
                                                          for t, received, _ in timeline) or not independent or
                          not all(plan.get(k) for k in ('cause','stabilized','sector_check','flow_check'))):
            issues.append('越界后回归，需核下跌路径与企稳证据')
        if (held or plan.get('last_exit')) and not independent:
            issues.append('新增投入需独立依据')
    if plan.get('invalidated') or plan.get('material_change'):
        issues.append('关键依据改变')
    if plan.get('extended') and not (independent and plan.get('original_reason')):
        issues.append('延长持有需保留原判断与新证据')
    if plan.get('switch') and not plan.get('sell_without_replacement'):
        issues.append('原持仓退出依据不足')
    if plan.get('switch'):
        result['switch'] = dict(fully_sold='核净回款和买价再评估', partial='仅按已到账资金复算',
                                price_outside='留现金并重评', friction=plan['fees'] + plan['slippage'])
    result['alternatives'] = ['维持原仓', '分批调整', '换股', '留现金']
    result['status'] = '需重评' if issues else '仍有效'
    return result


def decide(scan, reports, observations, now, book):
    """按当前持仓逐个复核，原首选失效后重排所有仍有效的机会。"""
    reviewed, valid, exits, independent = {}, [], set(), set()
    for report in reports:
        c = report['code']
        position = book['positions'].get(c, {})
        if not report.get('plan'):
            continue
        plan = report['plan']
        if plan['code'] != c or not all(plan.get(k) for k in ('reason', 'period', 'check', 'invalidation')):
            raise ValueError('需明确标的、周期、依据、失效条件与复核时间')
        previous = next((t for t in reversed(book['trades']) if t['code']==c and t.get('round_pnl') is not None), None)
        if previous:
            plan = dict(plan, last_exit=previous['finish'])
        held = position.get('qty', 0)
        sellable = min(held, position.get('sellable', held))
        if plan['action'] in ledger.SELL:
            today = now.astimezone(ledger.BJ).date().isoformat()
            locked = sum(t['qty'] for t in book['trades'] if t['code']==c and t['finish'][:10]==today
                         and t['action'] in ('买入','加仓'))
            locked += sum(a.get('bonus_qty',0) for a in book.get('actions',[]) if a['day']==today and a['code']==c)
            sellable = min(sellable, max(0, held-locked))
        result = review(plan, observations, now, held=held, sellable=sellable)
        reviewed[c] = result
        if result['status'] == '仍有效':
            if plan['action'] in ledger.SELL:
                quoted = datetime.fromisoformat(result['quote_at'])
                if quoted.replace(second=0, microsecond=0) != now.replace(second=0, microsecond=0):
                    result.update(status='资料不足', issues=['行情过期'])
                    continue
                if (plan.get('exit_policy')=='dynamic-v1' and report.get('order_based')
                        and (plan.get('exit_below') is not None or plan.get('exit_reason'))):
                    proof = _exit_proof(report, scan, result, now)
                    if not proof:
                        result.update(status='需重评', issues=['独立退出信号待核'])
                        continue
                    result['exit_proof'] = proof
                    independent.add(c)
                exits.add(c)
            valid.append(report)
    market = rank(scan, valid, now, reviewed_exits=exits, independent_exits=independent)
    personal = rank(scan, valid, now, personal=True, reviewed_exits=exits)
    for ranking in (market, personal):
        if not valid and reviewed and not scan.get('failed'):
            statuses = {r['status'] for r in reviewed.values()}
            ranking['status'] = ('数据缺失' if '资料不足' in statuses else '无合适机会' if statuses == {'已错过'}
                                 else '等待条件')
    for c, gaps in market['gaps'].items():
        reviewed[c]['evidence_gaps'] = gaps
    actions = []
    for choice in market['choices']:
        code = choice['code']
        plan = reviewed[code]['original']
        if not choice['simulated'] or plan['action'] not in (*ledger.SELL, '买入', '加仓'):
            continue
        if plan['action'] not in ledger.SELL and choice['tradable'] is not True:
            continue
        if plan['action'] in ledger.SELL and plan.get('exit_policy')=='dynamic-v1':
            row = reviewed[code]
            q = row['phases']['开盘后'][-1]
            if (q.get('suspended') is not False or not q.get('bid') or not q.get('limit_down')
                    or not q.get('bid_qty') or q['price_fen'] <= q['limit_down']
                    or not plan['low'] <= q['bid'] <= plan['high']):
                row.update(status='需重评', issues=['退出盘口待核或价格受限'])
                continue
            if 'target_pct' in plan:
                row.update(status='需重评',issues=['退出请指定股数或持仓比例'])
                continue
            size = plan.get('qty') or row['held'] * plan.get('sell_pct',100) // 100
            size = min(size,row['sellable'])
            if size < row['sellable']:
                size = size // 100 * 100
                if code.startswith('sh68') and size < 200:
                    size = 0
            if not size or q['bid_qty'] < size:
                row.update(status='需重评', issues=['退出数量或对手盘不足'])
                continue
            if size != row['held'] or plan['action'] != '清仓':
                plan = dict(plan, qty=size, action='减仓' if plan['action']=='清仓' else plan['action'])
                plan.pop('sell_pct',None)
                row['original'] = plan
        ledger._instruction(plan)
        actions.append(plan)
    actions.sort(key=lambda p: (p['action'] not in ledger.SELL,
                                -max(0, reviewed[p['code']]['invalidation_distance']) * reviewed[p['code']]['held'],
                                p['until']))
    return dict(at=now.isoformat(), market=market, personal=personal, reviews=reviewed, actions=actions)


def dispatch(pre, packet, now, url, allowed, *, quote_at=ledger.quote_at_acceptance, clock=None, record=None):
    """单一写入端调用。只有通过复评且含明确动作的模型答卷才能进入交易推送。"""
    clock = clock or (lambda: datetime.now(ledger.BJ))
    book = ledger.update(now)
    result = decide(packet['scan'], packet['reports'], packet['observations'], now, book)
    result.update(receipts=[],errors=[])
    for plan in result['actions']:
        def valid(at):
            stamp = datetime.fromisoformat(result['reviews'][plan['code']]['quote_at'])
            if plan['action'] in ledger.SELL and stamp.replace(second=0,microsecond=0) != at.replace(second=0,microsecond=0):
                return False
            return allowed(at) and at < datetime.fromisoformat(plan['until']) and 0 <= (at-stamp).total_seconds() <= plan['max_age']
        prices = {c:r['price_fen'] for c,r in result['reviews'].items() if r['status']=='仍有效'}
        if 'target_pct' in plan:
            latest, marks = {}, {}
            for r in packet['observations']:
                c = r['code']
                if c not in book['positions']:
                    continue
                times = _observed(r, now)
                if not times or (now-times[0]).total_seconds() > plan['max_age']:
                    continue
                stamp = times[0]
                if c not in latest or stamp > latest[c]:
                    latest[c], marks[c] = stamp, set()
                if stamp == latest[c]:
                    marks[c].add(r['price_fen'])
            for c, values in marks.items():
                if len(values) == 1:
                    prices[c] = next(iter(values))
                else:
                    prices.pop(c, None)
        review_row = result['reviews'][plan['code']]
        if not valid(clock()):
            review_row.update(status='需重评', issues=['发送前报价或计划过期'])
            continue
        pending = book['pending'] + book['uncertain_delivery']
        if pending and (plan['action'] not in ledger.SELL or plan['code'] in pending or 'target_pct' in plan):
            review_row.update(status='需重评', issues=['前序交易或余额待核'])
            continue
        try:
            prepared = ledger.prepare(plan, clock(), prices)
            if plan['action'] in ledger.SELL and prepared['planned_qty'] > review_row['sellable']:
                review_row.update(status='需重评', issues=['T+1 可卖不足'])
                continue
            if (plan['action'] in ledger.SELL and plan.get('exit_policy')=='dynamic-v1'
                    and prepared['planned_qty'] > review_row['phases']['开盘后'][-1]['bid_qty']):
                review_row.update(status='需重评', issues=['退出数量或对手盘不足'])
                continue
        except ValueError as exc:
            review_row.update(status='需重评', issues=[str(exc)])
            continue
        try:
            detail = url
            if packet.get('session'):
                from . import wechat_brief
                report = wechat_brief.trade_report(packet['session'],plan,review_row,prepared['planned_qty'])
                detail = pre.link(report,(pre.ROOT/'reader.bin').read_bytes())
            updated = ledger.push_trade(pre, plan, detail, valid, quote_at, prices=prices, clock=clock)
        except BaseException as exc:
            status = ledger.delivery_state(ledger.delivery_receipt(plan['message_id']))
            if status in ('未发送','已受理') or not isinstance(exc,(RuntimeError,ValueError,OSError)):
                # 受理后取价中断时保留渠道事实，由账本按原时刻恢复。
                review_row.update(status=status, issues=['入账待核' if status=='已受理' else status])
                if record:
                    record(review_row)
                raise
            updated = None
        if updated is None:
            book = ledger.update(clock())
            status = ledger.delivery_state(ledger.delivery_receipt(plan['message_id']))
            result['errors'].append(f"{plan['code']} {status}")
            review_row.update(status=status, issues=[status])
        else:
            book = updated
        trade = next((t for t in book['trades'] if t['message_id']==plan['message_id']), None)
        if trade:
            result['receipts'].append(trade)
            review_row['status'] = '已受理'
        if record:
            record(review_row,trade)
    if result['errors'] and not record:
        raise RuntimeError('、'.join(result['errors']))
    return result


def attribution(book, samples=()):
    """按买入批次先进先出归因，独立于账本的平均成本结算。"""
    lots, exits = {}, []
    for t in book['trades']:
        if not t['qty']:
            continue
        c = t['code']
        if t['action'] not in ledger.SELL:
            lots[t['message_id']] = dict(code=c, at=t['finish'], qty=t['qty'], left=t['qty'],
                cost=t['price_fen']*t['qty']+t['fee'], proceeds=0, action=t['action'], reductions=[],
                observed_peak=t['price_fen'], executable_peak=None)
            continue
        n, total = t['qty'], t['qty'] * t['price_fen'] - t['fee']
        for lot in lots.values():
            if lot['code'] != c or not lot['left'] or not n:
                continue
            take = min(lot['left'], n)
            net = total * take // n
            if t.get('execution', {}).get('status') == '盘口可覆盖' and lot['at'][:10] < t['finish'][:10]:
                lot['executable_peak'] = max(lot['executable_peak'] or 0, t['execution']['price_fen'])
            lot['left'] -= take
            lot['proceeds'] += net
            lot['reductions'].append(dict(at=t['finish'],qty=take,net=net))
            if not lot['left']:
                lot['exit'] = t['finish']
            total -= net
            n -= take
        later = [m[c] for day, m in sorted(book['marks'].items()) if day > t['finish'][:10] and c in m]
        exits.append(dict(code=c, at=t['finish'], released=t['qty']*t['price_fen']-t['fee'],
                          missed=max([0]+[p-t['price_fen'] for p in later])*t['qty'] if later else None,
                          avoided=max([0]+[t['price_fen']-p for p in later])*t['qty'] if later else None))
    quotes = {}
    for q in samples:
        quotes.setdefault(q['code'], []).append(q)
    for lot in lots.values():
        c = lot['code']
        end = lot.get('exit', '9999-12-31')
        closes = [m[c] for day, m in sorted(book['marks'].items()) if lot['at'][:10] <= day < end[:10] and c in m]
        observed = [t['price_fen'] for t in book['trades'] if t['code']==c and lot['at'] <= t['finish'] <= end and t['price_fen']]
        observed.append(lot['observed_peak'])
        executable = [lot['executable_peak']] if lot['executable_peak'] else []
        for q in quotes.get(c, []):
            stamp = q['quote_at']
            if not lot['at'] <= stamp <= end:
                continue
            observed.append(q['price_fen'])
            if stamp[:10] == lot['at'][:10]:
                continue
            left = lot['qty'] - sum(r['qty'] for r in lot['reductions'] if r['at'] < stamp)
            row = dict(code=c, action='卖出', finish=stamp, price_fen=q['price_fen'], market=q)
            if left and ledger._liquidity(row, left, left, left)['status']=='盘口可覆盖':
                executable.append(q['bid'])
        lot.update(observed_peak=max(observed), close_peak=max(closes, default=None), executable_peak=max(executable, default=None))
        if any(a['code'] == c and lot['at'][:10] < a['day'] <= end[:10] for a in book['actions']):
            lot['issue'] = '跨权息批次待复核'
            continue
        left = lot['left']
        basis = (lot['cost'] * left + lot['qty']//2) // lot['qty']
        lot['realized'] = lot['proceeds'] - (lot['cost'] - basis)
        last = book['days'][-1] if book['days'] else None
        marked = last and last['day'] >= lot['at'][:10] and c not in last['missing'] and c not in last['pending']
        if not left or (closes and marked):
            lot['floating'] = closes[-1]*left - basis if left else 0
            lot['net'] = lot['realized'] + lot['floating']
            lot['giveback'] = (max(closes)-closes[-1])*left if closes else None
        elif left:
            lot.update(floating=None, net=None, giveback=None)
    return dict(lots=lots, exits=exits)
