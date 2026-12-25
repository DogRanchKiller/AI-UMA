"""隔离样例账。金额、费用用分，单价用厘，数量用股或份。仅重放人工确认事件。"""
from collections import Counter
from datetime import datetime
from fractions import Fraction
from math import ceil
import hashlib
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from .exchange_calendar import is_session


def _integer(n, minimum=0):
    if type(n) is not int or n < minimum:
        raise ValueError('数量或金额不符合样例精度')
    return n


def _value(qty, price):
    # 样例按每笔半分进位，真实费用以券商核对结果为准。
    return (qty * _integer(price, 1) + 5) // 10


def _key(e):
    if e['kind'] == 'fill':
        return ('fill', e.get('trade_day', e['at'][:10]), e['deal'])
    return ('event', e['id'])


def _terms(e):
    return tuple(e[k] for k in ('order', 'qty', 'price', 'fee'))


def preview(events, rows):
    """交割明细预览。缺成交号只给同日同委托候选，不靠价格和数量自动合并。"""
    deals = {_key(e): dict(e) for e in events if e['kind'] == 'fill'}
    for e in events:
        if e['kind'] == 'fee':
            deals['fill', e['day'], e['deal']]['fee'] = e['fee']
    result = []
    for row in rows:
        item = dict(row, kind='fill', confirmed=False)
        if not row.get('deal'):
            matches = [d['deal'] for d in deals.values() if d['at'][:10] == row.get('trade_day', row['at'][:10])
                       and (not row.get('order') or d['order'] == row['order'])
                       and (d['qty'], d['price']) == (row['qty'], row['price'])]
            result.append(dict(status='待匹配', candidates=matches, row=item))
            continue
        old = deals.setdefault(_key(item), item)
        status = '待确认' if old is item else '重复' if _terms(old) == _terms(item) else '差异'
        result.append(dict(status=status, row=item, original=None if old is item else old['id']))
    return result


