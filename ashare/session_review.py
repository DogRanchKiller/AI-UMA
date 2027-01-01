"""交易日研究时间线。每日预案只读，独立研究、轮巡观察和模拟成交分别留档。"""
from collections import defaultdict
from datetime import datetime, timedelta
import json
import math

from . import evo_store, paths

BJ = evo_store.BJ
REFRESH = ('09:40','10:10','10:40','11:20','13:10','13:40','14:10','14:25','14:45')
PROMPT = '''独立复核公开市场资料，按优先顺序选出最多五只观察标的。隔夜指数只作背景，公告只见标题，
不能推断利好、订单或业绩。价格单位元，low、high 用整数分。只返回 JSON，reason 写隔夜影响、变化和局限，
ranked 数组每项含 code、low、high、reason、against、invalidation。可以不选，空时 empty 只能用缺资料或无合适机会。'''


def _read(file):
    return json.loads(file.read_bytes()) if file.is_file() else {}


def latest(root, now):
    folder = root/'session-review'/str(now.date())
    for path in sorted(folder.glob('????.json'), reverse=True):
        if path.stem > now.strftime('%H%M'):
            continue
        row = _read(path)
        if row['day'] == str(now.date()) and datetime.fromisoformat(row['at']) <= now:
            key = row.pop('id')
            if key != evo_store.digest(row):
                raise ValueError('动态复核版本不符')
            return dict(row, id=key)
    return {}


def _universe(root, now):
    from . import board, finance_packet, link_router, sources
    day = str(now.date())
    prior = link_router.previous(day)
    scan = finance_packet.scan_at(root, prior, now)
    universe = scan.get('universe', {})
    if not universe:
        frame = sources.saved_table(root/'daily'/prior/'market.csv', require_date=True)
        if frame is not None:
            for q in frame.itertuples():
                if board.tradable_name(q.name) and q.close > 0:
                    industry = getattr(q,'industry',None)
                    universe[q.code] = dict(name=q.name, close=q.close, pct=q.pct,
                                            industry=industry if isinstance(industry,str) else None)
    return prior, scan.get('finance_version'), universe


def _base(root, now):
    day = str(now.date())
    prior, version, universe = _universe(root, now)
    plan = _read(root/'ai_million/research'/f'{day}.json')
    if plan and (plan.get('model')=='隔离验证' or plan.get('target')!=day or plan.get('day')!=prior
                 or plan.get('study',{}).get('version') != version
                 or (plan.get('finished_at') or plan.get('reviewed_at') or plan.get('at',''))[:10]!=prior):
        plan = {}
    book = _read(root/'ai_million/account.json')
    review_issue = ''
    reports = plan.get('reports',[]) if plan.get('status')=='已有预案' else []
    unified = (root.parent/'unified_enabled').is_file()
    if unified:
        from . import close_proof
        if plan.get('status') in ('已有预案','主动空仓'):
            review_issue, reports = close_proof.reviewed_reports(root,plan)
        elif plan:
            review_issue = plan['status']
        else:
            review_issue = close_proof.study_failure(root,prior,now)
    plans = {r['code']:r['plan'] for r in reports}
    ranked = [] if review_issue else plan.get('study',{}).get('ranked',[])
    return dict(prior=prior, universe=universe, plans=plans, held=list(book.get('positions',{})),
                plan='缺资料' if review_issue and not plans and plan.get('status') in ('主动空仓','已有预案') else plan.get('status','缺事前预案'),
                ranked=ranked, audit=review_issue, formal=[r['code'] for r in ranked] if unified else None,
                version=version, decision=plan.get('packet',{}).get('decision',{}).get('id'))


def _shortlist(universe):
    # 取不同维度的代表供临时研究。缺净额的股票仍可按行情进入，不能把净额填零。
    codes = []
    for field in ('net','pm','pct','volume'):
        available = [c for c,q in universe.items() if q.get(field) is not None and math.isfinite(q[field])]
        codes.extend(sorted(available,key=lambda c:universe[c][field],reverse=True)[:10])
    return list(dict.fromkeys(codes))


