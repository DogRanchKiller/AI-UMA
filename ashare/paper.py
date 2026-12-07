"""隔夜模拟账户：封存资料、锁单及按交易日重算。"""
import csv
import hashlib
import inspect
import io
import json
import os
import random
import shutil
import tempfile
from bisect import bisect_right
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from . import backup, bars, board, daily, net, paths, web

FEES = dict(commission=0.00025, min_commission=5.0, stamp_sell=0.0005, transfer=0.00001)


def _now():
    return datetime.now(timezone(timedelta(hours=8)))


def _read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def _write(path, value, *, exclusive=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
    try:
        tmp.write_text(value if isinstance(value, str) else json.dumps(value, ensure_ascii=False,
                       indent=2, allow_nan=False), encoding='utf-8')
        if exclusive:
            os.link(tmp, path)  # 已收单时失败；并发交单也不能覆盖。
        else:
            tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _rows(path):
    with path.open(encoding='utf-8-sig', newline='') as f:
        return list(csv.DictReader(f))


def _csv(path, rows, fields):
    buf = io.StringIO(newline='')
    writer = csv.DictWriter(buf, fields, lineterminator='\n')
    writer.writeheader()
    writer.writerows(rows)
    _write(path, buf.getvalue())


def _d(value):
    return Decimal(str(value))


def _money(value):
    return _d(value).quantize(Decimal('.01'), ROUND_HALF_UP)


def _fee(amount, fees, sell=False):
    amount = _d(amount)
    return (_money(max(_d(fees['min_commission']), amount * _d(fees['commission'])))
            + _money(amount * _d(fees['transfer']))
            + (_money(amount * _d(fees['stamp_sell'])) if sell else 0))


def _risk(price, stop, shares, fees):
    return (price - stop) * shares + _fee(price * shares, fees) + _fee(stop * shares, fees, True)


def _price_key(leg):
    return 'max_price' if leg['mode'] == 'open' else 'limit_price'


def _buy(leg, bar):
    if not bar:
        return None, '没有行情，待核'
    op, low = _money(bar['open']), _money(bar['low'])
    lu = _money(board.limit_up(bar['preclose']))
    price = _money(leg[_price_key(leg)])
    if leg['mode'] == 'open':
        if op >= lu:
            return None, '开盘涨停'
        return (op, '') if op <= price else (None, '高于最高买价')
    if low >= lu:
        return None, '一字涨停'
    if op <= price:
        return op, ''
    if low <= _money(price * Decimal('.997')):
        return price, ''
    return None, '未穿价'


def _sell(pos, bar, sell):
    op, high, low, close = (_money(bar[k]) for k in ('open', 'high', 'low', 'close'))
    ld, stop = _money(board.limit_down(bar['preclose'])), pos['stop']
    limit = _money(sell['limit_price']) if sell.get('mode') == 'limit' else None
    if pos['pending_sell'] or sell.get('mode') == 'open' or op <= stop or (limit and op >= limit):
        if op > ld:
            reason = pos['pending_sell'] or ('开盘止损' if op <= stop else '卖单')
            return op, reason
        if high > ld:
            return ld, '跌停打开'
        pos['pending_sell'] = pos['pending_sell'] or ('开盘止损' if op <= stop else '卖单')
    elif low <= stop and stop > ld:
        return stop, '止损'
    elif low <= stop and low <= ld:
        return ld, '跌停打开'
    elif limit and high >= _money(limit * Decimal('1.003')):
        return limit, '卖单'
    pos['held_days'] += 1
    if pos['held_days'] >= pos['max_days']:
        if close > ld:
            return close, '到期'
        pos['pending_sell'] = pos['pending_sell'] or '到期'
    return None, None


def _shadow_buys(order, positions, cash, equity, fees):
    reserved = set(positions)
    state = order['state']
    closes = state['signal_close']
    buys = []
    for i, leg in enumerate(order['buys']):
        candidates = sorted(closes.keys() - reserved)
        if len(reserved) >= 2 or not candidates:
            break
        rng = random.Random(f"{order['seed']}|{order['signal_day']}|{i}|{order['shadow']}")
        code = rng.choice(candidates)
        key = _price_key(leg)
        original = _d(leg[key])
        price = _money(_d(closes[code]) * original / _d(closes[leg['code']]))
        stop = _money(price * _d(leg['stop']) / original)
        budget = original * leg['shares'] * equity / _d(state['equity'])
        shares = int(min(budget, cash) / price / 100) * 100
        while shares and price * shares + _fee(price * shares, fees) > cash:
            shares -= 100
        if shares:
            buys.append(dict(leg, code=code, name=order['names'].get(code, ''), shares=shares,
                             stop=float(stop), **{key: float(price)}))
            reserved.add(code)
            cash -= price * shares + _fee(price * shares, fees)
    return buys


def simulate(legs_by_day, bars_lookup, market_days, capital, fees, *, mechanical=False):
    """legs_by_day 以目标日索引，bars_lookup 以 (日期, 代码) 索引；均不修改。"""
    positions, trades, history = {}, [], []
    cash = equity = _money(capital)
    for day in market_days:
        order = legs_by_day.get(day, {})
        buys = order.get('buys', [])
        if 'shadow' in order:
            buys = _shadow_buys(order, positions, cash, equity, fees)
        overnight = set(positions)
        available = cash
        sells = {} if mechanical else {s['code']: s for s in order.get('sells', [])}
        stops = {} if mechanical else {s['code']: s['stop'] for s in order.get('stops', [])}
        for code, pos in list(positions.items()):
            if code in stops:
                pos['stop'] = _money(stops[code])
            bar = bars_lookup.get((day, code))
            if not bar:
                pos['flags'].append(f'{day} 没有行情，待核')
                continue
            adj = _d(bar['adj'])
            if adj != pos['adj']:
                pos['shares'] *= adj / pos['adj']
                pos['stop'] = _money(pos['stop'] * pos['adj'] / adj)
                pos['adj'] = adj
                pos['flags'].append(f'{day} 复权因子变了，按复权折算，待核')
            pos['last_close'] = _money(bar['close'])
            price, reason = _sell(pos, bar, sells.get(code, {}))
            if price is not None:
                amount = _money(price * pos['shares'])
                fee = _fee(amount, fees, True)
                cash += amount - fee
                pos['trade'].update(sell_day=day, sell_price=float(price), sell_fee=float(fee),
                                    sell_reason=reason, pnl=float(amount - fee - pos['cost']))
                del positions[code]
        for i, leg in enumerate(buys):
            code, shares = leg['code'], leg['shares']
            bar = bars_lookup.get((day, code))
            price, reason = _buy(leg, bar)
            worst, stop = _money(leg[_price_key(leg)]), _money(leg['stop'])
            cost = price * shares + _fee(price * shares, fees) if price is not None else None
            if len(overnight) >= 2 or code in overnight:
                price, reason = None, '持仓名额不足或已持有'
            elif cost is not None and cost > available:
                price, reason = None, '现金不足'
            flags = [] if bar else [f'{day} {code} 没有行情，待核']
            trade = dict(leg_id=f"{order['signal_day']}:{i}", code=code, name=leg.get('name', ''),
                         signal_day=order['signal_day'], target_day=day, shares=shares, flags=flags,
                         status='买到' if price is not None else '没买到：' + reason,
                         planned_risk=float(_risk(worst, stop, shares, fees)), reason=leg['reason'],
                         buy_price=None, buy_fee=None, sell_day=None, sell_price=None, sell_fee=None,
                         sell_reason=None, pnl=None)
            trades.append(trade)
            if price is not None:
                cash -= cost
                available -= cost
                overnight.add(code)
                trade.update(buy_price=float(price), buy_fee=float(cost - price * shares))
                positions[code] = dict(code=code, name=trade['name'], buy_day=day, buy_price=price,
                                       shares=_d(shares), stop=stop, held_days=0, max_days=leg['max_days'],
                                       pending_sell=False, flags=flags, cost=cost, adj=_d(bar['adj']),
                                       last_close=_money(bar['close']), trade=trade)
        equity = cash
        for pos in positions.values():
            amount = _money(pos['shares'] * pos['last_close'])
            equity += amount - _fee(amount, fees, True)
        history.append(dict(day=day, cash=float(cash), equity=float(equity), n_pos=len(positions)))
    public = [{k: float(v) if isinstance(v, Decimal) else v for k, v in pos.items()
               if k not in ('trade', 'adj', 'cost')} for pos in positions.values()]
    for pos in public:
        pos['pending_sell'] = bool(pos['pending_sell'])
    return dict(daily=history, trades=trades, positions=public)


def _verdict(n, end, trades, final, equity):
    k = sum(v >= equity for v in final)
    trips = sum(t['sell_day'] is not None for t in trades)
    if n < end:
        text = f'第 {n} / {end} 个交易日，没到终点，排名会变，不能当结论'
    elif trips < 40:
        text = '样本不足，不下结论'
    else:
        text = '本期在登记的比较里领先随机' if k <= 9 else '本期没有领先随机'
    return dict(n=n, end_n=end, round_trips=trips, k=k, p=(1+k)/(1+len(final)), text=text)


def _fingerprint():
    funcs = (_d, _money, _fee, _risk, _price_key, _buy, _sell, _shadow_buys, simulate,
             _verdict, _timeline, _comparison)
    return hashlib.sha256(''.join(inspect.getsource(f) for f in funcs).encode()).hexdigest()[:16]


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sealed(day, expected=None):
    folder = paths.PAPER / 'inputs' / day
    manifest = folder / 'manifest.json'
    if expected and _digest(manifest) != expected:
        raise ValueError(f'{day} 资料包摘要已变化')
    files = _read(manifest)['files']
    for name in ('picks.csv', 'state.json', '复盘.md', 'themes.csv'):
        if name == 'themes.csv' and name not in files:
            continue
        if _digest(folder / name) != files[name]:
            raise ValueError(f'{day} 封存资料已变化：{name}')
    return _read(folder / 'state.json'), {r['code']: r['name'] for r in _rows(folder / 'picks.csv')}


def _orders():
    return [_read(p) for p in sorted((paths.PAPER / 'orders').glob('????-??-??.json'))]


def _timeline(records, account, frame):
    market = sorted(frame['date'].unique())
    orders, pending, codes = {}, [], set()
    start = records[0]['order']['signal_day'] if records else None
    days = [d for d in market if start and d > start][:account['end_n']]
    for record in records:
        order = record['order']
        day = order['signal_day']
        idx = bisect_right(market, day)
        if idx == len(market):
            pending.append(day)
        elif market[idx] in days:
            state, names = _sealed(day, record['inputs_sha256'])
            buys = [dict(b, name=names[b['code']]) for b in order['buys']]
            orders[market[idx]] = dict(signal_day=day, buys=buys, sells=order['sells'],
                                       stops=order['stops'], names=names, state=state)
            codes.update(names)
    subset = frame[frame['date'].isin(days) & frame['code'].isin(codes)]
    lookup = {(r['date'], r['code']): r for r in subset.to_dict('records')}
    return orders, lookup, days, pending


def pack():
    now = _now()
    day = now.date().isoformat()
    latest = max(paths.DAILY.glob('????-??-??/summary.json'), default=None)
    if not latest or latest.parent.name != day:
        raise daily.Skip('最新复盘不是今天')
    if day < '2026-12-08' or now.hour != 18:
        raise daily.Skip('从 12-08 起，只在 18:00 至 19:00 前封存')
    marker = latest.parent / 'published.txt'
    if not marker.is_file() or marker.read_text(encoding='utf-8').strip() not in ('已发布', '等盘中页'):
        raise daily.Skip('复盘还没发布')
    folder = paths.PAPER / 'inputs' / day
    if folder.exists():
        return folder
    config = paths.PAPER / 'account.json'
    if not config.exists():
        _write(config, dict(id='A1', capital=20000, max_positions=2, risk=.02, end_n=120,
                            n_shadows=200, seed='A1-2026-12-07', fees=FEES,
                            created_at=now.isoformat()), exclusive=True)
    account = _read(config)
    records = _orders()
    cash = equity = account['capital']
    positions = []
    if records:
        frame = bars.load()
        if day not in frame['date'].values:
            raise daily.Skip('缺今天的市场日线，不能封存账户状态')
        orders, lookup, days, _ = _timeline(records, account, frame[frame['date'] <= day])
        if len(days) >= account['end_n']:
            raise daily.Skip('已到终点')
        result = simulate(orders, lookup, days, cash, account['fees'])
        if days:
            cash, equity = (result['daily'][-1][key] for key in ('cash', 'equity'))
        positions = result['positions']
    folder.parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(dir=folder.parent))
    try:
        shutil.copyfile(latest.parent / 'picks.csv', tmp / 'picks.csv')
        shutil.copyfile(paths.REPORTS / f'{day}.md', tmp / '复盘.md')
        theme = paths.DATA / 'themes' / f'{day}.csv'
        if theme.is_file():
            shutil.copyfile(theme, tmp / 'themes.csv')
        # 名单偶尔有没取到收盘价的票（11-27 有一只），不进 signal_close，也就不能买、替身不会抽到
        closes = {r['code']: float(r['close']) for r in _rows(tmp / 'picks.csv') if r['close']}
        rules = {k: account[k] for k in ('capital', 'max_positions', 'risk', 'fees')}
        _write(tmp / 'state.json', dict(cash=cash, equity=equity, positions=positions,
                                        signal_close=closes, rules=dict(rules, deadline='19:00')))
        _write(tmp / 'manifest.json', dict(files={p.name: _digest(p) for p in tmp.iterdir()},
                                           generated=now.isoformat()))
        tmp.rename(folder)
    finally:
        if tmp.exists():
            shutil.rmtree(tmp)
    return folder


