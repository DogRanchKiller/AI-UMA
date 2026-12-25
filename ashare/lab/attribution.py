"""只读封存预案和模拟账本。账户盈亏、账本一手对照与面板事件研究分别记账。"""
from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime
from statistics import fmean

from ashare import decision_sim
from ashare.patterns import COST, PATTERNS


def _read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def _mean(values):
    return round(fmean(values), 4) if values else None


def _fmt(value, unit='%'):
    return '—' if value is None else f'{value:+.2f}{unit}'


def _records(data, day):
    root = data / 'decision' / 'D1'
    books = {}
    invalid = []
    for path in sorted((root / 'book').glob('????-??-??.json')):
        if path.stem <= day:
            book = _read(path)
            if book['day'] == path.stem:
                books[path.stem] = book
            else:
                invalid.append('book/' + path.name)

    actions, reasons, failures = Counter(), defaultdict(Counter), Counter()
    pending, events, settled = [], [], 0
    for path in sorted((root / 'plans').glob('????-??-??.json')):
        plan = _read(path)
        signal, target = plan['day'], plan['target']
        if signal > day:
            continue
        try:
            decision_sim._seal_target(plan, datetime.fromisoformat(plan['sealed']), path.stem)
        except (ValueError, KeyError, TypeError):
            invalid.append('plans/' + path.name)
            continue
        book = books.get(target)
        matched = book and book['planned']
        if matched:
            orders = Counter((r['code'], r['action'], r['qty'], r['method'], r['reason'])
                             for r in plan['rows'] if r['qty'])
            executed = Counter((t['code'], t['action'], t.get('qty'), t.get('method'), t.get('trigger'))
                               for t in book['trades'])
            if orders != executed:
                invalid.append('委托与结算不符/' + path.name)
                continue
        if not matched:
            pending.append(dict(target=target, sealed=plan['sealed'], version=plan['version'],
                                status='未到目标日' if target > day else '缺结算',
                                actions=dict(Counter(r['action'] for r in plan['rows']))))
        else:
            settled += 1
        trades = {(t['code'], t['action']): t for t in book['trades']} if matched else {}
        for row in plan['rows']:
            action, code = row['action'], row['code']
            actions[action] += 1
            reasons[action][row['reason']] += 1
            if not matched:
                continue
            trade = trades.get((code, action))
            if row['qty'] and not trade:
                failures['缺执行记录'] += 1
                continue
            if trade and not trade.get('price'):
                failures[action + '：' + trade['reason']] += 1
            if action == '等待':
                group, reason = '等待', row['reason']
            elif action in ('建仓', '加仓') and trade:
                group = 'D1 成交' if trade.get('price') else '买入未成交'
                reason = trade.get('reason') or row['reason']
            else:
                continue
            events.append((signal, target, code, group, row['method'], reason))

    fills = [t for b in books.values() for t in b['trades'] if t.get('price')]
    exits = defaultdict(list)
    for t in fills:
        if 'realized' in t:
            exits[t['method'], t['trigger']].append(t['realized'])
    last = books[max(books)] if books else None
    account = dict(sessions=sum(not b.get('paused') for b in books.values()), last=last['day'] if last else None, fills=len(fills),
                   fees_yuan=sum(t['fee'] for t in fills) / 100,
                   equity_yuan=last['equity'] / 100 if last and last['equity'] is not None else None,
                   realized_yuan=last['realized'] / 100 if exits else None,
                   exits=[dict(method=m, reason=r, n=len(v), losses=sum(x < 0 for x in v),
                               net_yuan=sum(v) / 100) for (m, r), v in exits.items()])
    return (dict(settled=settled, pending=pending, invalid=invalid, actions=dict(actions),
                 reasons={k: dict(v.most_common()) for k, v in reasons.items()},
                 failures=dict(failures), account=account), books, events)


