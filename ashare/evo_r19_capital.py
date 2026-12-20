"""R19 连续账户的整手归因。金额为分，收益率、回撤和利用率为百分数。"""
import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import evo_r18 as prev
from .evo_r16_audit import split_pnl


def _account(capital, st, orders, daily):
    filled = orders.qty.gt(0)
    closed = orders[orders.pnl.notna()]
    opened = orders[filled & orders.pnl.isna()]
    assert opened.reason.eq('未结').all() and len(opened) == int(bool(st['issue']))
    floating = int(opened.floating.sum()) if len(opened) else 0
    realized = int(closed.pnl.sum())
    assert st['end'] == daily.equity.iloc[-1] == capital + realized + floating
    assert len(closed) == st['n'] and (filled == (orders.pnl.notna() | orders.reason.eq('未结'))).all()

    cut = (len(closed) + 19) // 20
    top = closed[closed.pnl.gt(0)].nlargest(cut, 'pnl')
    orders['trimmed_out'] = orders.index.isin(top.index)
    assert top.pnl.sum() == st['top']
    repair = closed[closed.key.eq('N') & closed.end.str.startswith('2025-')]
    excess = (-closed.pnl - closed.reserved).clip(lower=0)
    np.testing.assert_array_equal(excess, closed.excess)
    assert excess.gt(0).sum() == st['beyond']

    dd = 100 * (1 - daily.equity / daily.peak)
    trough = dd.idxmax()
    assert abs(dd.at[trough] - st['drawdown']) < 1e-9
    peak = daily.at[trough, 'peak']
    prior = daily.loc[:trough, 'equity']
    peak_idx = prior[prior.eq(peak)].index[-1]
    after = daily.loc[trough:, 'equity']
    recovery = after[after.ge(peak)].first_valid_index()
    return dict(**{k: v for k, v in st.items() if k != 'counts'}, realized=realized,
                floating=floating, open_n=len(opened), trimmed_profit=st['end']-capital-st['top'],
                repair_2025_n=len(repair), repair_2025_pnl=int(repair.pnl.sum()),
                excess=int(excess.sum()), max_excess=int(excess.max()) if len(excess) else 0,
                over_1pct=int((-100*closed.pnl > closed.equity).sum()),
                peak_day=daily.at[peak_idx, 'day'], trough=daily.at[trough, 'day'],
                drawdown_loss=peak-daily.at[trough, 'equity'],
                recovery=daily.at[recovery, 'day'] if recovery is not None else '',
                recovery_days=recovery-trough if recovery is not None else None)


def _pair(left, right, base, new):
    pair = split_pnl(left[left.pnl.notna()], right[right.pnl.notna()])
    both = pair['_merge'].eq('both')
    pair['common_qty'] = pair[['qty_base', 'qty_new']].min(axis=1).where(both, 0)
    pair['replacement'] = pair.delta.where(~both, 0)
    totals = {k: int(pair[k].sum()) for k in ('same_lot', 'lot_change', 'replacement')}
    floating_delta = new['floating'] - base['floating']
    delta = new['end'] - base['end']
    assert sum(totals.values()) == pair.delta.sum() == delta - floating_delta
    return pair, dict(**totals, floating_delta=floating_delta, end_delta=delta,
                      trimmed_delta=new['trimmed_profit']-base['trimmed_profit'],
                      repair_2025_delta=new['repair_2025_pnl']-base['repair_2025_pnl'])


def run(dest: Path):
    from . import evo_r19 as r

    r.check(dest)
    capital_grid = json.loads((dest.parent/'registration.json').read_bytes())['capital']
    assert capital_grid == list(range(1_500_000, 2_500_001, 100_000))
    ref = pd.read_csv(dest/'连续权益.csv', index_col='day')
    original = pd.read_csv(dest/'连续订单.csv', converters={'rules': str})
    ordinary = original[original.case.eq('常规')].groupby('mode')
    results = json.loads((dest/'results.json').read_bytes())['连续']
    px = prev.base.Panel(*prev.study.history.load_bars(prev.study.history.ROOT))
    a, b = px.days.index(ref.index[0]), px.days.index(ref.index[-1]) + 1
    assert px.days[a:b] == ref.index.tolist()
    _, _, _, books = r.books(px, '连续', a, b)
    accounts, orders_out, comparisons, pairs = [], [], [], []
    for capital in capital_grid:
        group = {}
        for name in r.MODES:
            mode = name if name in r.CONTROLS else r.W
            st, nav, rows, _, ledger = prev.replay(px, books[name], a, b, mode, capital=capital)
            orders = pd.DataFrame(rows)
            if capital == prev.CAP:
                np.testing.assert_array_equal(nav, ref[name])
                saved = ordinary.get_group(name).reset_index(drop=True)
                pd.testing.assert_frame_equal(orders, saved[orders.columns], check_exact=True, check_dtype=False)
                assert all(value == results[name][key] for key, value in st.items()), name
            account = _account(capital, st, orders, pd.DataFrame(ledger))
            group[name] = orders, account
            accounts.append(dict(capital=capital, mode=name, **account))
            orders_out.append(orders.assign(capital=capital, mode=name))
        for name, (orders, account) in group.items():
            for reference in (r.W, prev.BASE):
                if reference == name:
                    continue
                left, base = group[reference]
                pair, totals = _pair(left, orders, base, account)
                meta = dict(capital=capital, mode=name, reference=reference)
                comparisons.append(dict(**meta, **totals))
                pairs.append(pair.assign(**meta))
    for title, frame in [('整手敏感性', pd.DataFrame(accounts)), ('整手订单', pd.concat(orders_out)),
                         ('整手配对汇总', pd.DataFrame(comparisons)), ('整手配对明细', pd.concat(pairs))]:
        prev.save_csv(dest, title, frame.convert_dtypes())
