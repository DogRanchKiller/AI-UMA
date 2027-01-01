"""只读统一金融封包。先盲选，再核对规则对照。研究排序不代表可成交。"""
import re

from . import evo_store


SCREEN = '''从全体可见股票的这一批独立发现值得深研的企业，比较价格、资金、盈利质量、风险和缺口。
兼顾短线强势、趋势、回调、资金分歧、经营改善、事件及遗漏机会。财报按接收日区分，旧披露不代表当日更新。资金为来源方口径。
不按代码或单日涨幅排序。金额和价格用元，null 是未知。只返回 JSON 对象，codes 是按优先级排列的代码数组，最多 5 只，
reason 写明筛选取舍及其余未入选原因。可以全不选，此时 empty 必须是「缺资料」或「无合适机会」二者之一。'''

REVIEW = '''仅根据 stocks 逐股复核企业经营、产业链、订单、盈利质量、资金和反证。财报、资金、价格用元。
按 published、received 和 quality 区分此前披露与当日核查。独立行情只核对，不重复计票。缺资料不补造。
行业不能证明供需关系，公告标题不能证明订单、交付或回款，未知写待核，禁用外部知识。历史分钟只可作观察参考。
独立比较后给出次日研究优先级，允许全部排除。仍有研究价值但缺成交依据可列观察，不能声称可买。
返回 JSON 对象，reason 为总判断。ranked 数组按研究优先级排序，最多 5 只，每项含 code、reason、against、
low 和 high（观察区间，整数分）、invalidation（具体放弃条件）、refs（此股用到的原始字段名数组，如 ["minute","financial"]）。
excluded 为其余每只股票代码到具体排除理由的对象，不得遗漏。若 ranked 为空，empty 必须是「缺资料」或「无合适机会」。'''


def _profile(name, stock):
    report = stock.get('financial', {}).get('value', {})
    flow = stock.get('flow', {}).get('value', {})
    titles = [r['title'] for r in stock.get('titles', {}).get('value', [])]
    titles.extend(r['value']['title'] for r in stock.get('notices', []))
    leads = list(dict.fromkeys(t for t in titles if re.search('客户|供应|采购|合同|订单|中标|协议|交付|回款', t)))
    against = [label for value, label in (
        (report.get('profit'), '归母亏损'), (report.get('ocf'), '经营现金流为负'),
        (report.get('yoy'), '盈利同比下降'), (flow.get('net'), '全天净流出'),
        (flow.get('pm'), '午后净流出')) if value is not None and value < 0]
    return dict(company=name, industry=stock.get('industry', {}).get('value'),
                supply_chain='上下游关系待核', disclosure_leads=leads,
                orders=dict.fromkeys(('合同','交付','单价','毛利','回款')),
                earnings=report or None, flow=flow or None, counter=against)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def validate_review(answer, details):
    if not isinstance(answer, dict) or not _text(answer.get('reason')):
        raise ValueError('缺深研依据')
    ranked, rejected = answer.get('ranked'), answer.get('excluded')
    if (not isinstance(ranked, list) or len(ranked) > 5 or not isinstance(rejected, dict)
            or not all(_text(v) for v in rejected.values())
            or not ranked and answer.get('empty') not in ('缺资料','无合适机会')):
        raise ValueError('深研结论不完整')
    remaining = set(details)
    for item in ranked:
        c = item.get('code') if isinstance(item, dict) else None
        if (c not in remaining or not all(_text(item.get(k)) for k in ('reason','against','invalidation'))
                or not all(type(item.get(k)) is int for k in ('low','high')) or not 0 < item['low'] <= item['high']
                or not isinstance(item.get('refs'), list) or not set(item['refs']) - {'profile'}
                or not set(item['refs']) <= details[c].keys()):
            raise ValueError('研究提名、价格区间或引用不符')
        remaining.remove(c)
    if remaining != rejected.keys():
        raise ValueError('遗漏或重复排除理由')


def _routes(q, stock, day):
    """并行保留可复查线索，成交额只用于同路线内选择深研样本。"""
    quote = stock.get('quote', {}).get('value', {})
    if not quote:
        return []
    routes = list(q.get('groups', ()))
    flow = stock.get('flow', {}).get('value', {})
    if (flow.get('net') or 0) > 0 and (flow.get('pm') or 0) > 0:
        routes.append('全天及午后净流入')
    if (quote.get('pct') or 0) < 0 and (flow.get('pm') or 0) > 0:
        routes.append('下跌中午后流入')
    if 'industry' in stock and '逆势强股' in q.get('research_themes', ()):
        routes.append('逆势强股')
    report = stock.get('financial', {})
    values = report.get('value', {})
    if (values.get('yoy') or 0) > 0 and (values.get('ocf') or 0) > 0:
        routes.append('经营改善' if report['received'][:10] == day else '历史经营线索')
    if any(r['day'] == day for r in stock.get('titles', {}).get('value', ())) or any(
            n['published'] == day for n in stock.get('notices', ())):
        routes.append('当日披露线索')
    return routes


