"""R20 日线案例与半量成交归因。金额和价格均为分，交易按确认日、代码、类型配对。"""
import json
from collections import defaultdict
from pathlib import Path

import pandas as pd

from .evo_r16_audit import split_pnl
from .evo_r18 import CAP, save_csv
from .evo_r19_cases import year_cases


KEY = ['signal', 'code', 'key']
IMPORTANT = [('2024-09-05', 'sz000948', 'N'), ('2025-07-14', 'sz002940', 'C2')]


def _closed(orders, stats):
    done = orders[orders.qty.gt(0)]
    assert not stats['issue'] and len(done) == stats['n']
    assert done.pnl.notna().all() and orders.loc[orders.qty.eq(0), 'pnl'].isna().all()
    assert done.pnl.eq(done.qty * (done.sale - done.entry) + done.credit - done.fees).all()
    assert CAP + done.pnl.sum() == stats['end']
    return done


def _repair(done):
    return done[done.key.eq('N') & done.end.str.startswith('2025-', na=False)].set_index(KEY)


def _repair_cases(label, name, done, reference, screen, out):
    repair = _repair(done)
    fields = ['day', 'end', 'qty', 'entry', 'sale', 'fees', 'pnl', 'reason', 'excess',
              'weak', 'quality', 'falling', 'streak_before']
    pair = reference[fields].add_prefix('main_').join(repair[fields], how='outer', validate='one_to_one')
    screen = screen.rename(columns={'weak': 'signal_weak', 'quality': 'signal_quality'})
    rows = pair.reset_index().merge(screen, on=['signal', 'code'], how='left', validate='one_to_one', indicator=True)
    assert rows['_merge'].eq('both').all() and rows.loc[rows.qty.notna(), 'accepted'].all()
    if {'high', 'low'} <= set(rows):
        rows['top_quarter'] = 4 * (rows.close - rows.low) >= 3 * (rows.high - rows.low)
    rows['dense'] = rows.recent.ge(2)
    rows['above_prior_peak_cents'] = rows.close - rows.prior_peak
    rows['pnl_delta'] = rows.pnl.fillna(0) - rows.main_pnl.fillna(0)
    assert rows.pnl_delta.sum() == repair.pnl.sum() - reference.pnl.sum()
    rows['account_status'] = '共同成交'
    rows.loc[rows.main_qty.isna(), 'account_status'] = '本方案独有成交'
    rows.loc[rows.qty.isna() & rows.accepted, 'account_status'] = '入选未在本年结算'
    rows.loc[~rows.accepted, 'account_status'] = '筛除'
    rows['case_effect'] = '持平'
    rows.loc[rows.pnl_delta.gt(0), 'case_effect'] = '改善'
    rows.loc[rows.pnl_delta.lt(0), 'case_effect'] = '拖累'
    out['2025修复确认环境'].extend(rows.drop(columns='_merge').assign(label=label, mode=name).to_dict('records'))
    out['2025修复对照'].append(dict(label=label, mode=name, n=len(repair), pnl=int(repair.pnl.sum()),
        wins=int(repair.pnl.gt(0).sum()), losses=int(repair.pnl.lt(0).sum()), main_n=len(reference),
        main_pnl=int(reference.pnl.sum()), delta=int(rows.pnl_delta.sum()),
        improved=int(rows.pnl_delta.clip(lower=0).sum()), impaired=int(rows.pnl_delta.clip(upper=0).sum())))


def _half_cases(label, name, regular, half, done, half_done, stats, out):
    meta = dict(label=label, mode=name)
    paired = split_pnl(done, half_done)
    both = paired['_merge'].eq('both')
    lost = paired['_merge'].eq('left_only')
    added = paired['_merge'].eq('right_only')
    paired['replacement'] = paired.delta.where(~both, 0)
    paired['half_order_reason'] = half.set_index(KEY).reason.reindex(pd.MultiIndex.from_frame(paired[KEY])).to_numpy()
    paired['half_order_reason'] = paired.half_order_reason.fillna('未委托')
    assert paired.delta.eq(paired.same_lot + paired.lot_change + paired.replacement).all()
    delta = stats['stress']['半量成交']['end'] - stats['end']
    assert paired.delta.sum() == delta
    out['半量配对明细'].extend(paired.assign(**meta).to_dict('records'))
    zero = half[half.qty.eq(0)][KEY + ['day', 'planned_qty', 'reason']].merge(
        regular[KEY + ['qty', 'pnl']].rename(columns={'qty': 'regular_qty', 'pnl': 'regular_pnl'}),
        on=KEY, how='left', validate='one_to_one')
    out['半量零成交'].extend(zero.assign(**meta).to_dict('records'))
    out['半量归因'].append(dict(**meta, regular_n=len(done), half_n=len(half_done),
        regular_end=stats['end'], half_end=stats['stress']['半量成交']['end'], delta=delta,
        same_lot=int(paired.same_lot.sum()), lot_change=int(paired.lot_change.sum()),
        lost_n=int(lost.sum()), lost_effect=int(paired.loc[lost, 'delta'].sum()),
        added_n=int(added.sum()), added_effect=int(paired.loc[added, 'delta'].sum()),
        replacement=int(paired.replacement.sum()), zero_n=len(zero),
        below_lot=int(zero.reason.eq('半量不足一手').sum())))
    for signal, code, key in IMPORTANT:
        row = dict(**meta, signal=signal, code=code, key=key)
        for side, orders in [('regular', regular), ('half', half)]:
            target = orders[orders.signal.eq(signal) & orders.code.eq(code) & orders.key.eq(key)]
            assert len(target) <= 1
            row[side + '_reason'] = target.reason.iat[0] if len(target) else '未委托'
            if target.empty:
                held = orders[orders.qty.gt(0) & orders.day.le(signal) & orders.end.gt(signal)]
                other = orders[orders.signal.eq(signal)]
                if len(held):
                    row[side + '_holding'] = held.code.iat[0]
                if len(other):
                    row[side + '_other_order'] = other.code.iat[0]
            row[side + '_qty'] = int(target.qty.iat[0]) if len(target) else 0
            row[side + '_pnl'] = int(target.pnl.iat[0]) if row[side + '_qty'] else None
        out['半量关键错过'].append(row)


def run(dest: Path):
    from . import evo_r20 as r

    r.check(dest)
    results = json.loads((dest/'results.json').read_bytes())
    out = defaultdict(list)
    for label in ('连续', '后段'):
        orders = pd.read_csv(dest/f'{label}订单.csv')
        groups = orders.groupby(['mode', 'case'])
        nav = pd.read_csv(dest/f'{label}权益.csv', index_col='day')
        screen = pd.read_csv(dest/f'{label}筛选.csv')
        if 'key' in screen:
            screen = screen[screen.key.eq('N')]
        screens = screen.groupby('mode')
        reference = _repair(groups.get_group((r.MAIN, '常规')))
        for name in r.MODES:
            regular = groups.get_group((name, '常规'))
            half = groups.get_group((name, '半量成交'))
            stats = results[label][name]
            done = _closed(regular, stats)
            half_done = _closed(half, stats['stress']['半量成交'])
            assert nav[name].iloc[-1] == stats['end']
            year_cases(label, name, nav[name], done, out)
            _repair_cases(label, name, done, reference, screens.get_group(name).drop(columns='mode'), out)
            _half_cases(label, name, regular, half, done, half_done, stats, out)
    for title, rows in out.items():
        save_csv(dest, title, pd.DataFrame(rows).convert_dtypes())