def replay(account, events):
    """按确认顺序重算，保留历史估值和纠正时点。样例委托当日有效，跨日前需先确认余单状态。"""
    if not re.fullmatch(r'sample-[a-z0-9-]+', account):
        raise ValueError('仅支持样例账户')
    cash = fees = invested = 0
    units = Fraction(0)
    peak = Fraction(1)
    worst = Fraction(0)
    lots, curve, history = [], [], []
    orders, fills, disputes = {}, {}, {}
    fee_balance = {}
    ids = set()
    last = None
    reconciled = None

    def balances():
        positions, free = Counter(), Counter()
        for lot in lots:
            positions[lot['code']] += lot['qty']
            if lot['day'] < day or lot['available']:
                free[lot['code']] += lot['qty']
        blocked = 0
        for order in orders.values():
            if order['remaining']:
                if order['side'] == 'buy':
                    blocked += _value(order['remaining'], order['price']) + order['fee_left']
                else:
                    free[order['code']] -= order['remaining']
        if cash < blocked or any(q < 0 for q in free.values()):
            raise ValueError('可用资金或可卖量不足')
        for codes in disputes.values():
            for code in codes:
                free[code] = 0
        return dict(cash=cash, reserved=blocked, available=0 if disputes else cash-blocked,
                    positions=dict(+positions), sellable={c: free[c] for c in +positions}, fees=fees)

    for e in events:
        if (e['account'] != account or e.get('confirmed') is not True or not e['id'] or e['id'] in ids
                or e.get('source') not in ('manual', 'statement')):
            raise ValueError('账户、确认状态、事件编号或来源不可用')
        ids.add(e['id'])
        stamp = datetime.fromisoformat(e['at'])
        if stamp.tzinfo is not None or (last and stamp < last):
            raise ValueError('按北京时间顺序记录')
        day = stamp.date().isoformat()
        if last and last.date() != stamp.date() and any(o['remaining'] for o in orders.values()):
            raise ValueError('先核对跨日余单')
        last = stamp
        kind = e['kind']
        if (kind == 'open') != (len(ids) == 1):
            raise ValueError('须且仅可开账一次')
        if kind in ('order', 'fill') and not is_session(stamp.date()):
            raise ValueError('交易日未确认')
        if kind == 'open':
            cash = _integer(e['cash'])
            for lot in e.get('lots', []):
                qty = _integer(lot['qty'], 1)
                free = _integer(lot['sellable'])
                if free > qty:
                    raise ValueError('期初可卖量超出持仓')
                cost = _integer(lot['cost'])
                part = cost * free // qty
                for n, amount, available in ((free, part, True), (qty-free, cost-part, False)):
                    if n:
                        lots.append(dict(code=lot['code'], qty=n, cost=amount, day=day, available=available, id=e['id']))
        # 没有在途委托的单笔回报，委托与全额成交共用一个事件，避免中断后只占款。
        elif kind == 'order' or (kind == 'fill' and e['order'] == e['id']):
            if disputes or e['side'] not in ('buy', 'sell'):
                raise ValueError('待核差异或方向无效')
            qty = _integer(e['qty'], 1)
            fee_balance[e['id']] = _integer(e['fee'])
            orders[e['id']] = dict(code=e['code'], side=e['side'], price=_integer(e['price'], 1),
                                   fee_left=fee_balance[e['id']], remaining=qty, filled=0, status='已报')
        if kind in ('fill', 'cancel', 'reject'):
            o = orders[e['order']]
            if not o['remaining'] or (kind == 'reject' and o['filled']):
                raise ValueError('委托状态不符')
            if kind != 'fill':
                o.update(remaining=0, status='已撤' if kind == 'cancel' else '拒绝')
            else:
                n, fee = _integer(e['qty'], 1), _integer(e['fee'])
                buy = o['side'] == 'buy'
                value = _value(n, e['price'])
                if (not e['deal'] or _key(e)[1] != day or _key(e) in fills or n > o['remaining'] or
                        (e['price'] > o['price'] if buy else e['price'] < o['price'])):
                    raise ValueError('成交编号、余量或限价不符')
                fills[_key(e)] = dict(id=e['id'], order=e['order'], fee=fee, qty=n)
                fees += fee
                cash += (-value if buy else value) - fee
                # 保留超出预估的实付差额，后续修正费用时只冻结尚未支付的部分。
                fee_balance[e['order']] -= fee
                o.update(remaining=o['remaining']-n, filled=o['filled']+n, fee_left=max(0, fee_balance[e['order']]))
                o['status'] = '部分成交' if o['remaining'] else '全部成交'
                if buy:
                    lots.append(dict(code=o['code'], qty=n, cost=value+fee, day=day, available=False, id=e['id']))
                else:
                    for lot in lots:
                        if lot['code'] == o['code'] and (lot['day'] < day or lot['available']) and lot['qty']:
                            take = min(n, lot['qty'])
                            lot['cost'] -= lot['cost'] * take // lot['qty']
                            lot['qty'] -= take
                            n -= take
                    if n:
                        raise ValueError('不可卖出当日买入数量')
        elif kind == 'fee':
            fill = fills['fill', e['day'], e['deal']]
            delta = _integer(e['fee']) - fill['fee']
            fill['fee'] += delta
            order = orders[fill['order']]
            fee_balance[fill['order']] -= delta
            order['fee_left'] = max(0, fee_balance[fill['order']])
            cash -= delta
            fees += delta
            for lot in lots:
                if lot['id'] == fill['id']:
                    lot['cost'] += round(Fraction(delta * lot['qty'], fill['qty']))
        elif kind == 'dividend':
            cash += _integer(e['amount'])
            if e.get('bonus'):
                lots.append(dict(code=e['code'], qty=_integer(e['bonus'], 1), cost=0, day=day,
                                 available=e['available'] is True, id=e['id']))
        elif kind == 'dispute':
            disputes[e['id']] = [e['code']]
        elif kind == 'reconcile':
            b = balances()
            wrong = [c for c in e['positions'].keys() | b['positions'].keys()
                     if e['positions'].get(c, 0) != b['positions'].get(c, 0)]
            if e['cash'] != cash or wrong:
                disputes[e['id']] = wrong or list(b['positions'])
            else:
                for ref in e.get('resolves', []):
                    del disputes[ref]
                if not disputes:
                    reconciled = len(ids)
        elif kind not in ('open', 'order', 'flow', 'mark'):
            raise ValueError('仅支持已确认账务事件')

        b = balances()
        if kind in ('open', 'flow', 'mark'):
            prices = e.get('prices', {})
            missing = sorted(b['positions'].keys() - prices.keys())
            point = dict(at=e['at'], kind=kind, observation=e.get('observation', '盘中'), missing=missing,
                         equity=None, nav=None, drawdown=None, risk='待核')
            if missing or disputes:
                if kind != 'mark':
                    raise ValueError('出入金或开账需要可靠估值')
            else:
                equity = cash + sum(_value(q, prices[c]) for c, q in b['positions'].items())
                if kind == 'open':
                    invested = _integer(equity, 1)
                    units = Fraction(invested, 100)
                nav = Fraction(equity, 100) / units
                if kind == 'flow':
                    amount = e['amount']
                    if type(amount) is not int or not amount or equity+amount <= 0:
                        raise ValueError('样例出入金金额无效')
                    units *= Fraction(equity+amount, equity)
                    invested += amount
                    cash += amount
                    equity += amount
                    b = balances()
                peak = max(peak, nav)
                dd = 1-nav/peak
                worst = max(worst, dd)
                point.update(equity=equity, profit=equity-invested, units=str(units), nav=float(nav),
                             gain=float(nav-1), peak=float(peak), drawdown=float(dd), maximum=float(worst),
                             room=equity - ceil(peak * units * 90),
                             risk='停止新增' if dd >= Fraction(1, 10) else '样例未触及')
            curve.append(point)
        history.append(dict(id=e['id'], kind=kind, **b))
    if not history:
        raise ValueError('未开账')
    return dict(account=account, version=len(events), **b, orders=orders, lots=[x for x in lots if x['qty']],
                disputes=disputes, curve=curve, history=history, reconciled_version=reconciled,
                reconciliation='已核对' if reconciled and all(x['kind'] == 'mark' for x in events[reconciled:]) else '待对账',
                risk=curve[-1]['risk'] if kind in ('open', 'flow', 'mark') else '待重估')


