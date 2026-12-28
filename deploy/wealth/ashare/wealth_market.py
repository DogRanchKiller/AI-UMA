"""W02 事前封存与只读联验。沿用采集前锁定的名单、轮巡顺序，不以日档修补分钟档。"""
from collections import Counter
from datetime import datetime
from hashlib import sha256
import json

from . import board, evo_store, finance_intraday, finance_watch, finance_window, minute, paths, radar, sources


def _personal_plans(data, now, head, book, reports):
    """个人观察范围：本人当日余单，以及与本人账本和计划号绑定的独立准入回执。"""
    from . import wealth_admission, wealth_policy
    day = str(now.date())
    local = now.replace(tzinfo=None)
    context, _ = wealth_policy._context(data, None, day, head, local)
    plans = {o['code']:dict(until='15:01', reviewed_at=None) for o in book['orders'].values() if o['remaining']}
    for report in reports:
        code, p = report['code'], report['plan']
        receipt = context.get('strategies', {}).get(p.get('message_id'))
        if (not isinstance(receipt, dict) or code in plans or p['action'] == '持有'
                or p['action'] in ('卖出','减仓','清仓','加仓') and code not in book['positions']):
            continue
        plan = wealth_policy._desk_plan(p, code, day)
        if (receipt.get('plan_id') != plan['id'] or plan['quantity_pending']
                or not wealth_admission.strategy_grade(receipt, code, plan['action'], local.isoformat(), book['version'])):
            continue
        end = min(wealth_policy._local(x) for x in (context['until'], receipt['expires'], plan['until']))
        if end.strftime('%H:%M') > '09:30':
            plans[code] = dict(until=end.strftime('%H:%M'), reviewed_at=p['reviewed_at'])
    return plans


def _accounts(data, now):
    """仅首采前读取账户；缺档与已确认空仓分开，个人不继承模拟指令。"""
    from . import decision_sim, paper, wealth_book
    day = str(now.date())
    prior = finance_watch._previous(day)
    accounts = {}
    reports = []
    for label, directory in [('D1', 'decision/D1'), ('A1', 'paper'), ('A2', 'paper-a2'),
                             ('百万模拟', 'ai_million'), ('个人', 'personal')]:
        root = data/directory
        item = accounts[label] = dict(held=None, active=None, status='无档')
        try:
            if label == 'D1':
                book = root/'book'/f'{prior}.json'
                if book.is_file():
                    record = json.loads(book.read_bytes())
                    if record['day'] != prior:
                        raise ValueError
                    item['held'] = sorted(record['account']['positions'])
                plan = json.loads((root/'plans'/f'{day}.json').read_bytes())
                decision_sim._seal_target(plan, datetime.fromisoformat(plan['sealed']), day)
                held = sorted(r['code'] for r in plan['rows'] if r.get('held'))
                if item['held'] is not None and item['held'] != held:
                    raise ValueError
                item.update(held=held, active=sorted(r['code'] for r in plan['rows'] if r['qty']))
            elif label in ('A1', 'A2'):
                file = root/'orders'/f'{prior}.json'
                record = json.loads(file.read_bytes()) if file.is_file() else None
                with paper._account_dir(label):
                    state, _ = paper._sealed(prior, record['inputs_sha256'] if record else None)
                item['held'] = sorted(p['code'] for p in state['positions'])
                if not record:
                    continue
                order = record['order']
                received = datetime.fromisoformat(record['received_at'])
                if (received.tzinfo != minute.BJ or order['signal_day'] != prior
                        or str(received.date()) != prior or received.hour >= 19):
                    raise ValueError
                item['active'] = sorted({r['code'] for k in ('buys','sells','stops') for r in order[k]})
            elif label == '百万模拟':
                book = root/'account.json'
                if book.is_file():
                    record = json.loads(book.read_bytes())
                    if (datetime.fromisoformat(record['opened']) > now or record['pending']
                            or any(d['day'] >= day for d in record['days'])
                            or any(datetime.fromisoformat(t['finish']) > now for t in record['trades'])):
                        raise ValueError
                    item['held'] = sorted(record['positions'])
                packet = json.loads((root/'research'/f'{day}.json').read_bytes())
                if (packet['target'] != day or packet['day'] != prior or packet['status'] not in ('已有预案','主动空仓')
                        or (packet['status']=='已有预案') != bool(packet['reports'])
                        or datetime.fromisoformat(packet['reviewed_at']) > now):
                    raise ValueError
                plans = {}
                for report in packet['reports']:
                    code, p = report['code'], report['plan']
                    end = datetime.fromisoformat(p['until'])
                    if (code != p['code'] or end.tzinfo != minute.BJ or end.date() != now.date()
                            or not '09:30' < end.strftime('%H:%M') <= '15:00'
                            or datetime.fromisoformat(p['reviewed_at']) > now):
                        raise ValueError
                    if p['action'] != '持有':
                        plans[code] = dict(until=end.strftime('%H:%M'), reviewed_at=p['reviewed_at'])
                item.update(active=sorted(plans), plans=plans)
                reports = packet['reports']
            else:
                if not all((data.parent/f'{flag}_enabled').is_file() for flag in ('formal','independent','personal_book')):
                    item['status'] = '未启用'
                    continue
                events, head = wealth_book.load(data, 'personal')
                if not events:
                    continue
                if datetime.fromisoformat(events[-1]['at']) > now.replace(tzinfo=None):
                    raise ValueError
                book = wealth_book.replay('personal', events)
                if book['disputes']:
                    raise ValueError
                item['held'] = sorted(book['positions'])
                pending = {k for k, o in book['orders'].items() if o['remaining']}
                if any(e['id'] in pending and e['at'][:10] != day for e in events):
                    raise ValueError
                plans = _personal_plans(data, now, head, book, reports)
                item.update(active=sorted(plans), plans=plans)
            item['status'] = '已封存' if item['held'] is not None else '无档'
        except FileNotFoundError:
            continue
        except (ValueError, TypeError, KeyError, OSError):
            item.update(active=None, status='待核')
    return accounts


