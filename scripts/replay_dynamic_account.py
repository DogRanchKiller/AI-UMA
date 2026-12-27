"""本地 RISK-1226 原件 → 动态账户探索性联验，不写登记或正式账本。"""
import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

from ashare import evo_history, evo_trials, patterns
from ashare.dynamic_account import Account, Bar, Idea


TOPICS = ('S04', 'S10', 'S11', 'S16')


def prepare(data):
    root = data / 'research'
    folder = root / 'evo-history'
    old = root / 'risk-1226'
    inputs = json.loads((old / 'inputs.json').read_bytes())['files']
    signals = {t: root / 'm3b-1225' / ('round3-1226' if t == 'S16' else 'round2-1226')
               / t / 'calc/candidates.csv' for t in TOPICS}
    hashes = {}
    for file in [*signals.values(), folder / 'bars.parquet', folder / 'suspended.parquet',
                 old / '成交路径.csv', old / '窗口.csv']:
        key = 'data/' + file.relative_to(data).as_posix()
        with file.open('rb') as stream:
            hashes[key] = hashlib.file_digest(stream, 'sha256').hexdigest()
        if file.parent != old and hashes[key] != inputs[key]:
            raise ValueError(f'与历史登记摘要不符 {key}')
    frame = pd.read_parquet(folder / 'bars.parquet', columns=[
        'date', 'code', 'open', 'close', 'low', 'preclose', 'lu', 'ld', 'amount', 'isST', 'n', *patterns.PATTERNS])
    prices = evo_history.Prices(frame, pd.read_parquet(folder / 'suspended.parquet'))
    days = prices.days
    ids = {day: i for i, day in enumerate(days)}
    amount = np.full_like(prices.close, np.nan)
    low = np.full_like(prices.close, np.nan)
    positions = frame.date.map(ids).to_numpy(), frame.code.map(prices.index).to_numpy()
    amount[positions], low[positions] = frame.amount, frame.low
    del frame
    batches = defaultdict(dict)
    quotes = defaultdict(dict)
    reference = []
    for topic, file in signals.items():
        rows = pd.read_csv(file)
        for day, group in rows[rows.group == 'A'].groupby('date'):
            i = ids[day]
            if i + 2 >= len(days):
                continue
            codes = sorted(group.code, key=lambda c: hashlib.sha256((c + day).encode()).digest())[:4]
            ideas = []
            through = i + 1
            gap = ''
            for code in codes:
                j = prices.index[code]
                if not prices.market[i, j]:
                    raise ValueError(f'信号日不在合格市场 {day} {code}')
                limit = round(patterns._limit(prices.close[i, j], 1.10) * 100)
                ideas.append(Idea(code, limit, math.floor(amount[i, j])))  # 元的 1% 换成分
                start = i + 1
                path = ([], False) if prices.st[start, j] else evo_trials._path(
                    prices.quotes(code, start, len(days)), code, 1)
                if path is None:
                    gap = code
                values = path[0] if path else []
                through = max(through, i + len(values))
                reference.append(dict(topic=topic, date=day, code=code, buy_date=days[start] if values else None,
                                      buy=prices.open[start, j] if values else None,
                                      sell_date=days[i + len(values)] if values else None,
                                      gross=values[-1] if values else None,
                                      status='未结算' if gap == code else '已结算' if values else '留现'))
                for k in range(start, start + max(1, len(values))):
                    if prices.halt[k, j]:
                        quotes[k][code] = None
                    elif np.isfinite(prices.open[k, j]):
                        fields = (prices.open, prices.close, prices.preclose, prices.lu, prices.ld)
                        quotes[k][code] = Bar(*(round(f[k, j] * 100) for f in fields), st=bool(prices.st[k, j]),
                                              low=round(low[k, j] * 100))
            batches[topic][i] = (ideas, through, gap)
    keys = ['topic', 'date', 'code']
    actual = pd.DataFrame(reference).set_index(keys).sort_index()
    expected = pd.read_csv(old / '成交路径.csv').set_index(keys).sort_index()
    pd.testing.assert_frame_equal(actual, expected, atol=1e-12, rtol=0.)
    return prices, batches, quotes, actual, hashes


