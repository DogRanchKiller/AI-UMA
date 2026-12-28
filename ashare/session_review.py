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


def _base(root, now):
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
    plan = _read(root/'ai_million/research'/f'{day}.json')
    if plan and (plan.get('model')=='隔离验证' or plan.get('target')!=day or plan.get('day')!=prior
                 or plan.get('study',{}).get('version') != scan.get('finance_version')
                 or (plan.get('finished_at') or plan.get('reviewed_at') or plan.get('at',''))[:10]!=prior):
        plan = {}
    book = _read(root/'ai_million/account.json')
    plans = {r['code']:r['plan'] for r in plan.get('reports',[]) if plan['status']=='已有预案'}
    ranked = plan.get('study',{}).get('ranked',[])
    return dict(prior=prior, universe=universe, plans=plans, held=list(book.get('positions',{})),
                plan=plan.get('status','缺事前预案'), ranked=ranked,
                version=scan.get('finance_version'), decision=plan.get('packet',{}).get('decision',{}).get('id'))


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
        batch['books'] = {}
        try:
            for row in link_auction.collect_five(day,codes) if codes else []:
                stamp = link_auction._clock(row,book=True)
                if stamp[:5]==hm and stamp<=datetime.now(BJ).strftime('%H:%M:%S'):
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
            try:
                frame = sources.sina_flow().dropna()
                batch['flow'] = {q.code:[q.flow_close,q.flow_amount,q.net_main] for q in frame.itertuples()
                                 if q.code in base['universe'] and abs(q.net_main)<=q.flow_amount}
            except (OSError,ValueError,RuntimeError):
                batch['gaps'].append('新浪资金待核')
    at = datetime.now(BJ)
    batch['at'] = at.isoformat()
    evo_store.seal(file,batch)
    if at.date()==now.date() and hm not in REFRESH and (hm=='08:05' or at.strftime('%H:%M')==hm):
        run(at)


def _inputs(folder, now):
    from . import radar, sources, flow_audit
    day, hm = folder.name, now.strftime('%H:%M')
    books, notices, gaps = defaultdict(list), defaultdict(list), []
    morning, funds, prices, refs = {}, [], {}, {}
    for path in sorted((folder/'inputs').glob('????.json')):
        if path.stem > now.strftime('%H%M'):
            continue
        data = _read(path)
        if data['day']!=day or datetime.fromisoformat(data['at'])>now:
            continue
        refs[path.stem] = evo_store.digest(data)
        if 'study' in data:
            morning = data['study']
        gaps.extend(data.get('gaps',[]))
        for c, docs in data.get('notices',{}).items():
            for doc in docs:
                if doc['day']<=day and doc['url'] not in [n['url'] for n in notices[c]]:
                    notices[c].append(dict(doc,seen=data['at']))
        for c,b in data.get('books',{}).items():
            books[c].append([b['time'],b['bid'][0][0],b['ask'][0][0],b['imbalance']])
        if data.get('flow'):
            funds.append(data)
    daily = paths.DATA/'daily'/day
    if '09:26'<=hm<'09:30':
        frame = sources.saved_table(daily/'auction.csv')
        if frame is not None and datetime.fromtimestamp((daily/'auction.csv').stat().st_mtime,BJ)<=now:
            prices = {q.code:dict(price=q.close,pct=q.pct) for q in frame.itertuples() if q.close>0 and math.isfinite(q.pct)}
    if hm>='09:30':
        directory = paths.DATA/'minute'/day
        slot = '11:30' if '11:30'<=hm<'13:00' else hm
        for kind in ('radar','slots'):
            rows = radar._rows(directory,kind,slot) or {}
            for c,q in rows.items():
                if (radar._issue(q,day,slot,None) or q.get('stale') or q.get('conflict') or q.get('suspended')
                        or datetime.fromisoformat(q['collected_at'])>now or not q.get('preclose')):
                    prices.pop(c,None)
                    continue
                prices[c] = dict(price=q['price'],pct=round((q['price']/q['preclose']-1)*100,2),
                                 amount=q['amount'],quote_at=q['quote_at'],locked=q.get('limit_up')==q['price'] and not q.get('ask'))
    flow, source, flow_at = {}, None, None
    if '11:35'<=hm<'13:00' and (daily/'midday.csv').is_file():
        at = datetime.fromtimestamp((daily/'midday.csv').stat().st_mtime,BJ)
        if at<=now:
            noon = flow_audit.batch(daily,True,0)
            if not noon.issue:
                flow,source,flow_at = noon.rows.net_main.dropna().to_dict(),noon.source,at.isoformat()
    if not flow and funds and now-datetime.fromisoformat(funds[-1]['at'])<=timedelta(minutes=5):
        data = funds[-1]
        source,flow_at = '新浪',data['at']
        for c,q in prices.items():
            if c in data['flow'] and q.get('amount'):
                price,amount,net = data['flow'][c]
                if .90<=amount/q['amount']<=1.02 and abs(price/q['price']-1)<.02:
                    flow[c] = net
    return dict(study=morning, quotes=prices, flow=flow, source=source, flow_at=flow_at, books=books,
                notices=notices, gaps=list(dict.fromkeys(gaps)), refs=refs)