def discover(scan, finance, ask):
    """finance 由 finance_packet.read 核准。ask 只收到公开市场字段，故障由调用方留痕。"""
    base = dict(day=finance['day'], cutoff=finance['cutoff'], version=finance['version'])
    if scan['day'] != base['day'] or scan['finance_version'] != base['version']:
        raise ValueError('研究与金融资料版本不符')
    pool, excluded, rounds, routes, representatives = {}, {}, [], {}, {}
    for code, q in sorted(scan['universe'].items()):
        stock = finance['stocks'].get(code, {})
        if stock.get('conflict'):
            excluded[code] = '行情冲突待核'
            continue
        quote = stock.get('quote', {}).get('value', {})
        close = quote.get('close')
        if not close and (finance.get('slot') or {}).get('minute') == '15:00':
            close = stock.get('minute', {}).get('value', {}).get('price')
        if not close or close <= 0:
            excluded[code] = '缺可见收盘参考价'
            continue
        flow = stock.get('flow', {}).get('value', {})
        report = stock.get('financial', {}).get('value', {})
        if not (flow or report or stock.get('titles') or stock.get('valuation') or quote.get('pct') is not None):
            excluded[code] = '仅有孤立价格，缺可比较依据'
            continue
        pool[code] = [code, q['name'], close, quote.get('pct'), flow.get('net'), flow.get('pm'),
                      report.get('profit'), report.get('yoy'), report.get('ocf'),
                      stock.get('industry', {}).get('value'), stock.get('valuation', {}).get('value', {}).get('pe'),
                      stock.get('financial', {}).get('received'), stock.get('flow', {}).get('source')]
        routes[code] = _routes(q, stock, base['day'])
        amount = quote.get('amount')
        for route in routes[code]:
            if amount and amount > representatives.get(route, (0, None))[0]:
                representatives[route] = (amount, code)

    result = dict(base, scanned=len(scan['universe']), comparable=len(pool), rounds=rounds,
                  excluded=excluded, ranked=[], profiles={}, routes=routes, representatives={})
    codes = list(pool)
    insufficient = not codes
    while len(codes) > 12:
        shortlist = []
        for start in range(0, len(codes), 192):
            group = codes[start:start+192]
            batch = dict(base, stage='发现', columns=['code','name','close','pct','net','pm','profit','yoy','ocf','industry','pe',
                                                    'financial_received','flow_source'],
                         rows=[pool[c] for c in group])
            answer = ask(SCREEN, batch)
            if not isinstance(answer, dict) or not _text(answer.get('reason')):
                raise ValueError('缺分批筛选依据')
            selected = answer.get('codes')
            if (not isinstance(selected, list) or len(selected) > 5 or any(c not in group for c in selected)
                    or len(set(selected)) != len(selected)
                    or not selected and answer.get('empty') not in ('缺资料','无合适机会')):
                raise ValueError('分批提名不符')
            rounds.append(dict(digest=evo_store.digest(batch), codes=group, selected=selected, reason=answer['reason']))
            shortlist.extend(selected)
            insufficient |= not selected and answer['empty'] == '缺资料'
            for c in group:
                if c not in selected:
                    excluded[c] = '第%d批未提名，%s' % (len(rounds), answer['reason'])
        codes = shortlist

    # 盲选结束后才合并各路线代表，不向独立模型透露排名、规则归属和其他答卷。
    result['blind'] = codes.copy() if rounds else []
    for route, (_, code) in sorted(representatives.items()):
        if code not in codes:
            if len(codes) >= 12:
                continue
            codes.append(code)
            excluded.pop(code, None)
        result['representatives'][route] = code
    reason = '没有可交叉研究的价格与公开资料'
    if codes:
        details = {}
        for c in sorted(codes):
            stock = finance['stocks'][c]
            profile = result['profiles'][c] = _profile(scan['universe'][c]['name'], stock)
            details[c] = dict(profile=profile, **{k:stock[k] for k in (
                'quote','minute','financial','flow','valuation','industry','titles','notices','independent') if k in stock})
        packet = dict(base, stage='深研', stocks=details)
        result['digest'] = evo_store.digest(packet)
        answer = ask(REVIEW, packet)
        validate_review(answer, details)
        reason, ranked, rejected = answer['reason'], answer.get('ranked'), answer.get('excluded')
        for index, item in enumerate(ranked, 1):
            c = item['code']
            stock = finance['stocks'][c]
            gaps = [label for k, label in [('quote','正式收盘'),('flow','资金'),('financial','财报'),('industry','当日行业')]
                    if k not in stock]
            # 模型可能同时引用企业摘要，摘要不能另算一份原件。
            refs = [k for k in dict.fromkeys(item['refs']) if k != 'profile']
            result['ranked'].append(dict(item, rank=index, gaps=gaps, name=pool[c][1], refs=refs))
        excluded.update(rejected)
        insufficient |= not ranked and answer['empty'] == '缺资料'
    elif rounds:
        reason = '；'.join(r['reason'] for r in rounds)
    if not any('quote' in finance['stocks'][c] for c in pool):
        insufficient = True
    result['status'] = ('有研究候选' if any('正式收盘' not in r['gaps'] for r in result['ranked']) else
                        '缺资料' if insufficient or result['ranked'] else '无合适机会')
    result['reason'] = reason
    return result


def compare(study, chosen):
    """仅在独立研究结束后对照。缺对照与规则选出零只分开。"""
    if chosen is None:
        return None
    ranks = {r['code']:r['rank'] for r in study['ranked']}
    return dict(chosen=chosen, added=[c for c in ranks if c not in chosen],
                removed={c:study['excluded'].get(c, '不在当日研究范围') for c in chosen if c not in ranks},
                moved={c:[i,ranks[c]] for i,c in enumerate(chosen,1) if c in ranks and ranks[c] != i})