def _official(books, events, calendar):
    # 只用结算日写下的批次净值；同一入口日双方均可比才做差。
    rows = {(r['start'], r['days'], r['group']): r for b in books.values() for r in b['results']}
    batches = Counter((target, group) for _, target, _, group, _, _ in events)
    result = {}
    for h in (1, 3, 5, 20):
        groups = {}
        for group in ('D1 成交', '等待', '买入未成交'):
            valid, paired = [], []
            n = pending = excluded = 0
            for (start, label), count in batches.items():
                if label != group:
                    continue
                row = rows.get((start, h, group))
                if not row and start in calendar and calendar[start] + h >= len(calendar):
                    pending += count
                elif not row or not row['n'] or row['net'] is None or row['total'] != count:
                    excluded += count
                else:
                    n += row['n']
                    excluded += count - row['n']
                    valid.append(row['net'])
                    ref = rows.get((start, h, 'D1 成交'))
                    if (group != 'D1 成交' and ref and ref['n'] and ref['net'] is not None
                            and ref['total'] == batches[start, 'D1 成交']):
                        paired.append(ref['net'] - row['net'])
            groups[group] = dict(n=n, pending=pending, excluded=excluded, days=len(valid),
                                 net_pct=_mean(valid), paired_days=len(paired), fill_minus_group_pp=_mean(paired))
        result[str(h)] = groups
    return result


def _study(panel, track, events, day, calendar):
    """同一信号日先在组内等权，减同日可比全样本，再按日期等权。"""
    groups = defaultdict(list)
    if track is not None and not track.empty:
        # 只读入榜身份，未进入面板的原始记录也计入覆盖分母。
        listed = track.loc[track.date <= day, ['date', 'code', 'list']].drop_duplicates()
        for signal, code in listed[['date', 'code']].drop_duplicates().itertuples(index=False, name=None):
            groups['原名单', '合计', '去重'].append((signal, None, code))
        for signal, code, key in listed.itertuples(index=False, name=None):
            groups['原名单', '策略', PATTERNS[key]].append((signal, None, code))
    elif not panel.empty:
        listed = panel.loc[panel['listed'] & (panel.date <= day), ['date', 'code']]
        for signal, code in listed.itertuples(index=False, name=None):
            groups['原名单', '合计', '去重'].append((signal, None, code))
    for signal, target, code, group, method, reason in events:
        for kind, key in (('策略', method), ('原因', reason)):
            groups[group, kind, key].append((signal, target, code))
    dates = {d for rows in groups.values() for d, _, _ in rows}
    result = []
    if not dates:
        return result
    cols = ['date', 'code', 'y1', 'end1', 'y3', 'end3']
    frame = panel.loc[panel.date.isin(dates), cols] if not panel.empty else panel
    for h in (1, 3):
        y, end = f'y{h}', f'end{h}'
        known, market = {}, {}
        if not frame.empty:
            valid = frame.loc[frame[end].notna() & (frame[end] <= day) & (frame[end] > frame.date)
                              & frame[y].notna() & ~frame[y].isin([float('inf'), -float('inf')]), ['date', 'code', y]]
            market = valid.groupby('date')[y].mean().to_dict()
            known = valid.set_index(['date', 'code'])[y].to_dict()
        for (group, kind, key), items in groups.items():
            daily = defaultdict(list)
            pending = excluded = losses = 0
            for signal, target, code in items:
                i = calendar.get(signal)
                if i is None or (target and calendar.get(target) != i + 1):
                    excluded += 1
                elif i + 1 + h >= len(calendar):
                    pending += 1
                elif (signal, code) not in known:
                    excluded += 1
                else:
                    value = known[signal, code]
                    daily[signal].append(value)
                    losses += int(value < 0)
            means = {d: fmean(v) for d, v in daily.items()}
            result.append(dict(h=h, group=group, kind=kind, label=key, n=len(items)-pending-excluded,
                               pending=pending, excluded=excluded, losses=losses, days=len(means),
                               net_pct=_mean(list(means.values())), market_pct=_mean([market[d] for d in means]),
                               excess_pp=_mean([m-market[d] for d, m in means.items()])))
    return result


def _paper(data, day):
    result = {}
    for name, folder in (('A1', 'paper'), ('A2', 'paper-a2')):
        path = data / folder / 'ledger.json'
        if not path.is_file():
            continue
        ledger = _read(path)
        last = ledger['last_settled']
        if last and last <= day:
            v = ledger['verdict']['account']
            result[name] = dict(last=last, days=v['n'], round_trips=v['round_trips'],
                                equity_yuan=v['equity'], vs_capital_yuan=v['vs_capital'],
                                pending=bool(ledger['blocked'] or ledger['agent']['undetermined']))
    return result


