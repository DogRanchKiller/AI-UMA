"""隔夜模拟账户：封存资料、锁单及按交易日重算。"""
import csv
import hashlib
import inspect
import io
import json
import math
import os
import random
import re
import shutil
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from statistics import NormalDist, median

import pandas as pd

from . import backup, bars, board, daily, net, paths, trend, web

FEES = dict(commission=0.00025, min_commission=5.0, stamp_sell=0.0005, transfer=0.00001)
START = '2026-12-08'
A2_START = '2026-12-14'
_in_account = False
RANKING = dict(n=5, notional=10000, stop_pct=.07, max_days=3,
               buy='目标日开盘价；开盘价 ≥ 目标日涨停价或 > 信号日收盘的涨停价、或没日线，记 0',
               test='newey_west', lag=5, kernel='bartlett', alpha=.05, side='greater', coverage_min=.9)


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
        if op <= stop or sell.get('mode') == 'open':
            pos['pending_sell'] = pos['pending_sell'] or ('开盘止损' if op <= stop else '卖单')
    elif low <= stop:
        if close <= ld:
            pos['pending_sell'] = '止损'
        else:
            return (stop, '止损') if stop > ld else (ld, '跌停打开')
    elif limit and high >= _money(limit * Decimal('1.003')):
        return limit, '卖单'
    pos['held_days'] += 1
    if pos['held_days'] >= pos['max_days']:
        if close > ld:
            return close, '到期'
        pos['pending_sell'] = pos['pending_sell'] or '到期'
    return None, None


def _shadow_buys(order, positions, cash, equity, fees, funnel, attempts):
    reserved = set(positions)
    state = order['state']
    closes = state['signal_close']
    buys = []
    for i, leg in enumerate(order['buys']):
        attempt = dict(leg_id=f"{order['signal_day']}:{i}", sent=1, slot=0, cand=0, filled=0, reason='')
        attempts.append(attempt)
        funnel['sent'] += 1
        if len(reserved) >= 2:
            attempt['reason'] = '没名额'
            continue
        attempt['slot'] = 1
        funnel['slot'] += 1
        candidates = []
        key = _price_key(leg)
        original = _d(leg[key])
        budget = original * leg['shares'] * equity / _d(state['equity'])
        for code in sorted(closes.keys() - reserved):
            close = closes[code]
            price = _money(_d(close) * original / _d(closes[leg['code']]))
            price = max(_money(board.limit_down(close)), min(price, _money(board.limit_up(close))))
            stop = _money(price * _d(leg['stop']) / original)
            if not 0 < stop < price:
                continue
            shares = int((budget / price / 100).to_integral_value(ROUND_HALF_UP)) * 100
            while shares and (price * shares + _fee(price * shares, fees) > cash or
                              _risk(price, stop, shares, fees) > equity * Decimal('.02')):
                shares -= 100
            if shares:
                candidates.append((code, price, stop, shares))
        if not candidates:
            attempt['reason'] = '没候选'
            continue
        attempt['cand'] = 1
        funnel['cand'] += 1
        rng = random.Random(f"{order['seed']}|{order['signal_day']}|{i}|{order['shadow']}")
        code, price, stop, shares = rng.choice(candidates)
        buys.append(dict(leg, attempt=attempt, code=code, name=order['names'].get(code, ''), shares=shares,
                         stop=float(stop), **{key: float(price)}))
        reserved.add(code)
        cash -= price * shares + _fee(price * shares, fees)
    return buys