def replay(prices, batches, quotes, start, end, friction, capital, benchmarks):
    days = prices.days
    account = Account(capital, friction_bp=friction)
    through = start - 1
    gap = ''
    selected = {}
    for i in range(start, end):
        ideas = ()
        if i > through and i + 2 < end and i in batches:
            ideas, through, missing = batches[i]
            if missing:
                gap = f'{days[i]} {missing}'
                ideas = ()
            else:
                selected[days[i]] = i
        snap = account.step(days[i], quotes.get(i, {}), ideas)
        assert snap['cash'] >= snap['reserved'] >= 0
        if gap:
            break
    summary = account.summary()
    filled = defaultdict(list)
    for row in account.orders:
        if 'bought' in row:
            assert row['risk'] <= row['planned'] and row['qty'] % 100 == 0
            assert 'sold' not in row or row['sold'] > row['bought']
            filled[row['signal']].append(row)
    closed = []
    for signal, orders in filled.items():
        if any('sold' not in r for r in orders):
            continue
        i = selected[signal]
        if i not in benchmarks:
            benchmarks[i] = prices.benchmark(i, 1)
        closed.append(dict(signal=signal, net=sum(r['pnl'] for r in orders) / orders[0]['equity'],
                           **benchmarks[i]))
    returns = sorted(r['net'] for r in closed)
    drop = min(math.ceil(.05 * len(returns)), sum(r > 0 for r in returns))
    if not account.held:
        assert account.cash == capital + sum(r.get('pnl', 0) for r in account.orders)
        assert math.isclose(math.prod(1 + x for x in returns) - 1, summary['net'], abs_tol=1e-10)
    summary.update(gap=gap, last=account.daily[-1]['date'], batches=len(selected), active=len(filled),
                   closed=len(closed), delayed=sum(r['blocked'] > 0 for r in account.orders),
                   trimmed=math.prod(1 + x for x in returns[:len(returns)-drop]) - 1 if returns else None,
                   reasons=json.dumps(summary['reasons'], ensure_ascii=False, sort_keys=True),
                   unfilled_reasons=json.dumps(summary['unfilled_reasons'], ensure_ascii=False, sort_keys=True))
    return account, summary, closed


