"""AI 百万模拟账户。只以明确买卖的成功推送回执记账，金额及价格均为分。"""
from __future__ import annotations

import argparse
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

import requests

from . import daily, decision_auto, exchange_calendar, overseas, paths, sources


CAPITAL = 100_000_000
BJ = timezone(timedelta(hours=8))
REPORT = 'AI百万模拟账户.md'
SELL = ('卖出', '减仓', '清仓')
CODE = re.compile(r'(?:sh60[0135]|sh68[89]|sz00[0-3]|sz30[01]|bj920)[0-9]{3}')


def _save(path, obj):
    daily._write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=2), path)


def _instruction(row):
    mid, code, action = (row.get(k) for k in ('message_id', 'code', 'action'))
    if not isinstance(mid, str) or not mid.strip() or action not in ('买入', '加仓', '减仓', '卖出', '清仓'):
        raise ValueError('需要稳定的提醒编号和明确买卖动作')
    if not isinstance(code, str) or not CODE.fullmatch(code):
        raise ValueError('需要带交易所前缀的 A 股代码')
    order = dict(message_id=mid, code=code, action=action)
    sizes = [k for k in ('qty', 'buy_pct', 'sell_pct', 'target_pct') if row.get(k) is not None]
    if len(sizes) > 1 or (sizes and action == '清仓'):
        raise ValueError('清仓无需数量，其他动作只指定股数或比例之一')
    if sizes:
        k = sizes[0]
        if type(row[k]) is not int or row[k] <= 0:
            raise ValueError('数量和百分比需为正整数')
        if k != 'qty' and (row[k] > 100 or (k != 'target_pct' and (k == 'buy_pct') != (action not in SELL))):
            raise ValueError('比例与方向不符或超过 100%')
        order[k] = row[k]
    elif action != '清仓':
        raise ValueError('推送前须明确股数、比例或目标仓位，全卖请写清仓')
    return order


def _record(folder, row, opened, now):
    if row.get('status') != 'accepted':
        raise ValueError('未确认推送成功')
    if not isinstance(row.get('message_id'), str) or not row['message_id'].strip():
        raise ValueError('缺少提醒编号')
    target = folder / (sha256(row['message_id'].encode()).hexdigest() + '.json')
    old = json.loads(target.read_bytes()) if target.exists() else None
    legacy = old and not any(k in old for k in ('qty', 'buy_pct', 'sell_pct', 'target_pct', 'plan'))
    if legacy and old['action'] != '清仓':
        order = {k: row[k] for k in ('message_id', 'code', 'action')}
        if any(k in row for k in ('qty', 'buy_pct', 'sell_pct', 'target_pct')):
            raise ValueError('旧回执不可改仓位')
    else:
        order = _instruction(row)
    stamp = datetime.fromisoformat(row['finish'])
    if stamp.tzinfo is None or not opened <= stamp <= now:
        raise ValueError('推送时刻须带时区且在开户至当前时间内')
    price = row.get('price_fen')
    if price is not None and (type(price) is not int or price <= 0):
        raise ValueError('推送价须为正整数分，缺价时留空')
    plan_path = folder.parent / 'plans' / target.name
    if paths.unified():
        original = delivery_receipt(row['message_id'])
        if (not plan_path.is_file() or delivery_state(original, row['message_id']) != '已受理'
                or datetime.fromisoformat(original['finish']) != stamp):
            raise ValueError('缺事前定量或首次受理原件不符')
        if price is not None and not row.get('market'):
            raise ValueError('缺首次受理时刻盘口原件')
    if plan_path.exists():
        plan = json.loads(plan_path.read_bytes())
        if (order != plan['order'] or stamp < datetime.fromisoformat(plan['created'])
                or paths.unified() and datetime.fromisoformat(original['time']) < datetime.fromisoformat(plan['created'])
                or row.get('sequence', plan['sequence']) != plan['sequence']):
            raise ValueError('回执与事前指令不符')
        order.update(plan=plan, sequence=plan['sequence'])
    elif 'target_pct' in order:
        raise ValueError('目标仓位需事前核价定量')
    elif 'sequence' in row:
        if type(row['sequence']) is not int or row['sequence'] <= 0:
            raise ValueError('指令顺序须为正整数')
        order['sequence'] = row['sequence']
    elif old and 'sequence' in old:
        order['sequence'] = old['sequence']
    if old:
        first = datetime.fromisoformat(old['finish'])
        if {k: v for k, v in old.items() if k not in ('status', 'finish', 'price_fen', 'market')} != order:
            raise ValueError('同一提醒编号对应不同交易指令')
        # 只允许原时刻补价。重发时的新价格不能替换首发价格。
        if stamp > first or (stamp == first and old['price_fen'] is not None):
            return None
    market = row.get('market')
    if market is not None:
        if paths.unified() and (market.get('source')!='腾讯' or market.get('code')!=order['code']
                                or market.get('price_fen')!=price):
            raise ValueError('受理盘口来源、代码或价格不符')
        quoted = datetime.fromisoformat(market['quote_at'])
        if quoted.tzinfo is None or quoted.replace(microsecond=0) != stamp.replace(microsecond=0) or quoted > stamp:
            raise ValueError('报价不是首次受理时刻')
        if market.get('code', order['code']) != order['code']:
            raise ValueError('报价代码不符')
        if market.get('price_fen', price) != price:
            raise ValueError('盘口与推送价不符')
        for key in ('ask', 'bid', 'ask_qty', 'bid_qty', 'limit_up', 'limit_down'):
            if key in market and (type(market[key]) is not int or market[key] < 0):
                raise ValueError('盘口价格按分、数量按股记录')
        order['market'] = market
    _save(target, dict(**order, status='accepted', finish=stamp.astimezone(BJ).isoformat(), price_fen=price))
    return '首次受理时间更正' if old and stamp < first else ('原时刻补价' if old else '补录受理回执')


