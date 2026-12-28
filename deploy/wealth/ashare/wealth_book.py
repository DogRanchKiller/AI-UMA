"""个人与样例独立记账。金额、费用用分，单价用厘，数量用股、份或张。仅重放人工确认事件。"""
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
from typing import NamedTuple

from .exchange_calendar import is_session, next_session


class Instrument(NamedTuple):
    market: str
    asset: str
    unit: str
    intraday: bool
    stamp_tax: bool
    lot: int = 100


ETF_TYPE = '国内普通股票型ETF'
STOCK_TYPE = '沪深主板股票'
STOCK = Instrument('', STOCK_TYPE, '股', intraday=False, stamp_tax=True)
# 仅识别本人已发生的账务。二级市场当日回转和卖出印花税分别判断，投资准入另核。
PERSONAL_INSTRUMENTS = {
    '510300': Instrument('sh', ETF_TYPE, '份', intraday=False, stamp_tax=False),
    '510880': Instrument('sh', ETF_TYPE, '份', intraday=False, stamp_tax=False),
    '159915': Instrument('sz', ETF_TYPE, '份', intraday=False, stamp_tax=False),
    '518880': Instrument('sh', '黄金ETF', '份', intraday=True, stamp_tax=False),
    '513100': Instrument('sh', '跨境ETF', '份', intraday=True, stamp_tax=False),
    '511010': Instrument('sh', '债券ETF', '份', intraday=True, stamp_tax=False),
    '123001': Instrument('sz', '可转债', '张', intraday=True, stamp_tax=False, lot=10),
}


def instrument(code):
    item = PERSONAL_INSTRUMENTS.get(code[2:])
    return item if item and item.market == code[:2] else STOCK


def _integer(n, minimum=0):
    if type(n) is not int or n < minimum:
        raise ValueError('数量或金额不符合样例精度')
    return n


def _value(qty, price):
    # 样例按每笔半分进位，真实费用以券商核对结果为准。
    return (qty * _integer(price, 1) + 5) // 10


def _trade_day(e):
    return e.get('trade_day', e.get('trade_at', e['at'])[:10])


def _same_fill(old, row):
    # 补录单上的 at 可能是次日录入时间，trade_day 标明原成交日。
    at = row.get('trade_at', row['at'])
    if row.get('trade_day', at[:10]) == at[:10] and old['at'] != at:
        return False
    return (all(old[k] == row[k] for k in ('qty', 'price', 'fee'))
            and all(not row.get(k) or old.get(k) == row[k] for k in ('code', 'side'))
            and (not row.get('order') or old.get('order') == row['order']
                 or old.get('order') == old.get('id') and row['order'] == row.get('id')))


def matched(events):
    """用原成交时刻、委托身份和最新已核费用建立当日成交索引。"""
    orders = {e['id']: e for e in events if e['kind'] == 'order'}
    deals = {}
    for e in events:
        if e['kind'] == 'fill':
            order = orders.get(e['order'], e)
            deals[_trade_day(e), e['deal']] = dict(e, at=e.get('trade_at', e['at']), code=order['code'], side=order['side'])
        elif e['kind'] == 'fee':
            deals[e['day'], e['deal']]['fee'] = e['fee']
    return deals


def preview(events, rows):
    """交割明细预览。缺成交号只给同日同委托候选，不靠价格和数量自动合并。"""
    deals = matched(events)
    result = []
    for row in rows:
        item = dict(row, kind='fill', confirmed=False)
        if not row.get('deal'):
            matches = [d['deal'] for d in deals.values() if d['at'][:10] == _trade_day(item)
                       and (not row.get('order') or d.get('order') == row['order'])
                       and all(not row.get(k) or d.get(k) == row[k] for k in ('code', 'side'))
                       and (d['qty'], d['price']) == (row['qty'], row['price'])]
            result.append(dict(status='待匹配', candidates=matches, row=item))
            continue
        old = deals.setdefault((_trade_day(item), item['deal']), item)
        status = '待确认' if old is item else '重复' if _same_fill(old, item) else '差异'
        result.append(dict(status=status, row=item, original=None if old is item else old.get('id')))
    return result