def _valid_price(value):
    return (type(value) in (int, float) and _d(value).is_finite() and 0 < value < 1e15
            and _d(value) == _money(value))


def _validate(order, state):
    errors = []
    rules = state['rules']
    positions = {p['code']: p for p in state['positions']}
    costs = Decimal(0)
    groups = {}
    for group in ('buys', 'sells', 'stops'):
        legs = order.get(group)
        if not isinstance(legs, list):
            errors.append(f'{group} 必须是数组')
            legs = []
        groups[group] = set()
        for i, leg in enumerate(legs):
            prefix = f'{group}[{i}] '
            if not isinstance(leg, dict) or not isinstance(leg.get('code'), str):
                errors.append(prefix + '缺代码')
                continue
            code = leg['code']
            if code in groups[group]:
                errors.append(prefix + '代码重复')
            groups[group].add(code)
            pos = positions.get(code, {})
            if group != 'buys' and not pos:
                errors.append(prefix + '不在持仓')
            if group == 'stops':
                if not _valid_price(leg.get('stop')) or leg['stop'] <= pos.get('stop', 0):
                    errors.append(prefix + '新止损价不合法或没有上调')
                continue
            if leg.get('mode') not in ('open', 'limit'):
                errors.append(prefix + '方式必须是 open 或 limit')
                continue
            if group == 'sells' and leg['mode'] == 'open':
                continue
            price = leg.get(_price_key(leg))
            close = state['signal_close'].get(code, pos.get('last_close'))
            if not _valid_price(price) or (close and not board.limit_down(close) <= price <= board.limit_up(close)):
                errors.append(prefix + '委托价不合法或超涨跌停范围')
            if group == 'sells':
                continue
            if code not in state['signal_close'] or pos:
                errors.append(prefix + '不在名单、名单里没有收盘价或已经持有')
            shares, stop = leg.get('shares'), leg.get('stop')
            if type(shares) != int or shares <= 0 or shares % 100:
                errors.append(prefix + '股数不是正整手')
            if type(leg.get('max_days')) != int or not 1 <= leg['max_days'] <= 10:
                errors.append(prefix + '持有天数必须是 1–10')
            if not isinstance(leg.get('reason'), str) or not leg['reason'].strip() or len(leg['reason']) > 200:
                errors.append(prefix + '理由须为 1–200 字')
            if not _valid_price(stop) or (_valid_price(price) and stop >= price):
                errors.append(prefix + '止损价不合法')
            if type(shares) == int and shares > 0 and _valid_price(price):
                amount = _d(price) * shares
                costs += amount + _fee(amount, rules['fees'])
                if _valid_price(stop) and _risk(_d(price), _d(stop), shares, rules['fees']) > _d(state['equity']) * _d(rules['risk']):
                    errors.append(prefix + '计划风险超过 2%')
    if groups['sells'] & groups['stops']:
        errors.append('不能同时卖出和上调止损')
    if order.get('action') not in ('trade', 'none') or (order['action'] == 'none' and any(groups.values())):
        errors.append('action 不合法或 none 有委托')
    if len(positions) + len(groups['buys']) > rules['max_positions']:
        errors.append('超过持仓名额')
    if costs > _d(state['cash']):
        errors.append('现金不足')
    return errors