def stress(capital):
    code = 'sz000001'
    idea = Idea(code, 1000, capital, distance_bp=100, reviewed=True, confirmed=True)
    result = {}
    for name, prices in [('连续跌停', [900, 810, 729, 656, 660]), ('恢复确认', [900, 970, 970, 970, 970])]:
        acc = Account(capital)
        acc.step('2026-12-11', {}, [idea])
        pre = 1000
        for i, close in enumerate(prices):
            opening = 1000 if i == 0 else close
            bar = Bar(opening, close, pre, (pre * 11 + 5) // 10, (pre * 9 + 5) // 10, low=min(opening, close))
            acc.step(f'2026-12-{14+i}', {code: bar}, [idea] if i in (1, 2, 3) else [],
                     manual_resume=name == '恢复确认' and i in (0, 3))
            pre = close
        result[name] = dict(summary=acc.summary(), daily=acc.daily, orders=acc.orders)
    return result


def run(data, capital):
    prices, batches, quotes, reference, hashes = prepare(data)
    out = data / 'release/joint-1226/account'
    out.mkdir(parents=True, exist_ok=True)
    reference.to_csv(out / 'paths.csv')
    days = prices.days
    first, split, stop = days.index('2018-01-02'), days.index('2023-12-21'), days.index('2026-12-18') + 1
    main, windows, orders, daily, paired = [], [], [], [], []
    exits = reference[['buy_date', 'sell_date', 'gross']].to_dict('index')
    checked_exits = 0
    benchmarks = {}
    prior = pd.read_csv(data / 'research/risk-1226/窗口.csv')
    prior = prior[prior.policy == '原暂停'].set_index(['topic', 'start', 'rate'])
    for topic in TOPICS:
        for name, a, b in [('前段', first, split), ('后段', split, stop), ('全期', first, stop)]:
            spans = [(a, b)]
            if name != '全期':
                spans.extend((i, i + 120) for i in range(a, b - 119, 60))
            for start, end in spans:
                for friction in (10, 30):
                    key = dict(topic=topic, part=name, start=days[start], end=days[end-1], friction_bp=friction)
                    acc, summary, closed = replay(prices, batches[topic], quotes, start, end, friction, capital, benchmarks)
                    for row in acc.orders:
                        if 'bought' not in row:
                            continue
                        ref = exits[topic, row['signal'], row['code']]
                        assert row['bought'] == ref['buy_date']
                        if 'sold' not in row:
                            assert ref['sell_date'] > key['end']
                            continue
                        assert ref['sell_date'] == row['sold']
                        assert abs(row['proceeds'] - row['gross'] * ref['gross']) <= .500001
                        checked_exits += 1
                    if end - start == 120:
                        old = prior.loc[topic, days[start], .003 if friction == 10 else .007]
                        assert old.end == days[end-1]
                        windows.append(dict(**key, **summary, prior_net=old.net, prior_mdd=old.mdd,
                                            prior_pause=old.pause, comparable=bool(summary['batches'] and not summary['gap'])))
                        assert old.paired == bool(summary['batches'] and not summary['gap'])
                    else:
                        main.append(dict(**key, **summary))
                    orders.extend(dict(**key, **{k: v for k, v in r.items() if k != '_value'}) for r in acc.orders)
                    daily.extend(dict(**key, **r) for r in acc.daily)
                    paired.extend(dict(**key, **r) for r in closed)
    for name, records in [('main', main), ('windows', windows), ('orders', orders), ('daily', daily), ('pairs', paired)]:
        pd.DataFrame(records).to_csv(out / f'{name}.csv', index=False, encoding='utf-8-sig')
    case, _, _ = replay(prices, batches['S11'], quotes, days.index('2024-11-22'),
                        days.index('2024-11-28') + 1, 10, capital, benchmarks)
    totals = []
    frame = pd.DataFrame(windows)
    for bp, g in frame[frame.comparable].groupby('friction_bp'):
        reasons = sum((Counter(json.loads(row)) for row in g.reasons), Counter())
        unfilled = sum((Counter(json.loads(row)) for row in g.unfilled_reasons), Counter())
        totals.append(dict(friction_bp=int(bp), windows=len(g), net_median=g.net.median(), mdd_max=g.mdd.max(),
                           paused=int(g.pause.notna().sum()), over_target=int((g.mdd > .10).sum()),
                           evaluated=int(g.evaluated.sum()), reasons=reasons,
                           attempted=int(g.attempted.sum()), unfilled_reasons=unfilled,
                           unfilled_rate=g.unfilled.sum() / g.attempted.sum() if g.attempted.sum() else None,
                           low_dd=g.low_dd.max(), low_missing=int(g.low_missing.sum()),
                           flat_paused=int(g.flat_paused.sum()), excess_count=int(g.excess_count.sum()),
                           excess_loss=int(g.excess_loss.sum()), prior_mdd_max=g.prior_mdd.max(),
                           prior_net_median=g.prior_net.median(),
                           skip_rate=g.skipped.sum() / g.evaluated.sum(), exposure=g.exposure.mean(),
                           open_end=int(g.open_end.sum())))
    evidence = dict(capital=capital, historical_only=True, independent=0, forward=0,
                    checked=reference.status.value_counts().to_dict(), checked_exits=checked_exits,
                    inputs=hashes, windows=totals)
    for name, records in [('evidence', evidence), ('synthetic', stress(capital)),
                          ('s11-1122', dict(summary=case.summary(), daily=case.daily, orders=case.orders))]:
        (out / f'{name}.json').write_text(json.dumps(records, ensure_ascii=False, indent=2, allow_nan=False), encoding='utf-8')
    print(evidence['checked'], totals)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, required=True)
    parser.add_argument('--capital-cents', type=int, required=True)
    args = parser.parse_args()
    run(args.data, args.capital_cents)
