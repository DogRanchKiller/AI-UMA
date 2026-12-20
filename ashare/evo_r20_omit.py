"""R20 连续两万元账户的逐笔遗漏与盈利集中度。金额为分，收益和回撤为百分数。"""
from collections import defaultdict
from math import ceil
from pathlib import Path

import pandas as pd

from . import evo_r18 as prev
from . import evo_r20 as r


TARGETS = [('2024-09-05', 'sz000948', 'N'), ('2025-07-14', 'sz002940', 'C2')]


def metrics(st):
    values = {k: st[k] for k in ('end', 'cagr', 'drawdown', 'streak', 'pause', 'issue')}
    values['passed'] = st['cagr'] > 5 and st['drawdown'] <= 5.25 and not st['pause'] and not st['issue']
    return values


def filled(orders):
    trades = [x for x in orders if x['qty'] > 0]
    indexed = {(x['signal'], x['code'], x['key']): x for x in trades}
    assert len(indexed) == len(trades)
    return indexed


def omit_account(px, book, a, b, name, out):
    trade_mode = r.trade_mode(name)
    lookup = {(px.days[s.i], px.codes[s.j], s.key): s for group in book.values() for s in group}
    st, nav, orders, _, _ = prev.replay(px, book, a, b, trade_mode)
    original = filled(orders)
    assert not st['issue'] and len(original) == st['n']
    paths = {}
    for key, order in original.items():
        alt, _, trades, _, _ = prev.replay(px, book, a, b, trade_mode, omit={lookup[key]})
        after = filled(trades)
        assert key not in after
        added = sum(after[k].get('pnl', 0) for k in after.keys() - original.keys())
        lost = sum(original[k]['pnl'] for k in original.keys() - after.keys())
        common = sum(after[k].get('pnl', 0) - original[k]['pnl'] for k in original.keys() & after.keys())
        floating = sum(x.get('floating', 0) for x in after.values())
        contribution = st['end'] - alt['end']
        assert contribution == lost - added - common - floating
        direct = sum(k[2] != 'N' and order['day'] <= k[0] < order['end'] for k in after)
        row = dict(mode=name, signal=key[0], code=key[1], key=key[2], qty=order['qty'], pnl=order['pnl'],
                   contribution=contribution, added=added, lost=lost, common=common, floating=floating,
                   direct=direct, dd_change=st['drawdown'] - alt['drawdown'], **metrics(alt))
        paths[key] = row
        if row['pnl'] * contribution < 0:
            kind = '盈利却拖累' if row['pnl'] > 0 else '亏损却有益'
            out['贡献反例'].append(dict(row, kind=kind))
    out['逐笔贡献'].extend(paths.values())

    exposed = target_passed = 0
    for key in TARGETS:
        if key in paths:
            row = paths[key]
            exposed += 1
            target_passed += int(row['passed'])
            out['指定信号遗漏'].append(dict(row, status='成交'))
        else:
            out['指定信号遗漏'].append(dict(mode=name, signal=key[0], code=key[1], key=key[2], status='无暴露'))
    n = len(paths)
    passed = sum(row['passed'] for row in paths.values())
    meets_ratio = n > 0 and 100 * passed >= 95 * n
    out['遗漏汇总'].append(dict(mode=name, n=n, passed=passed, pass_rate=passed/n if n else None,
                                pass_95=meets_ratio, target_exposed=exposed, target_passed=target_passed,
                                omit_pass=meets_ratio and target_passed == exposed))

    winners = sorted((k for k in original if original[k]['pnl'] > 0), key=lambda k: -original[k]['pnl'])
    for cut, count in [('1笔', 1), ('3笔', 3), ('5%', ceil(n/20)), ('10%', ceil(n/10))]:
        chosen = winners[:count]
        removed = sum(original[k]['pnl'] for k in chosen)
        if len(chosen) == 1:
            alt_metrics = {k: paths[chosen[0]][k] for k in metrics(st)}
        else:
            alt = prev.replay(px, book, a, b, trade_mode, omit={lookup[k] for k in chosen})[0] if chosen else st
            alt_metrics = metrics(alt)
        end = st['end'] - removed
        out['集中度'].append(dict(mode=name, cut=cut, count=len(chosen), signals='|'.join('/'.join(k) for k in chosen),
                               removed=removed, direct_end=end, direct_net=100*(end/prev.CAP-1),
                               share=100*removed/(st['end']-prev.CAP) if st['end'] > prev.CAP else None,
                               **alt_metrics))
    return nav


def check_r19(out):
    paths = pd.DataFrame(out['逐笔贡献'])
    concentrations = pd.DataFrame(out['集中度'])
    for table, current, keys in (
        ('逐笔贡献', paths[paths.key.eq('N')], ['mode', 'signal', 'code']),
        ('替代成交遗漏', paths, ['mode', 'signal', 'code', 'key']),
        ('集中度', concentrations, ['mode', 'cut']),
    ):
        old = pd.read_csv(r.OLD/f'{table}.csv', keep_default_na=False, float_precision='round_trip')
        if 'label' in old:
            old = old[old.label.eq('连续')].drop(columns='label')
        old = old[old['mode'].isin(r.CONTROLS)].set_index(keys, verify_integrity=True).sort_index()
        new = current[current['mode'].isin(r.CONTROLS)].set_index(keys, verify_integrity=True).sort_index()
        if table == '替代成交遗漏':
            new = new.loc[old.index]
        pd.testing.assert_frame_equal(new[old.columns], old, check_dtype=False, check_exact=True)
        out['遗漏R19复核'].append(dict(table=table, matched=len(old)))


def run(dest: Path):
    r.check(dest)
    ref = pd.read_csv(r.OLD/'连续权益.csv')
    px = prev.base.Panel(*prev.study.history.load_bars(prev.study.history.ROOT))
    a, b = px.days.index(ref.day.iloc[0]), px.days.index(ref.day.iloc[-1]) + 1
    assert px.days[a:b] == ref.day.tolist()
    _, _, _, books = r.books(px, '连续', a, b)
    out = defaultdict(list)
    for name in r.MODES:
        nav = omit_account(px, books[name], a, b, name, out)
        if name in r.CONTROLS:
            assert (nav == ref[name].to_numpy()).all(), name
    check_r19(out)
    counter_columns = [*out['逐笔贡献'][0], 'kind']
    out['贡献反例'] = pd.DataFrame(out['贡献反例'], columns=counter_columns)
    for table, rows in out.items():
        prev.save_csv(dest, table, rows)
