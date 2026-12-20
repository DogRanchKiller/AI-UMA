"""R21 本机前向研究。只按已封存的信号簿重算持仓，金额为分。"""
import argparse
from dataclasses import asdict
from datetime import date, datetime, time
import hashlib
import json
from pathlib import Path

import numpy as np
import pandas as pd

from . import archive_identity, exchange_calendar as calendar, evo_r20 as r
from .duel import _digest
from .user_picks import BJ


ROOT = r.ROOT.parent / 'evo-r21'
OLD = r.ROOT / '20261221-000249-850208'
HOME = r.v.r.HOME
START = '2026-12-18'
MODES = [*r.CONTROLS, '低吸确认']


def check_registration():
    reg = ROOT / 'registration.json'
    spec = json.loads(reg.read_bytes())
    if (spec['through'], spec['modes'], spec['capital'], spec['cutoff']) != (START, MODES, r.CAP, '09:15'):
        raise ValueError('研究口径与登记不一致')
    for path, digest in spec['inputs'].items():
        if r.base.digest(HOME / path) != digest:
            raise ValueError(f'登记输入已变化：{path}')
    files = [reg, *sorted((HOME / 'ashare').glob('evo_r21*.py')),
             *sorted((HOME / 'tests').glob('test_evo_r21*.py'))]
    files.extend(HOME/'ashare'/f for f in ('evo_r6.py', 'evo_r6_signals.py', 'archive_identity.py', 'board.py'))
    locks = {str(f.relative_to(HOME)): r.base.digest(f) for f in files}
    return spec, locks


def session_window(day, now):
    current = date.fromisoformat(day)
    if not calendar.is_session(current) or now < datetime.combine(current, time(15), BJ):
        raise ValueError(f'{day} 不是已收盘的交易日')
    following = calendar.next_session(current)
    if following is None:
        return None, False
    cutoff = datetime.combine(following, time(9, 15), BJ)
    return following.isoformat(), now < cutoff


def market_check(frame, suspended, listing, now):
    days = sorted(frame.date.unique())
    session_window(days[-1], now)
    expected = [d.isoformat() for d in calendar.confirmed_sessions(date.fromisoformat(START), date.fromisoformat(days[-1]))]
    if not expected or [d for d in days if d >= START] != expected:
        raise ValueError('前向日线缺交易日或含非交易日')
    symbols = {k.replace('.', ''): v for k, v in listing.items()}
    for day in expected:
        listed = {code for code, (first, last) in symbols.items() if first <= day < last}
        seen = set(frame.loc[frame.date.eq(day), 'code']) | set(suspended.loc[suspended.date.eq(day), 'code'])
        if seen != listed:
            raise ValueError(f'{day} 上市股票行情或停牌记录与名册不符，差 {len(seen ^ listed)} 只')


def history_hashes(frame, suspended):
    # 新日档允许在末尾追加。历史成交、停牌和身份有修订时禁止改写已记账结果。
    state = hashlib.sha256()
    result = {}
    for df in (frame, suspended.sort_values(['date', 'code'])):
        rows = pd.util.hash_pandas_object(df, index=False).to_numpy()
        n = df.date.searchsorted(START)
        state.update(rows[:n].tobytes())
        for day, idx in df.iloc[n:].groupby('date').indices.items():
            result.setdefault(day, []).append(rows[n + idx].tobytes())
    for day, parts in sorted(result.items()):
        for part in parts:
            state.update(part)
        yield day, state.hexdigest()


def pack(px, signal):
    row = asdict(signal)
    row.pop('i')
    row['code'] = px.codes[row.pop('j')]
    return {k: v.item() if isinstance(v, np.generic) else v for k, v in row.items()}