def _background(base, day, codes, morning):
    from . import decision_feed, net, overseas
    result = dict(indices={}, notices={}, gaps=[])
    if morning:
        for symbol in overseas._US:
            try:
                now = datetime.now(BJ)
                bars = overseas._bars(overseas._fetch(symbol,now),symbol,now)
                end = overseas._weekday_before(now.date())
                start = overseas._weekday_before(end)
                result['indices'][symbol] = dict(day=str(end), source='腾讯',
                    pct=round((bars[end][1]/bars[start][1]-1)*100,2))
            except (OSError,ValueError,KeyError,TypeError,IndexError):
                result['gaps'].append(symbol+' 隔夜待核')
    if codes:
        try:
            rows = net.get_json(decision_feed.CN+'/new/data/szse_stock.json',retries=1)['stockList']
            ids = {x['code']:x['orgId'] for x in rows if x.get('orgId')}
            wanted = [c for c in codes if c[2:] in ids]
            if len(wanted)!=len(codes):
                result['gaps'].append('部分股票缺公告代码')
            if wanted:
                docs = decision_feed._announcements(wanted,base['prior'] if morning else day,day,ids)
                result['notices'] = {c:r['rows'] for c,r in docs.items() if r['rows']}
        except (OSError,ValueError,KeyError,TypeError,RuntimeError):
            result['gaps'].append('巨潮公告待核')
    return result


def _morning(base, news, codes, now, ask):
    universe = base['universe']
    packet = dict(day=str(now.date()), prior=base['prior'], version=base['version'],
                  overnight=news.copy(), stocks={c:{k:universe[c].get(k) for k in ('name','industry','close','net','pct')}
                                          for c in codes if c in universe})
    record = dict(packet=packet, scanned=len(universe), ranked=[], status='缺资料', receipt={})
    if not packet['stocks']:
        return record
    if ask is None:
        return dict(record,status='未执行')
    try:
        answer = ask('Cedar',PROMPT,packet,receipt=record['receipt'])
        ranked = answer['ranked']
        if (not isinstance(ranked,list) or len(ranked)>5 or not isinstance(answer['reason'],str)
                or not answer['reason'].strip() or not ranked and answer['empty'] not in ('缺资料','无合适机会')):
            raise ValueError('结论不完整')
        remaining = set(packet['stocks'])
        for r in ranked:
            remaining.remove(r['code'])
            if (any(not isinstance(r[k],str) or not r[k].strip() for k in ('reason','against','invalidation'))
                    or not all(type(r[k]) is int for k in ('low','high')) or not 0<r['low']<=r['high']):
                raise ValueError('观察条件不全')
        record.update(status='独立研究' if ranked else answer['empty'],ranked=ranked,reason=answer['reason'])
    except (OSError,RuntimeError,ValueError,TypeError,KeyError) as exc:
        record.update(status='调用失败',error=type(exc).__name__)
    return record


def collect(now):
    """独立采集任务。耗时数据先落档，下一分钟按实际收到时间生效。"""
    from . import ai_relay, link_auction, sources
    day, hm = str(now.date()), now.strftime('%H:%M')
    root = paths.DATA
    folder = root/'session-review'/day
    file = folder/'inputs'/f'{now:%H%M}.json'
    if file.exists():
        return
    base = _base(root,now)
    morning = hm=='08:05'
    last = latest(root,now)
    # 模型仅接收公开名单。账户变化不改变外发封包。
    public = list(dict.fromkeys([r['code'] for r in base['ranked']]+_shortlist(base['universe'])))
    focus = list(dict.fromkeys([*base['plans'],*base['held'],*last.get('focus',[]),*public]))[:60]
    batch = dict(day=day, slot=hm, gaps=[])
    if '09:15'<=hm<='09:25':
        from . import board
        codes = [c for c in focus if board.is_main(c)]
        batch['requested'] = codes
        batch['books'] = {}
        try:
            for row in link_auction.collect_five(day,codes) if codes else []:
                stamp = link_auction._clock(row,book=True)
                received = datetime.now(BJ)
                if stamp[:5]==hm and received.date()==now.date() and stamp<=received.strftime('%H:%M:%S'):
                    batch['books'][row['code']] = link_auction._book(row,stamp)
        except (OSError,ValueError,RuntimeError):
            batch['gaps'].append('竞价五档待核')
    elif morning or hm in REFRESH:
        batch.update(_background(base,day,focus,morning))
        if morning:
            ask = ai_relay.ask_decision if (paths.HOME/'million_relay_enabled').is_file() else None
            public_news = dict(batch, notices={c:docs for c,docs in batch['notices'].items() if c in public})
            batch['study'] = _morning(base,public_news,public,now,ask)
        else:
            batch['flow_source'] = '新浪'
            try:
                frame = sources.sina_flow()
                batch['flow'], batch['rejected'] = {}, {}
                for q in frame.itertuples():
                    if q.code not in base['universe']:
                        continue
                    values = [q.flow_close,q.flow_amount,q.net_main]
                    if not all(map(math.isfinite,values)):
                        batch['rejected'][q.code] = '资金字段缺失或同源冲突'
                    elif q.flow_close<=0 or q.flow_amount<=0 or abs(q.net_main)>q.flow_amount:
                        batch['rejected'][q.code] = '资金价额异常'
                    else:
                        batch['flow'][q.code] = values
            except (OSError,ValueError,RuntimeError):
                batch['gaps'].append('新浪资金待核')
    elif hm in ('11:36','11:44'):
        batch['noon'] = _noon(root/'daily'/day,datetime.now(BJ))
    at = datetime.now(BJ)
    batch['at'] = at.isoformat()
    evo_store.seal(file,batch)
    if at.date()==now.date() and hm not in REFRESH and (hm=='08:05' or at.strftime('%H:%M')==hm):
        run(at)