def freeze():
    """竞价核对后、首采前一次性绑定账户与实际采集名单。只在当前实例中执行。"""
    now = minute._now().astimezone(minute.BJ)
    day, data = str(now.date()), paths.DATA
    folder = data/'minute'/day
    target = data/'quote-groups'/f'{day}.json'
    if target.exists():
        return
    if (not paths.private_jobs() or now.strftime('%H:%M') not in ('09:28', '09:29')
            or any((folder/name).exists() for name in ('plan.json','radar-base.json','slots','radar'))):
        raise ValueError('缺竞价依据或已过事前封存窗口')
    auction = sources.saved_table(data/'daily'/day/'auction.csv')
    if auction is None or auction.empty or 'name' not in auction:
        raise ValueError('缺当天竞价依据')
    excluded = set(auction.loc[~auction.name.fillna('').map(board.tradable_name), 'code'])
    accounts = _accounts(data, now)
    plan = minute._plan(now.date(), scheduled=now.replace(second=0, microsecond=0))
    if not plan:
        raise ValueError('缺首采名单')
    # 共用名单只含行情代码，不写归属、仓位、委托或金额。只提升已在可采范围内的标的。
    names = radar.universe()
    priority = {c for field in ('held','active') for a in accounts.values() for c in a[field] or []
                if c in names and c not in excluded}
    fixed = set(plan['codes'])
    if priority or fixed & excluded:
        plan['extra'] += len(priority - fixed) - len(fixed & excluded)
        plan['codes'] = sorted(priority) + [c for c in plan['codes'] if c not in priority and c not in excluded]
        radar._save(plan, folder/'plan.json')
    # 与 minute.capture 首档相同，独立候选仅占原批次空位，不改变其他股票的轮次。
    added = set(plan.get('scout', {}).get('added', []))
    base = radar.prepare(folder, set(plan['codes']) - added, 0, minute.BATCH)
    if not base:
        raise ValueError('轮巡基准缺失')
    if added or excluded.intersection(names):
        base['groups'] = [[c for c in g if c not in added and c not in excluded] for g in base['groups']]
        radar._save(base, folder/'radar-base.json')
    bindings = {name:sha256((folder/name).read_bytes()).hexdigest() for name in ('plan.json','radar-base.json')}
    at = minute._now().astimezone(minute.BJ)
    if at < now or at.date() != now.date() or at.strftime('%H:%M') >= '09:30':
        raise ValueError('已过事前封存窗口')
    if accounts['个人']['held'] is not None:
        from . import wealth_book
        accounts['个人'] = wealth_book.seal_private(accounts['个人'], 'quote-groups/'+day)
    evo_store.seal(target, dict(day=day, frozen_at=at.isoformat(), bindings=bindings, accounts=accounts))