def simulate(legs_by_day, bars_lookup, market_days, capital, fees, *, mechanical=False, discarded=()):
    """legs_by_day 以目标日索引，bars_lookup 以 (日期, 代码) 索引；均不修改。"""
    positions, trades, history = {}, [], []
    cash = equity = _money(capital)
    funnel = dict(sent=0, slot=0, cand=0, filled=0)
    attempts = []
    for day_i, day in enumerate(market_days):
        order = legs_by_day.get(day, {})
        buys = order.get('buys', [])
        if 'shadow' in order:
            buys = _shadow_buys(order, positions, cash, equity, fees, funnel, attempts)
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
            ratio = pos['last_close'] / _money(bar['preclose'])
            if pos['last_day'] == market_days[day_i-1]:
                if abs(ratio - 1) < Decimal('.0001'):
                    ratio = 1
            elif ratio != 1 and (not math.isfinite(bar['adj']) or any(
                    c == code and pos['last_day'] < d < day for d, c in discarded)):
                ratio = 1
                pos['flags'].append(f'{day} 跨缺口，除权未核')
            if ratio != 1:
                pos['shares'] *= ratio
                pos['stop'] = _money(pos['stop'] / ratio)
                pos['flags'].append(f'{day} 除权，按昨收折算')
            pos['last_day'] = day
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
            if 'shadow' in order:
                attempt = leg['attempt']
                trade['leg_id'] = attempt['leg_id']
                attempt.update(filled=int(price is not None), reason=reason)
                funnel['filled'] += attempt['filled']
            if price is not None:
                cash -= cost
                available -= cost
                overnight.add(code)
                trade.update(buy_price=float(price), buy_fee=float(cost - price * shares))
                positions[code] = dict(code=code, name=trade['name'], buy_day=day, buy_price=price,
                                       shares=_d(shares), stop=stop, held_days=0, max_days=leg['max_days'],
                                       pending_sell=False, flags=flags, cost=cost, last_day=day,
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
    undetermined = any('待核' in f or '未核' in f for t in trades for f in t['flags'])
    return dict(daily=history, trades=trades, positions=public, undetermined=undetermined, funnel=funnel,
                attempts=attempts)


def _verdict(n, account, agent, shadow, blocked_text=''):
    end, capital = account['end_n'], account['capital']
    equity = agent['equity'][-1] if n else capital
    final = shadow['final']
    gain, diff = _money(equity) - _money(capital), _money(equity) - _money(median(final))
    text = f'总资产 {equity:.2f} 元，对本金 {gain:+.2f} 元，比替身中位数 {diff:+.2f} 元'
    k_min = k_max = k_est = None
    if agent['undetermined']:
        k_est = sum(v >= equity for v in final)
        text = f'暂估{text}；A1 有待核，名次定不了；按暂估净值有 {k_est} 个替身不低于它'
    else:
        unknown = shadow['undetermined']
        k_min = sum(v >= equity and not u for v, u in zip(final, unknown))
        k_max = k_min + sum(unknown)
        count = str(k_min) if k_max == k_min else f'{k_min}–{k_max}'
        text += f'；{len(final)} 个替身里有 {count} 个不低于 A1'
    if blocked_text:
        text = blocked_text + '；' + text
    elif n < end:
        text += f'；第 {n} / {end} 个交易日'
    return dict(n=n, end_n=end, equity=equity, vs_capital=float(gain), vs_median=float(diff),
                round_trips=sum(t['sell_day'] is not None for t in agent['trades']),
                k_min=k_min, k_max=k_max, k_est=k_est, text=text)


def _rank_return(code, signal_day, target_day, lookup, days_from_target, signal_close, fees, ranking,
                 discarded=()):
    bar = lookup.get((target_day, code))
    if not bar:
        return Decimal(0), True
    price = _money(bar['open'])
    if price >= _money(board.limit_up(bar['preclose'])) or price > _money(board.limit_up(signal_close[code])):
        return Decimal(0), False
    amount = _d(ranking['notional'])
    leg = dict(code=code, mode='open', max_price=price, shares=amount / price, reason='前 5 榜',
               stop=_money(price * (1 - _d(ranking['stop_pct']))), max_days=ranking['max_days'])
    result = simulate({target_day: dict(signal_day=signal_day, buys=[leg])}, lookup, days_from_target,
                      amount * 2, fees, mechanical=True, discarded=discarded)
    cost = amount + _fee(amount, fees)
    pnl = _money(result['daily'][-1]['equity']) - 2 * amount
    return pnl / cost, result['undetermined']


def _valid_top(top, closes, n):
    return (isinstance(top, list) and len(top) == min(n, len(closes)) and
            all(isinstance(c, str) and c in closes for c in top) and len(set(top)) == len(top))


def _rank_nights(days, packs, orders, lookup, account, discarded):
    ranking = account['ranking']
    series = []
    signal = account['start']
    for i, target in enumerate(days):
        state = packs.get(signal)
        closes = state['signal_close'] if state is not None else {}
        m = len(closes) if state is not None else None
        top = orders.get(target, {}).get('top5')
        status = 'empty' if m == 0 else 'missing'
        top_mean = pool_mean = None
        score, pending = Decimal(0), False
        if closes:
            returns = {}
            for code in closes:
                returns[code], unknown = _rank_return(code, signal, target, lookup, days[i:], closes,
                                                       account['fees'], ranking, discarded)
                pending |= unknown
            pool_mean = sum(returns.values()) / m
            if _valid_top(top, closes, ranking['n']):
                status = 'valid'
                top_mean = pool_mean if len(top) == m else sum(returns[c] for c in top) / len(top)
                score = top_mean - pool_mean
        series.append(dict(signal_day=signal, target_day=target, status=status, M=m,
                           top_mean=None if top_mean is None else float(top_mean * 100),
                           pool_mean=None if pool_mean is None else float(pool_mean * 100),
                           score=float(score * 100), stock_pending=pending,
                           undetermined=status == 'valid' and pending and m > ranking['n']))
        signal = target
    return series


def _newey_west(xs, lag):
    n = len(xs)
    if not n:
        return None, None, None
    mean = sum(xs) / n
    diff = [x - mean for x in xs]
    var = sum(x*x for x in diff) / n
    for h in range(1, min(lag+1, n)):
        gamma = sum(diff[t]*diff[t-h] for t in range(h, n)) / n
        var += 2 * (1 - h/(lag+1)) * gamma
    if n == 1 or var <= 1e-18:
        return mean, None, None
    se = math.sqrt(var / n)
    return mean, se, mean / se


def _t_crit(df, alpha):
    z = NormalDist().inv_cdf(1 - alpha)
    return (z + (z**3+z)/(4*df) + (5*z**5+16*z**3+3*z)/(96*df**2)
            + (3*z**7+19*z**5+17*z**3-15*z)/(384*df**3))


def _rank_verdict(nights, ranking, n_days, end_n, blocked_text=''):
    counted = [r for r in nights if r['status'] != 'empty']
    eligible = [r for r in counted if r['M'] is None or r['M'] > ranking['n']]
    coverage = sum(r['status'] == 'valid' for r in eligible) / len(eligible) if eligible else None
    uncertain = sum(r['undetermined'] for r in counted)
    # series 给页面的是百分点，方差门槛用原收益率。
    mean, se, t = _newey_west([r['score']/100 for r in counted], ranking['lag'])
    crit = None if t is None else _t_crit(len(counted)-1, ranking['alpha'])
    passed = alt = None
    if blocked_text:
        text = blocked_text
    elif n_days < end_n:
        text = f'第 {n_days} / {end_n} 晚，没到终点，不能当结论'
    elif coverage is None or coverage < ranking['coverage_min']:
        text = '覆盖不足 90%，不下结论'
    elif uncertain:
        text = f'有 {uncertain} 晚待核，结论待核'
        m, _, stat = _newey_west([r['score']/100 for r in counted if not r['undetermined']], ranking['lag'])
        alt = dict(mean=None if m is None else round(m*100, 3), t=stat)
    elif t is None:
        text = '数据不够，算不出'
    else:
        passed = t > crit
        text = f'前 5 榜比同晚名单平均每只{"多" if mean >= 0 else "少"} {abs(mean)*100:.3f} 个点，'
        text += 'Newey–West 单边 5% 下显著' if passed else '看不出比同晚名单好'
    return dict(nights=len(nights), counted=len(counted), valid=sum(r['status']=='valid' for r in counted),
                missing=sum(r['status']=='missing' for r in counted), empty=len(nights)-len(counted),
                undetermined=uncertain, coverage=coverage, mean=None if mean is None else round(mean*100, 3),
                se=None if se is None else round(se*100, 3), t=t, t_crit=crit, passed=passed, alt=alt, text=text)


def _fingerprint():
    funcs = (_d, _money, _fee, _risk, _price_key, _buy, _sell, _shadow_buys, simulate,
             _verdict, _timeline, _comparison, _validate, _valid_price, _valid_top, _sealed, _check_copy,
             _calendar, _rank_return, _rank_nights, _newey_west, _t_crit, _rank_verdict, _index_curve,
             board.limit_up, board.limit_down)
    source = ''.join(inspect.getsource(f) for f in funcs) + repr((board.LIMIT, START, FEES, RANKING))
    return hashlib.sha256(source.encode()).hexdigest()[:16]


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _sealed(day, expected=None):
    folder = paths.PAPER / 'inputs' / day
    manifest = folder / 'manifest.json'
    if expected and _digest(manifest) != expected:
        raise ValueError(f'{day} 资料包摘要已变化')
    files = _read(manifest)['files']
    if not {'picks.csv', 'state.json', '复盘.md', 'holdings.csv'}.issubset(files):
        raise ValueError(f'{day} 资料包缺文件')
    for name in files:
        if Path(name).name != name:
            raise ValueError(f'{day} 资料包文件名不合法')
        if _digest(folder / name) != files[name]:
            raise ValueError(f'{day} 封存资料已变化：{name}')
    return _read(folder / 'state.json'), {r['code']: r['name'] for r in _rows(folder / 'picks.csv')}


def _orders():
    return [_read(p) for p in sorted((paths.PAPER / 'orders').glob('????-??-??.json'))]


def _timeline(records, account, frame, market, index):
    start = account['start']
    targets = [d for d in market if d > start][:account['end_n']]
    by_signal = {r['order']['signal_day']: r for r in records}
    missing = sorted(by_signal.keys() - set(market))
    orders, packs, days, codes = {}, {}, [], set()
    blocked = None
    signal = start
    latest_index = max(index, default='')
    if start not in market:
        blocked = dict(day=start, reason='起始日不在日历里')
    for target in targets:
        if blocked:
            break
        if missing and missing[0] < target:
            blocked = dict(day=missing[0], reason='信号日不在日历里')
            break
        if latest_index < target:
            gap = datetime.fromisoformat(signal) + timedelta(days=1)
            while gap.date().isoformat() < target:
                if gap.weekday() < 5:
                    blocked = dict(day=target, reason='日历没核清')
                    break
                gap += timedelta(days=1)
            if blocked:
                break
        record = by_signal.get(signal)
        folder = paths.PAPER / 'inputs' / signal
        if folder.is_dir():
            try:
                state, names = _sealed(signal, record['inputs_sha256'] if record else None)
            except (OSError, ValueError, KeyError, TypeError):
                if record:
                    blocked = dict(day=target, reason='资料包校验失败')
                    break
            else:
                packs[signal] = state
                codes.update(state['signal_close'])
                if record:
                    order = record['order']
                    buys = [dict(b, name=names[b['code']]) for b in order['buys']]
                    orders[target] = dict(order, buys=buys, names=names, state=state)
        elif record:
            blocked = dict(day=target, reason='资料包不见了')
            break
        days.append(target)
        signal = target
    if not blocked and missing and len(days) < account['end_n']:
        blocked = dict(day=missing[0], reason='信号日不在日历里')
    settled = {o['signal_day'] for o in orders.values()}
    pending = [dict(signal_day=d, reason=blocked['reason'] if blocked else '待结算')
               for d in sorted(by_signal.keys() - settled)]
    subset = frame[frame['date'].isin(days) & frame['code'].isin(codes)].copy()
    prices = ('open', 'high', 'low', 'close', 'preclose')
    for col in (*prices, 'adj'):
        subset[col] = pd.to_numeric(subset[col], errors='coerce').astype(float)
    lookup, discarded = {}, set()
    for r in subset.to_dict('records'):
        key = r['date'], r['code']
        if all(math.isfinite(r[k]) and r[k] > 0 for k in prices):
            lookup[key] = r
        else:
            discarded.add(key)
    return orders, lookup, days, pending, blocked, packs, discarded


def _a2_dir():
    if _in_account:
        raise RuntimeError('账户目录已切换')
    return paths.PAPER.parent / 'paper-a2'


@contextmanager
def _account_dir(account):
    global _in_account
    if _in_account:
        raise RuntimeError('账户上下文不能嵌套')
    if account not in ('A1', 'A2'):
        raise ValueError(f'未知模拟账户：{account}')
    original = paths.PAPER
    if account == 'A2':
        paths.PAPER = _a2_dir()
    _in_account = True
    try:
        yield original
    finally:
        paths.PAPER = original
        _in_account = False


def _copy_calendar(original):
    src, dst = original / 'hs300.csv', paths.PAPER / 'hs300.csv'
    if not src.is_file():
        return
    # A1 的快照可能刚更新，只在同一份字节上比较日期、复制。
    data = src.read_bytes()
    days = {r['day'] for r in csv.DictReader(io.StringIO(data.decode('utf-8-sig')))}
    if dst.exists() and not days.issuperset(r['day'] for r in _rows(dst)):
        return
    with tempfile.NamedTemporaryFile(dir=dst.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        tmp.replace(dst)
    finally:
        tmp.unlink(missing_ok=True)


def _ensure_account(now, account_id='A1'):
    config = paths.PAPER / 'account.json'
    if not config.exists():
        specs = {}
        names = ['模拟账户方案-2026-12-07.md', '模拟账户实现规格-2026-12-07.md', '模拟账户变更规格-2026-12-08.md']
        if account_id == 'A2':
            names.append('模拟账户A2规格-2026-12-11.md')
        for name in names:
            path = paths.ROOT / 'docs' / name
            if not path.is_file():
                raise daily.Skip(f'缺登记文件：{name}')
            specs[name] = _digest(path)
        account = dict(id='A1', version=2, start=START, capital=20000, max_positions=2, risk=.02,
                       end_n=120, n_shadows=200, seed='A1-2026-12-07', fees=FEES, ranking=RANKING,
                       calendar='本地日线 ∪ 沪深 300', spec_sha256=specs, created_at=now.isoformat(),
                       evidence='私库 DogRanchKiller/ashare-data 的 Activity 页上、信号日 19:00 前的推送算有效凭证；推送失败那晚标「无凭证」')
        if account_id == 'A2':
            account.update(id='A2', version=1, start=A2_START, seed='A2-2026-12-11',
                           evidence='A2 单子也在' + account['evidence'])
        try:
            _write(config, account, exclusive=True)
        except FileExistsError:
            pass
    return _read(config)


def _check_copy(marker, stamp, bars_stamp, sources, tmp):
    return (all(src.stat().st_mtime_ns <= stamp[1] and _digest(src) == _digest(tmp / name)
                for name, src in sources.items()) and paths.BARS.stat().st_mtime_ns == bars_stamp and
            (marker.read_bytes(), marker.stat().st_mtime_ns) == stamp)


def _card_desc(k):
    if k['stale']:
        return f"这只本日没有有效日线，最后一根是 {k['d'][-1]}"
    d, n = k['desc'], len(k['c'])
    order = {'多头': '均线多头排列（5 日 > 10 日 > 20 日）', '空头': '均线空头排列（5 日 < 10 日 < 20 日）', '缠绕': '均线缠绕'}
    out = [order[d['order']]]
    if d['r20'] is not None:
        v = d['r20'] or 0
        out.append(f'近 20 个交易日 {"+" if v > 0 else ""}{v:.1f}%')
    if d['hi60'] is not None:
        out.append(f'收在近 {n} 日最高' if d['hi60'] >= 0 else f"离近 {n} 日最高 {d['hi60']:.1f}%")
    if d['vol'] is not None:
        out.append(f"近 5 天的量是之前 20 天的 {d['vol']:.2f} 倍")
    last = d['last_zt']
    if last is None:
        out.append(f'近 {n} 天没涨停')
    else:
        out.append('今天涨停' if last == 0 else f'{last} 个交易日前涨停过')
    if d['zt60']:
        out.append(f"近 {n} 天涨停 {d['zt60']} 次")
    return '；'.join(out)


def _card_prices(k):
    """放结构止损要用的几个价，免得 agent 自己往回数 K 线。"""
    ma10 = k['ma10'][-1]
    text = f"关键价：信号日收盘 {k['c'][-1]:.2f}，最低 {k['l'][-1]:.2f}，10 日线 {'—' if ma10 is None else f'{ma10:.2f}'}"
    hits = [i for i, z in enumerate(k['zt']) if z]
    if not hits:
        return text + f"；近 {len(k['c'])} 天没涨停"
    return text + f"；最近一次涨停 {k['d'][hits[-1]]}，那天以来最低 {min(k['l'][hits[-1]:]):.2f}"


def _write_cards(tmp, frame, closes, day, picks, asof):
    labels = {'ladder': '连板', 'first': '首板', 'pullback': '回调', 'breakout': '突破'}
    names, lists = {}, {}
    for r in picks:
        code = r['code']
        names[code] = r['name']
        lists.setdefault(code, {})[labels.get(r['list'], r['list'])] = None
    for code, k in trend.cards(frame, list(closes), day, n=60).items():
        buf = io.StringIO(newline='')
        buf.write(f"# {code} {names[code]}\n名单：{'、'.join(lists[code])}\n走势：{_card_desc(k)}\n")
        if not k['stale']:
            buf.write(_card_prices(k) + '\n')
        buf.write('价格是前复权（最后一根等于实际价），成交量单位是手，zt=1 是当天收盘涨停。\n\n```csv\n')
        buf.write('date,open,high,low,close,pct,volume,ma5,ma10,ma20,zt\n')
        writer = csv.writer(buf, lineterminator='\n')
        for *values, zt in zip(*(k[key] for key in ('d','o','h','l','c','pct','v','ma5','ma10','ma20','zt')), strict=True):
            writer.writerow([*values, int(zt)])
        name = f'k_{code}.md'
        _write(tmp / name, buf.getvalue() + '```\n')
        asof[name] = day + ' 收盘'


def pack(account='A1'):
    with _account_dir(account) as original:
        return _pack(account, original)


def _pack(account_id, original):
    now = _now()
    day = now.date().isoformat()
    start = A2_START if account_id == 'A2' else START
    if day < start or now.hour != 18:
        raise daily.Skip(f'从 {start} 起，只在 18:00 至 19:00 前封存')
    account = _ensure_account(now, account_id)
    latest = max(paths.DAILY.glob('????-??-??/summary.json'), default=None)
    if not latest or latest.parent.name != day:
        raise daily.Skip('最新复盘不是今天')
    marker = latest.parent / 'published.txt'
    folder = paths.PAPER / 'inputs' / day
    if folder.exists():
        return folder
    folder.parent.mkdir(parents=True, exist_ok=True)
    index = None
    for attempt in range(3):
        if attempt:
            time.sleep(20)
        if _now().hour != 18:
            raise daily.Skip('已过封存时段')
        tmp = Path(tempfile.mkdtemp(dir=folder.parent))
        try:
            stamp = marker.read_bytes(), marker.stat().st_mtime_ns
            if stamp[0].decode('utf-8').strip() not in ('已发布', '等盘中页'):
                continue
            if not paths.BARS.is_file():
                raise daily.Skip('缺今天的市场日线')
            bars_stamp = paths.BARS.stat().st_mtime_ns
            frame = bars.load()
            if index is None:
                if account_id == 'A2':
                    _copy_calendar(original)
                market, index = _calendar(frame, daily.log, now)
            else:
                market = sorted(set(frame.loc[frame.date <= day, 'date']) | index.keys())
            if day not in market or day not in frame.date.values:
                raise daily.Skip('缺今天的市场日线')
            orders, lookup, days, _, blocked, _, discarded = _timeline(_orders(), account, frame, market, index)
            if blocked:
                raise daily.Skip('账户状态没核清，不封存')
            if len(days) >= account['end_n']:
                raise daily.Skip('已到终点')
            if (days[-1] if days else account['start']) != day:
                raise daily.Skip('账户状态没核清，不封存')
            cash = equity = account['capital']
            result = simulate(orders, lookup, days, cash, account['fees'], discarded=discarded)
            if days:
                cash, equity = (result['daily'][-1][key] for key in ('cash', 'equity'))
            positions = result['positions']
            sources = {'picks.csv': latest.parent / 'picks.csv', '复盘.md': paths.REPORTS / f'{day}.md'}
            theme = paths.DATA / 'themes' / f'{day}.csv'
            if theme.is_file():
                sources['themes.csv'] = theme
            asof = {}
            for name, src in sources.items():
                shutil.copyfile(src, tmp / name)
                asof[name] = datetime.fromtimestamp(src.stat().st_mtime, now.tzinfo).isoformat()
            picks = _rows(tmp / 'picks.csv')
            closes = {r['code']: float(r['close']) for r in picks
                      if r['close'] and math.isfinite(float(r['close'])) and float(r['close']) > 0}
            rules = {k: account[k] for k in ('capital', 'max_positions', 'risk', 'fees')}
            rules.update(deadline='19:00', top_n=account['ranking']['n'])
            _write(tmp / 'state.json', dict(cash=cash, equity=equity, positions=positions, signal_close=closes, rules=rules))
            fields = ['date', 'code', 'open', 'high', 'low', 'close', 'preclose', 'volume', 'amount']
            held = frame[frame.code.isin([p['code'] for p in positions]) & (frame.date <= day)]
            held = held.sort_values(['code', 'date']).groupby('code').tail(20)
            _csv(tmp / 'holdings.csv', held[fields].to_dict('records'), fields)
            asof.update({'state.json': day+' 收盘', 'holdings.csv': day+' 收盘'})
            if account_id == 'A2':
                _write_cards(tmp, frame, closes, day, picks, asof)
            _write(tmp / 'manifest.json', dict(files={p.name: _digest(p) for p in tmp.iterdir()},
                                               generated=_now().isoformat(), asof=asof))
            if theme.is_file() != ('themes.csv' in sources) or not _check_copy(marker, stamp, bars_stamp, sources, tmp):
                continue
            tmp.rename(folder)
            return folder
        except FileNotFoundError:
            continue
        finally:
            if tmp.exists():
                shutil.rmtree(tmp)
    raise daily.Skip('复盘正在重做，资料包没封存')


def _valid_price(value):
    return (type(value) in (int, float) and _d(value).is_finite() and 0 < value < 1e15
            and _d(value) == _money(value))


def _validate(order, state):
    errors = []
    rules = state['rules']
    if not _valid_top(order.get('top5'), state['signal_close'], rules['top_n']):
        errors.append('top5 长度、重复代码或名单范围不合法')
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
            if not _valid_price(price):
                errors.append(prefix + '委托价不合法或超涨跌停范围')
            elif close:
                ld, lu = _money(board.limit_down(close)), _money(board.limit_up(close))
                if not ld <= _money(price) <= lu or (group == 'sells' and _money(price) == ld):
                    errors.append(prefix + '委托价不合法或超涨跌停范围（限价卖须高于跌停价）')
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
    if order.get('action') == 'trade' and not any(order.get(k) for k in groups):
        errors.append('trade 单没有委托，主动不动请用 none')
    if len(positions) + len(groups['buys']) > rules['max_positions']:
        errors.append('超过持仓名额')
    if costs > _d(state['cash']):
        errors.append('现金不足')
    return errors


def _ladder(folder):
    """连板代码，按 picks.csv 里的顺序。"""
    return list(dict.fromkeys(r['code'] for r in _rows(folder / 'picks.csv') if r['list'] == 'ladder'))


def _validate_a2(draft, state, ladder):
    errors = []
    # 结算按草稿原样走（多出 shadow、seed 会被当成随机替身记账），所以只收认得的字段
    extra = draft.keys() - {'signal_day', 'action', 'top5', 'top5_notes', 'buys', 'sells', 'stops', 'note'}
    if extra:
        errors.append('不认得的字段：' + '、'.join(sorted(extra)))
    note = draft.get('note', '')
    if not isinstance(note, str) or len(note) > 200:
        errors.append('note 须为 200 字以内的文字')
    if draft.get('sells') or draft.get('stops'):
        errors.append('A2 不能卖出或上调止损')
    closes, n, top = state['signal_close'], state['rules']['top_n'], draft.get('top5')
    top_codes = {c for c in top if isinstance(c, str)} if isinstance(top, list) else set()
    others = closes.keys() - set(ladder)
    if len(others) >= n:
        if top_codes & set(ladder):
            errors.append('top5 不能选连板')
    elif _valid_top(top, closes, n):
        fill = [c for c in ladder if c in closes][:n - len(others)]
        if set(top[:len(others)]) != others or top[len(others):] != fill:
            errors.append('名单去掉连板不到 5 只：top5 先写全非连板，再按名单顺序补连板 ' + '、'.join(fill))
    notes = draft.get('top5_notes')
    if (not isinstance(notes, list) or not isinstance(top, list) or len(notes) != len(top) or
            not all(isinstance(s, str) and s.strip() and len(s) <= 80 for s in notes)):
        errors.append('top5_notes 要和 top5 一样长，每条 1–80 字')
    buys = draft.get('buys')
    for i, leg in enumerate(buys if isinstance(buys, list) else []):
        if not isinstance(leg, dict):
            continue
        prefix = f'buys[{i}] '
        extra = leg.keys() - {'code', 'mode', 'shares', 'stop', 'max_days', 'reason', 'wrong_if', 'stop_basis',
                              'max_price' if leg.get('mode') == 'open' else 'limit_price'}
        if extra:
            errors.append(prefix + '不认得的字段：' + '、'.join(sorted(extra)))
        code = leg.get('code')
        if isinstance(code, str):
            if code in ladder:
                errors.append(prefix + '不能买连板')
            if code not in top_codes:
                errors.append(prefix + '买单必须在 top5 里')
        if type(leg.get('max_days')) != int or leg['max_days'] != 3:
            errors.append(prefix + 'max_days 必须是 3')
        for key, limit in (('wrong_if', 100), ('stop_basis', 60)):
            value = leg.get(key)
            if not isinstance(value, str) or not value.strip() or len(value) > limit:
                errors.append(f'{prefix}{key} 须为 1–{limit} 字')
        if leg.get('mode') in ('open', 'limit'):
            price, stop = leg.get(_price_key(leg)), leg.get('stop')
            if _valid_price(price) and _valid_price(stop):
                worst = _d(price)
                # 直接和乘积比、不先取整，止损最多是 97% 往下取到分，最少是 90% 往上取到分
                if not worst * Decimal('.90') <= _d(stop) <= worst * Decimal('.97'):
                    errors.append(prefix + '止损必须在最坏买价的 90%–97% 之间')
    return errors


def order(file, log=print, account='A1'):
    if not paths.enabled('paper'):
        raise ValueError('独立试跑只允许封包与结算，禁止交单')
    with _account_dir(account):
        return _order(file, log, account)


def _order(file, log, account):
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
        try:
            manifest_hash = _digest(folder / 'manifest.json')
            state, _ = _sealed(day, manifest_hash)
            errors.extend(_validate(draft, state))
            if account == 'A2':
                errors.extend(_validate_a2(draft, state, _ladder(folder)))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            errors.append(f'资料包校验失败：{exc}')
    else:
        errors.append('资料包不存在')
    rejects = paths.PAPER / 'rejects' / f'{day}.csv'
    history = _rows(rejects) if rejects.is_file() else []
    digest = hashlib.sha256(raw).hexdigest()
    if not errors:
        agent_file = 'paper-trader-a2.md' if account == 'A2' else 'paper-trader.md'
        config = paths.ROOT / '.StanAgent/agents' / agent_file
        content = config.read_bytes() if config.is_file() else None
        front = re.match(r'\A---\r?\n(.*?)\r?\n---(?:\r?\n|$)', content.decode('utf-8-sig'), re.S) if content else None
        model = re.search(r'^model:[ \t]*([^\r\n]+)', front[1], re.M) if front else None
        agent = dict(config_sha256=hashlib.sha256(content).hexdigest() if content is not None else '未提供',
                     model=model[1].strip().strip('\'"') if model else '未提供', rejected=len(history),
                     reject_reasons=[r['errors'] for r in history])
        fingerprint = _fingerprint()
        received = _now()
        if received.date() != now.date() or received.hour >= 19:
            errors.append('已过 19:00 截止')
        else:
            record = dict(order=draft, received_at=received.isoformat(), order_sha256=digest,
                          inputs_sha256=manifest_hash, code=fingerprint, agent=agent)
            try:
                _write(target, record, exclusive=True)
            except FileExistsError:
                errors.append('已经交单')
    if errors:
        message = '；'.join(errors)
        history.append(dict(at=_now().isoformat(), draft_sha256=digest, errors=message))
        _csv(rejects, history, ['at', 'draft_sha256', 'errors'])
        raise ValueError(message)
    receipt = backup.sync_paper(log, 'paper-a2') if account == 'A2' else backup.sync_paper(log)
    _write(target.with_suffix('.receipt.json'), dict(receipt, local_time=_now().isoformat()))
    return '单子收下了，已推送' if receipt['pushed'] else '单子收下了，推送失败，GitHub 上没有时间凭证'


def _comparison(orders, lookup, days, account, discarded):
    import numpy as np

    args = lookup, days, account['capital'], account['fees']
    agent = simulate(orders, *args, discarded=discarded)
    mirror = simulate(orders, *args, mechanical=True, discarded=discarded)
    curves, final, unknown = [], [], []
    funnel = dict(sent=0, slot=0, cand=0, filled=0)
    for k in range(account['n_shadows']):
        legs = {d: dict(v, seed=account['seed'], shadow=k) for d, v in orders.items()}
        result = simulate(legs, *args, mechanical=True, discarded=discarded)
        curve = [r['equity'] for r in result['daily']]
        unknown.append(result['undetermined'])
        for key in funnel:
            funnel[key] += result['funnel'][key]
        curves.append(curve)
        final.append(curve[-1] if days else account['capital'])
    bands = np.percentile(curves, [5, 50, 95], axis=0).round(2).tolist() if days else [[], [], []]
    shadow = dict(zip(('p5', 'p50', 'p95'), bands), final=final, undetermined=unknown, funnel=funnel)
    for result in (agent, mirror):
        history = result.pop('daily')
        result.update(equity=[r['equity'] for r in history], cash=[r['cash'] for r in history])
    return agent, mirror, shadow


def _calendar(frame, log, now):
    cutoff_date = now.date() if (now.hour, now.minute) >= (15, 30) else now.date() - timedelta(days=1)
    cutoff = cutoff_date.isoformat()
    path = paths.PAPER / 'hs300.csv'
    previous = {r['day']: float(r['close']) for r in _rows(path)} if path.exists() else {}
    cache = {d: v for d, v in previous.items() if d <= cutoff}
    if cutoff_date.weekday() < 5 and cutoff not in cache:
        try:
            response = net.get_json('https://web.ifzq.gtimg.cn/appstock/app/fqkline/get',
                                    {'param': 'sh000300,day,,,320,'})
            quotes = {row[0]: float(row[2]) for row in response['data']['sh000300']['day'] if row[0] <= cutoff}
            if not quotes or any(not _d(price).is_finite() or price <= 0 for price in quotes.values()):
                raise ValueError('无有效收盘价')
            cache.update(quotes)
        except Exception as exc:
            log(f'沪深 300 没取到：{exc}')
    if cache != previous:
        _csv(path, [dict(day=d, close=cache[d]) for d in sorted(cache)], ['day', 'close'])
    return sorted(set(frame.loc[frame.date <= cutoff, 'date']) | cache.keys()), cache


def _index_curve(start, days, cache, capital):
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


def _ranking_extra(nights, packs, days, lookup, account, discarded):
    extra = []
    for i, night in enumerate(nights):
        signal, target = night['signal_day'], night['target_day']
        mean = digest = None
        if signal in packs:
            folder = paths.PAPER / 'inputs' / signal
            digest = _read(folder / 'manifest.json')['files']['picks.csv']
            closes = packs[signal]['signal_close']
            codes = closes.keys() - _ladder(folder)
            if len(codes) == len(closes):
                mean = night['pool_mean']
            elif codes:
                returns = [_rank_return(c, signal, target, lookup, days[i:], closes, account['fees'],
                                        account['ranking'], discarded)[0] for c in sorted(codes)]
                mean = float(sum(returns) / len(returns) * 100)
        extra.append(dict(signal_day=signal, nonladder_mean=mean, picks_sha256=digest))
    return extra


def write_page():
    ledgers = []
    for root in (paths.PAPER, _a2_dir()):
        path = root / 'ledger.json'
        ledgers.append(_read(path) if path.is_file() else None)
    times = [datetime.fromisoformat(L['generated']) for L in ledgers if L]
    generated = max(times) if times else _now()
    try:
        page, error = web.paper_page(ledgers[0], generated, a2=ledgers[1]), None
    except Exception as exc:
        # A2 那一栏出错时 A1 照常出，A2 那栏写原因；A1 本身出错时这次重出也会再抛
        error = f'{type(exc).__name__}: {exc}'
        page = web.paper_page(ledgers[0], generated, a2_error=error)
    _write(paths.REPORTS / '模拟.html', page)
    return error


def settle(log=print, account='A1'):
    with _account_dir(account) as original:
        ledger = _settle(log, account, original)
    error = write_page()
    if error:
        message = f'模拟页 A2 那一栏没出来：{error}'
        if account == 'A2':
            raise RuntimeError(message)
        log(message)
    return ledger


def _settle(log, account_id, original):
    now = _now()
    start = A2_START if account_id == 'A2' else START
    if now.isoformat() < start + 'T18:00' and not (paths.PAPER / 'account.json').is_file():
        return
    account, records, frame = _ensure_account(now, account_id), _orders(), bars.load()
    if account_id == 'A2':
        _copy_calendar(original)
    market, index = _calendar(frame, log, now)
    orders, lookup, days, pending, blocked, packs, discarded = _timeline(records, account, frame, market, index)
    agent, mirror, shadow = _comparison(orders, lookup, days, account, discarded)
    receipts = []
    for record in records:
        order = record['order']
        day = order['signal_day']
        path = paths.PAPER / 'orders' / f'{day}.receipt.json'
        receipt = _read(path) if path.exists() else {}
        pushed = receipt.get('pushed', False)
        late = bool(receipt.get('local_time') and datetime.fromisoformat(receipt['local_time']) >=
                    datetime.fromisoformat(day+'T19:00:00+08:00'))
        receipts.append(dict(signal_day=day, action=order['action'], received_at=record['received_at'],
                             pushed=pushed, commit=receipt.get('commit'), late_local=late,
                             evidence='已推送，是否在 19:00 前以 Activity 页为准' if pushed else '无凭证',
                             n_buys=len(order['buys']), n_sells=len(order['sells']), note=order.get('note', '')))
    nights = _rank_nights(days, packs, orders, lookup, account, discarded)
    missed = [r['signal_day'] for r in nights if r['status']=='missing' and r['signal_day']+'T19:00' <= now.isoformat()]
    last = days[-1] if days else None
    verified = last or (account['start'] if account['start'] in market else '尚无核实日')
    blocked_text = f'核实到 {verified}，从 {blocked["day"]} 起未核（{blocked["reason"]}），不下结论' if blocked else ''
    ranking = _rank_verdict(nights, account['ranking'], len(days), account['end_n'], blocked_text)
    ledger = dict(account=account, last_settled=last, pending=pending, blocked=blocked, days=days,
                  agent=agent, mirror=mirror, shadow=shadow, orders=receipts, missed=missed,
                  hs300=_index_curve(account['start'], days, index, account['capital']), ranking=dict(series=nights),
                  flags=[f'{d} {c} 行情不全，待核' for d, c in sorted(discarded)] +
                        list(dict.fromkeys(f for t in agent['trades'] for f in t['flags'])),
                  corrections=_record_equity(days, agent['equity'], now),
                  code_changed=bool(records and records[0]['code'] != _fingerprint()),
                  verdict=dict(account=_verdict(len(days), account, agent, shadow, blocked_text), ranking=ranking))
    if account_id == 'A2':
        ledger['ranking_extra'] = _ranking_extra(nights, packs, days, lookup, account, discarded)
        verdict = ledger['verdict']['account']
        verdict['text'] = verdict['text'].replace('A1', 'A2')
    path = paths.PAPER / 'ledger.json'
    previous = _read(path) if path.exists() else {}
    generated = previous.pop('generated', None)
    ledger['generated'] = generated if generated and previous == ledger else now.isoformat()
    _write(path, ledger)
    return ledger