def _noon(daily, now):
    """午间多次补采会覆盖 CSV。按回执留存当时可见的那一版。"""
    from . import flow_audit, link_history
    try:
        meta = _read(daily/'midday.receipt.json')
        at = link_history._instant(meta['received'])
        if str(at.date())!=daily.name or at>now or at.strftime('%H:%M')<'11:30':
            return dict(issue='午间资金时点待核')
        batch = flow_audit.batch(daily,True,0)
        if batch.issue or meta['source']!=batch.label:
            return dict(issue=batch.issue or '午间资金口径不符')
        link_history._raw(daily/'midday.csv',meta['sha256'])
        rows = {r.Index:[r.pct,r.amount,r.net_main] for r in batch.rows.itertuples()
                if all(map(math.isfinite,(r.pct,r.amount,r.net_main)))}
        return dict(source=batch.source,at=at.isoformat(),digest=meta['sha256'],rows=rows)
    except link_history.BAD:
        return dict(issue='午间资金回执或原件待核')


def _minute_quotes(directory, slot, now):
    from . import minute, radar
    prices, conflicts, tiers = {}, set(), {}
    plan, base = _read(directory/'plan.json'), _read(directory/'radar-base.json')
    for kind in ('slots','radar'):
        rows = radar._rows(directory,kind,slot) or {}
        expected = set(rows)
        if kind=='slots' and plan.get('day')==directory.name and not plan.get('reconstructed') and (
                rows or not base or slot in minute.SLOTS and minute.SLOTS.index(slot)>=base['start']):
            expected = set(plan['codes'])
        if kind=='radar' and base.get('day')==directory.name and slot in minute.SLOTS:
            expected = set(radar.rotation(base,minute.SLOTS.index(slot)))
        tiers[kind] = expected
        for c,q in rows.items():
            if (radar._issue(q,directory.name,slot,None) or q.get('stale') or q.get('suspended')
                    or datetime.fromisoformat(q['collected_at'])>now or not q.get('preclose')):
                continue
            if q.get('conflict') or c in prices and any(prices[c][k]!=q[k] for k in ('price','amount','preclose')):
                conflicts.add(c)
                prices.pop(c,None)
            elif c in expected and c not in prices and c not in conflicts:
                prices[c] = dict(price=q['price'],pct=round((q['price']/q['preclose']-1)*100,2),
                                 amount=q['amount'],preclose=q['preclose'],quote_at=q['quote_at'],tier=kind,
                                 received=q['collected_at'],locked=q.get('limit_up')==q['price'] and not q.get('ask'))
    return prices, tiers, conflicts


