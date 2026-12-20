"""从 R17 信号、原始日线及逐日流水核验 R19。"""
from collections import defaultdict
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r18 as prev
from .evo_r18_audit import check_order, check_size, verify, verify_open


def selection(px, signals, screen, rules, filters):
    book = defaultdict(list)
    for s in signals[signals.keep & signals.key.ne('N')].itertuples():
        book[s.signal].append(s)
    for group in book.values():
        group.sort(key=lambda s: 0 if 'C' in rules and s.key == 'C2' and s.quality
                   else 1 if s.key == 'E1' else 2)
    original = set(book)
    repairs = signals[signals.key.eq('N') & signals.qualified].drop_duplicates('signal')
    assert repairs.index.equals(signals.index[signals.picked_a])
    assert screen.index.is_unique and set(screen.index) == set(repairs.signal)
    for s in repairs.itertuples():
        i, j = s.i, s.j
        assert px.days[i] == s.signal and px.codes[j] == s.code and i >= 19
        close = px.close[i-9:i+1, j].astype('int64')
        days = px.days[i-5:i]
        recent = len(original.intersection(days))
        w = slice(i-19, i+1)
        gap = 200
        if px.market[w, j].all():
            pre = px.preclose[w, j].astype('int64')
            drops = (10000 * np.maximum(0, pre-px.open[w, j]) + pre-1) // pre
            gap = sorted(drops)[-2] + 50 * int(np.median(px.amount[w, j]) < 2e8)
        assert s.gap == gap
        rising = close[-5:].sum() - close[-6:-1].sum()
        volumes = [round(float(v)*100) for v in px.volume[i-5:i+1, j]]
        flags = {'H': recent < 2, 'W': 10*close[-1] >= close.sum() and rising >= 0,
                 'A': recent < 2 or close[-1] >= max(close[-6:-1]),
                 'B': 10*volumes[-1] >= 3*sum(volumes[:-1]),
                 'C': gap < 200, 'D': original.isdisjoint(days[-2:])}
        accepted = ('N' in rules and all(flags[k] for k in 'HW' if k in rules)
                    and all(flags[k] for k in filters))
        row = screen.loc[s.signal]
        assert (row.code, row.recent, row.close, row.accepted) == (s.code, recent, close[-1], accepted), s.signal
        np.testing.assert_allclose([row.ma10, row.ma5_change], [close.mean(), rising/5], rtol=0, atol=1e-9)
        if accepted:
            book[s.signal].append(s)
    return book


def check_random(sample, old, stats, modes, controls, new, label):
    keys = ['mode', 'rep']
    expected = pd.MultiIndex.from_product([modes, range(100)], names=keys)
    indexed = sample.set_index(keys).sort_index()
    assert indexed.index.is_unique
    assert indexed.index.equals(expected.sort_values()) and np.isfinite(indexed.net).all()
    assert indexed.issue.isin(['', '未结']).all() and (label == '旧档' or indexed.issue.eq('').all())
    pd.testing.assert_frame_equal(indexed.loc[controls], old.set_index(keys).sort_index().loc[controls], check_exact=True)
    for name in new:
        group = indexed.loc[name]
        p90 = stats[name]['p90']
        if group.issue.ne('').any():
            assert p90 is None
        else:
            # 100 次抽样，线性九十分位落在有序数组第 90、91 个元素之间。
            values = np.sort(group.net)
            assert abs(p90 - (.9*values[89] + .1*values[90])) < 1e-9


