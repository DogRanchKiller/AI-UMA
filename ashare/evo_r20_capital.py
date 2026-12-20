"""R20 的整手本金敏感性和两万元连续账户的滚动三年观察。金额均为分。"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r18 as prev
from .evo_r19_capital import _account, _pair


def _windows(equity):
    days = pd.DatetimeIndex(equity.index)
    assert days.is_monotonic_increasing and days.is_unique
    assert set(days.year) == set(range(2018, 2027))
    rows = []
    for year in range(2018, 2025):
        first = days.searchsorted(pd.Timestamp(year, 1, 1))
        stop = days.searchsorted(pd.Timestamp(year + 3, 1, 1))
        # 后续窗口从上一年末收盘计时计价，包含跨年第一天的盈亏。
        start = first - 1 if first else 0
        path = equity.iloc[start:stop]
        span = (days[stop - 1] - days[start]).days / 365.2425
        rows.append(dict(window=f'{year}–{year + 2}', start=path.index[0], end=path.index[-1],
                         start_equity=path.iloc[0], end_equity=path.iloc[-1],
                         cagr=100 * ((path.iloc[-1] / path.iloc[0]) ** (1 / span) - 1),
                         drawdown=100 * (1 - path / path.cummax()).max()))
    return rows


def _check_orders(orders, saved):
    saved = saved.drop(columns=['mode', 'case', 'capital'], errors='ignore').reset_index(drop=True)
    # 合并多账户的 CSV 可含仅其他账户出现的列。
    assert saved[saved.columns.difference(orders.columns)].isna().all().all()
    pd.testing.assert_frame_equal(orders, saved[orders.columns], check_exact=True, check_dtype=False)


def run(dest: Path):
    from . import evo_r20 as r

    r.check(dest)
    spec = json.loads((dest.parent / 'registration.json').read_bytes())
    grid = spec['capital']
    assert grid == list(range(1_500_000, 2_500_001, 100_000))
    ref = pd.read_csv(dest / '连续权益.csv', index_col='day')
    ordinary = pd.read_csv(dest / '连续订单.csv', converters={'rules': str}).query("case == '常规'").groupby('mode')
    results = json.loads((dest / 'results.json').read_bytes())['连续']
    old_orders = pd.read_csv(r.OLD / '整手订单.csv', converters={'rules': str}).groupby(['capital', 'mode'])
    old_accounts = pd.read_csv(r.OLD / '整手敏感性.csv', float_precision='round_trip',
                               converters=dict.fromkeys(('pause', 'issue', 'recovery'), str))
    px = prev.base.Panel(*prev.study.history.load_bars(prev.study.history.ROOT))
    a, b = px.days.index(ref.index[0]), px.days.index(ref.index[-1]) + 1
    assert px.days[a:b] == ref.index.tolist()
    _, _, _, books = r.books(px, '连续', a, b)

    accounts, all_orders, comparisons, pairs, windows = [], [], [], [], []
    for capital in grid:
        group = {}
        for name in r.MODES:
            st, nav, rows, _, ledger = prev.replay(px, books[name], a, b, r.trade_mode(name), capital=capital)
            orders = pd.DataFrame(rows)
            if capital == prev.CAP:
                np.testing.assert_array_equal(nav, ref[name])
                _check_orders(orders, ordinary.get_group(name))
                assert all(value == results[name][key] for key, value in st.items()), name
                windows.extend(dict(mode=name, **row) for row in _windows(ref[name]))
            account = _account(capital, st, orders, pd.DataFrame(ledger))
            if name in r.CONTROLS:
                _check_orders(orders, old_orders.get_group((capital, name)))
            passed = st['cagr'] > 5 and st['drawdown'] <= 5.25 and not st['pause'] and not st['issue']
            accounts.append(dict(capital=capital, mode=name, **account, passed=passed))
            all_orders.append(orders.assign(capital=capital, mode=name))
            group[name] = orders, account
        for name, (orders, account) in group.items():
            for reference in (prev.BASE, r.MAIN):
                if reference == name:
                    continue
                left, base = group[reference]
                pair, totals = _pair(left, orders, base, account)
                meta = dict(capital=capital, mode=name, reference=reference)
                comparisons.append(dict(**meta, **totals))
                pairs.append(pair.assign(**meta))

    accounts = pd.DataFrame(accounts)
    controls = accounts[accounts['mode'].isin(r.CONTROLS)][old_accounts.columns]
    old = old_accounts[old_accounts['mode'].isin(r.CONTROLS)]
    keys = ['capital', 'mode']
    pd.testing.assert_frame_equal(controls.set_index(keys).sort_index(), old.set_index(keys).sort_index(),
                                  check_dtype=False, check_exact=True)
    passes = accounts.pivot(index='mode', columns='capital', values='passed').loc[list(r.MODES)]
    summary = pd.DataFrame({'capital_hits': passes.sum(axis=1),
                            'central_pass': passes[[1_900_000, 2_000_000, 2_100_000]].all(axis=1)})
    summary['passed'] = (summary.capital_hits >= spec['minimum_capital_hits']) & summary.central_pass
    for title, frame in [('整手敏感性', accounts), ('整手订单', pd.concat(all_orders)),
                         ('整手配对汇总', pd.DataFrame(comparisons)), ('整手配对明细', pd.concat(pairs)),
                         ('本金达标汇总', summary.reset_index()), ('滚动三年', pd.DataFrame(windows))]:
        prev.save_csv(dest, title, frame.convert_dtypes())