def _inputs(folder, now):
    from . import board, investment, sources
    day, hm = folder.name, now.strftime('%H:%M')
    books, notices, gaps = defaultdict(list), defaultdict(list), []
    morning, funds, prices, refs = {}, {}, {}, {}
    tiers, conflicts, noon = {}, set(), {}
    for path in sorted((folder/'inputs').glob('????.json')):
        if path.stem > now.strftime('%H%M'):
            continue
        data = _read(path)
        at = investment._instant(data.get('at'))
        if (not at or at.utcoffset()!=BJ.utcoffset(None) or data['day']!=day or str(at.date())!=day
                or at>now or path.stem>at.strftime('%H%M') or data.get('slot',path.stem).replace(':','')!=path.stem):
            continue
        refs[path.stem] = evo_store.digest(data)
        if 'study' in data:
            morning = data['study']
        gaps.extend(data.get('gaps',[]))
        for c, docs in data.get('notices',{}).items():
            for doc in docs:
                if doc['day']<=day and doc['url'] not in [n['url'] for n in notices[c]]:
                    notices[c].append(dict(doc,seen=data['at']))
        if 'books' in data and path.stem==now.strftime('%H%M'):
            tiers['auction'] = set(data.get('requested',data['books']))
        for c,b in data.get('books',{}).items():
            if (b['time'][:5].replace(':','')==path.stem and '0915'<=path.stem<='0925'
                    and b['time']<=at.strftime('%H:%M:%S') and b.get('source','腾讯')=='腾讯'):
                books[c].append([b['time'],b['bid'][0][0],b['ask'][0][0],b['imbalance']])
        if 'flow' in data or '新浪资金待核' in data.get('gaps',[]):
            funds = data
        if 'noon' in data:
            noon = data['noon']
    daily = paths.DATA/'daily'/day
    if '09:26'<=hm<'09:30':
        file = daily/'auction.csv'
        frame = sources.saved_table(file)
        if frame is not None:
            at = datetime.fromtimestamp(file.stat().st_mtime,BJ)
            if now.replace(hour=9,minute=25,second=0,microsecond=0)<=at<=now:
                prices = {q.code:dict(price=q.close,pct=q.pct,tier='auction',received=at.isoformat())
                          for q in frame.itertuples() if board.tradable_name(q.name) and q.close>0 and math.isfinite(q.pct)}
                tiers['auction'] = set(frame.code)
    if hm>='09:30':
        directory = paths.DATA/'minute'/day
        slot = '11:30' if '11:30'<=hm<'13:00' else hm
        prices,tiers,conflicts = _minute_quotes(directory,slot,now)
    if '11:35'<=hm<'13:00':
        noon = noon or _noon(daily,now)
        if noon.get('issue'):
            gaps.append(noon['issue'])
        elif datetime.fromisoformat(noon['at'])<=now:
            refs['midday'] = noon['digest']
    return dict(study=morning, quotes=prices, books=books, tiers=tiers, conflicts=conflicts,
                notices=notices, gaps=list(dict.fromkeys(gaps)), refs=refs,
                **_flow_snapshot(prices, now, funds, noon if 'midday' in refs else None))


def _flow_snapshot(prices, now, funds, noon=None):
    hm = now.strftime('%H:%M')
    flow, source, flow_at, rows, rejected = {}, None, None, {}, {}
    status = '未到盘中' if hm<'09:30' else '未收到'
    midday = '11:35'<=hm<'13:00'
    if midday:
        if noon:
            source,flow_at,rows = noon['source'],noon['at'],noon['rows']
            status = '午间快照'
    elif funds and hm>='09:30':
        source,flow_at = funds.get('flow_source','新浪'),funds['at']
        if source!='新浪':
            status = '资金口径不符'
        elif now-datetime.fromisoformat(flow_at)>timedelta(minutes=5):
            status = '已过期'
        else:
            rows,rejected = funds.get('flow',{}),funds.get('rejected',{})
            status = '当档快照' if rows else '本批缺数'
    issues = {}
    for c,q in prices.items():
        if c not in rows:
            if c in rejected:
                issues[c] = rejected[c]
            continue
        price,amount,net = rows[c]
        if not all(type(v) in (int,float) and math.isfinite(v) for v in (price,amount,net)):
            issues[c] = '资金字段缺失'
            continue
        matched = abs(price-q['pct'])<2 if midday else abs(price/q['price']-1)<.02
        if (not matched or not .90<=amount/q['amount']<=1.02 or abs(net)>min(amount,q['amount'])):
            issues[c] = '资金与行情价额冲突'
        else:
            flow[c] = net
    return dict(flow=flow, source=source, flow_at=flow_at, flow_issues=issues, flow_status=status, flow_rows=len(rows))


def _coverage(inputs, focus, held, hm):
    quotes, flow = inputs['quotes'], inputs['flow']
    visible = set(quotes)
    if '09:15'<=hm<'09:26':
        visible = {c for c,path in inputs['books'].items() if path[-1][0][:5]==hm}
    layers = {}
    for name,codes in {**inputs['tiers'],'focus':set(focus),'held':set(held)}.items():
        seen = codes & visible
        if name in ('slots','radar'):
            seen = {c for c in seen if quotes[c]['tier']==name}
        matched = seen & flow.keys()
        layers[name] = dict(expected=len(codes),quoted=len(seen),comparable=len(matched),
                            zero=sum(flow[c]==0 for c in matched),quote_conflicts=len(codes & inputs['conflicts']),
                            flow_issues=len(seen & inputs['flow_issues'].keys()))
    return layers