def load(root, account):
    if not re.fullmatch(r'sample-[a-z0-9-]+', account):
        raise ValueError('仅支持样例账户')
    events = []
    previous = None
    for i, path in enumerate(sorted((Path(root)/account).glob('*.json')), 1):
        raw = path.read_bytes()
        entry = json.loads(raw)
        if path.stem != f'{i:08d}' or entry['previous'] != previous or entry['event']['account'] != account:
            raise ValueError('账本缺页或摘要不符')
        events.append(entry['event'])
        previous = hashlib.sha256(raw).hexdigest()
    return events, previous


def confirm(root, account, event):
    """两个客户端争用同一版号时仅一方可建链，另一端重读后按业务编号去重。"""
    if event.get('confirmed') is not True or event['account'] != account or event.get('source') not in ('manual', 'statement'):
        raise ValueError('只允许本样例账户已确认的手工或交割事件')
    while True:
        events, previous = load(root, account)
        for old in events:
            if old == event:
                return '重复'
            if _key(old) == _key(event) and event['kind'] == 'fill':
                if preview(events, [event])[0]['status'] == '重复':
                    return '重复'
                event = dict(event, kind='dispute', code=next(o['code'] for o in events if o['id'] == old['order']),
                             id='dispute-'+event['id'], original=old['id'])
                break
        if event in events:
            return '重复'
        state = replay(account, events+[event])
        folder = Path(root)/account
        folder.mkdir(parents=True, exist_ok=True)
        raw = json.dumps(dict(previous=previous, event=event), sort_keys=True, allow_nan=False).encode()
        with NamedTemporaryFile(dir=folder, delete=False) as tmp:
            tmp.write(raw)
        try:
            os.link(tmp.name, folder/f'{len(events)+1:08d}.json')
            return '待对账' if event['id'] in state['disputes'] else '已确认'
        except FileExistsError:
            continue
        finally:
            os.unlink(tmp.name)