def prepare(order, now, prices=None):
    """按发送前已知余额和报价封存。prices 为本次核实的每股价格（分）。"""
    trade = _instruction(order)
    root = paths.DATA / 'ai_million'
    folder = root / 'plans'
    folder.mkdir(exist_ok=True, parents=True)
    path = folder / (sha256(trade['message_id'].encode()).hexdigest() + '.json')
    if path.exists():
        plan = json.loads(path.read_bytes())
        if plan['order'] != trade:
            raise ValueError('同一提醒不得重定量')
        return plan
    if (root / 'receipts' / path.name).exists():
        raise ValueError('编号已用于历史回执')
    book = update(now)
    code, action = trade['code'], trade['action']
    held = book['positions'].get(code, {}).get('qty', 0)
    prices = prices or {}
    price = prices.get(code)
    if any(type(p) is not int or p <= 0 for p in prices.values()):
        raise ValueError('定量报价须为正整数分')
    basis, denominator, budget = '指定股数', None, None
    if 'target_pct' in trade:
        if not price or book['positions'].keys() - prices.keys() or book['pending']:
            raise ValueError('目标仓位需要全部持仓现价和已核余额')
        basis = '总资产'
        denominator = book['cash'] + book['receivable'] + sum(p['qty'] * prices[c] for c, p in book['positions'].items())
        delta = denominator * trade['target_pct'] // 100 - held * price
        if action in SELL:
            qty = -delta // price
        else:
            budget = min(book['cash'], delta)
            qty = _affordable(budget, price, budget // price)
    elif 'buy_pct' in trade:
        if not price or book['pending']:
            raise ValueError('买入预算需要发送前报价和已核余额')
        basis, denominator = '可用现金', book['cash']
        budget = denominator * trade['buy_pct'] // 100
        qty = _affordable(budget, price, budget // price)
    elif 'sell_pct' in trade or action == '清仓':
        if code in book['pending']:
            raise ValueError('可用持仓待核')
        basis, denominator = '该股持仓', held
        qty = held * trade.get('sell_pct', 100) // 100
    else:
        qty = trade['qty']
    if qty <= 0:
        raise ValueError('按当前仓位与预算无法执行该方向')
    sequence = max((json.loads(p.read_bytes())['sequence'] for p in folder.glob('*.json')), default=0) + 1
    plan = dict(order=trade, created=now.isoformat(), sequence=sequence, basis=basis,
                denominator=denominator, held=held, cash=book['cash'], prices=prices, budget=budget,
                planned_qty=qty, reason=order.get('reason'), invalidation=order.get('invalidation'))
    plan.update({k:order[k] for k in ('low','high','until') if k in order})
    _save(path, plan)
    return plan


def quote_at_acceptance(code, stamp):
    """腾讯逐秒时间戳，不用下一秒的价替代受理时刻。盘口手数换算为股。"""
    stamp = stamp.astimezone(BJ)
    rows = [v for c, v in sources.qq_lines([code]) if c == code]
    if len(rows) != 1:
        return None
    v = rows[0]
    if len(v) < 50 or v[2] != code[2:] or v[30] != stamp.strftime('%Y%m%d%H%M%S'):
        return None
    market = dict(code=code, quote_at=stamp.isoformat(timespec='seconds'), source='腾讯', suspended=v[40] == 'S')
    for key, i in [('price_fen', 3), ('bid', 9), ('bid_qty', 10), ('ask', 19), ('ask_qty', 20),
                   ('limit_up', 47), ('limit_down', 48)]:
        if v[i]:
            market[key] = round(float(v[i]) * 100)
    if not market.get('price_fen') or market['suspended'] or float(v[6]) <= 0:
        market['price_fen'] = None
    return market


def delivery_state(receipt, message_id=None, *, digest=None):
    """微信原始回执。提交中断不能推定为拒绝、实收或已读。"""
    if not receipt:
        return '未发送'
    if message_id:
        digest = sha256(message_id.encode()).hexdigest()
    if digest and receipt.get('status')=='accepted' and (paths.unified() or 'message_sha256' in receipt):
        try:
            sent = datetime.fromisoformat(receipt['time'])
            finish = datetime.fromisoformat(receipt['finish'])
        except (KeyError, ValueError, TypeError):
            return '结果未知'
        if (receipt.get('message_sha256')!=digest
                or receipt.get('http')!=200 or type(receipt.get('errcode')) is not int
                or receipt['errcode']!=0 or receipt.get('has_msgid') is not True
                or not sent.tzinfo or not finish.tzinfo or sent>finish):
            return '结果未知'
    return {'authorizing': '发送前受阻', 'blocked': '发送前受阻', 'rejected': '明确拒绝',
            'accepted': '已受理'}.get(receipt.get('status'), '结果未知')


def delivery_receipt(message_id):
    path = paths.DATA / 'ai_million' / 'delivery' / (sha256(message_id.encode()).hexdigest()+'.json')
    return json.loads(path.read_bytes()) if path.is_file() else {}


def deliveries(root):
    """按渠道原件归日；研究中断或定量文件缺失也保留发送事实。"""
    for file in sorted((root/'delivery').glob('*.json')):
        receipt = json.loads(file.read_bytes())
        plan_path = root/'plans'/file.name
        plan = json.loads(plan_path.read_bytes()) if plan_path.is_file() else {}
        stamp = receipt.get('finish') or receipt.get('time') or plan.get('created')
        if not stamp:
            continue
        day = datetime.fromisoformat(stamp).astimezone(BJ).date()
        channel = delivery_state(receipt, digest=file.stem)
        yield day, file, receipt, plan, channel


def push_trade(pre, order, url, allowed, quote_at=quote_at_acceptance, *, prices=None, clock=None):
    """供明确交易提醒调用。quote_at 按首次受理时间取价，缺价返回 None。"""
    root = paths.DATA / 'ai_million'
    if not (root / 'opened.json').is_file():
        raise ValueError('请先建立 AI 百万模拟账户')
    clock = clock or (lambda: datetime.now(BJ))
    plan = prepare(order, clock(), prices)
    trade = plan['order']
    folder = root / 'delivery'
    folder.mkdir(exist_ok=True)
    receipt = folder / (sha256(trade['message_id'].encode()).hexdigest() + '.json')
    if not receipt.exists():
        try:
            text = f"AI模拟{trade['action']}·点开核对条件" if url else f"AI模拟{trade['action']} {trade['code']}"
            pre.deliver_notice(receipt, trade['message_id'], text, url, allowed)
        except (RuntimeError,ValueError,OSError) as exc:
            if not receipt.exists():
                _save(receipt,dict(status='blocked' if isinstance(exc,ValueError) else 'unknown',
                                   finish=clock().isoformat(), error=type(exc).__name__))
            raise
    result = pre.read(receipt)
    if delivery_state(result, trade['message_id']) == '已受理':
        row = dict(**trade, status='accepted', finish=result['finish'])
        saved = root / 'receipts' / receipt.name
        stamp = datetime.fromisoformat(result['finish'])
        if saved.exists():
            old = json.loads(saved.read_bytes())
            if old['price_fen'] is not None and datetime.fromisoformat(old['finish']) <= stamp:
                return update(clock())
        try:
            quote = quote_at(trade['code'], stamp)
        except (requests.RequestException, ValueError, OverflowError) as exc:
            print('首次受理价待核', type(exc).__name__)
            quote = None
        if isinstance(quote, dict):
            row.update(price_fen=quote['price_fen'], market=quote)
        else:
            row['price_fen'] = quote
        return update(clock(), receipt=row)


def _affordable(cash, price, qty):
    low, high = 0, min(qty, cash // price)
    while low < high:
        mid = (low + high + 1) // 2
        amount = mid * price
        if amount + decision_auto.fees(amount) <= cash:
            low = mid
        else:
            high = mid - 1
    return low


def _size(code, cap, sellable):
    """按盘口上限取最大合法股数。卖出可一次带走零股，买入时 sellable 为 None。"""
    if code.startswith(('sh68', 'bj')):
        return cap if cap >= (200 if code.startswith('sh68') else 100) or cap == sellable else 0
    odd = sellable % 100 if sellable else 0
    return cap // 100 * 100 + (odd if cap % 100 >= odd else 0)


def _liquidity(row, qty, sellable, held, *, available=None):
    market = row.get('market', {})
    code, sell = row['code'], row['action'] in SELL
    stamp = datetime.fromisoformat(row['finish']).astimezone(BJ)
    hm = stamp.strftime('%H%M%S')
    side = 'bid' if sell else 'ask'
    price, depth = market.get(side), market.get(side + '_qty')
    limit = market.get('limit_down' if sell else 'limit_up')
    issues, unknown = [], []
    session = exchange_calendar.is_session(stamp.date())
    if session is None:
        unknown.append('日历')
    elif not session or not ('093000' <= hm <= '113000' or '130000' <= hm < '145700'):
        issues.append('非连续竞价')
    if market.get('suspended') or market.get('halted'):
        issues.append('停牌')
    elif market.get('suspended') is not False:
        unknown.append('停牌状态')
    plan = row.get('plan', {})
    if plan.get('until') and stamp >= datetime.fromisoformat(plan['until']):
        issues.append('受理时计划已过期')
    if price and 'low' in plan and 'high' in plan and not plan['low'] <= price <= plan['high']:
        issues.append('对手价超出计划区间')
    if market.get('limit_locked'):
        issues.append('封板待核')
    if limit and (row['price_fen'] <= limit if sell else row['price_fen'] >= limit):
        issues.append('跌停待核' if sell else '涨停待核')
    elif not limit:
        unknown.append('涨跌停价')
    elif price and (price < limit if sell else price > limit):
        issues.append('对手价超出涨跌停范围')
    if price is None or depth is None:
        unknown.append('盘口')
    elif not price or not depth:
        issues.append('对手盘不足')
    # 独立估算该笔在一档对手盘的上限；不改变首次受理价的模拟成绩。
    executable = 0 if issues else None
    if sell and qty > sellable:
        issues.append('T+1 可卖不足')
        if not sellable:
            executable = 0
    if depth and depth < qty:
        issues.append('对手盘不足')
    if executable is None and not unknown:
        cap = min(qty, depth, sellable if sell else qty)
        if not sell and available is not None:
            affordable = _affordable(available, price, cap)
            if affordable < cap:
                issues.append('对手价含费预算不足')
            cap = affordable
        executable = _size(code, cap, sellable if sell else None)
        if executable != cap:
            issues.append('交易单位不符')
    fee = decision_auto.fees(executable * price, sell) if executable else executable
    slip = (price - row['price_fen']) * (-1 if sell else 1) if price else None
    return dict(status='受限' if issues else ('待核' if unknown else '盘口可覆盖'), issues=issues,
                unknown=unknown, sellable=sellable, held=held, depth=depth, price_fen=price,
                executable_qty=executable, executable_fee=fee,
                unfilled=None if executable is None else qty-executable,
                slippage_fen_per_share=slip)


def _execute(book, row, sellable):
    positions = book['positions']
    code, action = row['code'], row['action']
    pos = positions.get(code, {'qty': 0, 'cost': 0})
    held = pos['qty']
    sell = action in SELL
    plan = row.get('plan', {})
    price, qty = row.get('price_fen'), plan.get('planned_qty', row.get('qty'))
    note = ''
    unit = 200 if code.startswith('sh68') else 100
    budget = plan.get('budget')
    if not plan and 'buy_pct' in row:
        budget = book['cash'] * row['buy_pct'] // 100
        qty = budget // price if price else None
    elif not plan and 'sell_pct' in row:
        qty = max(1, held * row['sell_pct'] // 100) if held else 0
    elif qty is None:
        qty = held if action in ('卖出', '清仓') else unit
        if action != '清仓':
            note = '旧回执默认卖出余仓' if action == '卖出' else '旧回执默认一个参考单位'
    trade = dict(planned_qty=qty, qty=0, fee=0, unfilled=qty, budget=budget, cash_before=book['cash'],
                 held_before=held, note=note)
    if sell and not held:
        return dict(trade, reason='无对应模拟持仓')
    if price is None:
        return dict(trade, reason='推送价待核', provisional=True, unfilled=None)
    if sell:
        if qty > held:
            qty, note = held, '按实际持仓卖出'
    else:
        available = book['cash'] if budget is None else min(book['cash'], budget)
        affordable = _affordable(available, price, qty)
        if not affordable:
            return dict(trade, reason='模拟预算不足，未成交')
        if affordable < qty:
            note = '已按含费可用现金缩量'
        qty = affordable
    amount = price * qty
    fee = decision_auto.fees(amount, sell)
    trade.update(qty=qty, price_fen=price, fee=fee, unfilled=trade['planned_qty'] - qty,
                 execution=_liquidity(row, qty, sellable.get(code, 0), held, available=None if sell else available))
    if note:
        trade['note'] = note
    if sell:
        sellable[code] = max(0, sellable.get(code, 0) - qty)
        basis = (pos['cost'] * qty + held // 2) // held
        trade['realized'] = amount - fee - basis
        trade['net_return'] = trade['realized'] / basis if basis else None
        pos['round_pnl'] += trade['realized']
        book['realized'] += trade['realized']
        book['cash'] += amount - fee
        pos['qty'] -= qty
        pos['cost'] -= basis
        if not pos['qty']:
            trade.update(round_pnl=pos['round_pnl'], round_return=pos['round_pnl'] / pos['invested'])
            del positions[code]
    else:
        book['cash'] -= amount + fee
        positions[code] = dict(qty=held + qty, cost=pos['cost'] + amount + fee,
                               invested=pos.get('invested', 0) + amount + fee, round_pnl=pos.get('round_pnl', 0))
    book['fees'] += fee
    return trade


def _marks(day, codes, saved, bases, *, online):
    missing = codes - saved.keys()
    if not missing:
        return saved
    frame = sources.saved_table(paths.day_dir(day) / 'market.csv', require_date=True)
    if frame is not None:
        for r in frame.itertuples():
            if r.code in missing and r.close > 0 and r.volume > 0:
                saved[r.code] = round(r.close * 100)
                if getattr(r, 'preclose', 0) > 0:
                    bases[r.code] = round(r.preclose * 100)
    missing = codes - saved.keys()
    if online and missing:
        try:
            # 通用 snapshot_qq 会过滤主板以外的持仓。按原始行情的日期和时窗核价。
            quotes = sources._qq(sorted(missing), window=('150000', '235959'))
            for r in quotes:
                if r['code'] not in missing or r['trade_date'] != day.strftime('%Y%m%d'):
                    continue
                price = float(r['close'])
                if math.isfinite(price) and price > 0 and float(r['volume']) > 0:
                    saved[r['code']] = round(price * 100)
                    if r.get('preclose') and float(r['preclose']) > 0:
                        bases[r['code']] = round(float(r['preclose']) * 100)
        except (requests.RequestException, ValueError) as exc:
            print('持仓收盘价待核', type(exc).__name__)
    return saved


def _settlement(root, row, opened, now):
    """导入已核收盘及权息凭据，股数和税后派现金额均为本账户应得总数。"""
    day = date.fromisoformat(row['day'])
    code = row['code']
    if (not opened.date() <= day <= now.date() or not exchange_calendar.is_session(day)
            or not CODE.fullmatch(code) or not row.get('source')):
        raise ValueError('需核实股票、交易日和对账来源')
    if row.get('suspended') and 'close' in row:
        raise ValueError('停牌日不可填入成交收盘价')
    for key in ('close', 'ex_price', 'prior_close', 'entitled_qty', 'cash_fen', 'bonus_qty'):
        if key in row and (type(row[key]) is not int or row[key] < (0 if key in ('cash_fen', 'bonus_qty') else 1)):
            raise ValueError('收盘、权息价格按分，送转按股')
    if 'ex_price' in row or 'cash_fen' in row or 'bonus_qty' in row:
        if not {'ex_price', 'prior_close', 'entitled_qty'} <= row.keys():
            raise ValueError('需核对权益股数及除权前后价格')
        if row.get('cash_fen') and date.fromisoformat(row['pay_day']) < day:
            raise ValueError('到账日早于除息日')
    if not row.get('suspended') and 'close' not in row and 'ex_price' not in row:
        raise ValueError('缺少结算内容')
    target = root / 'settlement' / f'{day}-{code}.json'
    target.parent.mkdir(exist_ok=True)
    if target.exists() and json.loads(target.read_bytes()) != row:
        raise ValueError('该日该股已有不同的核对凭据')
    _save(target, row)


def _rights(book, key, records, prices, pending, payments):
    for code, r in records.items():
        if 'ex_price' not in r:
            continue
        pos = book['positions'].get(code)
        if (not pos or pos['qty'] != r['entitled_qty'] or prices.get(code) != r['prior_close']
                or pending):
            pending.add(code)
            book['issues'].append(f'{key} {code} 权益股数或前收待核')
            continue
        pos['qty'] += r.get('bonus_qty', 0)
        cash = r.get('cash_fen', 0)
        pos['round_pnl'] += cash
        book['realized'] += cash
        book['receivable'] += cash
        if cash:
            payments[r['pay_day']] = payments.get(r['pay_day'], 0) + cash
        book['actions'].append(r)


def _performance(book, now):
    index = overseas._domestic_bars(now, book['issues'])
    peak = book['capital']
    peak_day = date.fromisoformat(book['opened'][:10])
    worst, recovered, start = 0, None, None
    base = last = None
    started = False
    for d in book['days']:
        day = date.fromisoformat(d['day'])
        if d['session']:
            op, last = index.get(day, (None, None))
            if not started:
                base, started = op, True
        elif d['session'] is None:
            last = None
        d['benchmark_return'] = last / base - 1 if last and base else None
        equity = d['equity']
        d['drawdown'] = d['invested_ratio'] = None
        if equity is None:
            continue
        if equity >= peak:
            if start is not None and recovered is None:
                recovered = (day - start).days
            peak, peak_day = equity, day
        d['drawdown'] = (peak - equity) / peak
        if equity:
            d['invested_ratio'] = d['market_value'] / equity
        if d['drawdown'] > worst:
            worst, start, recovered = d['drawdown'], peak_day, None
    book.update(max_drawdown=worst, recovery_days=recovered,
                incomplete=bool(book['pending'] or book['uncertain_delivery']) or any(
                    d['equity'] is None or d['pending'] or d['session'] is None for d in book['days']))


def _changes(old, book, now, reason):
    revisions = book['revisions']
    for group, key, fields in [('days', 'day', ('cash', 'equity', 'pnl', 'pending', 'missing')),
                               ('trades', 'message_id', ('finish', 'price_fen', 'qty', 'fee', 'realized', 'reason'))]:
        prior = {r[key]: r for r in old.get(group, [])}
        for row in book[group]:
            before = prior.get(row[key])
            if not before:
                continue
            changes = {}
            for k in fields:
                a, b = before.get(k), row.get(k)
                if a != b:
                    changes[k] = dict(before=a, after=b, delta=b-a if type(a) is type(b) is int else None)
            if changes:
                revisions.append(dict(at=now.isoformat(), reason=reason, group=group, key=row[key], changes=changes))


def update(now, *, init=False, online=False, receipt=None, settlement=None):
    root = paths.DATA / 'ai_million'
    settings = root / 'opened.json'
    if not settings.exists():
        if not init:
            raise ValueError('请先建立 AI 百万模拟账户')
        (root / 'receipts').mkdir(parents=True, exist_ok=True)
        _save(settings, dict(opened=now.isoformat(), capital=CAPITAL))
    config = json.loads(settings.read_bytes())
    opened = datetime.fromisoformat(config['opened']).astimezone(BJ)
    now = now.astimezone(BJ)
    capital = config['capital']
    book = dict(**config, cash=capital, positions={}, realized=0, trades=[], days=[], fees=0,
                receivable=0, actions=[], issues=[], uncertain_delivery=[])
    path = root / 'account.json'
    # 按首次成功时间重放，补到的回执会连同其后的日收益一起重算。
    old = json.loads(path.read_bytes()) if path.exists() else {}
    marks = old.get('marks', {})
    book.update(marks=marks, bases=old.get('bases', {}), revisions=old.get('revisions', []))
    folder = root / 'receipts'
    reason = None
    if receipt is not None:
        reason = _record(folder, receipt, opened, now)
    if settlement is not None:
        _settlement(root, settlement, opened, now)
        reason = '补核收盘或公司行动'
    settlements = {}
    for file in (root / 'settlement').glob('*.json'):
        r = json.loads(file.read_bytes())
        settlements.setdefault(r['day'], {})[r['code']] = r
    uncertain_since = {}
    for day, file, delivery, plan, channel in deliveries(root):
        if day>now.date() or channel not in ('已受理','结果未知'):
            continue
        order = plan.get('order',{})
        matched = order and sha256(order['message_id'].encode()).hexdigest()==file.stem
        if channel=='结果未知' or not matched:
            code = order['code'] if matched else '标的待核'
            uncertain_since[code] = min(day, uncertain_since.get(code,day))
        elif not (folder / file.name).exists():
            reason = _record(folder, dict(**order, status='accepted', finish=delivery['finish']), opened, now)
    book['uncertain_delivery'] = sorted(uncertain_since)
    events = {}
    for file in sorted(folder.glob('*.json')):
        row = json.loads(file.read_bytes())
        stamp = datetime.fromisoformat(row['finish'])
        if opened <= stamp <= now:
            events.setdefault(stamp.date(), []).append(row)
    previous = capital
    day = opened.date()
    prices = {}
    last_known = {}
    pending = set()
    payments = {}
    halted = []
    while day <= now.date():
        key = day.isoformat()
        records = settlements.get(key, {})
        overnight = set(book['positions'])
        sellable = {c: p['qty'] for c, p in book['positions'].items()}
        _rights(book, key, records, last_known, pending, payments)
        paid = payments.pop(key, 0)
        book['cash'] += paid
        book['receivable'] -= paid
        rows = events.get(day, [])
        # 渠道时间保留原精度，同一秒的资金分配只认发送前顺序。
        by_time = {}
        for row in rows:
            second = datetime.fromisoformat(row['finish']).replace(microsecond=0)
            by_time.setdefault(second, []).append(row)
        ambiguous = set()
        ordered = []
        for second, group in sorted(by_time.items()):
            seq = {r.get('sequence') for r in group}
            if len(group)>1 and (None in seq or len(seq) != len(group)):
                ambiguous.update(r['message_id'] for r in group)
            ordered.extend(sorted(group, key=lambda r:r.get('sequence', 0)))
        for row in ordered:
            if pending or row['message_id'] in ambiguous:
                reason_pending = '同一时刻指令顺序待核' if row['message_id'] in ambiguous else '前序交易或余额待核'
                result = dict(reason=reason_pending, provisional=True, qty=0, fee=0, unfilled=None,
                              planned_qty=row.get('plan', {}).get('planned_qty', row.get('qty')))
                pending.add(row['code'])
            else:
                result = _execute(book, row, sellable)
                if result.get('provisional'):
                    pending.add(row['code'])
            result.setdefault('provisional',False)
            result.setdefault('reason',result.get('note') if result['unfilled'] else None)
            result['booking_state'] = ('暂估' if result['provisional'] else '未成交' if not result['qty']
                                       else '部分入账' if result['unfilled'] else '已入账')
            book['trades'].append({**row, **result, 'cash_after': book['cash']})
        session = exchange_calendar.is_session(day)
        if session and day == now.date() and now.hour < 15:
            break
        positions = book['positions']
        if session:
            saved, bases = marks.setdefault(key, {}), book['bases'].setdefault(key, {})
            halted = sorted(c for c, r in records.items() if r.get('suspended'))
            for code, r in records.items():
                if 'close' in r:
                    saved[code] = r['close']
            tracked = {t['code'] for t in book['trades'] if t.get('round_pnl') is not None}
            codes = (positions.keys() | pending | overnight | tracked) - set(halted)
            current = _marks(day, codes, saved, bases, online=online and day == now.date()).copy()
            for c in halted:
                current.pop(c, None)
                if c in prices:
                    current[c] = records[c].get('ex_price', prices[c])
            for c in (overnight & bases.keys()) - set(halted):
                expected = records.get(c, {}).get('ex_price', last_known.get(c))
                if expected and expected != bases[c]:
                    pending.add(c)
                    book['issues'].append(f'{key} {c} 昨收基准变化，除权除息待核')
            # 跨缺档只用旧收盘核昨收基准，不借用它补估值。
            last_known.update(current)
            prices = current
        elif session is None:
            prices, halted = {}, []
        missing = sorted(positions.keys() - prices.keys())
        value = equity = pnl = total = floating = None
        uncertain = sorted(c for c,since in uncertain_since.items() if since<=day)
        if not missing and not pending and not uncertain:
            value = sum(p['qty'] * prices[c] for c, p in positions.items())
            equity = book['cash'] + value + book['receivable']
            total = equity - capital
            floating = value - sum(p['cost'] for p in positions.values())
            if previous is not None:
                pnl = equity - previous
        book['days'].append(dict(day=key, session=session, cash=book['cash'], market_value=value,
                                 equity=equity, realized=book['realized'], floating=floating,
                                 pnl=pnl, daily_return=pnl / previous if pnl is not None and previous else None,
                                 total=total, total_return=total / capital if total is not None else None,
                                 fees=book['fees'], receivable=book['receivable'], suspended=halted,
                                 missing=missing, pending=sorted(pending), uncertain_delivery=uncertain))
        previous = equity
        day += timedelta(days=1)
    book['pending'] = sorted(pending)
    from .investment import attribution, _observed
    samples = []
    if book['trades']:
        for file in (root/'monitor').glob('*.json'):
            if not book['trades'][0]['finish'][:10] <= file.stem <= str(now.date()):
                continue
            try:
                observations = json.loads(file.read_bytes())['samples']
            except (OSError, ValueError, KeyError):
                book['issues'].append(f'{file.stem} 分钟归因档待核')
                continue
            for q in observations:
                times = _observed(q, now)
                if (times and q.get('source')=='腾讯' and q.get('revision') and q['quote_at'][:10]==file.stem
                        and times[0].replace(second=0, microsecond=0)==times[1].replace(second=0, microsecond=0)):
                    samples.append(q)
    book['attribution'] = attribution(book, samples)
    _performance(book, now)
    _changes(old, book, now, reason or '收盘补档')
    _save(path, book)
    daily._write_text(_report(book), paths.REPORTS / REPORT)
    return book


def _money(x):
    return '待核' if x is None else f'{x / 100:,.2f}'


def _pct(x):
    return '待核' if x is None else f'{x:.4%}'


def _report(book):
    lines = ['# AI 百万模拟账户', '',
             f"开户日期 {book['opened'][:10]}　初始资金 **{_money(book['capital'])} 元**　独立模拟，金额单位为元。", '',
             '按首次成功推送时的报价记账，扣除模拟费用。实际成交还受 T+1、涨跌停和滑点影响。', '']
    if book['pending']:
        lines += ['**暂估**　交易价格、权息或所依赖的余额待核。暂只统计已核部分，补核后按原时点重算。' + '、'.join(book['pending']), '']
    if book['uncertain_delivery']:
        lines += ['**渠道或指令待核**　' + '、'.join(book['uncertain_delivery']) + '，相关日结待核。', '']
    lines.extend(f'- {issue}' for issue in book['issues'])
    if book['days']:
        d = book['days'][-1]
        lines += [f"**{d['day']}**　总资产 **{_money(d['equity'])}**　当日盈亏 **{_money(d['pnl'])}**　当日收益率 **{_pct(d['daily_return'])}**", '',
                  f"累计盈亏 {_money(d['total'])}　累计收益率 {_pct(d['total_return'])}　已实现 {_money(d['realized'])}　持仓浮盈亏 {_money(d['floating'])}", '']
        if d['missing']:
            lines += ['缺少收盘报价　' + '、'.join(d['missing']), '']
        recovery = book['recovery_days']
        duration = f'{recovery} 个自然日' if recovery is not None else ('尚未恢复' if book['max_drawdown'] else '无回撤')
        lines += [f"资金投入率 {_pct(d['invested_ratio'])}　累计费用 {_money(d['fees'])}　应收分红 {_money(d['receivable'])}", '',
                  f"{'已核区间暂估' if book['incomplete'] else ''}最大回撤 {_pct(book['max_drawdown'])}　前高至恢复 {duration}　同期沪深 300 {_pct(d['benchmark_return'])}（首个交易日开盘起）", '']
    lines += ['## 每日结算', '', '| 日期 | 状态 | 现金 | 持仓市值 | 总资产 | 当日盈亏 | 当日收益率 | 累计盈亏 | 累计收益率 |',
              '|---|---|---:|---:|---:|---:|---:|---:|---:|']
    for d in reversed(book['days']):
        state = '待核' if d['pnl'] is None or d['session'] is None else ('收盘' if d['session'] else '休市')
        if d['pending']:
            state += '·暂估'
        if d['suspended']:
            state += '·停牌 ' + '、'.join(d['suspended'])
        lines.append(f"| {d['day']} | {state} | {_money(d['cash'])} | {_money(d['market_value'])} | {_money(d['equity'])} | {_money(d['pnl'])} | {_pct(d['daily_return'])} | {_money(d['total'])} | {_pct(d['total_return'])} |")
    lines += ['', '日收益率按前一日总资产计算，首日以初始资金为准。累计收益率按初始资金计算。除息日计应收分红，到账前不可用。', '',
              f"## 当前持仓　可用现金 {_money(book['cash'])} 元", '']
    for code, pos in book['positions'].items():
        lines.append(f"- {code}　{pos['qty']} 股，含费成本 {_money(pos['cost'])} 元")
    if not book['positions']:
        lines.append('空仓。')
    lines += ['', '## 模拟买卖', '']
    if not book['trades']:
        lines.append('尚无买卖推送回执。')
    for t in reversed(book['trades']):
        detail = f"{t['qty']} 股，单价 {_money(t['price_fen'])}，费用 {_money(t['fee'])}" if t['qty'] else t['reason']
        if 'realized' in t:
            detail += f"，已实现净盈亏 {_money(t['realized'])}（{_pct(t['net_return'])}）"
        if 'round_pnl' in t:
            detail += f"，本轮净盈亏 {_money(t['round_pnl'])}（{_pct(t['round_return'])}）"
        if t.get('note'):
            detail += '，' + t['note']
        if t.get('planned_qty') is not None:
            detail += f"，计划 {t['planned_qty']} 股，未执行 {t['unfilled'] if t['unfilled'] is not None else '待核'} 股"
        if 'execution' in t:
            check = t['execution']
            detail += f"。可成交性 {check['status']} {'、'.join(check['issues'] + check['unknown'])}，每股滑点 {_money(check['slippage_fen_per_share'])}"
            if check['executable_qty'] is not None:
                detail += f"，一档最多 {check['executable_qty']} 股，估算费用 {_money(check['executable_fee'])} 元"
        lines.append(f"- {t['finish']}　{t['code']} {t['action']}　{detail}")
    if book['actions']:
        lines += ['', '## 权息对账', '']
        for r in book['actions']:
            lines.append(f"- {r['day']} {r['code']}　应收 {_money(r.get('cash_fen', 0))} 元，送转 {r.get('bonus_qty', 0)} 股，依据 {r['source']}")
    if book['revisions']:
        lines += ['', '## 修订记录', '']
        for r in reversed(book['revisions']):
            text = '，'.join(f"{k} {_money(v['before'])} → {_money(v['after'])}（差额 {_money(v['delta'])}）"
                             for k, v in r['changes'].items() if k in ('cash', 'equity', 'pnl', 'fee', 'realized', 'price_fen'))
            lines.append(f"- {r['at']} {r['key']}　{r['reason']}　{text or '状态更新，详见账本'}")
    return '\n'.join(lines) + '\n'


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('init', 'daily', 'receipt', 'settlement'))
    parser.add_argument('file', nargs='?', type=Path)
    args = parser.parse_args()
    row = None
    if args.mode in ('receipt', 'settlement'):
        if not args.file:
            parser.error('需要成功回执或结算凭据文件')
        row = json.loads(args.file.read_bytes())
    now = datetime.now(BJ)
    result = update(now, init=args.mode == 'init', online=args.mode == 'daily',
                    **({args.mode: row} if row is not None else {}))
    if args.mode == 'daily':
        from . import million_forward
        million_forward.after_close(result, now)
    print(paths.REPORTS / REPORT)
    if result['days']:
        print(json.dumps(result['days'][-1], ensure_ascii=False))
