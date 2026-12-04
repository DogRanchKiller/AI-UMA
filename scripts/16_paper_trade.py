"""离线模拟盘：收盘登记信号，在下一真实交易日按照原价开盘结算。

--as-of YYYY-MM-DD 指定已收盘日期，--advice 全程只读。新账独立于旧收盘账本。
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from ashare import paper
from ashare.next_day_plan import build_plan, observation_gate, plan_lines, sellable_before_open
from ashare.watch_journal import load_history
from ashare.universe import panel_tradeable_at_open

RAW = ROOT / 'data/raw/baostock_raw_v1'
SIGNAL = ROOT / 'output/signal.json'
BOOK = ROOT / 'data/paper_next_open'
BENCH = 'sh000300'
REFERENCE = 'sh000905'


def positive(value):
    try:
        value = float(value)
        return value if math.isfinite(value) and value > 0 else None
    except (ValueError, TypeError):
        return None


def bars(raw, code, day):
    if not re.fullmatch(r'(?:sh|sz)\d{6}', code):
        raise ValueError(f'证券代码无效 {code}')
    path = raw / f'{code}.csv'
    if not path.exists():
        return {}
    result = {}
    with path.open(encoding='utf-8-sig', newline='') as handle:
        for row in csv.DictReader(handle):
            d = row['date']
            if d > day:
                continue
            if row['code'] != code or d in result or d != date.fromisoformat(d).isoformat():
                raise ValueError(f'{code} 行情日期或代码无效 {d}')
            result[d] = row
    return result


def gate_state(signal):
    if signal.get('risk_on') is True:
        return True, '市场闸门开启'
    return False, signal.get('notice') or '市场闸门关闭（基准在 60 日均线下方或状态缺失）'


def candidate(path, day, calendar, force):
    try:
        signal = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(signal, dict) or signal.get('date') != day:
            return None, '无当日信号，旧信号或未来信号不登记'
        score = signal.get('score_date', day)
        if score not in calendar or len(calendar) - 1 - calendar.index(score) >= 20:
            return None, '评分过期或无有效评分日'
        gate, note = gate_state(signal)
        if type(signal.get('risk_on')) is not bool:
            raise ValueError('闸门状态缺失')
        rows = signal['buy']
        if not isinstance(rows, list) or (not rows and (gate or force)):
            raise ValueError('缺候选名单')
        targets = []
        seen = set()
        for row in rows:
            code = row['code']
            if not re.fullmatch(r'(?:sh(?:60|68)|sz(?:00|30))\d{4}', code) or code in seen:
                raise ValueError('证券代码无效或重复')
            weight = positive(row.get('weight_pct'))
            if not weight or weight > 100:
                raise ValueError('目标权重无效')
            seen.add(code)
            targets.append(dict(code=code, name=row.get('name') or code, weight_pct=weight))
        return dict(date=day, buy=targets if gate or force else [], risk_on=gate or force), note
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return None, f'无法登记信号：{exc}'


def open_market(raw, day, prior, codes, positions, last_day):
    opens, closes, blocked, reasons, factors = {}, {}, {}, [], {}
    for code in sorted(codes):
        history = bars(raw, code, day)
        row = history.get(day, {})
        prev = history.get(prior, {})
        op, close, factor = (positive(row.get(k)) for k in ('open', 'close', 'adj_factor'))
        if code in positions:
            old = positions[code]['factor']
            for d, bar in history.items():
                if last_day < d <= day and positive(bar.get('adj_factor')) != old:
                    raise ValueError(f'{code} 持仓跨除权或因子缺失，需独立权益结算，账户暂停')
        factors[code] = factor
        if close:
            closes[code] = close
        if op:
            opens[code] = op
        prev_cl, prev_factor = positive(prev.get('close')), positive(prev.get('adj_factor'))
        if not op or not prev_cl or not factor or not prev_factor or not positive(row.get('volume')):
            reason = '缺当日原价开盘' if not op else '停牌/无量或缺昨收、因子'
            blocked[code] = (True, True)
            reasons.append(f'{code} {reason}，不撮合')
            continue
        mats = {k: pd.DataFrame({code: values}) for k, values in {
            'open': [None, op], 'close': [prev_cl, None], 'adj_factor': [prev_factor, factor],
            'volume': [None, 1]}.items()}
        buy, sell = panel_tradeable_at_open(mats)
        blocked[code] = (not buy.iloc[-1, 0], not sell.iloc[-1, 0])
        if blocked[code][0]:
            reasons.append(f'{code} 开盘涨停，不能买入')
        if blocked[code][1]:
            reasons.append(f'{code} 开盘跌停，不能卖出')
    return opens, closes, blocked, reasons, factors


def settle(account, pending, opens, blocked, factors, day, index_open):
    # 旧版 SQLite 的仓位没有买入日，不补造日期。无法核实 T+1 时继续持有。
    blocked = dict(blocked)
    locked = []
    targets = {row['code'] for row in pending['buy']}
    for code, position in account.positions.items():
        if code not in targets and not sellable_before_open(position.get('entry_date'), day):
            blocked[code] = (blocked.get(code, (False, False))[0], True)
            locked.append(f'{code} 最近买入日缺失或未满足 T+1，继续持有')
    sells, buys, issues = paper.plan_trades(pending, opens, account, allow_buy=pending['risk_on'], blocked=blocked)
    issues.extend(locked)
    trades = []
    for order in sells + buys:
        pos = account.positions.get(order.code, {})
        row = vars(order).copy()
        row.update(date=day, execution_date=day, signal_date=pending['date'], open_price=order.price,
                   price=order.price * (1 + (1 if order.side == 'buy' else -1) * paper.SLIPPAGE),
                   slippage=round(abs(order.amount - order.shares * order.price), 2),
                   realized_pnl=None, return_pct=None, benchmark_return_pct=None)
        account = paper.apply_orders(account, [order], opens)
        if order.side == 'sell':
            pnl = order.amount - order.fee - pos['basis']
            row.update(realized_pnl=round(pnl, 2), return_pct=100 * pnl / pos['basis'],
                       benchmark_return_pct=(100 * (index_open * pos['benchmark_units'] / pos['basis'] - 1)
                                             if index_open and pos.get('benchmark_units') else None))
        else:
            basis = order.amount + order.fee
            units = (pos.get('benchmark_units', 0) + basis / index_open
                     if index_open and pos.get('benchmark_units', 0) is not None else None)
            after = account.positions[order.code]
            after.update(basis=round(pos.get('basis', 0) + basis, 2), factor=factors[order.code],
                         benchmark_units=units, entry_date=day)
            after['cost'] = after['basis'] / after['shares']
        trades.append(row)
    return account, trades, issues


def step(state, signal_path, raw, day, force=False, watch_gate=None):
    benchmark = bars(raw, BENCH, day)
    calendar = sorted(benchmark)
    if day not in benchmark or not positive(benchmark[day].get('close')):
        raise ValueError(f'{day} 无已收盘沪深300基准日线，不能推进')
    if day < state['last_day']:
        raise ValueError('拒绝倒序推进账本')
    pending = state['pending']
    account = paper.Account.from_dict(state['account'])
    reference = bars(raw, REFERENCE, day)
    start = pending['date'] if pending else state['last_day'] or day
    if {d for d in reference if d >= start} != {d for d in calendar if d >= start}:
        raise ValueError('沪深300与中证500日历不一致，拒绝推算下一交易日')
    prior = calendar[-2] if len(calendar) > 1 else None
    due = pending and pending['date'] < day
    codes = set(account.positions)
    if due and prior == pending['date']:
        codes.update(row['code'] for row in pending['buy'])
    opens, closes, blocked, notes, factors = open_market(raw, day, prior, codes, account.positions, state['last_day'])
    trades = []
    if due:
        if prior == pending['date']:
            account, trades, issues = settle(account, pending, opens, blocked, factors, day, positive(benchmark[day]['open']))
            notes.extend(issues)
        else:
            notes.append(f"错过 {pending['date']} 的下一交易日开盘，取消待处理信号")
        state['pending'] = None
    proposed, reason = candidate(signal_path, day, calendar, force)
    notes.append(reason)
    if watch_gate is not None:
        expected = {'open': True, 'closed': False}.get(watch_gate)
        current = state['pending'] or proposed
        if current and (expected is None or current['risk_on'] is not expected or
                        proposed and proposed['risk_on'] is not expected):
            state['pending'] = proposed = None
            account.signal_date = day
            notes.append('观察开关未知或与主策略冲突，取消当日目标')
    if proposed and account.signal_date != day:
        state['pending'] = proposed
        account.signal_date = day
    missing = account.missing_prices(closes)
    equity = None if missing else account.equity(closes)
    if missing:
        notes.append('持仓缺当日收盘，暂停净值发布：' + '、'.join(missing))
    status = ('已模拟成交' if trades else '本次无成交') + ('，有信号待下一交易日开盘处理' if state['pending'] else '')
    source_date = pending['date'] if due else (state['pending'] or {}).get('date')
    result = dict(as_of=day, signal_date=source_date, execution_date=day if trades else None,
                  attempt_date=day if due else None, gate=(proposed or pending or {}).get('risk_on'),
                  pending_signal_date=(state['pending'] or {}).get('date'), status=status, equity=equity,
                  cash=account.cash, buys=[t for t in trades if t['side']=='buy'], sells=[t for t in trades if t['side']=='sell'],
                  positions=[], notes=notes, missing=missing)
    for code, position in account.positions.items():
        close = closes.get(code)
        value = round(close * position['shares'], 2) if close else None
        basis = position['basis']
        index_close = positive(benchmark[day]['close'])
        units = position['benchmark_units']
        result['positions'].append({**position, 'code': code, 'close': close, 'value': value,
                                    'unrealized_pnl': round(value - basis, 2) if value is not None else None,
                                    'return_pct': (value / basis - 1) * 100 if value is not None else None,
                                    'benchmark_return_pct': (index_close * units / basis - 1) * 100 if units else None})
    state.update(last_day=day, account=account.to_dict())
    return result


def run(day, *, raw=RAW, signal_path=SIGNAL, book=BOOK, capital=100000., advice=False, force=False, watch_gate=None):
    if force and not advice:
        raise ValueError('--force-buy 只允许用于 --advice 预览')
    if not positive(capital) or date.fromisoformat(day).isoformat() != day:
        raise ValueError('日期或本金无效')
    if (book / 'account.json').exists() or (book / 'equity.csv').exists() or (book / 'ledger.csv').exists():
        raise ValueError('目录含旧收盘账本，请选择独立目录')
    db = book / 'next_open.sqlite3'
    if not advice:
        book.mkdir(parents=True, exist_ok=True)
    target = db.resolve().as_uri()+'?mode=ro' if advice and db.exists() else ':memory:' if advice else str(db)
    connection = sqlite3.connect(target, uri=advice)
    try:
        if not advice or not db.exists():
            connection.execute('CREATE TABLE IF NOT EXISTS days(day TEXT PRIMARY KEY, state TEXT NOT NULL, report TEXT NOT NULL)')
        connection.execute('BEGIN' if advice else 'BEGIN IMMEDIATE')
        last = connection.execute('SELECT state FROM days ORDER BY day DESC LIMIT 1').fetchone()
        state = json.loads(last[0]) if last else dict(last_day='',pending=None,account=paper.Account(capital,capital).to_dict())
        booked_target = state['pending'] if state['last_day'] == day else None
        result = step(state, signal_path, raw, day, force, watch_gate)
        target = state['pending']
        result['pending_target'] = target
        result['queue_state'] = ('none' if not target else 'booked' if not advice or target == booked_target else 'preview')
        previous = connection.execute('SELECT report FROM days WHERE day = ?', (day,)).fetchone()
        if previous:
            # 日报展示当天全部成交。重复调用和只读预览都保留开盘已入账的记录。
            old = json.loads(previous[0])
            if old['attempt_date']:
                if result['gate'] is None:
                    result['gate'] = old['gate']
                for key in ('buys', 'sells', 'execution_date', 'attempt_date', 'signal_date'):
                    result[key] = old[key]
                if old['execution_date']:
                    result['status'] = '已模拟成交' + ('，有信号待下一交易日开盘处理' if state['pending'] else '')
            result['notes'] = list(dict.fromkeys(old['notes'] + result['notes']))
        if advice and not previous and (result['buys'] or result['sells']):
            result['preview_only_fills'] = True
        if not advice:
            connection.execute('INSERT OR REPLACE INTO days VALUES (?, ?, ?)',
                               (day, json.dumps(state, allow_nan=False), json.dumps(result, allow_nan=False)))
            connection.commit()
        return result
    finally:
        connection.close()


def main(argv=None, *, raw=RAW, signal_path=SIGNAL):
    now = datetime.now(timezone(timedelta(hours=8)))
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--as-of', default=now.date().isoformat())
    parser.add_argument('--paper-dir', type=Path, default=BOOK)
    parser.add_argument('--advice', action='store_true')
    parser.add_argument('--watch-preview', type=Path, help='只读预演可引用同日观察报告 JSON')
    parser.add_argument('--watch-db', type=Path, default=ROOT / 'output/daily_watch/observations.sqlite')
    parser.add_argument('--plan', action='store_true', help='在 JSON 附上次开盘条件单')
    parser.add_argument('--watch-gate', choices=('open', 'closed', 'unknown'),
                        help='当期收盘观察开关，缺失时不新增挂单')
    parser.add_argument('--force-buy', action='store_true', help='模拟覆盖信号日闸门，仅登记当期信号')
    parser.add_argument('--capital', type=float, default=100000.)
    parser.add_argument('--json', action='store_true')
    args = parser.parse_args(argv)
    try:
        day = date.fromisoformat(args.as_of)
        if day > now.date() or day == now.date() and now.hour < 15:
            raise ValueError('目标日尚未收盘')
        snapshot = next((s for s in load_history(args.watch_db) if s.get('date') == args.as_of
                         and s.get('rule_version') == 2), None)
        if args.watch_preview:
            if not args.advice:
                raise ValueError('--watch-preview 仅供 --advice 使用')
            preview = json.loads(args.watch_preview.read_text(encoding='utf-8-sig')).get('snapshot')
            if not isinstance(preview, dict) or preview.get('rule_version') != 2 or preview.get('date') != args.as_of:
                raise ValueError('预演快照日期或规则不符')
            if snapshot is None:
                snapshot = preview
            elif observation_gate(snapshot, args.as_of) != observation_gate(preview, args.as_of):
                raise ValueError('预演快照和已登记开关冲突')
        recorded_gate = observation_gate(snapshot, args.as_of)
        gate = args.watch_gate if args.watch_gate is not None else recorded_gate
        if gate != recorded_gate:
            gate = 'unknown'
        result = run(args.as_of, raw=raw, signal_path=signal_path, book=args.paper_dir,
                     advice=args.advice, force=args.force_buy, capital=args.capital, watch_gate=gate)
    except (ValueError, OSError, KeyError, sqlite3.Error) as exc:
        parser.exit(1, f'模拟盘未推进：{exc}\n')
    result['mode'] = 'advice' if args.advice else 'step'
    if result.pop('preview_only_fills', False):
        for field in ('buys', 'sells'):
            result['preview_' + field], result[field] = result[field], []
        result['execution_date'] = None
        result['status'] = '只读预演，试算成交未入账'
    if args.plan or not args.json:
        plan = build_plan(snapshot, result)
        if gate == 'unknown' and snapshot:
            plan = build_plan({**snapshot, 'gate': None}, result)
        result['next_day_plan'] = plan
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(f"{args.as_of} {result['status']}，现金 {result['cash']}，净值 {result['equity']}")
        for row in result['buys'] + result['sells']:
            print(f"{row['signal_date']} → {row['execution_date']} {row['side']} {row['code']} {row['shares']}股，开盘 {row['open_price']}，成交 {row['price']}，费用 {row['fee']}，已实现盈亏 {row['realized_pnl']}，沪深300同期收益率(%) {row['benchmark_return_pct']}")
        print('\n'.join(result['notes']))
        print('下一交易日模拟条件单')
        print('\n'.join(plan_lines(result['next_day_plan'])))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
