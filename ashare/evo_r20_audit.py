"""用封存信号、确认日行情和逐日流水独立核对 R20。"""
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

from . import evo_r18 as replay
from . import evo_r19 as prior
from . import evo_r19_audit as audit19


def selection(px, base_book, filters, dense, screen, originals):
    """按过滤前的原信号日期判定密集期，保留封存首位和同日次序。"""
    original_days = {day for day, rows in base_book.items() if any(s.key != 'N' for s in rows)}
    repair_days = set()
    expected = {}
    book = {}
    offset = -1 if filters == 'L' else 1 if filters == 'S' else 0
    for day, rows in base_book.items():
        selected = []
        for s in rows:
            i, j = s.i, s.j
            assert px.days[i] == day and px.codes[j] == s.code
            close = int(px.close[i, j])
            if s.key == 'N':
                recent = len(original_days.intersection(px.days[i-5:i]))
                peak = int(px.close[i-5:i, j].max())
                keep = not dense or recent < 2 or close >= peak + offset
                if 'N' in filters:
                    keep = keep and 4*close >= 3*int(px.high[i, j]) + int(px.low[i, j])
                if keep:
                    repair_days.add(day)
            else:
                assert s.key in ('E1', 'C2')
                keep = True
                if s.key == 'E1' and 'T' in filters:
                    keep = s.quality or close >= px.ma5[i, j]
                if s.key == 'C2' and 'P' in filters:
                    keep = s.quality or not s.weak
                expected[day, s.code, s.key] = bool(keep)
            if keep:
                selected.append(s)
        if selected:
            book[day] = selected

    assert screen.accepted.dtype == bool and originals.accepted.dtype == bool
    assert set(screen.index[screen.accepted]) == repair_days
    observed = originals.set_index(['signal', 'code', 'key'], verify_integrity=True).accepted
    assert observed.to_dict() == expected
    return book


def check_years(days, equity, orders, annual, st):
    closed = orders.loc[orders.pnl.notna(), ['end', 'pnl']].to_dict('records')
    years = replay.v.v.annual_stats(days, equity.to_numpy(), closed)
    report = annual.set_index('year', verify_integrity=True)
    assert set(years) == set(st['annual']) == set(report.index.astype(str))
    for year, values in years.items():
        np.testing.assert_allclose(report.loc[int(year), list(values)].astype(float),
                                   list(values.values()), rtol=0, atol=1e-9)
        assert abs(values['net'] - st['annual'][year]) < 1e-9


def audit(dest: Path):
    from . import evo_r20 as r

    r.check(dest)
    results = json.loads((dest/'results.json').read_bytes())
    assert set(results) == set(replay.m.LABELS)
    cases = ('常规', *replay.study.STRESS)
    expected = {(name, case) for name in r.MODES for case in cases}
    summary = []
    for source, labels in [(replay.study.history.ROOT, replay.m.LABELS[:4]),
                           (replay.m.r.r6.OLD/'holdout', replay.m.LABELS[4:])]:
        px = replay.base.Panel(*replay.study.history.load_bars(source))
        loc = {day: i for i, day in enumerate(px.days)}
        for label in labels:
            group = results[label]
            assert set(group) == set(r.MODES)
            signals = pd.read_csv(replay.OLD/f'{label}信号.csv')
            archived = pd.read_csv(r.OLD/f'{label}筛选.csv').groupby('mode')
            orders, events, ledger, nav, screen, originals, annual = [
                pd.read_csv(dest/f'{label}{n}.csv') for n in ('订单', '持仓', '资金', '权益', '筛选', '原信号', '年度')]
            old_nav = pd.read_csv(r.OLD/f'{label}权益.csv')
            assert nav.day.tolist() == old_nav.day.tolist() == px.days[loc[nav.day.iloc[0]]:loc[nav.day.iloc[-1]]+1]
            np.testing.assert_array_equal(nav[r.CONTROLS], old_nav[r.CONTROLS])
            sample, old = [pd.read_csv(folder/f'{label}随机.csv', keep_default_na=False, float_precision='round_trip')
                           for folder in (dest, r.OLD)]
            audit19.check_random(sample, old, group, r.MODES, r.CONTROLS, r.NEW, label)

            codes = [c[:2]+'.'+c[2:] for c in orders.code.unique()]
            bars = pd.read_parquet(source/'daily_bs.parquet', columns=['date', 'code', 'close', 'preclose', 'open', 'low', 'isST'],
                filters=[('code', 'in', codes), ('tradestatus', '==', 1), ('date', '>=', nav.day.iloc[0]), ('date', '<=', nav.day.iloc[-1])])
            prices = {(x.date, x.code.replace('.', '')): x for x in bars.itertuples()}
            od, ev, funds = [t.groupby(['mode', 'case']) for t in (orders, events, ledger)]
            assert set(funds.groups) == expected and set(od.groups) <= expected and set(ev.groups) <= expected
            assert set(screen['mode']) == set(originals['mode']) == set(annual['mode']) == set(r.MODES)
            base_books = {}
            for name, filters in r.MODES.items():
                dense = name == r.MAIN or name in r.NEW
                trade = prior.W if dense else name
                assert r.trade_mode(name) == trade
                rules = replay.MODES[trade]
                reference = archived.get_group(trade).set_index('signal').sort_index()
                if trade not in base_books:
                    base_books[trade] = audit19.selection(px, signals, reference, rules, '')
                current = screen[screen['mode'].eq(name)].set_index('signal', verify_integrity=True).sort_index()
                fields = ['code', 'recent', 'close', 'ma10', 'ma5_change']
                pd.testing.assert_frame_equal(current[fields], reference[fields], check_exact=True)
                book = selection(px, base_books[trade], filters, dense, current, originals[originals['mode'].eq(name)])
                assert set(book) <= set(nav.day.iloc[:-25])
                assert set(group[name]['stress']) == set(cases[1:])
                for case in cases:
                    key = (name, case)
                    g = funds.get_group(key)
                    o = od.get_group(key) if key in od.groups else orders.iloc[:0]
                    e = ev.get_group(key) if key in ev.groups else events.iloc[:0]
                    st = group[name] if case == '常规' else group[name]['stress'][case]
                    assert not st['issue'] or label == '旧档'
                    np.testing.assert_array_equal(g.day, nav.day)
                    row = audit19.check_account(px, loc, prices, book, rules, case, o, e, g, st)
                    if case == '常规':
                        np.testing.assert_array_equal(g.equity, nav[name])
                        check_years(nav.day, nav[name], o, annual[annual['mode'].eq(name)], st)
                    summary.append(dict(label=label, mode=name, case=case, **row))
            print(label, '复核通过', flush=True)
        del px
    table = pd.DataFrame(summary)
    assert len(table) == 300
    replay.save_csv(dest, '账户复核', table[table.case.eq('常规')])
    replay.save_csv(dest, '压力复核', table[table.case.ne('常规')])


if __name__ == '__main__':
    audit(Path(sys.argv[1]))