def order(file, log=print):
    raw = Path(file).read_bytes()
    draft = json.loads(raw.decode('utf-8-sig'))
    now = _now()
    day = now.date().isoformat()
    if not isinstance(draft, dict) or draft.get('signal_day') != day:
        raise ValueError('信号日必须是今天')
    folder = paths.PAPER / 'inputs' / day
    target = paths.PAPER / 'orders' / f'{day}.json'
    errors = []
    if now.hour >= 19:
        errors.append('已过 19:00 截止')
    if target.exists():
        errors.append('已经交单')
    if folder.is_dir():
        state, _ = _sealed(day)
        errors.extend(_validate(draft, state))
    else:
        errors.append('资料包不存在')
    if errors:
        raise ValueError('；'.join(errors))
    manifest_hash, fingerprint = _digest(folder / 'manifest.json'), _fingerprint()
    received = _now()
    if received.date() != now.date() or received.hour >= 19:
        raise ValueError('已过 19:00 截止')
    record = dict(order=draft, received_at=received.isoformat(), order_sha256=hashlib.sha256(raw).hexdigest(),
                  inputs_sha256=manifest_hash, code=fingerprint)
    _write(target, record, exclusive=True)
    receipt = backup.sync_paper(log)
    _write(target.with_suffix('.receipt.json'), dict(receipt, local_time=_now().isoformat()))
    return '单子收下了，已推送' if receipt['pushed'] else '单子收下了，推送失败，GitHub 上没有时间凭证'


