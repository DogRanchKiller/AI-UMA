"""样例账持仓的历史情景试算。封存只读，临时估值只参与当天重算。"""
from dataclasses import asdict
from datetime import datetime, timedelta
from decimal import Decimal
import gzip
from hashlib import sha256
import json

from . import board, minute, wealth_market, wealth_plan
from .exchange_calendar import next_session
from .wealth_book import _value, replay


def _snapshot(archives, day, hm):
    for stage in ('final', 'close', 'noon', 'am'):
        paths = list((archives/day).glob(stage+'-*.json.gz'))
        if not paths:
            continue
        if len(paths) != 1:
            raise ValueError('同批封存存在多个版本')
        raw = gzip.decompress(paths[0].read_bytes())
        digest = sha256(raw).hexdigest()
        report = json.loads(raw)
        if (paths[0].name != f'{stage}-{digest}.json.gz' or report['day'] != day or report['stage'] != stage
                or report['source'] != '腾讯' or not report['receipt'] or report['mode'] not in ('live', 'replay')):
            raise ValueError('封存摘要、来源或回执待核')
        if report['until'] < hm.replace(':', ''):
            raise ValueError('尚无该分钟封存，等待核价')
        return report, digest
    raise ValueError('该日无封存，等待核价')


def _basket_comparison(archives, codes):
    # 申赎清单在午间才取得，独立于早盘版本和任何数量计算。
    path = max((archives.parents[1]/'R04').glob('????-??-??/baskets.json'), default=None)
    if not path:
        return None
    data = json.loads(path.read_bytes())['baskets']
    a, b = data['510300'], data['510880']
    if a['day'] != b['day'] or not all(f['balanced'] for f in (a, b)):
        return None
    left, right = a['components'], b['components']
    shared = left.keys() & right.keys()
    return dict(day=a['day'], count=len(shared), overlap=sum(min(left[c]['weight'], right[c]['weight']) for c in shared),
                funds=[dict(code=f['fund'], observed=f['observed'], management=f['management_bp'], custody=f['custody_bp'],
                            matched={s:f['components'][s]['weight'] for s in codes if s in f['components']}) for f in (a, b)])


def compare(archives, events, state, at):
    """在指定分钟末重放当天各档，使用已确认流水和可见的固定名单报价。"""
    now = datetime.strptime(at, '%Y-%m-%dT%H:%M')
    day, hm = now.date().isoformat(), now.strftime('%H:%M')
    if hm not in minute.SLOTS or now.replace(tzinfo=minute.BJ) > datetime.now(minute.BJ):
        raise ValueError('请选择已有封存的交易分钟')
    stamp = now.replace(second=59).isoformat()
    if not events or events[-1]['at'] > stamp:
        raise ValueError('请选择最后一笔已确认流水之后的时点')
    if not state['positions'] or state['disputes']:
        raise ValueError('请先核对账本差异和持仓')
    if events[-1]['at'][:10] < day and any(o['remaining'] for o in state['orders'].values()):
        raise ValueError('先核对跨日余单')
    report, digest = _snapshot(archives, day, hm)
    folder = archives.parents[3]/'minute'/day
    gaps = {(r['minute'], r['code']):r['issues'] for r in report['gaps'] if r['channel']=='slots'}
    unexpected = {r['minute']:set(r['unexpected']) for r in report['slots'] if r['channel']=='slots'}
    chain, missing = [], []
    consumed = observations = 0
    account = state['account']
    for slot in minute.SLOTS[:minute.SLOTS.index(hm)+1]:
        end = day+'T'+slot+':59'
        while consumed < len(events) and events[consumed]['at'] <= end:
            chain.append(events[consumed])
            consumed += 1
        if not chain:
            continue
        balance = state['history'][consumed-1]
        positions = balance['positions']
        if not positions:
            continue
        name = 'slots/'+slot.replace(':','')+'.json'
        path = folder/name
        raw = path.read_bytes() if path.is_file() else b''
        rows = {}
        if raw and sha256(raw).hexdigest() == report['files'].get(name) and slot in unexpected:
            doc = json.loads(raw)
            if (doc['day'], doc['minute'], doc['source']) == (day, slot, '腾讯'):
                rows = doc['rows']
        prices, issues, quotes = {}, {}, {}
        scheduled = datetime.fromisoformat(end).replace(second=0, tzinfo=minute.BJ)
        for code in positions:
            row = rows.get(code)
            valid, errors = wealth_market.quote(row, scheduled)
            if code in unexpected.get(slot, ()):
                errors = ['不在本档计划']
            if errors or (slot, code) in gaps:
                issues[code] = gaps.get((slot, code), errors)
                continue
            price = Decimal(str(valid['price']))*1000
            if price != int(price):
                issues[code] = ['报价精度待核']
                continue
            quotes[code], prices[code] = row, int(price)
        if issues:
            missing.append(dict(minute=slot, issues=issues))
        elif slot != hm:
            chain.append(dict(id='scenario-'+slot, kind='mark', source='manual', confirmed=True,
                              account=account, at=end, prices=prices))
            observations += 1

    result = dict(ledger=state['version'], account=account, at=stamp, stage=report['stage'], batch=digest,
                  mode=report['mode'], missing=missing, observations=observations, actions=[],
                  baskets=_basket_comparison(archives, state['positions']), trial=asdict(wealth_plan.Trial()))
    if issues:
        return dict(result, reason='本档缺价，等待核价', issues=issues)
    next_time = now+timedelta(minutes=1)
    check = next_time.strftime('%H:%M')
    if hm == '11:30':
        check = '13:00'
    elif hm == '15:00':
        following = next_session(now.date())
        check = f'{following} 09:30' if following else '下一交易日待核'
    assets = {c:dict(lot=100, sector='合并压力', loss=500) for c in prices}
    for code, row in quotes.items():
        if not row.get('name') or not board.tradable_name(row['name']) or not row.get('preclose'):
            assets[code]['halt'] = True
        elif row['price'] <= board.limit_down(row['preclose']):
            assets[code]['limit'] = 'down'
    for order in state['orders'].values():
        if order['remaining'] and order['side']=='buy':
            assets.setdefault(order['code'], dict(lot=100, sector='合并压力', loss=500))
    for code, held in state['positions'].items():
        price = prices[code]
        plan = dict(account=account, day=day, code=code, low=price, high=price, stop=price*95//100,
                    start=now.isoformat(), until=next_time.isoformat(), target=held//2, check=check)
        options = []
        for action in ('持有','减仓','退出'):
            card = wealth_plan.review(dict(plan, action=action), stamp, chain, quotes, assets, wealth_plan.Trial())
            if 'before' not in card:
                return dict(result, actions=[], reason=card['reason'])
            options.append(dict(action=action, qty=card['qty'], fee=card.get('fee'), net=card.get('net'),
                                left=card.get('left', held), reason=card['reason'], risk=card['after']))
        result['actions'].append(dict(code=code, value=_value(held, price), price=price, quoted=card['quote_at'],
                                      held=held, free=card['sellable'][code], options=options))
    result['actions'].sort(key=lambda r:-r['value'])
    return dict(result, check=check, until=plan['until'], before=card['before'], valuation=card['valuation'],
                observations=observations+1, reason='已触及 10%，停止新增，恢复条件待核' if card['valuation']['maximum']>=.1
                else '部分时段缺价，历史高点待核' if missing else '仅比较持仓风险，新增计划待核')
