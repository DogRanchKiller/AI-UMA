"""python -m ashare.lab.lookahead YYYY-MM-DD。只读截断复算，不进版本登记。"""
import argparse

import pandas as pd

from . import adaptive, challengers, environment, learning, position, sample, shortlist


def _snapshot(ctx, cutoff):
    days, panel = ctx['calendar'], ctx['panel']
    ctx['results'] = {'2': environment.run(ctx)}
    rows, records, _, _ = adaptive.study(ctx, shortlist.Tape(ctx))
    ranks = {}
    with challengers.blas_limit():
        learning._walk_forward(panel, days, ctx['day'], {}, rankings=ranks)
    stage = position.run(ctx)
    signals, runners = position._signals(panel, days)
    # 只在全量运行完成后截取用于比较的数据，不比较当时尚未成熟的收益标签。
    prefix = rows.loc[rows.date <= cutoff, ['date', 'code', 'state', *adaptive.BASE, *adaptive.EXTRA]].copy()
    decisions = {days[i]: r for i, r in records.items() if days[i] <= cutoff}
    maps = {'三日决策': decisions, '五日岭回归前十': ranks, '突破首选': signals, '突破次选': runners}
    for key in position.CASES:
        maps[key] = {r['day']: r for r in stage['attribution'][key]['daily']}
        trades = {}
        for trade in stage['losses'][key]['trades']:
            for fill in trade['fills']:
                trades.setdefault(fill['day'], []).append((trade['code'], fill))
        maps[key + '成交'] = trades
    return prefix, {k: {d: v for d, v in series.items() if d <= cutoff} for k, series in maps.items()}


def check(cutoff, data=None):
    ctx = sample.load(data)
    days = ctx['calendar']
    if cutoff not in days[:-learning._WAIT] or cutoff < ctx['panel'].date.min():
        raise ValueError('请选择有样本且距末日至少九个交易日的截断日')
    full_rows, full = _snapshot(ctx, cutoff)
    del ctx
    short = sample.load(data, through=cutoff)
    if short['calendar'] != days[:days.index(cutoff) + 1]:
        raise ValueError('截断前后市场日历不一致')
    rows, replay = _snapshot(short, cutoff)
    pd.testing.assert_frame_equal(full_rows, rows, rtol=1e-9, atol=1e-9)
    for key, expected in full.items():
        actual = replay[key]
        # 五日历史验证略过末尾未成熟九日，但截断当日有独立的收盘排名。
        if key == '五日岭回归前十':
            for day in short['calendar'][-learning._WAIT:-1]:
                expected.pop(day, None)
        for day in sorted(expected.keys() | actual.keys()):
            if expected.get(day) != actual.get(day):
                raise ValueError(f'{day} {key} 有差异，全量 {expected.get(day)}，截断 {actual.get(day)}')
    return {key: len(values) for key, values in replay.items()}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cutoff')
    args = parser.parse_args()
    counts = check(args.cutoff)
    print(args.cutoff, '截断复算一致，各项可比日数（0 表示无样本）', counts)