def _comparison(orders, lookup, days, account):
    import numpy as np

    args = lookup, days, account['capital'], account['fees']
    agent = simulate(orders, *args)
    mirror = simulate(orders, *args, mechanical=True)
    curves, final = [], []
    for k in range(account['n_shadows']):
        legs = {d: dict(v, seed=account['seed'], shadow=k) for d, v in orders.items()}
        curve = [r['equity'] for r in simulate(legs, *args, mechanical=True)['daily']]
        curves.append(curve)
        final.append(curve[-1] if days else account['capital'])
    bands = np.percentile(curves, [5, 50, 95], axis=0).round(2).tolist() if days else [[], [], []]
    shadow = dict(zip(('p5', 'p50', 'p95'), bands), final=final)
    for result in (agent, mirror):
        history = result.pop('daily')
        result.update(equity=[r['equity'] for r in history], cash=[r['cash'] for r in history])
    return agent, mirror, shadow


def _index_curve(start, days, latest, capital, log):
    path = paths.PAPER / 'hs300.csv'
    cache = {r['day']: float(r['close']) for r in _rows(path)} if path.exists() else {}
    if latest and latest not in cache:
        try:
            response = net.get_json('https://web.ifzq.gtimg.cn/appstock/app/fqkline/get',
                                    {'param': 'sh000300,day,,,320,'})
            quotes = {row[0]: float(row[2]) for row in response['data']['sh000300']['day']}
            if not quotes or any(not _d(price).is_finite() or price <= 0 for price in quotes.values()):
                raise ValueError('无有效收盘价')
            cache.update(quotes)
            _csv(path, [dict(day=d, close=cache[d]) for d in sorted(cache)], ['day', 'close'])
        except Exception as exc:
            log(f'沪深 300 没取到：{exc}')
    if start not in cache:
        return None
    return [float(_money(_d(capital) * _d(cache[d]) / _d(cache[start]))) if d in cache else None for d in days]