def post_fill(events, event, *, original=None, difference=''):
    """流水按入账顺序追加。跨日漏单不回写旧余额，先核对当日持仓与现金。"""
    at = event.get('trade_at', event['at'])
    day = _trade_day(event)
    posted = max(event['at'], events[-1]['at'])
    if not difference and day < posted[:10]:
        difference = '跨日漏记成交，请核对原始回报、现金和持仓'
    if not difference and at < events[0]['at']:
        difference = '成交早于期初余额，请核对是否已计入期初持仓和现金'
    if difference:
        reported = {k: event[k] for k in ('code', 'side', 'order', 'deal', 'qty', 'price', 'fee') if k in event}
        if 'code' not in reported or 'side' not in reported:
            order = next((o for o in events if o['kind']=='order' and o['id']==event['order']), original)
            if not order:
                raise ValueError('未找到原委托')
            reported.setdefault('code', order['code'])
            reported.setdefault('side', order['side'])
        reported['at'] = at
        return dict(event, kind='dispute', at=posted, day=day, reported=reported, difference=difference,
                    original=original['id'] if original else None, code=original['code'] if original else reported['code'])
    if at < posted:
        return dict(event, at=posted, trade_at=at)
    return event


def settled(lot, day, account):
    if lot['available']:
        return account != 'personal' or lot['day'] <= day.isoformat()
    if account != 'personal':
        return lot['day'] < day.isoformat()
    if lot.get('unlisted'):
        return False
    opened = datetime.fromisoformat(lot['day']).date()
    if opened >= day:
        return False
    following = next_session(opened)
    return following is not None and following <= day