def frozen_groups(data, day):
    path = data/'quote-groups'/f'{day}.json'
    if not path.is_file():
        return None
    raw = path.read_bytes()
    doc = json.loads(raw, object_pairs_hook=finance_intraday._unique)
    if 'private_v1' in doc['accounts'].get('个人', {}):
        from . import wealth_book
        doc['accounts']['个人'] = wealth_book.open_private(doc['accounts']['个人'], 'quote-groups/'+day)
    at = datetime.fromisoformat(doc['frozen_at'])
    if (doc['day'] != day or at.tzinfo != minute.BJ or str(at.date()) != day
            or at.strftime('%H:%M') not in ('09:28','09:29')):
        raise ValueError('分组并非当天事前封存')
    return dict(doc, revision=sha256(raw).hexdigest())


def quote(sample, scheduled, previous=None, adjacent=False):
    """仅向下游交付当档可核值，异常返回原因，禁止沿用上次成交价。"""
    row = finance_intraday._quote(sample, scheduled)
    if row is None:
        return None, ['缺报价' if sample is None else '非白名单行']
    hm = scheduled.strftime('%H:%M')
    minute._compare(row, previous, hm, adjacent)
    if row['issues']:
        labels = set(row['issues'])
        detail = finance_window._time_issue(sample, scheduled)
        if detail:
            labels.discard('时点不符')
            labels.add(detail)
        return None, sorted(labels)
    return row, []


