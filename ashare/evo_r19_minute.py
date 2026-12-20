"""R19 离线分时执行诊断。价格和金额均为分。"""
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r18 as prev, evo_r18_paths


PREPLACED = {'仅趋势预挂': {'E1'}, '仅低吸预挂': {'C2'}, '仅修复预挂': {'N'},
             '趋势低吸预挂': {'E1', 'C2'}}
WAIT = {'迟到后仅趋势等原限价穿价': 'E1', '迟到后仅修复等原限价穿价': 'N'}


def scenarios(px, costs, minutes):
    opening = costs['开盘', '原执行']
    yield '开盘', '开盘预挂', opening
    lookup = {(px.days[s.i], px.codes[s.j], s.key): s for s in opening}
    for time in prev.TIMES[1:]:
        late = costs[time, '原执行']
        yield time, '全部迟到', late
        for policy, keys in PREPLACED.items():
            yield time, policy, {s: opening[s] if s.key in keys else price for s, price in late.items()}
        waiting = {}
        for q in minutes[minutes.time.eq(time) & minutes.key.isin(WAIT.values())].itertuples():
            s = lookup[q.signal, q.code, q.key]
            i, j = s.i + 1, s.j
            # R18 等回落取 min(opening, limit)。用原限价作上限，保持原涨跌停及严格穿价条件。
            waiting[s] = prev.delayed(s, q, s.limit, int(px.lu[i, j]), int(px.ld[i, j]), '等回落')
        for policy, key in WAIT.items():
            yield time, policy, {s: waiting[s] if s.key == key else price for s, price in late.items()}


def fixed_order(px, order, s, quotes, b):
    price = quotes[s]
    original = int(order.pnl) if order.qty else 0
    pnl = 0
    if price:
        row = dict(key=s.key, code=order.code, rules=order.rules, risk=order.risk, bp=order.bp,
                   planned_qty=order.planned_qty, horizon=order.horizon)
        position = dict(s=s, row=row, start=s.i + 1)
        prev.v.v.enter(px, position, s.i + 1, '', 10, quotes)
        for t in range(s.i + 1, b):
            if not prev.advance(px, t, position, 10, False)[1]:
                pnl = row['pnl']
                break
        else:
            raise ValueError((order.signal, order.code, '固定委托未结'))
    status = ('双方成交' if price else '错过') if order.qty else ('补入' if price else '均未成交')
    return dict(signal=order.signal, code=order.code, key=s.key, qty=order.planned_qty, entry=order.entry,
                price=price, status=status, pnl=pnl, original=original, delta=pnl-original,
                missed_profit=max(0, original) if not price else 0,
                avoided_loss=max(0, -original) if not price else 0)


def verify_controls(old_dir, out, controls):
    # 逐笔维持历史下单顺序。R18 其他策略独有的稀疏列在四个对照中应全空。
    for table, records in out.items():
        old = pd.read_csv(old_dir/f'{table}.csv', dtype={'time': str}, float_precision='round_trip')
        old = old[old['mode'].isin(controls) & old.policy.eq('原执行')].drop(columns='policy')
        new = pd.DataFrame(records)
        new = new[new['mode'].isin(controls) & new.policy.isin(['开盘预挂', '全部迟到'])]
        for frame in (old, new):
            assert len(frame.groupby(['mode', 'time'])) == len(controls)*len(prev.TIMES)
        old = old.sort_values(['mode', 'time'], kind='stable').reset_index(drop=True)
        new = new.sort_values(['mode', 'time'], kind='stable').reset_index(drop=True)
        pd.testing.assert_frame_equal(new.reindex(columns=old.columns).fillna(''), old.fillna(''),
                                      check_dtype=False, check_exact=True)


def run(dest: Path):
    from . import evo_r19 as r

    r.check(dest)
    px = prev.base.Panel(*prev.study.history.load_bars(prev.study.history.ROOT))
    dates = pd.read_csv(dest/'连续权益.csv', usecols=['day']).day.tolist()
    a, b = px.days.index(dates[0]), px.days.index(dates[-1]) + 1
    assert px.days[a:b] == dates
    items, pool, good, books = r.books(px, '连续', a, b)
    costs = evo_r18_paths.prices(px, items, pool, good)
    minutes = pd.read_csv(prev.OLD/'分钟价格.csv', dtype={'time': str})
    cases = list(scenarios(px, costs, minutes))
    orders = pd.read_csv(dest/'连续订单.csv', converters={'rules': str})
    orders = orders[orders.case.eq('常规')]
    out = {'分时汇总': [], '分时委托': [], '固定委托': []}
    for name in r.MODES:
        book = books[name]
        trade_mode = name if name in r.CONTROLS else r.W
        lookup = {(px.days[s.i], px.codes[s.j], s.key): s for group in book.values() for s in group}
        opening = costs['开盘', '原执行']
        restricted = {i: [s for s in group if s in opening] for i, group in book.items()}
        covered = sum(map(len, restricted.values()))
        fixed = []
        for x in orders[orders['mode'].eq(name)].itertuples():
            s = lookup[x.signal, x.code, x.key]
            if s in opening:
                fixed.append((x, s))
        for time, policy, quotes in cases:
            meta = dict(mode=name, time=time, policy=policy)
            st, nav, trades, _, _ = prev.replay(px, book, a, b, trade_mode, quotes=quotes)
            assert not st['issue'], meta
            rows = [fixed_order(px, order, s, quotes, b) for order, s in fixed]
            if time == '开盘':
                np.testing.assert_array_equal(nav, prev.replay(px, restricted, a, b, trade_mode)[1])
                assert all(x['price'] == x['entry'] and x['delta'] == 0 for x in rows), meta
            out['固定委托'].extend(dict(**meta, **x) for x in rows)
            out['分时委托'].extend(dict(**meta, **x) for x in trades)
            out['分时汇总'].append(dict(**meta, coverage=covered, fixed_n=len(rows),
                fixed_delta=sum(x['delta'] for x in rows), missed_profit=sum(x['missed_profit'] for x in rows),
                avoided_loss=sum(x['avoided_loss'] for x in rows), **{k: v for k, v in st.items() if k != 'counts'}))
    verify_controls(r.OLD, out, r.CONTROLS)
    for table, records in out.items():
        prev.save_csv(dest, table, records)


if __name__ == '__main__':
    run(Path(sys.argv[1]))