def replay(account, events):
    """按确认顺序重算，保留历史估值和纠正时点。样例委托当日有效，跨日前需先确认余单状态。"""
    if account != 'personal' and not re.fullmatch(r'sample-[a-z0-9-]+', account):
        raise ValueError('账户范围不符')
    cash = fees = invested = 0
    units = Fraction(0)
    peak = Fraction(1)
    worst = Fraction(0)
    lots, curve, history = [], [], []
    orders, fills, disputes = {}, {}, {}
    fee_balance, order_times, intraday_times = {}, {}, {}
    ids = set()
    last = None
    reconciled = None
    paused = False
    reserves = {}

    def balances():
        positions, free = Counter(), Counter()
        for lot in lots:
            positions[lot['code']] += lot['qty']
            if settled(lot, stamp.date(), account):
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
            order_times[e['id']] = stamp
            orders[e['id']] = dict(code=e['code'], side=e['side'], price=_integer(e['price'], 1),
                                   fee_left=fee_balance[e['id']], remaining=qty, filled=0, status='已报')
        if kind in ('fill', 'cancel', 'reject'):
            if e['order'] not in orders:
                raise ValueError('未找到原委托')
            o = orders[e['order']]
            if not o['remaining'] or (kind == 'reject' and o['filled']):
                raise ValueError('委托状态不符')
            if kind != 'fill':
                o.update(remaining=0, status='已撤' if kind == 'cancel' else '拒绝')
            else:
                n, fee = _integer(e['qty'], 1), _integer(e['fee'])
                if any(k in e and e[k] != o[k] for k in ('code', 'side')):
                    raise ValueError('成交代码或方向与委托不符')
                traded = stamp
                if 'trade_at' in e:
                    traded = datetime.fromisoformat(e['trade_at'])
                    if (traded.tzinfo is not None or traded.date() != stamp.date() or traded > stamp
                            or e['order'] != e['id'] and traded < order_times[e['order']]):
                        raise ValueError('请核对原成交时间')
                buy = o['side'] == 'buy'
                value = _value(n, e['price'])
                if (not e['deal'] or _trade_day(e) != day or (day, e['deal']) in fills or n > o['remaining'] or
                        (e['price'] > o['price'] if buy else e['price'] < o['price'])):
                    raise ValueError('成交编号、余量或限价不符')
                fills[day, e['deal']] = dict(id=e['id'], order=e['order'], fee=fee, qty=n, value=value)
                fees += fee
                cash += (-value if buy else value) - fee
                # 保留超出预估的实付差额，后续修正费用时只冻结尚未支付的部分。
                fee_balance[e['order']] -= fee
                o.update(remaining=o['remaining']-n, filled=o['filled']+n, fee_left=max(0, fee_balance[e['order']]))
                o['status'] = '部分成交' if o['remaining'] else '全部成交'
                if buy:
                    intraday = account == 'personal' and instrument(o['code']).intraday
                    if intraday:
                        intraday_times[e['id']] = traded
                    lots.append(dict(code=o['code'], qty=n, cost=value+fee, day=day, available=intraday, id=e['id']))
                else:
                    for lot in lots:
                        # 补录按确认顺序入账，不能拿实际卖出以后才成交的买单抵扣。
                        if (lot['code'] == o['code'] and lot['qty'] and settled(lot, traded.date(), account)
                                and intraday_times.get(lot['id'], traded) <= traded):
                            take = min(n, lot['qty'])
                            lot['cost'] -= lot['cost'] * take // lot['qty']
                            lot['qty'] -= take
                            n -= take
                    if n:
                        raise ValueError('成交时可卖量不足，请核对成交时间、可卖日期和冻结量')
        elif kind == 'fee':
            fill = fills[e['day'], e['deal']]
            delta = _integer(e['fee']) - fill['fee']
            fill['fee'] += delta
            order = orders[fill['order']]
            fee_balance[fill['order']] -= delta
            order['fee_left'] = max(0, fee_balance[fill['order']])
            cash -= delta
            fees += delta
            for lot in lots:
                if lot['id'] == fill['id']:
                    # 与卖出留尾差的口径一致，按最终费用重算，避免逐次舍入累积偏差。
                    lot['cost'] = ceil(Fraction((fill['value'] + fill['fee']) * lot['qty'], fill['qty']))
        elif kind in ('pause', 'resume', 'reserve', 'release') and account == 'personal':
            if kind in ('pause', 'resume'):
                paused = kind == 'pause'
            elif kind == 'reserve':
                if not e.get('purpose') or datetime.fromisoformat(e['review_at']) <= stamp:
                    raise ValueError('预留用途或复核时间待核')
                reserves[e['id']] = dict(amount=_integer(e['amount'], 1), purpose=e['purpose'], review_at=e['review_at'])
            else:
                del reserves[e['reserve']]
        elif kind == 'dividend':
            cash += _integer(e['amount'])
            if e.get('bonus'):
                lots.append(dict(code=e['code'], qty=_integer(e['bonus'], 1), cost=0, day=day,
                                 available=e['available'] is True, id=e['id']))
                # 送股上市日不能从到账日推算。仅在重放批次标记，原始事件不变。
                if account == 'personal' and not e['available']:
                    lots[-1]['unlisted'] = True
        elif kind == 'dispute':
            disputes[e['id']] = [e['code']]
            other = e.get('reported', {}).get('code')
            if other and other != e['code']:
                disputes[e['id']].append(other)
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
                if account == 'personal':
                    point['risk'] = '达到回撤管理目标，核对风险来源和减险顺序' if dd >= Fraction(1, 10) else '目标以内'
            curve.append(point)
        history.append(dict(id=e['id'], kind=kind, **b))
    if not history:
        raise ValueError('未开账')
    if account == 'personal':
        b.update(paused=paused, reserves=reserves, earmarked=sum(r['amount'] for r in reserves.values()))
    return dict(account=account, version=len(events), **b, orders=orders, lots=[x for x in lots if x['qty']],
                disputes=disputes, curve=curve, history=history, reconciled_version=reconciled,
                reconciliation='已核对' if reconciled and all(x['kind'] == 'mark' for x in events[reconciled:]) else '待对账',
                risk=curve[-1]['risk'] if kind in ('open', 'flow', 'mark') else '待重估')