def run(ctx: dict) -> dict:
    data, day = ctx['data'], ctx['day']
    calendar = {d: i for i, d in enumerate(ctx['calendar']) if d <= day}
    d1, books, events = _records(data, day)
    official = _official(books, events, calendar)
    study = _study(ctx['panel'], ctx.get('track'), events, day, calendar)
    paper = _paper(data, day)
    account = d1['account']
    total = d1['settled'] + len(d1['pending'])
    summary = f"D1 封存 {total} 份，已结算 {d1['settled']} 份，模拟成交 {account['fills']} 笔，"
    summary += (f"卖出已实现合计 {_fmt(account['realized_yuan'], ' 元')}。" if account['exits']
                else '尚无已实现卖出盈亏可评估。')
    lines = []
    for p in d1['pending']:
        counts = '、'.join(f'{k} {v}' for k, v in p['actions'].items())
        lines.append(f"{p['target']}（v{p['version']}，{p['status']}）：{counts}。")
    if d1['invalid']:
        lines.append('封存或账本未通过核对，已排除相关归因：' + '、'.join(d1['invalid']))
    for action in ('等待', '待核'):
        if action in d1['reasons']:
            top = list(d1['reasons'][action].items())[:3]
            lines.append(f'封存{action}主因（含待执行）：' + '；'.join(f'{r} {n} 次' for r, n in top))
    if d1['failures']:
        lines.append('执行受阻：' + '；'.join(f'{k} {v} 次' for k, v in d1['failures'].items()))
    if books:
        lines.append(f"D1 账本截至 {account['last']}，权益 {_fmt(account['equity_yuan'], ' 元')}，"
                     f"累计成交费用 {account['fees_yuan']:.2f} 元。卖出按账本含费成本核算，减仓也计一次。")
    for r in account['exits']:
        lines.append(f"{r['method']} · {r['reason']}：卖出 {r['n']} 次，亏损 {r['losses']} 次，净额 {_fmt(r['net_yuan'], ' 元')}。")
    if events:
        table = ['|账本一手对照|可比/未到期/不可比|日均净收益|同日成交减该组（配对日）|', '|---|---:|---:|---:|']
        for h, groups in official.items():
            for group, r in groups.items():
                if r['n'] + r['pending'] + r['excluded']:
                    gap = '—' if not r['paired_days'] else f"{_fmt(r['fill_minus_group_pp'], ' 点')}（{r['paired_days']}）"
                    table.append(f"|{group} {h} 日|{r['n']}/{r['pending']}/{r['excluded']}|{_fmt(r['net_pct'])}|{gap}|")
        lines.append('D1 账本按开盘各一手、固定期限、双边扣费。等待与未成交只是假设对照，不计入账户。')
        lines.append('\n'.join(table))
    lines.append(f'独立事件对照（非账户盈亏）：原名单合计按信号日和代码去重，分榜可重叠，成交指买入。面板次日开盘至持有 1/3 日开盘，'
                 f'出口受限最多延 3 日，扣 {COST:.1%}；先比同日可比主板样本，再按日等权。未到名义出口单列，到期仍无结果归不可比。')
    if study:
        table = ['|分组与期限|可比/未到期/不可比|亏损笔数|可比日|净收益|较同日样本|', '|---|---:|---:|---:|---:|---:|']
        for r in study:
            table.append(f"|{r['group']}·{r['kind']} {r['label']} {r['h']} 日|{r['n']}/{r['pending']}/{r['excluded']}|"
                         f"{r['losses']}|{r['days']}|{_fmt(r['net_pct'])}|{_fmt(r['excess_pp'], ' 点')}|")
        lines.append('\n'.join(table))
    if not any(r['group'] == '原名单' for r in study):
        lines.append('面板没有匹配的原名单记录。')
    for name, p in paper.items():
        flag = '（待核）' if p['pending'] else ''
        lines.append(f"另账 {name}{flag} 截至 {p['last']}：{p['days']} 日，已完成 {p['round_trips']} 笔，"
                     f"权益较本金 {_fmt(p['vs_capital_yuan'], ' 元')}（含持仓估值）。")
    return dict(title='决策执行与失败归因', summary=summary, lines=lines,
                metrics=dict(d1=d1, official=official, study=study, paper=paper))