def select(px, i):
    from . import evo_r21_signals as signals

    items, good = signals.build(px, i - 5, i + 1)
    original = r.m.schedule(s for s in items if s.keep)
    books = r.schedules(px, original, {day: group[0] for day, group in good.items()})
    choices = {name: [pack(px, s) for s in books[name].get(i, ())] for name in MODES}
    candidates = []
    breadth5 = float(px.breadth[i-4:i+1].mean())
    peers = signals.peer_strength(px, i, i+1)
    for s in [s for s in items if s.i == i] + list(good.get(i, ())):
        accepted = [name for name in MODES if s in books[name].get(i, ())]
        if s.key == 'N':
            reason = '普跌后修复首位' if good[i][0] == s else '非修复首位，不递补'
            if good[i][0] == s and not accepted:
                reason = '修复首位未站稳'
        elif s.key == 'E1':
            reason = (f'趋势候选。近五个交易日上涨股票占比平均为 {breadth5:.2%}，'
                      f"{'在' if s.keep else '不在'}原规则要求的 45%（含）至 55%（不含）之间")
        else:
            reason = '回调低吸，成交量' + ('达到' if s.keep else '低于') + '此前五日均量'
            if r.MAIN in accepted and '低吸确认' not in accepted:
                reason += '。弱市下未通过二次强势确认'
        peer = peers.get((px.days[i], px.codes[s.j])) if s.key != 'N' else None
        candidates.append(dict(**pack(px, s), accepted=accepted, reason=reason, close=int(px.close[i, s.j]),
                               peer=peer, peer_missing=s.key != 'N' and peer is None))
    return dict(candidates=candidates, choices=choices, recent=sum(bool(original.get(t)) for t in range(i-5, i)),
                breadth=float(px.breadth[i]), breadth5=breadth5, eligible=int(px.market[i].sum()))


def track(px, records):
    # 按逐日昨收连接，除权时不把价格跳变算作盈亏。观察收益不含交易成本。
    rows = []
    last_update = px.days.index(records[-1]['day']) if records else -1
    for record in records:
        start = px.days.index(record['day'])
        if not record['timely'] or start + 3 < last_update:
            continue
        for candidate in record['candidates']:
            code = candidate['code']
            j = px.index[code]
            value = 1.
            status = '可核'
            for t in range(start + 1, min(start + 4, len(px.days))):
                if status == '可核' and (px.halt[t, j] or min(px.preclose[t, j], px.close[t, j]) <= 0):
                    status = '停牌' if px.halt[t, j] else '缺价'
                if status == '可核':
                    value *= int(px.close[t, j]) / int(px.preclose[t, j])
                if t > last_update:
                    rows.append(dict(signal=record['day'], code=code, key=candidate['key'], horizon=t-start,
                                     day=px.days[t], accepted=candidate['accepted'], status=status,
                                     change=100*(value-1) if status == '可核' else None))
    return rows


def accounts(px, records):
    from . import evo_r21_account as account

    start = px.days.index(START)
    out = {}
    for name in MODES:
        book = {}
        for record in records:
            if not record['timely']:
                continue
            i = px.days.index(record['day'])
            book[i] = [r.v.Signal(i=i, j=px.index[row['code']], **{k: v for k, v in row.items() if k != 'code'})
                       for row in record['choices'][name]]
        state = account.replay(px, book, start, len(px.days), name)
        daily = state.pop('daily')
        for record in records[:-1]:
            offset = px.days.index(record['day']) - start
            if daily[offset] != record['accounts'][name]['ledger']:
                raise ValueError(f"{name} {record['day']} 旧账不符")
        state['ledger'] = daily[-1]
        out[name] = state
    return out


def prior_records(folder, hashes, version):
    records = []
    previous = version
    for path in sorted(folder.glob('*.json')):
        row = json.loads(path.read_bytes())
        digest = row.pop('digest')
        if (row['previous'] != previous or digest != _digest(row) or path.stem != row['day']
                or hashes.get(row['day']) != row['history']):
            raise ValueError(f'{path.name} 封存记录或历史行情变化')
        records.append(row)
        previous = digest
    return records, previous