def evaluate(base, inputs, previous, now):
    hm = now.strftime('%H:%M')
    phase = ('盘前' if hm<'09:15' else '可撤竞价' if hm<'09:20' else '不可撤竞价' if hm<'09:25'
             else '竞价揭晓' if hm<'09:30' else '上午' if hm<'11:30' else '午间' if hm<'13:00'
             else '下午' if hm<'14:25' else '尾盘' if hm<'15:00' else '收盘')
    study, universe, plans = inputs['study'], base['universe'], base['plans']
    ranks = {r['code']:r for r in [*study.get('ranked',[]),*base['ranked']]}
    focus = list(dict.fromkeys([*ranks,*plans,*base['held']]))
    quotes, flow = inputs['quotes'], inputs['flow']
    old = previous.get('watch',{})
    watch, eligible, blocked, sectors = {}, [], {}, defaultdict(list)
    gaps = inputs['gaps'].copy()
    if hm>='09:30' and not flow:
        gaps.append('当档缺可比资金')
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
        if hm>='15:00' and not p:
            issue.append('当日观察已结束')
        path = inputs['books'].get(c,[])
        if '09:15'<=hm<'09:26':
            if not path or path[-1][0][:5]!=hm:
                issue.append('缺当档竞价')
            elif path[-1][1] and path[-1][1]<max(t[1] for t in path):
                issue.append('竞价买一回落')
        if hm>='09:26' and not q:
            issue.append('报价过期或缺失')
        if q and (p or r):
            price = round(q['price']*100)
            limits = p or r
            if q.get('locked') or price>limits['high']:
                issue.append('已错过，等待重新确认')
            elif price<limits['low']:
                issue.append('低于观察区间')
            elif prior.get('missed'):
                issue.append('回到区间，需二次复核')
        if c in focus:
            watch[c] = dict(issues=issue, price=q.get('price'), quote_at=q.get('quote_at'), net=net,
                            last_net=net if net is not None else prior.get('last_net'),
                            source=inputs['source'] if net is not None else prior.get('source'),
                            missed=prior.get('missed',False) or any('已错过' in x for x in issue),
                            auction=path, notices=inputs['notices'].get(c,[]))
            if p.get('action') in ('买入','加仓') and issue:
                blocked[c] = issue
        if issue or c in base['held'] or p and p.get('action') not in ('买入','加仓'):
            continue
        if c not in focus and (not net or net<=0 or q['pct']<=0 or q.get('locked')):
            continue
        info = universe.get(c,{})
        eligible.append(dict(code=c,name=info.get('name'),industry=info.get('industry'),net=net,
                             price=q.get('price'),pct=q.get('pct'),origin='AI 研究' if r else '事前预案' if p else '轮巡待研究',
                             reason=r.get('reason') or p.get('reason') or '当档上涨且资金净流入，需独立研究',
                             invalidation=r.get('invalidation') or p.get('invalidation') or '价格或资金转弱即退出观察'))
    if hm>='09:26':
        eligible.sort(key=lambda x:(x['code'] not in focus, x['net'] is None, -(x['net'] or 0),-(x['pct'] or 0)))
    first = eligible[0]['code'] if eligible else None
    prior = previous.get('first') if previous else next((c for c,p in plans.items() if p['action'] in ('买入','加仓')),None)
    change = previous.get('change')
    if prior!=first:
        change = dict(at=hm, previous=prior, current=first,
                      reason='、'.join(watch.get(prior,{}).get('issues',[])) or ('重新比较资金和涨幅' if prior else '首选出现'))
    holdings = {}
    for c in base['held']:
        item, p = watch[c],plans.get(c,{})
        if item['issues']:
            action = '复核保护条件'
        elif p.get('action') in ('减仓','卖出','清仓') and hm>='09:30':
            action = '核对原'+p['action']+'条件'
        else:
            action = '继续跟踪'
        holdings[c] = dict(action=action, prior=old.get(c,{}).get('price'),price=item['price'],issues=item['issues'])
    sectors = sorted((dict(industry=k,net=round(sum(v),2),count=len(v)) for k,v in sectors.items()),
                     key=lambda s:-abs(s['net']))
    return dict(day=str(now.date()),prior=base['prior'],at=now.isoformat(),phase=phase,plan=base['plan'],decision=base['decision'],
                version=base['version'],research=study.get('status','待核'),reason=study.get('reason'),
                indices=study.get('packet',{}).get('overnight',{}).get('indices',{}),
                universe=len(universe),covered=len(quotes.keys() & universe.keys()),flow_count=len(flow),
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
