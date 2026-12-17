"""逐日、逐单重放。资金用分，股价用分，ETF 报价用厘。与原账户没有写入通道。"""
from datetime import date

from . import board, decision_auto, decision_sim, exchange_calendar, paper


FUNDS = {'sh510300': '宽基', 'sh510880': '红利', 'sh518880': '黄金'}


def product(day, code, name):
    stamp = date.fromisoformat(day)
    if stamp.year not in (2025, 2026) or exchange_calendar.is_session(stamp) is not True:
        raise ValueError('日期不在已核规则或非交易日')
    if code in FUNDS:
        return FUNDS[code], 10, code == 'sh518880'
    if board.is_main(code) and name and board.tradable_name(name):
        return '主板', 1, False
    raise ValueError('产品或当日资格待核')


def _fee(amount, sell, kind):
    if kind == '主板':
        return decision_auto.fees(amount, sell)
    # ETF 采用与股票相同的佣金假设，不计印花税和股票过户费。
    return max(500, (amount + 2000)//4000)


def replay(sessions, *, capital=decision_auto.CAPITAL, ideal=False, slip=0):
    """按输入顺序撮合当日有效单，余单收盘撤销。depth 是同证券整场共享的可用股数。"""
    if type(capital) is not int or capital < 0 or type(slip) is not int or slip < 0:
        raise ValueError('起始金额和滑点须为非负整数')
    cash, positions, marks, ledger, curve = capital, {}, {}, [], []
    last = None
    for session in sessions:
        day, quotes = session['day'], session['quotes']
        stamp = date.fromisoformat(day)
        if (stamp.year not in (2025, 2026) or not exchange_calendar.is_session(stamp) or
                last and exchange_calendar.next_session(last) != stamp):
            raise ValueError('回放日期不连续或规则待核')
        last = stamp
        available = positions.copy()
        depth = {code: q.get('depth') for code, q in quotes.items()}
        for code, event in session.get('actions', {}).items():
            if code not in positions:
                continue
            qty = positions[code]
            dividend = event.get('net_per_share', 0)
            n, d = event.get('split', (1, 1))
            if (any(type(v) is not int for v in (dividend, n, d)) or dividend < 0 or min(n, d) < 1
                    or qty*n % d or event.get('eligible') != qty):
                raise ValueError('权益登记数量、净分红或折算尾差待核')
            cash += qty * dividend
            positions[code] = available[code] = qty*n//d
            ledger.append(dict(day=day, code=code, action='权益到账', before=qty, position=positions[code],
                               available=available[code], cash=cash, dividend=qty*dividend, fee=0))
        for index, order in enumerate(session['orders'], 1):
            code, qty, side = order['code'], order['qty'], order['action']
            if type(qty) is not int or qty <= 0 or side not in ('建仓', '加仓', '减仓', '清仓'):
                raise ValueError('指令数量或方向错误')
            sell = side in ('减仓', '清仓')
            q = quotes.get(code, {})
            kind, scale, today = product(day, code, q.get('name', order.get('name')))
            old = positions.get(code, 0)
            free = available.get(code, 0)
            room = depth.get(code)
            reason, fill, price, gross, fee = '', 0, None, 0, 0
            if not q:
                reason = '缺行情'
            elif q.get('halted'):
                reason = '停牌'
            elif not all(type(q.get(k)) is int and q[k] > 0 for k in ('op', 'prev', 'close')):
                reason = '报价待核'
            elif not q.get('standard', False):
                reason = '非普通涨跌幅或资格待核'
            elif qty % 100 and not (sell and qty == free):
                reason = '非整手且非一次卖清余股'
            elif order.get('close', q['prev']) != q['prev']:
                reason = '委托基准已变'
            else:
                up, down = (q['prev']*11+5)//10, (q['prev']*9+5)//10
                px = q['op'] + (-slip if sell else slip)
                if not down <= q['op'] <= up or not down <= q['close'] <= up:
                    reason = '超出涨跌幅'
                elif (sell and q['op'] == down) or (not sell and q['op'] == up):
                    reason = '开盘跌停' if sell else '开盘涨停'
                elif not max(down, order.get('low', down)) <= px <= min(up, order.get('high', up)):
                    reason = '超出限价'
                elif not ideal and (type(room) is not int or room < 0):
                    reason = '缺盘口，未验证'
                else:
                    fill = min(qty, free if sell else qty, qty if ideal else room)
                    if not (sell and fill == free):
                        fill = fill//100*100
                    if fill < qty:
                        reason = '可卖不足或 T+1' if sell and free <= fill else '共享量不足'
                    budget = min(cash, order.get('budget', cash))
                    while fill:
                        amount = (fill * px + scale//2)//scale
                        cost = _fee(amount, sell, kind)
                        if sell or amount + cost <= budget:
                            price, gross, fee = px, amount, cost
                            break
                        fill -= 100
                        reason = '现金或预算不足'
            delta = -fill if sell else fill
            cash += (gross if sell else -gross) - fee
            if fill and not ideal:
                depth[code] -= fill
            if old + delta:
                positions[code] = old + delta
            else:
                positions.pop(code, None)
            available[code] = free + (delta if sell or today else 0)
            if cash < 0 or not 0 <= available[code] <= old + delta:
                raise ValueError('资金或可卖量不平')
            ledger.append(dict(day=day, index=index, code=code, product=kind, action=side, qty=qty,
                               filled=fill, cancelled=qty-fill, reason=reason, price=price, gross=gross,
                               fee=fee, cash=cash, position=old+delta, available=available[code],
                               remaining=None if ideal else depth.get(code)))
        equity = cash
        for code, qty in positions.items():
            q = quotes.get(code)
            if q and q.get('halted'):
                equity = None
                continue
            if (not q or not q.get('close') or code in marks and marks[code] != q.get('prev')
                    and code not in session.get('actions', {})):
                raise ValueError(f'{day} {code} 持仓缺估值或除权待核')
            scale = 10 if code in FUNDS else 1
            if equity is not None:
                equity += (qty*q['close'] + scale//2)//scale
            marks[code] = q['close']
        marks = {code: marks[code] for code in positions if code in marks}
        curve.append(dict(day=day, cash=cash, positions=positions.copy(), equity=equity))
    return dict(ledger=ledger, curve=curve, fees=sum(r['fee'] for r in ledger),
                unverified=sum(r.get('reason') == '缺盘口，未验证' for r in ledger))


def d1(books):
    """使用已核过的原封存委托。没有开盘深度时仅列假设和待核，不能拿日成交量替代。"""
    sessions, held = [], set()
    for day, book in books.items():
        path = decision_sim._root()/'plans'/f'{day}.json'
        orders = [r for r in paper._read(path)['rows'] if r['qty']] if book['planned'] else []
        held.update(r['code'] for r in orders)
        market = decision_sim._market(day)
        quotes = {c: dict(market[c], standard=True) for c in held if c in market}
        sessions.append(dict(day=day, quotes=quotes, orders=orders))
    base = replay(sessions, ideal=True)
    actual = [(r['code'], r['qty'] if r.get('price') else 0, r.get('price'), r['fee'])
              for b in books.values() for r in b['trades']]
    if [(r['code'], r['filled'], r['price'], r['fee']) for r in base['ledger']] != actual:
        raise ValueError('独立回放与原成交或费用不符')
    for row in base['curve']:
        record = books[row['day']]
        positions = {c:p['qty'] for c,p in record['account']['positions'].items()}
        if (row['equity'], row['cash'], row['positions']) != (record['equity'], record['account']['cash'], positions):
            raise ValueError('独立回放与原资金或库存不符')
    # 固定压力情景，非实测盘口。开盘单只共享一手，逆向一档。
    for session in sessions:
        for q in session['quotes'].values():
            q['depth'] = 100
    stress = replay(sessions, slip=1)
    return dict(base=base, stress=stress, verified_depth=False,
                difference=stress['curve'][-1]['equity'] - base['curve'][-1]['equity'])