def check_account(px, loc, prices, book, rules, case, orders, events, ledger, st):
    g = ledger.reset_index(drop=True)
    if st['issue']:
        verify_open(st, orders, events, g, prices, case)
    else:
        verify(st, orders, events, g, prices, case, prev.v.v.prev.MAIN)
    assert (g.held + g.waiting <= 1).all() and orders.prior.eq(0).all() and (g.cash >= g.frozen).all()
    assert g.equity.eq(g.cash + g.value).all() and g.peak.eq(g.equity.clip(lower=prev.CAP).cummax()).all()
    paused = g.loc[100*g.equity <= 93*g.peak, 'day']
    assert st['pause'] == (paused.iloc[0] if len(paused) else '')
    assert orders.rules.fillna('').eq(rules).all() and orders.signal.lt(g.day.iloc[-25]).all()
    assert (orders.risk + orders.cushion <= orders.share).all() and orders.share.eq(orders.equity//100).all()
    check_size(orders, g, book, rules, case, st['pause'])
    for order in orders.itertuples():
        check_order(order, px, loc, case, rules)
    done = orders[orders.pnl.notna()]
    assert done.end.is_monotonic_increasing and done.day.lt(done.end).all()
    assert done.excess.eq((-done.pnl-done.reserved).clip(lower=0)).all()
    assert done.excess.gt(0).sum() == st['beyond']
    dd = 1-g.equity/g.peak
    trough = dd.idxmax()
    after = g[(g.index > trough) & (g.equity >= g.peak[trough])]
    losses = done[done.end <= g.day[g.streak.idxmax()]].tail(st['streak'])
    assert losses.pnl.lt(0).all() and len(losses) == st['streak']
    np.testing.assert_allclose([st['net'], st['drawdown'], st['max_usage']],
        [100*(g.equity.iloc[-1]/prev.CAP-1), 100*dd.max(), 100*(g.value/g.equity).max()], rtol=0, atol=1e-9)
    return dict(orders=len(orders), trough=g.day[trough], peak=g.peak[trough],
                recovery=after.day.iloc[0] if len(after) else '',
                recovery_days=after.index[0]-trough if len(after) else None,
                losing_pnl=losses.pnl.sum(), peak_plan=100*((orders.risk+orders.cushion)/orders.equity).max(),
                over_1pct=(-100*done.pnl > done.equity).sum(), failed='、'.join(st.get('failed', [])),
                **{k: v for k, v in st.items() if not isinstance(v, (list, dict))})


def audit(dest: Path):
    from . import evo_r19 as r

    r.check(dest)
    results = json.loads((dest/'results.json').read_bytes())
    assert set(results) == set(prev.m.LABELS)
    cases = ('常规', *prev.study.STRESS)
    summary = []
    for source, labels in [(prev.study.history.ROOT, prev.m.LABELS[:4]),
                           (prev.m.r.r6.OLD/'holdout', prev.m.LABELS[4:])]:
        px = prev.base.Panel(*prev.study.history.load_bars(source))
        loc = {day: i for i, day in enumerate(px.days)}
        for label in labels:
            group = results[label]
            assert set(group) == set(r.MODES)
            signals = pd.read_csv(prev.OLD/f'{label}信号.csv')
            orders, events, ledger, nav, screen, annual = [pd.read_csv(dest/f'{label}{n}.csv')
                for n in ('订单', '持仓', '资金', '权益', '筛选', '年度')]
            old_nav = pd.read_csv(r.OLD/f'{label}权益.csv')
            assert nav.day.tolist() == old_nav.day.tolist() == px.days[loc[nav.day.iloc[0]]:loc[nav.day.iloc[-1]]+1]
            np.testing.assert_array_equal(nav[r.CONTROLS], old_nav[r.CONTROLS])
            rand, old_rand = [pd.read_csv(folder/f'{label}随机.csv', keep_default_na=False, float_precision='round_trip')
                              for folder in (dest, r.OLD)]
            check_random(rand, old_rand, group, r.MODES, r.CONTROLS, r.NEW, label)
            codes = [c[:2]+'.'+c[2:] for c in orders.code.unique()]
            bars = pd.read_parquet(source/'daily_bs.parquet', columns=['date','code','close','preclose','open','low','isST'],
                filters=[('code','in',codes), ('tradestatus','==',1), ('date','>=',nav.day.iloc[0]), ('date','<=',nav.day.iloc[-1])])
            prices = {(x.date, x.code.replace('.', '')): x for x in bars.itertuples()}
            keys = ['mode', 'case']
            orders_by, events_by, ledger_by = [table.groupby(keys) for table in (orders, events, ledger)]
            expected = {(name, case) for name in r.MODES for case in cases}
            assert set(ledger_by.groups) == expected and set(orders_by.groups) <= expected and set(events_by.groups) <= expected
            assert set(screen['mode']) == set(annual['mode']) == set(r.MODES)
            for name, filters in r.MODES.items():
                rules = prev.MODES[r.W if name in r.NEW else name]
                book = selection(px, signals, screen[screen['mode'].eq(name)].set_index('signal'), rules, filters)
                for case in cases:
                    key = (name, case)
                    g = ledger_by.get_group(key)
                    o = orders_by.get_group(key) if key in orders_by.groups else orders.iloc[:0]
                    e = events_by.get_group(key) if key in events_by.groups else events.iloc[:0]
                    st = group[name] if case == '常规' else group[name]['stress'][case]
                    assert not st['issue'] or label == '旧档'
                    np.testing.assert_array_equal(g.day, nav.day)
                    row = check_account(px, loc, prices, book, rules, case, o, e, g, st)
                    if case == '常规':
                        np.testing.assert_array_equal(g.equity, nav[name])
                        closed = o.loc[o.pnl.notna(), ['end', 'pnl']].to_dict('records')
                        years = prev.v.v.annual_stats(nav.day, nav[name].to_numpy(), closed)
                        report = annual[annual['mode'].eq(name)].set_index('year')
                        assert report.index.is_unique
                        assert set(years) == set(st['annual']) == set(report.index.astype(str))
                        for year, values in years.items():
                            np.testing.assert_allclose(report.loc[int(year), list(values)].astype(float), list(values.values()), rtol=0, atol=1e-9)
                            assert abs(values['net'] - st['annual'][year]) < 1e-9
                    summary.append(dict(label=label, mode=name, case=case, **row))
            print(label, '复核通过', flush=True)
        del px
    table = pd.DataFrame(summary)
    assert len(table) == 300
    prev.save_csv(dest, '账户复核', table[table.case.eq('常规')])
    prev.save_csv(dest, '压力复核', table[table.case.ne('常规')])


if __name__ == '__main__':
    audit(Path(sys.argv[1]))
