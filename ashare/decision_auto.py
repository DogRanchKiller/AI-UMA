"""本机决策实验 D1。只根据当时可见资料产生下一市场日的模拟指令。"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
from statistics import median, pstdev

from . import exchange_calendar, paper


CAPITAL = 2_000_000  # 以下账户金额和委托价格均为分
CAP = 40_000
PORTFOLIO_RISK_PCT = 4
HOLD = {'短线接力': 3, '波段趋势': 20, '均值回归': 5, '成长观察': 60, '价值观察': 120}
EVENTS = ('立案', '风险提示', '减持', '退市', '处罚', '亏损', '预亏', '违约', '冻结', '非标意见')


def fees(amount, sell=False):
    return int(paper._fee(amount / 100, paper.FEES, sell) * 100)


def _technical(q):
    if any(q.get(k) is None for k in ('ma20', 'ma60', 'r20', 'peer20', 'atr', 'vx')):
        return None
    close = q['close']
    if q['lists'] and ('首板' in q['lists'] or '连板' in q['lists']) and close > q['ma20'] and q['vx'] >= 1:
        return '短线接力'
    if (q['new60'] or q['retest']) and close > q['ma20'] > q['ma60'] and q['peer20'] > 0 and q['vx'] >= 1:
        return '波段趋势'
    series = q.get('series', [])[-21:]
    if len(series) == 21 and all(v and v > 0 for v in series):
        def lower(a):
            return sum(a) / 20 - 2 * pstdev(a)
        if series[-2] < lower(series[:-1]) and series[-1] >= lower(series[1:]) and q['pct'] > 0 and close < q['ma20']:
            return '均值回归'
    return ''


def _strength(flow):
    net, amount = flow.get('net'), flow.get('amount')
    cap = flow.get('floatValue') or flow.get('floatEstimate')
    if not amount or amount <= 0 or net is None or abs(net) > amount or not cap or cap <= 0:
        return None
    return net / amount, net / cap


def shortlist(data, flows):
    """在同一份发现页截面上筛榜外标的，补数规模有界，按各方法轮流取样。"""
    desk = data['desk']
    market = data['market'][desk['day']]
    if not market.get('rows'):
        return []
    end = data['dates'].index(desk['day']) + 1
    groups = defaultdict(list)
    for code, q in desk['stocks'].items():
        if code in market['lists'] or not q.get('industry') or not q.get('ma60'):
            continue
        strength = _strength(flows.get(code, {}))
        if not strength or strength[0] <= 0 or q['close'] * 100 > 4000:
            continue
        rank = min(strength[0]/.20, 1) + min(strength[1]/.01, 1)
        method = _technical(dict(q, lists='', series=data['price'].get(code, [])[:end]))
        if method:
            groups[method].append((-rank, code))
        elif method == '' and (q.get('r120') or 0) > 0 and q['close'] > q['ma60']:
            groups['中长期'].append((-rank, code))
    return [c for key in sorted(groups) for _, c in sorted(groups[key])[:6]]


def _market(d):
    b, stocks = d['breadth'], d['stocks']
    groups = defaultdict(list)
    for q in stocks.values():
        if q['industry']:
            groups[q['industry']].append(q['pct'])
    sectors = sorted((median(v), k) for k, v in groups.items() if len(v) >= 5)
    sector = '、'.join(f'{k} {v:+.1f}%' for v, k in sectors[-3:][::-1])
    n = b.get('n') or 0
    if not n or n < len(stocks) * .7 or not d['feed']['complete']:
        return dict(label='覆盖不足，暂停新增', limit=0, note='连续行情或四榜完整性未核', sector=sector)
    short, long = b['above20']/n, b['above60']/n
    if short < .35 or b['low60'] > b['high60'] * 2:
        label, limit = '市场偏弱，暂停新增', 0
    elif min(short, long) >= .55:
        label, limit = '短中期同步走强', 60
    elif short > .55 and long < .4:
        label, limit = '短期回暖，中期偏弱', 20
    else:
        label, limit = '趋势分化', 35
    note = f'站上 20 日线 {short:.1%} · 60 日线 {long:.1%} · 60 日新高 / 新低 {b["high60"]}/{b["low60"]}'
    if s := d.get('recap'):
        pools = '、'.join(f'{name} {s[k]} 家' if s.get(k) is not None else f'{name}未核'
                         for k, name in [('zt', '涨停'), ('zb', '炸板'), ('dt', '跌停')])
        note += f'。短线情绪{s.get("mood") or "未核"}，{pools}'
    return dict(label=label, limit=limit, weak=limit == 0, sector=sector, note=note)


def _assess(d, c, q):
    feed, day = d['feed'], d['day']
    flow = d['flows'].get(c, {})
    net = flow.get('net')
    method = _technical(q)
    report = feed['reports'].get(c, {})
    news = feed['news'].get(c, {}).get('rows')
    val = feed['values'].get(c, {})
    pe, pb = val.get('pe'), val.get('pb')
    missing, against, evidence = [], [], []
    if not feed.get('updated'):
        missing.append('当日补数')
    if method is None:
        missing.append('连续量价或同行样本')
    if not q['industry']:
        missing.append('行业')
    if net is None:
        missing.append('当日资金')
    else:
        evidence.append(f'主力 {net/1e8:+.2f} 亿')
        if flow.get('pm') is not None:
            evidence.append(f'同源下午 {flow["pm"]/1e8:+.2f} 亿')
        if net <= 0:
            against.append('主力未净流入')
        if (flow.get('pm') or 0) < 0:
            against.append('下午净流出')
        if flow.get('ft') is not None and net * flow['ft'] < 0:
            against.append('资金来源方向相反')
    if method:
        evidence.append({'短线接力':'封板且放量、收盘在 20 日线上', '波段趋势':'突破或回踩确认，均线向上排列且强于同行',
                         '均值回归':'收涨、重回 20 日波动带内，仍低于均线'}[method])
    if q.get('vx') is not None and q.get('peer20') is not None:
        evidence.append(f'量比前五日 {q["vx"]:.2f} 倍，20 日相对同行 {q["peer20"]:+.1f} 个百分点')
    if q.get('atr') and q['atr'] > .08 * q['close']:
        against.append('14 日平均波幅超过收盘价 8%')
    if not report.get('published') or not report.get('period') or not (
            report['period'] <= report['published'] <= day) or report.get('profit') is None:
        missing.append('可见财报')
    elif (date.fromisoformat(day) - date.fromisoformat(report['period'])).days > 185:
        missing.append('近期财报')
    else:
        evidence.append(f'{report["period"]} 归母 {report["profit"]/1e8:.2f} 亿')
        if report.get('yoy') is not None:
            evidence.append(f'归母同比 {report["yoy"]:+.1f}%')
        if report.get('ocf') is not None and report['profit'] > 0:
            evidence.append(f'经营现金净额为归母的 {report["ocf"]/report["profit"]:.2f} 倍')
        if report['profit'] <= 0:
            against.append('归母利润非正')
    if pe is None or pb is None:
        missing.append('估值')
    elif pe <= 0 or pb <= 0:
        against.append('盈利或净资产估值非正')
    else:
        evidence.append(f'PE {pe:.1f} / PB {pb:.2f}')
    if (news is None or any(not x.get('day') or x['day'] > day or not x.get('title') for x in news)):
        missing.append('近七日公告')
    else:
        alert = next((x['title'] for x in news if any(t in x['title'] for t in EVENTS)), '')
        if alert:
            against.append('公告标题需复核：' + alert)
        evidence.append(f'近七日公告 {len(news)} 条')
        for label, words in [('分红待核', ('分红', '权益分派')), ('业绩待核', ('业绩预告', '业绩快报')),
                             ('资本变动', ('回购', '增持', '重组', '限售'))]:
            event = next((x for x in news if any(t in x['title'] for t in words)), None)
            if event:
                evidence.append(f'{label} · {event["day"]} {event["title"]}')
    if method == '' and not missing and (q.get('r120') or 0) > 0 and q['close'] > q['ma60']:
        if (report.get('core') or 0) > 0 and (report.get('ocf') or 0) > 0:
            if (report.get('yoy') or 0) >= 20 and 0 < pe <= 40:
                method = '成长观察'
                evidence.append('归母同比增长至少 20%，扣非与经营现金流为正，PE 不高于 40')
            elif 0 < pe <= 15 and 0 < pb <= 2 and (q.get('r250') or 0) > 0:
                method = '价值观察'
                evidence.append('PE ≤ 15、PB ≤ 2，扣非与经营现金流为正，250 日上涨')
    caution = []
    if report.get('ocf') is not None and report['ocf'] < 0:
        caution.append('经营现金净额为负，需结合行业看利润兑现')
    if report.get('yoy') is not None and report['yoy'] < 0:
        caution.append('归母利润同比下降')
    if pe and pe > 40:
        caution.append('PE 高于 40 倍，估值对盈利变化敏感')
    if q.get('r60') is not None and q['r60'] < 0:
        caution.append('近 60 日仍下跌')
    if flow.get('pm') is None:
        caution.append('没有同源午间资金，无法拆分下午流向')
    return dict(code=c, name=q['name'], method=method or '观察', why=evidence, against=against, caution=caution, missing=missing,
                close=round(q['close']*100), sector=q['industry'], net=net, action='等待', qty=0)


def _holding(row, pos, q, market):
    row.update(method=pos['method'], days=pos['days'], stop=pos['stop'], held=pos['qty'])
    if pos.get('stale'):
        row.update(action='待核', reason=pos['stale'], missing=row['missing'] + ['持仓估值'])
        return
    cause = ''
    if row['close'] <= pos['stop']:
        cause = '收盘达到止损位'
    elif pos['days'] >= HOLD[pos['method']]:
        cause = '达到预定持有期'
    elif pos['method'] == '均值回归' and q.get('ma20') and q['close'] >= q['ma20']:
        cause = '回到 20 日均线'
    elif pos['method'] != '均值回归' and q.get('ma60') and q['close'] < q['ma60']:
        cause = '跌破 60 日均线'
    if cause:
        row.update(action='清仓', qty=pos['qty'], reason=cause)
    elif pos.get('pending'):
        row.update(pos['pending'])
    elif (market.get('weak') or (row['net'] is not None and row['net'] < 0 and q.get('ma20') and q['close'] < q['ma20'])):
        n = max(100, pos['qty']//200*100)
        row.update(action='减仓' if n < pos['qty'] else '清仓', qty=n,
                   reason='市场偏弱' if market.get('weak') else '主力流出且跌破 20 日线')
    elif (market['limit'] and not pos['added'] and row['close'] * pos['qty'] * 100 >= pos['cost'] * 105 and q.get('new60')
          and not row['against'] and not row['missing']):
        row.update(action='加仓', reason='含费浮盈达到 5%，再创 60 日新高')
    else:
        row.update(action='待核' if row['missing'] else '持有', reason='资料不足，保留原仓' if row['missing'] else '未触发退出或加仓条件')


def _compare_entry(r, q, flow, peers, overhead):
    """仅对准备新增的仓位评估。收益端为波幅情景，不推断胜率；以同一手的含费损益比较。"""
    strength = _strength(flow)
    if not strength:
        r['missing'].append('成交额或流通市值')
    if not overhead:
        r['missing'].append('至少 60 日可比量价')
    if r['missing']:
        r.update(action='待核', reason='缺少' + '、'.join(r['missing']))
        return
    share, size = strength
    am, pm, amount, first = flow.get('am'), flow.get('pm'), flow['amount'], flow.get('amAmount')
    pace, delta = '分时强度待核', 0
    if (None not in (am, pm, first) and 0 < first < amount and abs(am) <= first and abs(pm) <= amount-first):
        morning, afternoon = am/first, pm/(amount-first)
        pace = f'净流入占分段成交额：上午 {morning:.1%}、下午 {afternoon:.1%}'
        if min(first, amount-first) < amount*.10:
            pace += '，一段成交不足全天 10%，不判加速'
        elif pm > am and afternoon > morning:
            pace += '，金额与占比同步增强'
            delta = 1
        elif pm < am and afternoon < morning:
            pace += '，金额与占比同步减弱'
            delta = -1
        else:
            pace += '，金额与占比未同步变化'
    industry, resonance = '同行不足 5 只，行业强度待核', 0
    if len(peers) >= 5:
        up, mid = sum(x > 0 for x in peers)/len(peers), median(peers)
        resonance = 1 if up >= .6 and mid > 0 else -1 if up <= .4 and mid < 0 else 0
        industry = f'剔除自身后同行 {len(peers)} 只，上涨 {up:.1%}，涨幅中位数 {mid:+.2f}%'
    gap = q['close']/q['ma20'] - 1
    if gap >= .20 or q['r20'] >= 40:
        stage = '高位过热'
    elif gap >= .10 or q['r20'] >= 20:
        stage = '加速段'
    elif q['new60'] or q['retest'] or r['method'] == '短线接力':
        stage = '突破初段'
    else:
        stage = '回归修复' if gap < 0 else '趋势延续'
    above, wall = overhead['above'], overhead['wall']
    method = r['method']
    high = r['close'] * 102 // 100
    if method == '均值回归':
        goal = q['ma20']
    else:
        multiple = {'短线接力': 2.5, '波段趋势': 4.5, '成长观察': 6, '价值观察': 6}[method]
        goal = q['close'] + multiple*q['atr']
    target = round(100*min(goal, wall if wall is not None else goal))
    stop = max(r.get('stop', 0), (high*93+50)//100)
    cost = high*100 + fees(high*100)
    gain = target*100 - fees(target*100, True) - cost
    loss = cost - stop*100 + fees(stop*100, True)
    ratio = max(0, gain) / loss if loss > 0 else 0
    # 各项封顶，避免单一的大额资金或高波幅压倒其余证据。
    quality = (min(share/.20, 1) + min(size/.01, 1) + delta + resonance
               + {'突破初段': 1, '加速段': -.5, '高位过热': -1.5}.get(stage, 0)
               - above/100 - .25*len(r['caution']) + min(ratio, 2))
    r['entry'] = dict(score=round(quality, 4), ratio=round(ratio, 4), gain=gain, loss=loss, target=target, high=high,
                      stage=stage, pace=pace, industry=industry, gap=gap, share=share, size=size,
                      estimated=not flow.get('floatValue'), **overhead)
    if stage == '高位过热' and (delta < 0 or resonance < 0):
        reason = '高位过热，' + ('行业偏弱' if resonance < 0 else '资金转弱')
    elif gain < loss or loss <= 0:
        reason = '一手含费情景盈亏比不足 1∶1' if gain > 0 else '上方空间不足以覆盖入场价和费用'
    elif quality <= 0:
        reason = '资金、行业与位置综合偏弱'
    else:
        return
    r.update(action='持有' if r.get('held') else '等待', reason=reason)


def pressure(cost, price, qty):
    proceeds = (price * 90 // 100) * qty
    return max(0, cost - proceeds + fees(proceeds, True))


def _allocate(rows, account, market):
    """只花已有现金，不提前使用拟卖款。按买价上限预占资金，亏损不与浮盈对冲。"""
    positions, cash = account['positions'], account['cash']
    value = sum(p['mark'] * p['qty'] for p in positions.values())
    equity = cash + value
    sectors = {p['sector'] for p in positions.values()}
    used = {c: pressure(p['cost'], p['mark'], p['qty']) for c, p in positions.items()}
    total = sum(used.values())
    buys = [r for r in rows if r['action'] in ('建仓', '加仓')]
    buys.sort(key=lambda r: (-r['entry']['score'], -r['entry']['ratio'], r['code']))
    methods = {p['method'] for p in positions.values()}
    single = None

    def reserve(r, qty):
        nonlocal value, cash, total
        c = r['code']
        pos = positions.get(c, {})
        old = pos.get('qty', 0)
        if not old and not r['qty'] and r['sector'] in sectors:
            return '同行业已有持仓或预案'
        high = r['close'] * 102 // 100
        low = (r['close'] * 98 + 99) // 100
        spend = high * qty + fees(high * qty)
        # 第二手合并为同一笔委托，替换第一手的预算和压力损失。
        projected = value - pos.get('mark', 0)*old + high*(old + qty - r['qty'])
        if spend > cash + r.get('budget', 0):
            return '剩余现金不足一手含费金额'
        if high * (old + qty) * 5 > equity:
            return '单股仓位超过净值 20%'
        if projected * 100 > equity * market['limit']:
            return '组合剩余仓位不足一手'
        risk = max(pressure(pos.get('cost', 0) + px*qty + fees(px*qty), px, old + qty) for px in range(low, high+1))
        after = total - used.get(c, 0) + risk
        if risk > CAP:
            return '单股压力损失超过 400 元'
        if after * 100 > equity * PORTFOLIO_RISK_PCT:
            return f'组合压力损失超过净值 {PORTFOLIO_RISK_PCT}%'
        cash += r.get('budget', 0) - spend
        value, total, used[c] = projected, after, risk
        sectors.add(r['sector'])
        methods.add(r['method'])
        r.update(qty=qty, low=low, high=high, budget=spend, risk=risk,
                 stopMax=max(r.get('stop', 0), (high*93+50)//100))
        return ''

    # 先覆盖尚未持有的策略，再按质量给其他候选一手，最后给排名靠前的新仓补第二手。
    for first in (True, False):
        for r in buys:
            if r['qty'] or (first and r['method'] in methods):
                continue
            reason = reserve(r, 100)
            if reason:
                if not first:
                    r.update(action='持有' if r.get('held') else '等待', reason=reason)
            elif single is None:
                single = r['code']
    for r in buys:
        if r['action'] == '建仓' and r['qty']:
            reserve(r, 200)
    if any(p.get('stale') for p in positions.values()):
        return dict(reserved=0, risk=None, weight=None)
    return dict(reserved=account['cash']-cash, gross=sum(r['qty']*r.get('high', 0) for r in buys),
                risk=total, weight=round(value*100/equity, 2) if equity else None,
                single=single)


def decide(d, account):
    market, day = _market(d), d['day']
    target = exchange_calendar.next_session(date.fromisoformat(day))
    positions = account['positions']
    full = set(d['candidates']) | set(d.get('extra', [])) | set(positions)
    if any(p.get('stale') for p in positions.values()):
        market.update(limit=0, label='持仓估值待核，暂停新增')
    if exchange_calendar.is_session(date.fromisoformat(day)) is not True:
        target = None
    if not target or d.get('fallback'):
        market.update(limit=0, label='交易日或行情待核，暂停执行')
    rows, scan = [], {}
    industries = defaultdict(dict)
    for c, q in d['stocks'].items():
        industries[q['industry']][c] = q['pct']
    for c, q in d['stocks'].items():
        if c not in full:
            scan[c] = _technical(q)
            continue
        r = _assess(d, c, q)
        if c in positions:
            _holding(r, positions[c], q, market)
        elif r['missing']:
            r.update(action='待核', reason='缺少' + '、'.join(r['missing']))
        elif r['against']:
            r['reason'] = r['against'][0]
        elif r['method'] == '观察':
            r['reason'] = '量价或中长期条件未满足'
        elif market['limit']:
            r.update(action='建仓', reason='方法条件成立，次日开盘复核')
        else:
            r['reason'] = market['label']
        if r['action'] in ('建仓', '加仓'):
            peers = [v for code, v in industries[q['industry']].items() if code != c]
            _compare_entry(r, q, d['flows'][c], peers, d['overhead'].get(c))
        rows.append(r)
    for c in full - d['stocks'].keys():
        pos = positions.get(c, {})
        rows.append(dict(code=c, name=pos.get('name', c), action='待核', reason='没有同日有效行情',
                         method=pos.get('method','观察'), held=pos.get('qty'), qty=0, why=[], against=[], missing=['行情'], net=None))
    for row in rows:
        if row['method'] in HOLD:
            row['daysMax'] = HOLD[row['method']]
            row['exit'] = '回到 20 日均线' if row['method'] == '均值回归' else '跌破 60 日均线'
        if not target or d.get('fallback'):
            row.update(action='待核', reason=market['label'], qty=0)
    priority = ['清仓', '减仓', '加仓', '持有', '建仓', '等待', '待核']
    risk = _allocate(rows, account, market)
    single = risk.pop('single', None)
    rows.sort(key=lambda r: (priority.index(r['action']), -r.get('entry', {}).get('score', -100), r['code']))
    funds = []
    for f in d['allocation']['funds']:
        hist = [x for x in f['rows'] if x[0] <= day][-60:]
        state = '行情或净值待核'
        if len(hist) == 60 and hist[-1][0] == day and hist[-1][2] and all(x[1] for x in hist):
            price = hist[-1][1]
            state = '溢价超过 1%，等待' if price > hist[-1][2]*1.01 else (
                '高于 60 期均价' if price > sum(x[1] for x in hist)/60 else '未高于 60 期均价')
        funds.append(f'{f["name"]}：{state}')
    return dict(day=day, target=str(target) if target else None, market=market, risk=risk, rows=rows, scan=scan,
                version=2, single=single,
                funds=funds, counts=dict(Counter(r['action'] for r in rows)), outside=sum(bool(v) for v in scan.values()))
