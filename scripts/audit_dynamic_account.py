"""从成交记录、历史日线和费率独立重建账面，不导入账户及回放模块。"""
import argparse
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP
from fractions import Fraction
import json
from pathlib import Path

import pandas as pd


def cost(gross, day, bp, sell=False):
    def charge(rate):
        return int((gross * Decimal(rate)).quantize(Decimal(1), rounding=ROUND_HALF_UP))

    commission = max(500, charge('0.00025'))
    transfer = charge('0.00002' if day < '2022-04-29' else '0.00001')
    stamp = charge('0.001' if day < '2023-08-28' else '0.0005') if sell else 0
    return commission + transfer + stamp + charge(Decimal(bp) / 10000)


def audit(data):
    out = data / 'release/joint-1226/account'
    keys = ['topic', 'part', 'start', 'end', 'friction_bp']
    orders = pd.read_csv(out / 'orders.csv').fillna({'bought': '', 'sold': ''})
    daily = pd.read_csv(out / 'daily.csv')
    accounts = pd.concat([pd.read_csv(out / f'{name}.csv') for name in ('main', 'windows')]).set_index(keys)
    folder = data / 'research/evo-history'
    bars = pd.read_parquet(folder / 'bars.parquet', columns=['date', 'code', 'open', 'preclose', 'close', 'low'])
    calendar = sorted(bars.date.unique())
    dates = {d: i for i, d in enumerate(calendar)}
    needed = set()
    for r in orders[orders.bought != ''].itertuples():
        needed.update((d, r.code) for d in calendar[dates[r.bought]:dates[r.sold or r.end]+1])
    selected = pd.DataFrame(sorted(needed), columns=['date', 'code'])
    prices = {(r.date, r.code): r for r in bars.merge(selected, validate='1:1').itertuples()}
    del bars
    suspended = set(pd.read_parquet(folder / 'suspended.parquet')[['date', 'code']].itertuples(index=False, name=None))
    grouped = orders.groupby(keys)
    filled = exits = checked = 0
    assert daily.groupby(keys).ngroups == len(accounts) and accounts.index.is_unique
    for key, days in daily.groupby(keys):
        summary = accounts.loc[key]
        cash = peak = int(summary.capital)
        bp = int(key[-1])
        flow, held, gap, exposure = Counter(), Counter(), Counter(), Counter()
        fees = extra = count = 0
        records = grouped.get_group(key) if key in grouped.groups else orders.iloc[:0]
        assert len(records) == summary.evaluated
        assert (records.qty == 0).sum() == summary.skipped
        assert ((records.qty > 0) & (records.bought == '')).sum() == summary.unfilled
        for r in records[records.bought != ''].itertuples():
            filled += 1
            assert dates[r.bought] == dates[r.signal] + 1 and r.qty > 0 and r.qty % 100 == 0
            start = dates[r.bought]
            stop = dates[r.sold or r.end]
            assert not r.sold or stop > start
            gross = round(prices[r.bought, r.code].open * 100) * r.qty
            fee = cost(gross, r.bought, bp)
            assert gross == int(r.gross) and fee == int(r.buy_fee) and gross + fee <= int(r.reserve)
            fees += fee
            flow[r.bought] -= gross + fee
            value = Fraction(gross)
            for i in range(start, stop + 1):
                day = calendar[i]
                exposure[day] += gross / r.equity
                if (day, r.code) in suspended:
                    assert day != r.sold
                    held[day] += round(value)
                    continue
                quote = prices[day, r.code]
                units = value / round((quote.open if i == start else quote.preclose) * 100)
                sold_open = day == r.sold and i > start + 1
                value = units * round((quote.open if sold_open else quote.close) * 100)
                if not sold_open:
                    gap[day] += round(value) - round(units * round(quote.low * 100))
                if day != r.sold:
                    held[day] += round(value)
                    continue
                proceeds = round(value)
                sell_fee = cost(proceeds, day, bp, True)
                pnl = proceeds - sell_fee - gross - fee
                excess = max(0, -pnl - int(r.planned))
                assert (proceeds, sell_fee, pnl, excess) == tuple(map(int, (r.proceeds, r.sell_fee, r.pnl, r.excess_loss)))
                fees += sell_fee
                extra += excess
                count += excess > 0
                flow[day] += proceeds - sell_fee
                exits += 1
        assert (fees, extra, count) == (summary.fee, summary.excess_loss, summary.excess_count)
        paused = False
        flat = 0
        assert days.date.tolist() == calendar[dates[key[2]]:dates[summary['last']]+1]
        for r in days.itertuples():
            cash += flow[r.date]
            equity = cash + held[r.date]
            low = equity - gap[r.date]
            assert (cash, held[r.date], equity, low) == (r.cash, r.held, r.equity, r.low)
            assert abs(max(0., 1 - low / peak) - r.low_dd) < 1e-12
            peak = max(peak, equity)
            paused = paused or equity * 100 <= peak * 93
            flat += paused and not r.held
            assert r.paused == paused and r.peak == peak and not r.resumed
            assert abs(1 - equity / peak - r.drawdown) < 1e-12
            assert abs(exposure[r.date] - r.exposure) < 1e-12
        assert flat == summary.flat_paused and equity == summary.equity
        checked += len(days)
    result = dict(accounts=len(accounts), daily=checked, orders=len(orders), filled=filled, exits=exits,
                  open_end=filled - exits, mismatches=0)
    (out / 'audit.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    print(result)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data', type=Path, required=True)
    audit(parser.parse_args().data)