def audit(folder, until, positions=None, active=None, *, frozen=None):
    """按交易分钟统计间隔，含首尾等待，另列逐股连续漏采次数。"""
    day = folder.name
    files = {}

    def read(name):
        raw = (folder/name).read_bytes()
        files[name] = sha256(raw).hexdigest()
        return json.loads(raw, object_pairs_hook=finance_intraday._unique)

    try:
        plan, base = read('plan.json'), read('radar-base.json')
    except FileNotFoundError:
        raise ValueError('缺事前名单，无法核实覆盖率') from None
    if (plan['day'] != day or base['day'] != day or plan['reconstructed'] is not False
            or base.get('reconstructed') or not base['prior'] or base['prior'] >= day):
        raise ValueError('缺事前名单或日期不符')
    if frozen is not None:
        if frozen['day'] != day or frozen['bindings'] != files or positions is not None or active is not None:
            raise ValueError('事前分组与采集名单不符')
        accounts = frozen['accounts']
    elif positions is not None or active is not None:
        accounts = {'D1':dict(held=positions, active=active, status='指定样本')}
    else:
        accounts = {}
    plans = {name:a['plans'] for name,a in accounts.items() if a.get('plans')}
    fixed = set(plan['codes'])
    outside = [c for group in base['groups'] for c in group]
    if fixed.intersection(outside) or len(set(outside)) != len(outside) or len(fixed) != len(plan['codes']):
        raise ValueError('重复计划代码')
    slots = minute.SLOTS[:minute.SLOTS.index(until[:2]+':'+until[2:])+1]
    funds = {}
    if until >= '1300' and (folder/'radar-noon.json').exists():
        funds = read('radar-noon.json')
        if funds.get('day') != day or funds.get('source') not in ('新浪', '东财'):
            funds = {}
    summary, signals, gaps, table, clocks = {}, [], [], [], []
    delays, slowest, latest = Counter(), Counter(), {}
    # 有截止时刻的预案只统计有效期内的档，过期后同股持仓仍照常核对。
    timed = {}
    for account, active_plans in plans.items():
        for code, p in active_plans.items():
            timed.setdefault(code, {})[account] = dict(expected=0, delays=[], run=0, longest=0, interval=0,
                                                       last=None, until=p['until'])
    for channel, universe in [('slots', sorted(fixed)), ('radar', outside)]:
        rotating = channel == 'radar'
        last, states, rounds = {}, {}, []
        counts, valid, halted, run, longest, interval = (Counter() for _ in range(6))
        reasons = Counter()
        for i, hm in enumerate(slots):
            codes = radar.rotation(base, i) if rotating else universe
            if hm == '13:00':
                states.clear()
            if rotating and base['groups'] and i >= base['start'] and (i-base['start']) % len(base['groups']) == 0:
                rounds.append(dict(start=hm, batches=0, expected=0, valid=0))
            if not codes:
                continue
            scheduled = datetime.fromisoformat(day+'T'+hm).replace(tzinfo=minute.BJ)
            key = hm.replace(':', '')
            name = f'{channel}/{key}.json'
            problem = None
            try:
                doc = read(name)
                if (not isinstance(doc, dict) or doc.keys() != {'day','minute','source','rows'}
                        or doc.get('day') != day or doc.get('minute') != hm
                        or doc.get('source') != '腾讯' or not isinstance(doc.get('rows'), dict)):
                    raise ValueError
                rows = doc['rows']
            except (OSError, ValueError) as exc:
                problem = '缺档' if isinstance(exc, FileNotFoundError) else '档案无效'
                rows = {}
            for clock in sorted((folder/'clocks'/channel).glob(key+'-*.json')):
                rel = clock.relative_to(folder).as_posix()
                batches = read(rel)
                if clock.stem != key+'-'+files[rel]:
                    raise ValueError('时钟记录摘要不符')
                clocks.append(dict(channel=channel, minute=hm, revision=files[rel], batches=batches))
            ok = 0
            for code in codes:
                counts[code] += 1
                old_i, old = last.get(code, (-1, None))
                raw = rows.get(code)
                row, errors = quote(raw, scheduled, old, not rotating and old_i == i-1)
                windows = [w for w in timed[code].values() if hm < w['until']] if not rotating and code in timed else ()
                for window in windows:
                    window['expected'] += 1
                if row is None:
                    for window in windows:
                        window['run'] += 1
                        window['longest'] = max(window['longest'], window['run'])
                    errors = [problem] if problem else errors
                    reasons.update(errors)
                    if '停牌' in errors:
                        halted[code] += 1
                    run[code] += 1
                    longest[code] = max(longest[code], run[code])
                    gaps.append(dict(code=code, channel=channel, minute=hm, issues=errors,
                                     quoted=raw.get('quote_at') if isinstance(raw, dict) else None,
                                     received=raw.get('collected_at') if isinstance(raw, dict) else None,
                                     price=None, trigger=False))
                    states.pop(code, None)
                    continue
                ok += 1
                valid[code] += 1
                # _quote 已校验两个时刻在同一个北京时间分钟内。
                received = datetime.fromisoformat(row['collected_at'])
                delay = received.second + received.microsecond / 1_000_000 - int(row['quote_at'][-2:])
                delays[code] += delay
                slowest[code] = max(slowest[code], delay)
                latest[code] = (row['quote_at'], row['collected_at'])
                for window in windows:
                    window['delays'].append(delay)
                    window['interval'] = max(window['interval'], i-window.get('index', 0))
                    window.update(run=0, last=latest[code], index=i)
                interval[code] = max(interval[code], i-old_i if old else i)
                run[code] = 0
                last[code] = i, row
                at = hm+':'+row['quote_at'][-2:]
                available = funds if hm >= '13:00' and funds.get('available','99') <= at else {}
                result = None if radar._issue(raw, day, hm, None) else radar.conditions(base['history'].get(code), raw, available, code)
                previous = states.pop(code, set())
                current = {j for j, v in enumerate(result[0]) if v and j != radar.TIMING_ALIAS} if result else set()
                if previous != current:
                    signals.append(dict(code=code, minute=hm, channel=channel, quoted=row['quote_at'],
                                        received=row['collected_at'], price=row['price'], revision=files[name],
                                        on=[radar.KINDS[j] for j in sorted(current-previous)],
                                        off=[radar.KINDS[j] for j in sorted(previous-current)],
                                        basis=result[1] if result else '历史或昨收不足', reason='仅观察，未获个人使用批准'))
                states[code] = current
            table.append(dict(channel=channel, minute=hm, expected=len(codes), valid=ok,
                              revision=files.get(name), unexpected=sorted(rows.keys()-set(codes))))
            if rotating:
                r = rounds[-1]
                r.update(end=hm, batches=r['batches']+1, expected=r['expected']+len(codes), valid=r['valid']+ok)
        suspended = {c for c in universe if counts[c] and counts[c] == halted[c]}
        traded = set(universe)-suspended
        for c in traded:
            interval[c] = max(interval[c], len(slots)-1-last[c][0] if c in last else len(slots))
        expected = sum(counts.values())
        denominator = expected-sum(halted[c] for c in suspended)
        total = sum(valid.values())
        summary[channel] = dict(expected=expected, valid=total, raw_symbols=len(universe), touched=len(valid),
                                tradable_symbols=len(traded), tradable_points=denominator,
                                coverage=total/denominator if denominator else None,
                                reach=len(valid)/len(traded) if traded else None,
                                only_suspended=sorted(suspended), reasons=dict(reasons),
                                max_consecutive=max((longest[c] for c in traded), default=None),
                                max_interval=max((interval[c] for c in traded), default=None), rounds=rounds,
                                complete=sum(r['batches'] == len(base['groups']) and r['valid'] == len(outside) for r in rounds),
                                symbols={c: [counts[c], valid[c], longest[c], interval[c] if c in traded else None] for c in universe})

    def metrics(codes, *, rotating=False, expires=None):
        if codes is None:
            return dict(status='无档', symbols=None, unplanned=None, expected=None, valid=None, missing=None,
                        coverage=None, mean_delay_s=None, max_delay_s=None, max_interval_min=None, max_consecutive=None,
                        quote_at=None, collected_at=None, reviewed_at=None, displayed_at=None)
        symbols = summary['radar' if rotating else 'slots']['symbols']
        scheduled = set(codes) & symbols.keys()
        if expires in plans:
            windows = {c:timed[c][expires] for c in scheduled}
            stats = {c:[w['expected'], len(w['delays']), w['longest'], max(w['interval'],w['run'])]
                     for c, w in windows.items()}
            samples = [d for w in windows.values() for d in w['delays']]
            total, peak = sum(samples), max(samples, default=None)
            times = {c:w['last'] for c,w in windows.items() if w['last']}
        else:
            stats = {c:symbols[c] for c in scheduled}
            total = sum(delays[c] for c in scheduled)
            peak = max((slowest[c] for c in scheduled if c in latest), default=None)
            times = {c:latest[c] for c in scheduled if c in latest}
        points = sum(s[0] for s in stats.values())
        good = sum(s[1] for s in stats.values())
        # 留同一有效样本的四个时刻。后台封存、读档不是 AI 复核或用户展示。
        code = max(times, key=lambda c:(times[c],c), default=None)
        quoted, collected = times.get(code, (None, None))
        unplanned = len(codes)-len(scheduled)
        return dict(status='未排齐' if unplanned else '已核' if codes else '已确认空组', symbols=len(codes), unplanned=unplanned,
                    expected=points, valid=good, missing=points-good, coverage=good/points if points and not unplanned else None,
                    mean_delay_s=total/good if good else None, max_delay_s=peak,
                    max_consecutive=max((s[2] for s in stats.values()), default=None),
                    max_interval_min=max((s[3] for s in stats.values() if s[3] is not None), default=None),
                    quote_at=datetime.strptime(quoted,'%Y%m%d%H%M%S').replace(tzinfo=minute.BJ).isoformat() if quoted else None,
                    collected_at=collected, reviewed_at=plans[expires][code]['reviewed_at'] if expires in plans and code else None,
                    displayed_at=None)

    groups, service, overlaps, assigned = {}, {}, {}, set()
    for account, item in accounts.items():
        held, planned = item['held'], item['active']
        overlaps[account] = len(set(held) & set(planned)) if held is not None and planned is not None else None
        for kind, codes in [('持仓', held), ('活跃计划', planned)]:
            label = account+kind
            service[label] = metrics(codes, expires=account if kind=='活跃计划' else None)
            if codes is None:
                service[label]['status'] = item['status']
                continue
            assigned.update(codes)
            # W02 留 D1 旧接口；个人代码与分组对应关系仅存本机事前档。
            if account == 'D1':
                groups[label] = {c:summary['slots']['symbols'].get(c) for c in codes}
    if not accounts:
        for label in ('持仓', '活跃计划'):
            service[label] = dict(metrics(None), status='待核')
    service['其他重点' if accounts else '固定名单（账户归属待核）'] = metrics(fixed - assigned)
    service['普通轮巡'] = metrics(set(outside) - assigned, rotating=True)
    return dict(day=day, until=until, source='腾讯', files=files, summary=summary, groups=groups,
                quote_service=service, held_active_overlap=overlaps.get('D1'), account_overlaps=overlaps,
                group_snapshot={k:frozen[k] for k in ('frozen_at','revision')} if frozen else None,
                slots=table, gaps=gaps, signals=signals, clocks=clocks, exchange_time=None,
                repairs=[], fallback='该档不可触发，收盘资料仅作收盘参考')