def phase_at(hm):
    return ('盘前' if hm<'09:15' else '可撤竞价' if hm<'09:20' else '不可撤竞价' if hm<'09:25'
             else '竞价揭晓' if hm<'09:30' else '上午' if hm<'11:30' else '午间' if hm<'13:00'
             else '下午' if hm<'14:25' else '尾盘' if hm<'15:00' else '收盘')


def evaluate(base, inputs, previous, now):
    hm = now.strftime('%H:%M')
    phase = phase_at(hm)
    study, universe, plans = inputs['study'], base['universe'], base['plans']
    ranks = {r['code']:r for r in [*study.get('ranked',[]),*base['ranked']]}
    focus = list(dict.fromkeys([*ranks,*plans,*base['held']]))
    quotes, flow = inputs['quotes'], inputs['flow']
    formal = base.get('formal')
    layers = _coverage(inputs,focus,base['held'],hm)
    old = previous.get('watch',{})
    watch, eligible, blocked, sectors = {}, [], {}, defaultdict(list)
    gaps = inputs['gaps'].copy()
    if base.get('audit'):
        gaps.append(base['audit'])
    if hm>='09:30' and not flow:
        gaps.append('当档缺可比资金：'+inputs['flow_status'])
    if inputs['flow_issues']:
        gaps.append(f"{len(inputs['flow_issues'])} 只资金字段或价额待核")
    if inputs['conflicts']:
        gaps.append(f"{len(inputs['conflicts'])} 只报价冲突")
    if '09:15'<=hm<'09:26' and not layers.get('auction',{}).get('quoted'):
        gaps.append('缺当档竞价盘口')
    if hm>='09:26' and not quotes:
        gaps.append('缺当档报价')
    for c,v in universe.items():
        if c in flow and v.get('industry'):
            sectors[v['industry']].append(flow[c])
    for c in dict.fromkeys([*focus,*quotes]):
        if c not in universe and c not in focus:
            continue
        p, q, r, prior = plans.get(c,{}), quotes.get(c,{}), ranks.get(c,{}), old.get(c,{})
        issue = []
        opening = p.get('action') in ('买入','加仓')
        qualified = c in focus and (formal is None or c in formal)
        net = flow.get(c)
        before = prior.get('last_net') if prior.get('source')==inputs['source'] else None
        if inputs['notices'].get(c):
            issue.append('新公告待核原文')
        if before is not None and before>0 and net is not None and net<0:
            issue.append('资金由正转负')
        elif net is not None and net<0:
            issue.append('资金净流出')
        if p.get('until') and datetime.fromisoformat(p['until'])<=now:
            issue.append('预案已过期')
        if hm>='15:00':
            issue.append('当日观察已结束')
        path = inputs['books'].get(c,[])
        recheck = prior.get('recheck')
        if '09:15'<=hm<'09:26':
            if not path or path[-1][0][:5]!=hm or not path[-1][1]:
                issue.append('缺当档竞价')
            elif path[-1][1]<max(t[1] for t in path):
                issue.append('竞价买一回落')
                recheck = '竞价买一回落'
        if hm>='09:26' and not q:
            issue.append('报价冲突' if c in inputs['conflicts'] else '报价过期或缺失')
        if q and (p or r):
            price = round(q['price']*100)
            limits = p or r
            if q.get('locked') or price>limits['high']:
                issue.append('已错过，等待重新确认')
                recheck = '已错过'
            elif price<limits['low']:
                issue.append('低于观察区间')
                recheck = '低于观察区间'
            elif prior.get('missed') or recheck:
                issue.append('回到区间，需二次复核')
        elif recheck and not issue:
            issue.append(recheck+'，需二次复核')
        if hm>='09:30' and c in focus and q:
            if q['tier']!='slots':
                issue.append('仅有轮巡报价')
            if net is None:
                issue.append(inputs['flow_issues'].get(c,'缺可比资金：'+inputs['flow_status']))
        if c in focus:
            watch[c] = dict(issues=issue, price=q.get('price'), quote_at=q.get('quote_at'), net=net,
                            received=q.get('received'),tier=q.get('tier'),qualified=qualified,recheck=recheck,
                            flow_at=inputs['flow_at'] if net is not None else None,
                            last_net=net if net is not None else prior.get('last_net'),
                            last_flow_at=inputs['flow_at'] if net is not None else prior.get('last_flow_at'),
                            source=inputs['source'] if net is not None else prior.get('source'),
                            missed=prior.get('missed',False) or any('已错过' in x for x in issue),
                            auction=path, notices=inputs['notices'].get(c,[]))
            if opening and (issue or not qualified):
                blocked[c] = issue if qualified else [*issue,'新增仓位缺正式候选资格']
        if issue or c in base['held'] or p and p.get('action') not in ('买入','加仓'):
            continue
        if c not in focus and (net is None or net<=0 or q['pct']<=0 or q.get('locked')):
            continue
        info = universe.get(c,{})
        eligible.append(dict(code=c,name=info.get('name'),industry=info.get('industry'),net=net,
                             qualified=qualified,tier=q.get('tier'),
                             price=q.get('price'),pct=q.get('pct'),origin='AI 研究' if r else '事前预案' if p else '轮巡待研究',
                             reason=r.get('reason') or p.get('reason') or ('观察依据待核' if c in focus else '当档上涨且资金净流入，需独立研究'),
                             invalidation=r.get('invalidation') or p.get('invalidation') or '价格或资金转弱即退出观察'))
    def priority(row):
        c = row['code']
        if hm<'09:26':
            return (not row['qualified'],ranks.get(c,{}).get('rank_sum',focus.index(c)))
        return (not row['qualified'], c not in focus,row['net'] is None,-(row['net'] or 0),-(row['pct'] or 0))
    eligible.sort(key=priority)
    first = None
    if eligible and eligible[0]['qualified']:
        if len(eligible)>1 and priority(eligible[0])==priority(eligible[1]):
            gaps.append('首位并列，暂缺唯一首选')
        else:
            first = eligible[0]['code']
    prior = previous.get('first') if previous else next((c for c,p in plans.items() if p['action'] in ('买入','加仓')),None)
    change = previous.get('change')
    if prior!=first:
        reason = '、'.join(watch.get(prior,{}).get('issues',[]))
        if not reason and not first:
            reason = '首位并列' if eligible and eligible[0]['qualified'] else '无合格首选'
        change = dict(at=hm, previous=prior, current=first,
                      reason=reason or ('重新比较资金和涨幅' if prior else '首选出现'))
    holdings = {}
    for c in base['held']:
        item, p = watch[c],plans.get(c,{})
        if p.get('action') in ('减仓','卖出','清仓') and hm>='09:30' and item['price'] is not None:
            action = '核对原'+p['action']+'条件'
        elif item['issues']:
            action = '复核保护条件'
        else:
            action = '继续跟踪'
        holdings[c] = dict(action=action, prior=old.get(c,{}).get('price'),price=item['price'],issues=item['issues'])
    sectors = sorted((dict(industry=k,net=round(sum(v),2),count=len(v)) for k,v in sectors.items()),
                     key=lambda s:-abs(s['net']))
    return dict(day=str(now.date()),prior=base['prior'],at=now.isoformat(),phase=phase,plan=base['plan'],decision=base['decision'],
                version=base['version'],research=study.get('status','待核'),reason=study.get('reason'),
                indices=study.get('packet',{}).get('overnight',{}).get('indices',{}),
                universe=len(universe),covered=len(quotes.keys() & universe.keys()),flow_count=len(flow),
                layers=layers,flow_status=inputs['flow_status'],flow_rows=inputs['flow_rows'],
                flow_zero=sum(v==0 for v in flow.values()),
                source=inputs['source'],flow_at=inputs['flow_at'],sectors=sectors[:5],focus=focus,watch=watch,
                first=first,change=change,ranked=eligible[:5],blocked=blocked,holdings=holdings,gaps=gaps,
                refs=inputs['refs'],previous=previous.get('id'))


def run(now):
    root = paths.DATA
    folder = root/'session-review'/str(now.date())
    file = folder/f'{now:%H%M}.json'
    if file.exists():
        return _read(file)
    result = evaluate(_base(root,now),_inputs(folder,now),latest(root,now),now)
    result['id'] = evo_store.digest(result)
    evo_store.seal(file,result)
    return result