def _record_equity(days, equity, now):
    settled = paths.PAPER / 'settled.csv'
    corrections = paths.PAPER / 'corrections.csv'
    rows = _rows(settled) if settled.exists() else []
    changes = _rows(corrections) if corrections.exists() else []
    first = {r['day']: _d(r['equity']) for r in rows}
    previous = dict(first, **{r['day']: _d(r['now']) for r in changes})
    n, m = len(rows), len(changes)
    for day, value in zip(days, equity):
        if day not in first:
            rows.append(dict(day=day, equity=value))
        elif _d(value) != previous[day]:
            changes.append(dict(day=day, first=first[day], now=value, at=now.isoformat()))
    if len(rows) != n:
        _csv(settled, rows, ['day', 'equity'])
    if len(changes) != m:
        _csv(corrections, changes, ['day', 'first', 'now', 'at'])
    return len(changes)


def settle(log=print):
    config = paths.PAPER / 'account.json'
    page = getattr(web, 'paper_page', None)
    if not config.exists():
        # 第一次封存之前也写一页「还没开始」，本机栏目条上的「模拟」不会点开是空链接
        if page:
            _write(paths.REPORTS / '模拟.html', page(None, _now()))
        return
    now = _now()
    account, records, frame = _read(config), _orders(), bars.load()
    orders, lookup, days, pending = _timeline(records, account, frame)
    agent, mirror, shadow = _comparison(orders, lookup, days, account)
    receipts = []
    for record in records:
        order = record['order']
        day = order['signal_day']
        path = paths.PAPER / 'orders' / f'{day}.receipt.json'
        receipt = _read(path) if path.exists() else {}
        receipts.append(dict(signal_day=day, action=order['action'], received_at=record['received_at'],
                             pushed=receipt.get('pushed', False), commit=receipt.get('commit'),
                             n_buys=len(order['buys']), n_sells=len(order['sells']), note=order.get('note', '')))
    submitted = {r['signal_day'] for r in receipts}
    missed = sorted(p.parent.name for p in (paths.PAPER / 'inputs').glob('????-??-??/manifest.json')
                    if p.parent.name not in submitted and p.parent.name + 'T19:00' <= now.isoformat())
    capital = account['capital']
    start = receipts[0]['signal_day'] if receipts else None
    index = _index_curve(start, days, frame.date.max() if not frame.empty else None, capital, log)
    ledger = dict(account=account, last_settled=days[-1] if days else None, pending=pending, days=days,
                  agent=agent, mirror=mirror, shadow=shadow, orders=receipts, missed=missed, hs300=index,
                  flags=list(dict.fromkeys(f for t in agent['trades'] for f in t['flags'])),
                  corrections=_record_equity(days, agent['equity'], now),
                  code_changed=bool(records and records[0]['code'] != _fingerprint()),
                  verdict=_verdict(len(days), account['end_n'], agent['trades'], shadow['final'],
                                   agent['equity'][-1] if days else capital))
    path = paths.PAPER / 'ledger.json'
    previous = _read(path) if path.exists() else {}
    generated = previous.pop('generated', None)
    ledger['generated'] = generated if generated and previous == ledger else now.isoformat()
    _write(path, ledger)
    if page:
        _write(paths.REPORTS / '模拟.html', page(ledger, datetime.fromisoformat(ledger['generated'])))
    return ledger
