"""单仓机会成本。只读取隔离历史，所有金额为分。"""
from collections import Counter
from datetime import datetime
import json
from pathlib import Path

import pandas as pd

from . import evo_r15, evo_r16, evo_r18, evo_r20 as r


HOME = Path(__file__).resolve().parents[1]
ROOT = HOME / 'data/night21/cedar'
REG = ROOT / 'registration.json'
REGISTERED = '7333752977bb3a535100e64c9da7a43f7cbbc3bd7c85a22fcbd38cf03736fd68'


def replay(px, book, a, b, name, policy, case='常规'):
    """盘后逐日决策。只在原始计划上收紧额度，沿用既有撮合和退出。"""
    rules = evo_r18.MODES[r.trade_mode(name)]
    slip = 30 if case == '三倍滑点' else 10
    cash = peak = r.CAP
    streak = value = 0
    pause = ''
    held = pending = None
    orders, daily, decisions = [], [], []
    for t in range(a, b):
        day = px.days[t]
        if pending and t == pending['start']:
            cost = evo_r15.enter(px, pending, t, case, slip, None)
            row = pending['row']
            if cost:
                assert cost <= row['budget'] <= cash and row['reserved'] <= row['risk']
                assert row['qty'] % 100 == 0 and row['entry'] <= row['limit']
                cash -= cost
                held = pending
            elif row['reason'] == '缺价':
                raise ValueError((day, row['code'], '缺价'))
            pending = None
        if held:
            gain, value, _, _ = evo_r18.advance(px, t, held, slip, case == '止损晚卖')
            cash += gain
            if not value:
                assert t > held['start']
                streak = streak + 1 if held['row']['pnl'] < 0 else 0
                held = None
        equity = cash + value
        peak = max(peak, equity)
        if not pause and equity * 100 <= peak * 93:
            pause = day

        candidates = list(book.get(t, ()))
        if policy == '同日替换' and len(candidates) >= 2:
            candidates[0], candidates[1] = candidates[1], candidates[0]
        first = policy == '分阶段' and not any(book.get(i) for i in range(max(a, t-5), t))
        for s in candidates:
            if s.i != t:
                raise ValueError('信号日期不符')
            blocker = held or pending
            if pause:
                why = '回撤暂停'
            elif policy == '等确认' and not s.quality:
                why = '等确认'
            elif blocker:
                why = '持仓占用' if held else '在途占用'
            else:
                row, why = evo_r16.plan(s, rules, equity, peak, streak, slip)
                if not why and first:
                    share = min(row['share'], equity // 200)
                    qty, budget, risk = r.m.size(cash, share, s.limit, row['size_bp'], slip)
                    if qty:
                        row.update(share=share, planned_qty=qty, budget=budget, risk=risk)
                    else:
                        why = '首阶段不足一手'
                if not why:
                    assert row['risk'] <= row['share'] <= equity // 100
                    row.update(signal=day, code=px.codes[s.j], first=first)
                    orders.append(row)
                    pending = dict(s=s, original=s, row=row, start=t+1+int(case == '买入晚一天'))
            decisions.append(dict(signal=day, code=px.codes[s.j], key=s.key, quality=s.quality,
                                  limit=s.limit, equity=equity, reason=why or '意向', first=first,
                                  blocker=blocker['row']['code'] if blocker else '',
                                  blocked_since=blocker['row']['signal'] if blocker else ''))
        assert not (held and pending)
        daily.append(dict(day=day, equity=equity, cash=cash, value=value, peak=peak,
                          frozen=pending['row']['budget'] if pending else 0))

    floating = 0
    if held:
        row = held['row']
        floating = value - row['entry'] * row['qty'] + row['credit'] - row['buy_fee']
        row.update(reason='未结', floating=floating, pending=held['pending'])
    if pending:
        pending['row'].update(reason='在途')
    assert equity == r.CAP + sum(x.get('pnl', 0) for x in orders) + floating
    counts = Counter(x['reason'] for x in decisions)
    ledger = pd.DataFrame(daily)
    stats = dict(end=equity, pnl=equity-r.CAP, pause=pause, issue='未结' if held else '在途' if pending else '',
                 drawdown=float(100*(1-ledger.equity/ledger.peak).max()),
                 usage=float(100*(ledger.value/ledger.equity).mean()),
                 idle=float((ledger.cash-ledger.frozen).mean()), orders=len(orders),
                 n=sum('pnl' in x for x in orders), fills=sum(x.get('qty', 0)>0 for x in orders),
                 fees=sum(x.get('fees', x.get('buy_fee', 0)) for x in orders),
                 beyond=sum(x.get('excess', 0)>0 for x in orders),
                 occupied=counts['持仓占用'], queued=counts['在途占用'], skipped=counts['等确认'],
                 insufficient=counts['不足一手'] + counts['首阶段不足一手'])
    return stats, ledger, decisions, orders


def diagnostics(px, book, a, b, name, stats, decisions, orders):
    """只有完成整段原序回放才做归因，独立试算互不占用、不能累加。"""
    mode = r.trade_mode(name)
    dates = {day: i for i, day in enumerate(px.days)}
    blocked, waits = [], []
    for d in decisions:
        if d['reason'] not in ('持仓占用', '在途占用'):
            continue
        t = dates[d['signal']]
        s, = [x for x in book[t] if (px.codes[x.j], x.key) == (d['code'], d['key'])]
        st, _, trial, _, _ = evo_r18.replay(px, {t: [s]}, t, b, mode, capital=d['equity'])
        x = trial[0] if trial else {}
        outcome = st['issue'] or ('不足一手' if not x else x['reason'])
        if 'pnl' in x:
            outcome = '盈利' if x['pnl'] > 0 else '亏损' if x['pnl'] < 0 else '持平'
        blocked.append(dict(**d, outcome=outcome, qty=x.get('qty'), entry=x.get('entry'),
                            day=x.get('day'), end=x.get('end'), exit_reason=x.get('reason'),
                            fees=x.get('fees'), pnl=x.get('pnl'), risk=x.get('risk')))
    for x in orders:
        t = dates[x['signal']]
        st, _, trial, _, _ = evo_r18.replay(px, book, a, b, mode, omit=book[t])
        nxt = next((y for y in trial if y['signal'] > x['signal'] and y['qty']), None)
        release = x.get('end') if x['qty'] else x['day']
        waits.append(dict(signal=x['signal'], code=x['code'], qty=x['qty'], original=x.get('pnl'),
                          release=release, next_signal=nxt and nxt['signal'], next_code=nxt and nxt['code'],
                          next_fill=nxt and nxt['day'], next_pnl=nxt and nxt.get('pnl'),
                          before_release=bool(nxt and release and nxt['day'] < release),
                          delta=st['end']-stats['end'], drawdown=st['drawdown'], pause=st['pause'], issue=st['issue']))
    return blocked, waits


def run():
    if r.base.digest(REG) != REGISTERED:
        raise ValueError('登记已变化')
    spec = json.loads(REG.read_bytes())
    assert spec['capital_cents'] == r.CAP and spec['cases'][1:] == list(r.study.STRESS)
    src = r.ROOT / spec['source']
    r.check(src)
    inputs = [REG, Path(__file__), src/'lock.json', src/'连续权益.csv', src/'results.json',
              evo_r16.OLD/'连续信号.csv', evo_r15.OLD/'连续信号.csv',
              r.study.history.ROOT/'daily_bs.receipt.json', r.study.history.ROOT/'meta.receipt.json']
    dest = ROOT / datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    dest.mkdir()
    r.base.save(dest/'inputs.json', {p.relative_to(HOME).as_posix(): r.base.digest(p) for p in inputs})
    ref = pd.read_csv(src/'连续权益.csv')
    saved = json.loads((src/'results.json').read_bytes())['连续']
    px = r.base.Panel(*r.study.history.load_bars(r.study.history.ROOT))
    a, b = (px.days.index(day) for day in spec['sample'])
    b += 1
    assert ref.day.tolist() == px.days[a:b]
    _, _, _, books = r.books(px, '连续', a, b)
    tables = {k: [] for k in ('decisions', 'orders', 'blocked', 'waits', 'annual')}
    ledgers, accounts, effects = [], [], []
    for name in spec['books']:
        book = books[name]
        assert all(a <= i < b-25 for i in book)
        for case in spec['cases']:
            for policy in spec['policies']:
                meta = dict(book=name, case=case, policy=policy)
                st, ledger, decisions, orders = replay(px, book, a, b, name, policy, case)
                if policy == '原序':
                    original = st
                    target = saved[name] if case == '常规' else saved[name]['stress'][case]
                    for k in ('end', 'n', 'fees', 'beyond', 'pause', 'issue', 'drawdown'):
                        assert st[k] == target[k], (meta, k, st[k], target[k])
                    if case == '常规':
                        assert ledger.equity.equals(ref[name])
                        blocked, waits = diagnostics(px, book, a, b, name, st, decisions, orders)
                        tables['blocked'].extend(dict(book=name, **x) for x in blocked)
                        tables['waits'].extend(dict(book=name, **x) for x in waits)
                        effects.append(dict(book=name, blocked=len(blocked),
                                            outcomes=dict(Counter(x['outcome'] for x in blocked)),
                                            trials=len(waits), earlier=sum(x['before_release'] for x in waits),
                                            better=sum(x['delta']>0 for x in waits), worse=sum(x['delta']<0 for x in waits)))
                accounts.append(dict(**meta, **st, delta=st['end']-original['end']))
                for key, rows in [('decisions', decisions), ('orders', orders)]:
                    tables[key].extend(dict(**meta, **x) for x in rows)
                ledgers.append(ledger.assign(**meta))
                prior = r.CAP
                for year, part in ledger.groupby(ledger.day.str[:4]):
                    end = int(part.equity.iloc[-1])
                    tables['annual'].append(dict(**meta, year=year, pnl=end-prior, end=end))
                    prior = end
    for key, rows in tables.items():
        pd.DataFrame(rows).convert_dtypes().to_csv(dest/f'{key}.csv', index=False, encoding='utf-8-sig')
    pd.concat(ledgers).to_csv(dest/'daily.csv.gz', index=False, compression={'method':'gzip', 'mtime':0})
    r.base.save(dest/'summary.json', dict(study=spec['study'], sample=spec['sample'], days=b-a,
                historical_only=True, personal_verified=False, currency='CNY cents', rates='percent',
                accounts=accounts, diagnostics=effects))
    print(dest)


if __name__ == '__main__':
    run()
