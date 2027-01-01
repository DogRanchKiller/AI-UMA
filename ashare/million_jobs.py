"""香港百万账户的盘后研究、盘中复评和独立日结入口。"""
from datetime import date, datetime
from hashlib import sha256
import json

from . import ai_million as ledger, ai_relay, exchange_calendar, investment, minute, paths, review_receipts
from .ai_million import delivery_state


TASK = '''用封包里的收盘资料独立制定次日模拟预案。股票 close、ETF 收盘用元，账户金额、成本和答卷价格用分。只返回 JSON 对象，包含 reason 和 plans 数组。
无机会时 plans 为空并说明理由。每条包含 code、action（买入、加仓、减仓、卖出、清仓、持有）、reason、against、period、
invalidation、check、low、high、stop、objective、until（次日北京时间 HH:MM）、new_evidence（无则空字符串）。
买入或加仓用 qty 股、buy_pct 可用现金百分比、target_pct 总资产目标百分比三选一。减仓或卖出用 qty 或 sell_pct 持仓百分比，
清仓和持有不填数量。比例为整数。只根据可见证据，比较维持、分批调整、换股与留现，陈述反证和实际失效条件。
股票交易仅在 low 至 high 内触发，包括卖出。卖出 low 是最低可接受价，可低于原止损 stop。题材仅作背景。订单驱动时写 order_based=true，business 中列合同、交付、单价、毛利、回款，未知留 null。
不因持有时间到期或单一形态卖出。对每个持仓单独作答。ETF 与现金仅供对照。逆势强股须有已核经营依据，并在 sector_check 中说明独立驱动及补跌风险。
订单驱动的持仓须区分原买入依据失效（entry_invalidated=true）、当前方案失效（invalidated=true）和未解分歧（conflict=true）。
经营资料缺失本身不是卖出理由。已有仓位可另列减仓或清仓方案，给出独立于订单的保护依据 exit_reason 和保护价 exit_below（整数分，在卖出区间内且低于当日收盘价）。
触发需连续两个相邻交易分钟价格在 low 至保护价之间。有分歧时还须已核异源全天资金净流出。无独立依据时继续跟踪，不编造证据。'''


def _current_reports(research, state):
    reports = []
    for report in research.get('reports', []):
        revision = state.get('revisions', {}).get(report['code'], {})
        if revision.get('status') == '已复评':
            plan = revision['plan']
            if plan['supersedes'] == report['plan']['message_id']:
                report = dict(report, plan=plan, reviewed_at=plan['reviewed_at'])
        reports.append(report)
    return reports


def latest_reports(day):
    """读取指定交易日的最新预案，复评中或失败时仍保留原版。"""
    root = paths.DATA / 'ai_million'
    source = root / 'research' / f'{day}.json'
    monitor = root / 'monitor' / f'{day}.json'
    if not source.is_file():
        return []
    record = json.loads(source.read_bytes())
    if paths.unified():
        from . import close_proof
        return close_proof.reviewed_reports(paths.DATA,record)[1]
    return _current_reports(record, json.loads(monitor.read_bytes()) if monitor.is_file() else {})


