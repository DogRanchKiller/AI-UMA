"""R20 两万元账户的分时重排、固定原委托与操作延迟检验。"""
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r18 as prev
from .evo_r19_minute import fixed_order


PRIMARY_TIMES = ('0935', '0940', '0945')
DELAY_TIMES = (*PRIMARY_TIMES, '1000')
OPEN = '开盘预挂'
LATE = '全部迟到'
PREPLACED = '趋势低吸预挂'
WAIT_TREND = '迟到后仅趋势等原限价穿价'
WAIT_BOTH = '迟到后趋势修复均等原限价穿价'


def scenarios(px, targets, minutes):
    lookup = {(px.days[s.i], px.codes[s.j], s.key): s for s in targets}
    opening = {}
    for time in ('开盘', *DELAY_TIMES):
        late, waiting = {}, {}
        for q in minutes[minutes.time.eq(time)].itertuples():
            s = lookup[q.signal, q.code, q.key]
            i, j = s.i + 1, s.j
            assert q.day == px.days[i] and q.limit == s.limit and s not in late
            up, down = int(px.lu[i, j]), int(px.ld[i, j])
            late[s] = prev.delayed(s, q, int(px.open[i, j]), up, down, '原执行')
            assert late[s] == q.price, (q.signal, q.code, time)
            if time != '开盘' and s.key in ('E1', 'N'):
                # 封存的 low 只含到达后有量柱，等待用原限价，不用原开盘价封顶。
                waiting[s] = prev.delayed(s, q, s.limit, up, down, '等回落')
        if time == '开盘':
            opening = late
            yield time, OPEN, opening
            continue
        assert late.keys() == opening.keys(), time
        yield time, LATE, late
        yield time, PREPLACED, {s: opening[s] if s.key in ('E1', 'C2') else p for s, p in late.items()}
        yield time, WAIT_TREND, {s: waiting[s] if s.key == 'E1' else p for s, p in late.items()}
        yield time, WAIT_BOTH, late | waiting


def delay_summary(name, summaries):
    trials = {row['time']: row for row in summaries if row['policy'] == LATE}
    result = dict(mode=name)
    count = 0
    for time in PRIMARY_TIMES:
        row = trials[time]
        passed = row['cagr'] > 5 and row['drawdown'] <= 5.25 and not row['pause'] and not row['issue']
        result['cagr_' + time] = row['cagr']
        result['pass_' + time] = bool(passed)
        count += int(passed)
    return dict(**result, pass_count=count, all_pass=count == len(PRIMARY_TIMES))


def verify_controls(old_dir, out, controls):
    keys = ['mode', 'time', 'policy']
    expected = {(name, '开盘', OPEN) for name in controls}
    expected.update((name, time, policy) for name in controls for time in PRIMARY_TIMES
                    for policy in (LATE, PREPLACED, WAIT_TREND))
    for table, records in out.items():
        old = pd.read_csv(old_dir / f'{table}.csv', dtype={'time': str}, float_precision='round_trip')
        frames = []
        for frame in (old, pd.DataFrame(records)):
            index = pd.MultiIndex.from_frame(frame[keys])
            selected = frame[index.isin(expected)]
            assert set(selected[keys].itertuples(index=False, name=None)) == expected, table
            frames.append(selected.sort_values(keys, kind='stable').reset_index(drop=True).fillna(''))
        before, after = frames
        pd.testing.assert_frame_equal(before, after[before.columns], check_exact=True, check_dtype=False,
                                      obj=f'R19 {table}')


def run(dest: Path):
    from . import evo_r20 as r

    r.check(dest)
    px = prev.base.Panel(*prev.study.history.load_bars(prev.study.history.ROOT))
    days = pd.read_csv(dest / '连续权益.csv', usecols=['day']).day.tolist()
    a, b = px.days.index(days[0]), px.days.index(days[-1]) + 1
    assert px.days[a:b] == days
    items, pool, good, books = r.books(px, '连续', a, b)
    targets = prev.prev.minute.targets(items, pool, good)
    minutes = pd.read_csv(prev.OLD / '分钟价格.csv', dtype={'time': str})
    cases = list(scenarios(px, targets, minutes))
    opening = cases[0][2]
    assert len(opening) == 735
    orders = pd.read_csv(dest / '连续订单.csv', converters={'rules': str})
    orders = orders[orders.case.eq('常规')]
    out = {'分时汇总': [], '分时委托': [], '固定委托': []}
    delays = []
    for name in r.MODES:
        book = books[name]
        mode = r.trade_mode(name)
        lookup = {(px.days[s.i], px.codes[s.j], s.key): s for group in book.values() for s in group}
        restricted = {i: [s for s in group if s in opening] for i, group in book.items()}
        coverage = sum(map(len, restricted.values()))
        fixed = []
        for order in orders[orders['mode'].eq(name)].itertuples():
            s = lookup[order.signal, order.code, order.key]
            if s in opening:
                fixed.append((order, s))
        summaries = []
        for time, policy, quotes in cases:
            meta = dict(mode=name, time=time, policy=policy)
            st, nav, trades, _, _ = prev.replay(px, book, a, b, mode, quotes=quotes)
            rows = [fixed_order(px, order, s, quotes, b) for order, s in fixed]
            if time == '开盘':
                np.testing.assert_array_equal(nav, prev.replay(px, restricted, a, b, mode)[1])
                assert all(x['price'] == x['entry'] and x['delta'] == 0 for x in rows), meta
            out['分时委托'].extend(dict(**meta, **x) for x in trades)
            out['固定委托'].extend(dict(**meta, **x) for x in rows)
            summaries.append(dict(**meta, coverage=coverage, fixed_n=len(rows),
                fixed_delta=sum(x['delta'] for x in rows), missed_profit=sum(x['missed_profit'] for x in rows),
                avoided_loss=sum(x['avoided_loss'] for x in rows), **{k: v for k, v in st.items() if k != 'counts'}))
        out['分时汇总'].extend(summaries)
        delays.append(delay_summary(name, summaries))
    verify_controls(r.OLD, out, r.CONTROLS)
    for table, records in out.items():
        prev.save_csv(dest, table, records)
    prev.save_csv(dest, '分时达标', delays)


if __name__ == '__main__':
    run(Path(sys.argv[1]))