def _personal_cipher():
    # 独立于登录口令、程序目录及冷备。恢复时由运行账号单独提供，缺失时禁止自动换钥。
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    path = Path.home()/'.config/uma-private/personal.key'
    try:
        with path.open('rb') as stream:
            info = os.fstat(stream.fileno())
            if os.name == 'posix' and (info.st_uid != os.getuid() or info.st_mode & 0o077):
                raise ValueError('个人账本密钥权限不符')
            key = stream.read(33)
    except OSError:
        raise ValueError('个人账本缺独立密钥') from None
    if len(key) != 32:
        raise ValueError('个人账本密钥长度不符')
    return AESGCM(key)


def seal_private(value, purpose):
    nonce = os.urandom(12)
    raw = json.dumps(value, sort_keys=True, allow_nan=False).encode()
    body = _personal_cipher().encrypt(nonce, raw, purpose.encode())
    return dict(private_v1=(nonce + body).hex())


def open_private(envelope, purpose):
    from cryptography.exceptions import InvalidTag
    cipher = _personal_cipher()
    try:
        if set(envelope) != {'private_v1'}:
            raise ValueError
        raw = bytes.fromhex(envelope['private_v1'])
        return json.loads(cipher.decrypt(raw[:12], raw[12:], purpose.encode()))
    except (InvalidTag, ValueError, TypeError):
        raise ValueError('个人资料密钥或密文不符') from None


def load(root, account):
    if account != 'personal' and not re.fullmatch(r'sample-[a-z0-9-]+', account):
        raise ValueError('账户范围不符')
    events = []
    previous = None
    for i, path in enumerate(sorted((Path(root)/account).glob('*.json')), 1):
        raw = path.read_bytes()
        entry = json.loads(raw)
        if account == 'personal' and ('private_v1' in entry or (Path(root).parent/'formal_enabled').is_file()):
            entry = open_private(entry, 'personal/'+path.name)
        if path.stem != f'{i:08d}' or entry['previous'] != previous or entry['event']['account'] != account:
            raise ValueError('账本缺页或摘要不符')
        events.append(entry['event'])
        previous = hashlib.sha256(raw).hexdigest()
    return events, previous


def confirm(root, account, event):
    """两个客户端争用同一版号时仅一方可建链，另一端重读后按业务编号去重。"""
    if event.get('confirmed') is not True or event['account'] != account or event.get('source') not in ('manual', 'statement'):
        raise ValueError('只允许本样例账户已确认的手工或交割事件')
    incoming = event
    while True:
        event = incoming
        events, previous = load(root, account)
        if event in events:
            return '重复'
        if events and event['kind'] == 'fill':
            old = matched(events).get((_trade_day(event), event['deal']))
            if old and _same_fill(old, event):
                return '重复'
            posted = post_fill(events, event, original=old, difference='成交信息不符，请核实原始回报' if old else '')
            if posted['kind'] == 'dispute':
                posted['id'] = 'dispute-'+event['id']
                if any(d['id']==posted['id'] and d.get('reported')==posted['reported'] for d in events):
                    return '重复'
            event = posted
        state = replay(account, events+[event])
        folder = Path(root)/account
        folder.mkdir(parents=True, exist_ok=True)
        name = f'{len(events)+1:08d}.json'
        entry = dict(previous=previous, event=event)
        if account == 'personal' and ((Path(root).parent/'formal_enabled').is_file() or
                                      events and 'private_v1' in json.loads((folder/'00000001.json').read_bytes())):
            if not all((Path(root).parent/f'{flag}_enabled').is_file() for flag in ('formal', 'independent', 'personal_book')):
                raise ValueError('个人账本未启用')
            entry = seal_private(entry, 'personal/'+name)
        raw = json.dumps(entry, sort_keys=True, allow_nan=False).encode()
        with NamedTemporaryFile(dir=folder, delete=False) as tmp:
            tmp.write(raw)
        try:
            os.link(tmp.name, folder/name)
            return '待对账' if event['id'] in state['disputes'] else '已确认'
        except FileExistsError:
            continue
        finally:
            os.unlink(tmp.name)