def _study(scan, finance, root, now, ask):
    from . import active_research, daily_picks, evo_store, research_levels
    path = root/'studies'/scan['day']/(finance['version']+'.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    model = 'decision' if ask is None else '隔离验证'
    saved = json.loads(path.read_bytes()) if path.exists() else dict(model=model, attempts=[])
    if saved['model'] != model:
        raise ValueError('研究模型与初次封存不符')
    if 'study' in saved:
        if ask is None:
            from . import close_proof
            prior = saved['study']
            if 'qualification' not in prior or (prior['qualification']['verified'] and not close_proof.verified_study(
                    saved, scan, prior['decision'])):
                return dict(prior, status='缺资料', reason='旧版或审核凭据待核，仅观察', qualification={}, decision={})
        return saved['study']
    if saved.get('status') == '请求结果待核' or len(saved['attempts']) >= 2:
        raise RuntimeError(saved['status'] + '，不再自动请求')
    calls = []
    saved['attempts'].append(calls)
    saved.update(status='请求结果待核', at=now.isoformat(), version=finance['version'], scanned=len(scan['universe']))

    def save():
        ledger._save(path, saved)

    def request(prompt, data):
        key = evo_store.digest([prompt, data])
        for prior in saved['attempts'][:-1]:
            for completed in prior:
                if (completed['request'] == key and completed['stage'] == '发现'
                        and completed is not prior[-1] and 'answer' in completed):
                    return completed['answer']
        call = dict(stage=data['stage'], model=model, request=key,
                    started_at=(datetime.now(ledger.BJ) if ask is None else now).isoformat())
        if data['stage']=='发现':
            call['codes'] = [row[0] for row in data['rows']]
        calls.append(call)
        save()
        if ask is not None:
            answer = ask(prompt, data)
        elif data['stage']=='深研':
            from . import joint_research
            members = call['members'] = {}
            screens = [c for batch in saved['attempts'] for c in batch if c['stage']=='发现']
            panel, answer = joint_research.consult(data, members, save, screens=screens)
            saved['panel'] = {k:v for k,v in panel.items() if k!='calls'}
        else:
            answer = ai_relay.ask_decision('Cedar', prompt, data, receipt=call)
        call['answer'] = answer
        return answer

    try:
        study = active_research.discover(scan, finance, request)
        if ask is None and datetime.now(ledger.BJ).date() != now.date():
            raise ValueError('主动研究已过期')
    except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
        if not isinstance(exc, OSError) and str(exc) != 'AI 中转连接失败或超时':
            saved['status'] = '研究失败'
        saved['error'] = type(exc).__name__
        ledger._save(path, saved)
        raise
    # 规则精选可能在独立研究之后才封存，允许交付时再对照，不能预填空名单。
    sealed = daily_picks._file(scan['day'])
    chosen = None
    if sealed.is_file():
        try:
            rule = json.loads(sealed.read_bytes())
            seal = rule.pop('sha256')
            if (seal == daily_picks._seal(rule) and rule['packet']['date'] == scan['day']
                    and investment._instant(rule['at']) <= now):
                chosen = rule['packet']['chosen']
        except (KeyError, TypeError, ValueError, OSError, AttributeError):
            saved['rule_issue'] = '规则原件待核'
    study['rule'] = active_research.compare(study, chosen)
    until = datetime.fromisoformat(f'{exchange_calendar.next_session(now.date())}T15:00:00+08:00')
    qualification = study['qualification'] = research_levels.classify(scan, finance, study, saved, until)
    if 'panel' in saved:
        panel = saved['panel']
        study['decision'] = dict(id=panel['id'], status=panel['status'], verified=qualification['verified'],
                                 qualification=evo_store.digest(qualification), cost_fen=qualification['cost_fen'],
                                 until=until.isoformat())
        if panel['status'] in ('研究失败','缺答降级'):
            study['status'] = panel['status']
    if ask is None and study['status'] not in ('研究失败','缺答降级') and (
            not qualification['verified'] or study['ranked'] and not qualification['formal']):
        study['status'] = '缺资料'
        study['reason'] += ' 仅观察：'+'、'.join(qualification['issues'] or ['行情、研究依据或策略资格待核'])
    study['screen'] = active_research.compare(study, [r['code'] for r in scan['research']['candidates']])
    saved.update(study=study, status=study['status'], error=None)
    ledger._save(path, saved)
    return study


def research(scan, now, ask=None):
    day = str(now.date())
    target = exchange_calendar.next_session(now.date())
    if day != scan['day'] or not target or now.hour < 15 or not exchange_calendar.is_session(now.date()):
        raise ValueError('研究日或次日时点不符')
    root = paths.DATA / 'ai_million'
    path = root / 'research' / f'{target}.json'
    record = json.loads(path.read_bytes()) if path.is_file() else None
    if ask is None and paths.unified() and not scan.get('finance_version'):
        raise ValueError('统一研究缺金融版本')
    if record:
        if ask is None and 'finance_version' in scan:
            from . import close_proof
            if record.get('study',{}).get('version') != scan['finance_version']:
                raise ValueError('研究资料与首次封存不符')
            if record['status'] in ('已有预案','主动空仓','缺资料','无合适机会'):
                issue = close_proof.audit(paths.DATA,record)
                if issue and (record['status'] in ('已有预案','主动空仓') or record['study'].get('ranked')):
                    return dict(record, status='缺资料', reason=issue, reports=[], ranking={}, packet={},
                                study=dict(version=scan['finance_version'],status='缺资料',ranked=[]))
        if record['status'] in ('已有预案','主动空仓','缺资料','无合适机会') or (record.get('study') and not record.get('attempts')):
            return record
        if record['status'] != '研究失败' or len(record.get('attempts', [])) >= 2:
            raise RuntimeError(record['status'] + '，不再自动请求')
    if 'universe' not in scan or 'flow_source' not in scan:
        # 早期初筛只封候选。只有首次研究已保存的原包能补足行情与来源。
        if not record:
            raise ValueError('旧初筛未封存行情及来源，无法核对原始资料')
        original = record['packet']
        rows = [r for r in scan['research']['candidates'] if r['code'] in original['stocks']]
        if original['facts'] != rows:
            raise ValueError('候选资料与首次封存不符')
        scan = dict(scan, universe=original['stocks'], flow_source=original['source'],
                    research=dict(scan['research'], candidates=rows))
    book = json.loads((root / 'account.json').read_bytes())
    ready = (book['days'] and book['days'][-1]['day'] == day and not book['pending']
             and not book.get('uncertain_delivery') and book['days'][-1]['equity'] is not None)
    if not ready:
        raise ValueError('当日模拟账本未核完')
    path.parent.mkdir(exist_ok=True)
    candidates = scan['research']['candidates']
    # 旧封包仍按原分组选代表。新研究独立提名，持仓始终进入复评。
    selected = set(book['positions'])
    entries = set()
    groups = {}
    cutoff = investment._instant(record['at']) if record else now
    if 'at' in scan:
        sealed = investment._instant(scan['at'])
        if not sealed or sealed > cutoff or str(sealed.astimezone(ledger.BJ).date()) != day:
            raise ValueError('初筛封存时刻不符')
        cutoff = sealed
    finance = study = None
    if 'finance_version' in scan:
        from . import finance_packet
        finance = finance_packet.read(scan, cutoff)
        if record and record['packet'].get('finance', {}).get('version') != finance['version']:
            raise ValueError('研究资料与首次封存不符')
        if not record or 'study' in record:
            study = _study(scan, finance, root, now, ask)
            if ask is None:
                qualification = study['qualification']
                if qualification.get('verified'):
                    entries.update(qualification['formal'])
            else:
                entries.update(r['code'] for r in study['ranked'] if '正式收盘' not in r['gaps'])
            selected.update(entries)
    facts = {}
    for row in candidates:
        c = row['code']
        if study and c not in selected:
            continue
        verified = finance['stocks'].get(c, {}) if finance else {}
        if verified.get('conflict'):
            if c in selected:
                raise ValueError('持仓跨源行情冲突，待核')
            continue
        if 'sources' in row:
            sources = []
            for e in row['sources']:
                category = {'行情':'quote','当日下跌':'quote','全天净额':'flow','午后净额':'flow',
                            '经营':'financial','归母利润非正':'financial'}.get(e['kind'])
                visible = investment._evidence_visible(e, day, cutoff)
                if finance and category and category not in verified:
                    visible = False
                sources.append(e if visible else dict(e, fact=None))
            row = dict(row, sources=sources, evidence={e['kind']:e['fact'] for e in sources if e['fact'] is not None})
        facts[c] = row
        if study or not row['evidence'] and not row.get('sources'):
            continue
        industry = scan['universe'][c]['industry'] if not finance or 'industry' in verified else None
        group = (industry, tuple(row['themes']), row.get('volatility_band'))
        score = (investment.source_counts(row['sources'])[1] if 'sources' in row else len(row['evidence']))
        groups.setdefault(group, []).append((score,c))
    for peers in groups.values():
        best = max(score for score,_ in peers)
        selected.update(c for score,c in peers if score==best)
    universe = {c: scan['universe'][c].copy() for c in sorted(selected) if c in scan['universe']}
    # 初筛摘要与逐项证据会同时发给模型，不能从摘要读回已被屏蔽的数值。
    exit_reference = {}
    for c, stock in universe.items():
        rows = facts.get(c, {}).get('sources', [])
        for e in rows:
            if e['fact'] is not None:
                continue
            fields = {'行情':('close','pct','volume'), '全天净额':('net',), '午后净额':('pm',)}.get(e['kind'], ())
            # 只缺供应商时刻的旧收盘档可供持仓保护复核，不能混入模型证据。
            if (c in book['positions'] and e['kind'] in ('行情','全天净额') and not e.get('visible')
                    and 'collected_at' not in e and not any(e.get(k) for k in ('conflict','issues','stale'))
                    and not (e['kind']=='行情' and stock.get('available_at'))):
                field = fields[0]
                exit_reference.setdefault(c,{})[field] = stock.get(field)
            stock.update({k:None for k in fields if k in stock})
        if stock.get('available_at') and not investment._evidence_visible(
                dict(stock, visible=stock['available_at']), day, cutoff):
            stock.update(close=None, pct=None, volume=None)
    if book['positions'].keys() - universe.keys():
        raise ValueError('持仓缺少当日行情，无法完成研究')
    packet = dict(day=day, target=str(target), cash=book['cash'], positions=book['positions'],
                  funds=scan['research'].get('funds', {}), cash_return=0,
                  stocks=universe, facts=[r for c,r in facts.items() if c in selected],
                  source=scan['flow_source'], gaps=scan['gaps'])
    if book.get('receivable'):
        packet['receivable'] = book['receivable']
    last_exits = {t['code']:t['finish'] for t in book['trades']
                  if t['code'] in universe and t.get('round_pnl') is not None}
    if last_exits:
        packet['last_exits'] = last_exits
    if 'at' in scan:
        packet['scan_at'] = scan['at']
    if finance:
        packet['finance'] = finance_packet.project(finance, selected)
        if study:
            packet['research'] = [r for r in study['ranked'] if r['code'] in entries]
            if 'decision' in study:
                packet['decision'] = study['decision']
            # 原初筛可能有从过期行业、缺时刻资金推导的方向，只保留核准的逐项证据。
            packet['facts'] = []
        for c, stock in universe.items():
            verified = finance['stocks'].get(c, {})
            if verified.get('conflict'):
                raise ValueError('持仓跨源行情冲突，待核')
            if 'industry' not in verified:
                stock['industry'] = None
            if 'quote' not in verified:
                stock.update(close=None, pct=None, volume=None)
            if 'flow' not in verified:
                stock.update(net=None, pm=None)
            if study:
                flow = verified.get('flow', {}).get('value', {})
                stock.update(net=flow.get('net'), pm=flow.get('pm'))
                universe[c] = {k:stock.get(k) for k in ('name','close','pct','volume','industry','net','pm',
                                                       'available_at','collected_at','quote_source','market_sha256')}
                sources = facts.get(c, {}).get('sources', [])
                if sources:
                    packet['facts'].append(dict(code=c, sources=[e for e in sources if e.get('fact') is not None]))
    if record:
        if record['packet'] != packet or record.get('exit_reference', {}) != exit_reference:
            raise ValueError('研究资料与首次封存不符')
        if 'attempts' not in record:
            record['attempts'] = [dict(attempt=1, started_at=record['at'], finished_at=None,
                                       status=record['status'], error=record.get('error'), model=record['model'])]
    else:
        record = dict(at=now.isoformat(), day=day, target=str(target), packet=packet,
                      exit_reference=exit_reference, reports=[], attempts=[])
        if study:
            record['study'] = dict(version=study['version'], status=study['status'], ranked=packet['research'],
                                   first=study['qualification'].get('first'), counts=study['qualification'].get('counts'))
            if not universe:
                status = ('主动空仓' if study['status']=='无合适机会' and ask is None
                          and study['qualification'].get('verified') else study['status'])
                checked = datetime.now(ledger.BJ) if ask is None else now
                record.update(status=status, reason=study['reason'], reviewed_at=checked.isoformat(),
                              finished_at=checked.isoformat(), model='decision' if ask is None else '隔离验证',
                              ranking=dict(status=study['status'], choices=[], excluded=study['excluded'], gaps={}),
                              coverage=dict(scanned=study['scanned'], nominated=len(candidates), submitted=0, planned=0))
                ledger._save(path, record)
                return record
    model = ai_relay.settings()['model'] if ask is None else '隔离验证'
    attempt = dict(attempt=len(record['attempts'])+1, started_at=now.isoformat(), finished_at=None,
                   status='请求结果待核', error=None, model=model)
    record['attempts'].append(attempt)
    record.update(attempt)
    ledger._save(path, record)
    try:
        task = TASK
        if study:
            task += '\n仅 research 内允许买入或加仓。其他持仓只复评持有、减仓或退出。无预案时必须提供 empty，取值「缺资料」或「无合适机会」。公告标题不能证明订单或上下游关系。'
        if ask is None:
            call = attempt['call'] = dict(model=model, started_at=attempt['started_at'])
            answer = review_receipts.ask_logged(task, packet, call)
        else:
            answer = ask(task, packet)
        checked = datetime.now(ledger.BJ) if ask is None else now
        if (checked.date() != now.date() or not isinstance(answer, dict) or not isinstance(answer.get('reason'), str)
                or not answer['reason'].strip() or not isinstance(answer.get('plans'), list)):
            raise ValueError('答卷不完整或过期')
        reports = []
        for p in answer['plans']:
            c = p['code']
            if c not in universe or any(r['code']==c for r in reports):
                raise ValueError('答卷股票重复或不在封包')
            if study and p['action'] in ('买入','加仓') and (p.get('order_based') or c not in entries):
                raise ValueError('缺主动提名或订单原文依据')
            if not all(isinstance(p.get(k), str) and p[k].strip() for k in ('reason','against','period','check','invalidation')):
                raise ValueError('缺少投资判断依据')
            if (any(type(p[k]) is not int or p[k] <= 0 for k in ('low','high','stop','objective'))
                    or p['low'] > p['high'] or (p['action'] not in ledger.SELL and p['stop'] >= p['low'])):
                raise ValueError('预案价格范围不符')
            until = datetime.fromisoformat(f"{target}T{p['until']}:00+08:00")
            if not '09:30' < until.strftime('%H:%M') <= '15:00':
                raise ValueError('预案有效时间不符')
            mid = sha256(f'million:{target}:{c}'.encode()).hexdigest()[:32]
            plan = dict(p, message_id=mid, plan_version=1, exit_policy='dynamic-v1', supersedes=None, trigger='盘后研究',
                        at=checked.isoformat(), reviewed_at=checked.isoformat(),
                        until=until.isoformat(), max_age=60)
            if p['action'] != '持有':
                ledger._instruction(plan)
            evidence = facts.get(c, {}).get('sources')
            if not evidence:
                stock = universe[c]
                quote = dict(kind='行情', source=stock.get('quote_source'), required=True,
                             visible=stock.get('available_at'))
                quote.update({k:stock[k] for k in ('collected_at','market_sha256') if k in stock})
                quote['fact'] = stock.get('close') if investment._evidence_visible(quote, day, cutoff) else None
                evidence = [quote]
            reports.append(dict(code=c, day=day, reviewed_at=checked.isoformat(), plan=plan,
                                themes=facts.get(c, {}).get('themes', []),
                                order_based=p.get('order_based', False), business=p.get('business', {}),
                                against=p['against'], invalidation=p['invalidation'],
                                evidence=evidence))
        if book['positions'].keys() - {r['code'] for r in reports}:
            raise ValueError('有持仓未复评')
        ranking = investment.rank(scan,reports,checked)
        status = '已有预案' if reports else '主动空仓'
        if not reports:
            if study and answer.get('empty') not in ('缺资料','无合适机会'):
                raise ValueError('空预案缺少判断类别')
            ranking['status'] = answer['empty'] if study else '无合适机会' if universe else '数据缺失'
            if study and (answer['empty']=='缺资料' or ask is not None):
                status = answer['empty']
            elif study and not all(review_receipts.plan_verified(a.get('call',{})) for a in record['attempts']):
                status = ranking['status'] = '缺资料'
        record.update(reason=answer['reason'], reports=reports, status=status,
                      reviewed_at=checked.isoformat(), ranking=ranking,
                      coverage=dict(scanned=len(scan['universe']), nominated=len(candidates),
                                    submitted=len(universe), planned=len(reports)))
        if study and ask is None:
            from . import close_proof
            attempt['account_digest'] = close_proof.account_digest(record)
    except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
        unknown = isinstance(exc, OSError) or str(exc)=='AI 中转连接失败或超时'
        record.update(status='请求结果待核' if unknown else '研究失败', error=type(exc).__name__)
        raise
    finally:
        if record['status']!='请求结果待核' or record.get('error'):
            record['finished_at'] = (datetime.now(ledger.BJ) if ask is None else now).isoformat()
        attempt.update(status=record['status'], error=record['error'], finished_at=record['finished_at'])
        ledger._save(path, record)
    return record


def _reassess(report, state, now, ask, history):
    code, old = report['code'], report['plan']
    revisions = state.setdefault('revisions', {})
    if code in revisions or old['action'] not in ('买入','加仓'):
        return report
    review = investment.review(old, state['samples'], now)
    if '越界后回归，需核下跌路径与企稳证据' not in review['issues']:
        return report
    revision = dict(status='请求结果待核', trigger='越界后回归', supersedes=old['message_id'],
                    started_at=now.isoformat(), model='隔离验证')
    revisions[code] = revision
    ledger._save(history, state)
    try:
        response = ask('复核越界与回归路径，给出 cause、stabilized、sector_check、flow_check 和 new_evidence。',
                       dict(code=code, plan=old.copy(), phases=review['phases'], at=now.isoformat()))
        fields = ('cause','stabilized','sector_check','flow_check','new_evidence')
        if not isinstance(response, dict) or not all(isinstance(response.get(k), str) and response[k].strip() for k in fields):
            raise ValueError('复评依据不足')
        mid = sha256(f"million:{now.date()}:{code}:2".encode()).hexdigest()[:32]
        plan = dict(old, **{k:response[k] for k in fields}, message_id=mid, plan_version=2,
                    trigger=revision['trigger'], supersedes=old['message_id'], reviewed_at=now.isoformat())
        revision.update(status='已复评', plan=plan)
    except (TypeError,ValueError,OSError,RuntimeError) as exc:
        revision.update(status='复评失败', error=type(exc).__name__)
        return report
    finally:
        ledger._save(history, state)
    return dict(report, plan=plan, reviewed_at=plan['reviewed_at'])


def _minute_result(plan, review, now, receipt, trade=None):
    channel = delivery_state(receipt, plan['message_id'])
    decision = review['status']
    row = dict(at=now.isoformat(), code=plan['code'], action=plan['action'], status=decision, decision=decision,
                issues=review['issues'], evidence_gaps=review.get('evidence_gaps', []),
                message_id=plan['message_id'], plan_version=plan.get('plan_version',1),
               quote_at=review.get('quote_at'), collected_at=review.get('collected_at'), reviewed_at=plan['reviewed_at'],
               delivery_state=channel, submitted_at=None if channel=='发送前受阻' else receipt.get('time'),
               finished_at=receipt.get('finish'), errcode=receipt.get('errcode'), received=None, read=None,
               booking_state='入账待核' if channel=='已受理' else '未入账', planned_qty=plan.get('qty'),
               qty=None, unfilled=None, reason=None, provisional=False)
    if trade:
        row.update({k:trade.get(k) for k in ('planned_qty','qty','unfilled','reason','execution','price_fen','fee')})
        row.update(provisional=trade.get('provisional',False), booking_state=trade['booking_state'])
    if 'exit_proof' in review:
        row['exit_proof'] = review['exit_proof']
    return row


def monitor(pre, now, *, clock=None, quote_at=ledger.quote_at_acceptance, reassess=None, session=None):
    day = str(now.date())
    root = paths.DATA / 'ai_million'
    path = root / 'research' / f'{day}.json'
    if not path.is_file():
        return
    research = json.loads(path.read_bytes())
    if session and (session['day']!=day or session['at'][:16]!=now.isoformat()[:16]
                    or session['plan']!='已有预案' or research.get('model')=='隔离验证'):
        return
    if research['status'] != '已有预案' or research['target'] != day:
        return
    unified = paths.unified()
    if unified:
        from . import close_proof, evo_store
        if (not session or session.get('version')!=research.get('study',{}).get('version')
                or session.get('decision')!=research.get('packet',{}).get('decision',{}).get('id')
                or datetime.fromisoformat(session['at'])>now
                or session.get('id')!=evo_store.digest({k:v for k,v in session.items() if k!='id'})):
            return
        _, current = close_proof.reviewed_reports(paths.DATA,research)
        if not current:
            return
    folder = paths.DATA / 'minute' / day
    hm = now.strftime('%H:%M')
    evidence = {}
    slots, issue = minute._slot(folder, hm, evidence=evidence)
    history = root / 'monitor' / f'{day}.json'
    history.parent.mkdir(exist_ok=True)
    state = json.loads(history.read_bytes()) if history.exists() else dict(samples=[], gaps=[], results={})
    if hm in state['results']:
        return
    if session:
        state.setdefault('session_versions',{})[hm] = session['id']
    reports, rows = [], {}

    def allowed(at):
        t = at.strftime('%H:%M')
        return at.date() == now.date() and ('09:30' <= t < '11:30' or '13:00' <= t < '14:57')
    if not unified:
        current = _current_reports(research, state)
    for r in current:
        code = r['code']
        q = slots.get(code, {})
        if issue or q.get('issues') != [] or not q.get('price') or q.get('conflict') or q.get('stale'):
            state['gaps'].append(dict(at=hm, code=code, issue=issue or q.get('issues') or ('报价待核' if q else '缺报价')))
            continue
        try:
            stamp = datetime.strptime(q.get('quote_at') or '', '%Y%m%d%H%M%S').replace(tzinfo=ledger.BJ)
        except (ValueError, TypeError):
            state['gaps'].append(dict(at=hm, code=code, issue='报价时刻待核'))
            continue
        collected = investment._instant(q.get('collected_at'))
        if not collected or not stamp <= collected <= now:
            state['gaps'].append(dict(at=hm, code=code, issue='采集时刻待核'))
            continue
        if stamp.date() != now.date() or stamp.strftime('%H:%M') != hm:
            state['gaps'].append(dict(at=hm, code=code, issue='行情过期'))
            continue
        sample = dict(code=code, quote_at=stamp.isoformat(), collected_at=q['collected_at'],
                       price_fen=round(q['price']*100), visible=q['collected_at'], **evidence)
        for key in ('halted','suspended','limit_locked','bid_qty','ask_qty'):
            if key in q:
                sample[key] = q[key]
        for key in ('ask','bid','limit_up','limit_down','ask_volume','bid_volume'):
            if q.get(key) is not None:
                sample[key.replace('_volume','_qty')] = round(q[key]*100)
        state['samples'].append(sample)
        if session and r['plan']['action'] in ('买入','加仓'):
            blocked = session['blocked'].get(code)
            if unified and not blocked:
                watch = session.get('watch',{}).get(code,{})
                if (watch.get('qualified') is not True or watch.get('issues')!=[] or watch.get('tier')!='slots'
                        or watch.get('net') is None or watch['net']<0 or not watch.get('flow_at')
                        or watch.get('quote_at')!=q['quote_at'] or watch.get('received')!=q['collected_at']
                        or watch.get('price')!=q['price']):
                    blocked = ['当档资格、资金或固定报价待核']
            if blocked:
                state['gaps'].append(dict(at=hm,code=code,issue=blocked))
                continue
        original_id = r['plan']['message_id']
        previous = delivery_state(ledger.delivery_receipt(original_id),original_id)
        if (reassess and allowed(now) and research.get('model')=='隔离验证'
                and previous in ('未发送','明确拒绝')):
            r = _reassess(r, state, now, reassess, history)
        if previous=='未发送' or r['plan'].get('supersedes')==original_id:
            reports.append(dict(r, tradable=True))
    stocks = research['packet']['stocks'].copy()
    for code, reference in research.get('exit_reference', {}).items():
        stocks[code] = dict(stocks[code], **reference)
    packet = dict(scan=dict(day=research['day'], universe=stocks,
                            flow_source=research['packet'].get('source'), sealed_at=research.get('at')), reports=reports,
                  observations=state['samples'], session=session)
    state['results'][hm] = rows
    evidence_gaps = research.get('ranking', {}).get('gaps', {})
    missing = {g['code']:g['issue'] for g in state['gaps'] if g['at']==hm}
    for report in current:
        c = report['code']
        if c in missing:
            why = missing[c]
            status = '需重评' if session and c in session['blocked'] else '资料不足'
            review = dict(status=status, issues=why if isinstance(why,list) else [why],
                          evidence_gaps=evidence_gaps.get(c, []))
            rows[c] = _minute_result(report['plan'], review, now, {})

    def record(review, trade=None):
        plan = review['original']
        review.setdefault('evidence_gaps', evidence_gaps.get(plan['code'], []))
        receipt = ledger.delivery_receipt(plan['message_id'])
        rows[plan['code']] = _minute_result(plan, review, now, receipt, trade)
        if receipt:
            ledger._save(history, state)

    errors = []
    if allowed(now) and (reports or missing):
        state.setdefault('rankings', {})[hm] = dict(at=now.isoformat(), missing=missing)
    if reports and allowed(now):
        result = investment.dispatch(pre, packet, now, '', allowed, clock=clock, quote_at=quote_at, record=record)
        errors = result['errors']
        for scope in ('market', 'personal'):
            ranking = result[scope]
            state['rankings'][hm][scope] = {k:ranking[k] for k in ('first','tied','reserves','by_theme','status','excluded')}
        for c, review in result['reviews'].items():
            if c not in rows:
                excluded = result['market']['excluded'].get(c)
                if excluded:
                    review.update(status='需重评', issues=excluded)
                record(review)
    elif missing and allowed(now):
        for scope in ('market', 'personal'):
            state['rankings'][hm][scope] = dict(first=None, tied=[], reserves=[], by_theme={}, status='数据缺失', excluded={})
    ledger._save(history, state)
    if errors:
        raise RuntimeError('、'.join(errors))
    return state


def _booking_issue(receipt, frozen, original, trade, unified, sellable):
    # 原件的 qty 是指定股数，流水的 qty 则是按含费预算实际记入的股数。
    order = frozen.get('order',{})
    planned = frozen.get('planned_qty')
    if (not trade or not order or trade.get('plan')!=frozen or original.get('plan')!=frozen
            or any(original.get(k)!=v for k,v in order.items())
            or any(trade.get(k)!=v for k,v in order.items() if k!='qty')
            or planned!=trade.get('planned_qty') or order.get('qty',planned)!=planned
            or original.get('status')!='accepted' or original.get('finish')!=trade['finish']
            or datetime.fromisoformat(receipt['finish'])!=datetime.fromisoformat(trade['finish'])
            or original.get('price_fen')!=trade.get('price_fen') or original.get('market')!=trade.get('market')):
        return '渠道受理，定量或入账待核'
    if trade.get('provisional') or trade.get('price_fen') is None:
        return '已受理，入账待核：'+(trade.get('reason') or '推送价待核')
    qty, unfilled = trade['qty'], trade['unfilled']
    sell = trade['action'] in ledger.SELL
    amount = qty*trade['price_fen']
    fee = ledger.decision_auto.fees(amount,sell) if qty else 0
    if (qty<0 or unfilled is None or unfilled<0 or qty+unfilled!=planned or trade['fee']!=fee
            or trade['cash_after']!=trade['cash_before']+(amount if sell else -amount)-fee):
        return '入账数量、费用或现金不符'
    if unified and qty:
        budget = frozen.get('budget')
        available = trade['cash_before'] if budget is None else min(budget,trade['cash_before'])
        execution = ledger._liquidity(original,qty,sellable,trade['held_before'],available=available)
        if execution['executable_qty'] is None or execution != trade.get('execution'):
            return '受理盘口可成交数量、费用或限制待核'


def evidence(day):
    root = paths.DATA / 'ai_million'
    def read(file):
        return json.loads(file.read_bytes()) if file.is_file() else {}
    book = read(root / 'account.json')
    close = next((d for d in book.get('days', []) if d['day']==day), {})
    plan = read(root / 'research' / f'{day}.json')
    research_status = plan.get('status')
    actual = [t for t in book.get('trades', []) if t['finish'][:10]==day]
    evidence = read(root / 'monitor' / f'{day}.json')
    issues = []
    if not close or close.get('equity') is None or close.get('pending') or close.get('pnl') is None:
        issues.append('日结待核')
    session = exchange_calendar.is_session(date.fromisoformat(day))
    reasons = {}
    by_id = {t['message_id']:t for t in actual}
    by_digest = {sha256(mid.encode()).hexdigest():t for mid,t in by_id.items()}
    channels, accepted = {}, set()
    unified = paths.unified()
    # 按账本入账顺序还原可卖量；渠道文件按摘要排列，当日买入和当日送股均不能增加可卖量。
    sellable, remaining = {}, {}
    if unified:
        for action in book.get('actions',[]):
            if action['day'] < day:
                code = action['code']
                remaining[code] = remaining.get(code,0) + action.get('bonus_qty',0)
        for t in book.get('trades',[]):
            code = t['code']
            balance = remaining.get(code,0)
            if t['finish'][:10] < day:
                remaining[code] = balance + (-t['qty'] if t['action'] in ledger.SELL else t['qty'])
            elif t['finish'][:10] == day:
                sellable[t['message_id']] = balance
                if t['action'] in ledger.SELL:
                    remaining[code] = max(0,balance-t['qty'])
    reports = plan.get('reports',[]) if unified else _current_reports(plan, evidence)
    replaced = {sha256(r['plan']['supersedes'].encode()).hexdigest() for r in reports if r['plan'].get('supersedes')}
    for when, file, receipt, frozen, channel in ledger.deliveries(root):
        if str(when)!=day:
            continue
        channels[file.stem] = channel
        order = frozen.get('order',{})
        code = order.get('code','标的待核')
        if channel!='已受理':
            if channel!='明确拒绝' or file.stem not in replaced:
                issues.append(f'{code} {channel}')
            continue
        accepted.add(file.stem)
        trade = by_digest.get(file.stem)
        original = read(root/'receipts'/file.name)
        issue = _booking_issue(receipt,frozen,original,trade,unified,sellable.get(order.get('message_id'),0))
        if issue:
            issues.append(f'{code} {issue}')
        if trade and trade.get('reason'):
            reasons[code] = trade['reason']
    uncertain = '结果未知' in channels.values() or bool(by_digest.keys()-accepted)
    if by_digest.keys()-accepted:
        issues.append('渠道回执与入账不符')
    if session is None:
        issues.append('交易日历待核')
    if session:
        if (not plan.get('reason') or plan.get('target') != day or not plan.get('reviewed_at')
                or plan['reviewed_at'][:10] != plan.get('day') or plan['day'] >= day
                or str(exchange_calendar.next_session(date.fromisoformat(plan['day']))) != day
                or plan.get('status') != ('已有预案' if reports else '主动空仓')):
            if research_status=='主动空仓':
                research_status = '缺资料'
            if unified and not plan:
                from . import close_proof, link_router
                research_status = close_proof.study_failure(paths.DATA,link_router.previous(day),datetime.fromisoformat(day+'T00:00:00+08:00'))
            issues.append('事前研究'+research_status if research_status in ('缺资料','缺答降级','研究失败','请求结果待核') else '缺事前研究')
        elif unified:
            from . import close_proof
            issue = close_proof.audit(paths.DATA,plan)
            if issue:
                if research_status=='主动空仓':
                    research_status = '缺资料'
                issues.append(issue)
        if plan.get('model') == '隔离验证' and (paths.HOME/'million_writer_enabled').is_file():
            issues.append('隔离样例不计正式验收')
        planned = {r['plan']['message_id'] for r in reports}
        if by_id.keys() - planned:
            issues.append('入账缺对应预案')
        if channels.keys() - replaced - {sha256(mid.encode()).hexdigest() for mid in planned}:
            issues.append('渠道记录缺对应研究预案')
        if research_status=='主动空仓' and (channels or actual or close.get('market_value')):
            research_status = '缺资料'
            issues.append('主动空仓与交易或持仓不符')
        for r in reports:
            mid = r['plan']['message_id']
            c = r['code']
            checks = [row[c] for _,row in sorted(evidence.get('results', {}).items())
                      if c in row and row[c].get('message_id', mid)==mid]
            if not checks or not any(s['code']==c and s['quote_at'][:10]==day for s in evidence.get('samples', [])):
                issues.append(f'{c} 缺盘中复评')
            channel = channels.get(sha256(mid.encode()).hexdigest())
            if channel=='已受理':
                if mid in by_id and by_id[mid]['code']!=c:
                    issues.append(f'{c} 入账代码与预案不符')
                if unified and not any(row['status']=='已受理' and row.get('message_id')==mid for row in checks):
                    issues.append(f'{c} 受理缺当档复评')
            elif any(row['status']=='已受理' for row in checks):
                uncertain = True
                issues.append(f'{c} 渠道回执或入账待核')
            elif channel:
                reasons[c] = channel
            elif checks:
                if r['plan']['action'] == '持有':
                    reasons[c] = r['plan']['reason']
                else:
                    reasons[c] = next(('、'.join(row['issues']) for row in reversed(checks) if row['issues']), '')
                    if not reasons[c] or any(row['status'] in ('仍有效','未受理') for row in checks):
                        issues.append(f'{c} 缺未成交依据或回执')
    states = list(dict.fromkeys(channels.values()))
    delivery = ('渠道回执待核' if uncertain else '渠道受理' if accepted else '、'.join(states) or '无已受理交易')
    return dict(day=day, issues=issues, accepted=len(accepted), reason=plan.get('reason') or '、'.join(issues),
                research=research_status,
                unfilled=reasons, executed=sum(t['qty']>0 for t in actual),
                delivery=delivery, channels={label:list(channels.values()).count(label) for label in states},
                bookings=[dict(code=t['code'],state=t['booking_state'],planned_qty=t['planned_qty'],qty=t['qty'],
                               unfilled=t['unfilled'],fee=t['fee'],reason=t.get('reason'),execution=t.get('execution'))
                          for t in actual], received=None, read=None,
                observations=len(evidence.get('samples', [])), gaps=len(evidence.get('gaps', [])),
                equity=close.get('equity'), strategy_qualified=False)