def describe(row):
    day = row['day']
    mode = '按时封存' if row['timely'] else '已超时或交易日历缺失，仅核算已有持仓'
    lines = [f'# {day} 收盘后的第二十一轮研究', '', f"北京时间 {row['at'][:19].replace('T', ' ')} {mode}。",
             f"下个交易日 {row['next_day'] or '待核'}。主板非 ST 且满足上市天数的股票共 {row['eligible']} 只，"
             f"其中上涨占 {row['breadth']:.2%}。此前五日有 {row['recent']} 天出现原信号。", '']
    if row['skipped']:
        lines.append('未封存决定的交易日为 ' + '、'.join(row['skipped']) + '，这些日期不补单。')
    if not row['candidates']:
        lines.append('当日没有符合原始候选条件的股票。')
    for c in row['candidates']:
        names = '、'.join(c['accepted']) or '无'
        lines.append(f"- {c['code']}（{c['key']}）{c['reason']}。入选方案为 {names}。")
    if any(c['peer_missing'] for c in row['candidates']):
        lines += ['', '部分候选缺少同期同业相对强度，沿用原规则不计该项。趋势候选的市场环境筛选不依赖此项。']
    lines += ['', '## 五个独立影子账户', '', '|方案|权益（元）|持仓市值（元）|已结笔数|最大回撤|当晚新委托|',
              '|---|---:|---:|---:|---:|---|']
    for name, state in row['accounts'].items():
        plans = [f"{x['code']} {x['planned_qty']} 股，限价 {x['limit']/100:.2f} 元，计划风险 {x['risk']/100:.2f} 元"
                 for x in state['orders'] if x['signal'] == day]
        lines.append(f"|{name}|{state['end']/100:,.2f}|{state['value']/100:,.2f}|{state['n']}|"
                     f"{state['drawdown']:.2f}%|{'、'.join(plans) or '无'}|")
    lines += ['', f"已取得登记后的交易日行情 {row['observed']} 天。初始资金各 20,000 元。"
              '在途委托尚未成交。前向满一年后再评估年化收益。', '', '## 前期候选跟踪', '']
    if not row['tracked']:
        lines.append('本次没有到期的候选观察结果。')
    for item in row['tracked']:
        text = f"{item['change']:+.2f}%" if item['change'] is not None else item['status']
        lines.append(f"- {item['signal']} 的 {item['code']}（{item['key']}）第 {item['horizon']} 个交易日收盘变化为 {text}。")
    lines += ['', '候选涨跌按逐日昨收衔接，不含成本。账户按限价、整手、费用、滑点与持仓规则核算。',
              f"[当次封存记录]({day}.json)", '']
    return '\n'.join(lines)


def run(source):
    spec, locks = check_registration()
    lock = ROOT / 'lock.json'
    if lock.exists() and json.loads(lock.read_bytes()) != locks:
        raise ValueError('执行版本有变化，需另行登记')
    frame, suspended = r.study.history.load_bars(source)
    market_check(frame, suspended, archive_identity._listing(source/'meta.csv'), datetime.now(BJ))
    hashes = dict(history_hashes(frame, suspended))
    folder = ROOT / 'forward'
    prior, previous = prior_records(folder, hashes, _digest(locks))
    day = frame.date.iat[-1]
    path = folder / f'{day}.json'
    if path.exists():
        return path
    px = r.base.Panel(frame, suspended)
    i = len(px.days) - 1
    picks = select(px, i)
    now = datetime.now(BJ)
    next_day, timely = session_window(day, now)
    if now < datetime.fromisoformat(spec['at']):
        raise ValueError('系统时间早于事前登记')
    last = px.days.index(prior[-1]['day']) + 1 if prior else px.days.index(START)
    row = dict(day=day, next_day=next_day, timely=timely, previous=previous, history=hashes[day],
               observed=i-px.days.index(START), skipped=px.days[last:i], tracked=track(px, prior), **picks)
    row['accounts'] = accounts(px, [*prior, row])
    row['at'] = datetime.now(BJ).isoformat()
    if session_window(day, datetime.fromisoformat(row['at']))[1] != timely:
        raise ValueError('计算跨越封存截止时间，请重新计算')
    row['digest'] = _digest(row)
    folder.mkdir(exist_ok=True)
    if not lock.exists():
        r.base.save(lock, locks)
    r.base.save(path, row)
    path.with_suffix('.md').write_text(describe(row), encoding='utf8')
    return path


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=r.study.history.ROOT, help='带下载回执的完整研究行情目录')
    args = parser.parse_args()
    print(run(args.source))
