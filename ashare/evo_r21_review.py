"""R21 只读复核 R20 封存历史。底表金额为分，报告和输出表金额为元。"""
import json
from pathlib import Path

import pandas as pd


BASE, DENSE, DIP = '灵活单仓', '密集择强', '低吸确认'
MODES = (BASE, '修复站稳', '留空站稳', DENSE, DIP)
LABELS = ('连续', '早段', '前段', '后段')
CAP = 2_000_000
KEY = ['signal', 'code', 'key']
TARGETS = [('2024-09-05', 'sz000948', 'N'), ('2025-07-14', 'sz002940', 'C2')]
TIMES = ('开盘', '0935', '0940', '0945', '1000')


def _read(source, name):
    df = pd.read_csv(source / f'{name}.csv', dtype={'time': str}, float_precision='round_trip')
    keep = df['mode'].isin(MODES)
    if 'case' in df:
        keep &= df.case.eq('常规')
    return df[keep]


def _signals(name, signals, orders, ledger):
    """还原收盘决策次序。在首张委托之前尝试过但未下单的信号才算不足一手。"""
    priority = {'E1': 1, 'C2': 2, 'N': 3}
    issued = orders.set_index('signal')
    assert issued.index.is_unique
    held_by = orders[orders.qty.gt(0)].set_index('day').code.reindex(ledger.index).ffill()
    book = {}
    for s in signals.itertuples():
        if s.accepted:
            rank = 0 if name != BASE and s.key == 'C2' and s.quality else priority[s.key]
            book.setdefault(s.signal, []).append((rank, s.code, s.key))
    status = {}
    for day, rows in book.items():
        busy = ledger.at[day, 'held']
        selected = False
        for _, code, key in sorted(rows):
            if busy:
                why = '持仓占用 ' + held_by[day]
            elif selected:
                why = '同日已有委托'
            elif day in issued.index and (issued.at[day, 'code'], issued.at[day, 'key']) == (code, key):
                selected = True
                why = '成交' if issued.at[day, 'qty'] else issued.at[day, 'reason']
            else:
                why = '不足一手'
            status[day, code, key] = why
        assert selected == (day in issued.index)
    assert set(issued.index) <= book.keys()
    return status


def _account(label, name, nav, ledger, orders, status):
    assert ledger.index.equals(nav.index) and nav.eq(ledger.cash + ledger.value).all()
    assert nav.eq(ledger.equity).all() and nav.iloc[0] == CAP
    assert ledger.held.eq(ledger.value.gt(0)).all() and (ledger.held + ledger.waiting <= 1).all()
    assert ledger.index[ledger.waiting.eq(1)].tolist() == orders.signal.tolist()
    assert orders.qty.mod(100).eq(0).all() and orders.risk.mul(100).le(orders.equity).all()
    deals = orders[orders.qty.gt(0)]
    assert deals.pnl.notna().all() and not ledger.held.iloc[-1]
    gross = (deals.qty * (deals.sale - deals.entry) + deals.credit).sum()
    assert gross - deals.fees.sum() == deals.pnl.sum()
    assert CAP + deals.pnl.sum() == nav.iloc[-1]
    peak = nav.cummax()
    drawdown = 100 * (1 - nav / peak)
    assert drawdown.max() < 7  # 这批常规账户无暂停，未下单原因不含暂停。
    trough = drawdown.idxmax()
    years = (pd.Timestamp(nav.index[-1]) - pd.Timestamp(nav.index[0])).days / 365.2425
    return dict(区间=label, 组别=name, 开始=nav.index[0], 结束=nav.index[-1], 交易日=len(nav),
                净盈亏=deals.pnl.sum()/100, 成本前盈亏=gross/100, 费用及滑点=deals.fees.sum()/100,
                年化率=100*((nav.iloc[-1]/CAP)**(1/years)-1),
                最大回撤=drawdown.max(), 峰值日=nav.loc[:trough].idxmax(), 谷底日=trough,
                利用率=100*(ledger.value/nav).mean(), 日均可用现金=(ledger.cash-ledger.frozen).mean()/100,
                空仓日=ledger.held.eq(0).sum(), 在途日=ledger.waiting.sum(),
                纯空仓日=(ledger.held + ledger.waiting).eq(0).sum(), 入选=len(status),
                持仓占用=sum(x.startswith('持仓占用') for x in status.values()),
                同日已有委托=sum(x == '同日已有委托' for x in status.values()),
                不足一手=sum(x == '不足一手' for x in status.values()), 委托=len(orders),
                成交=len(deals), 仅一手=deals.qty.eq(100).sum(), 最大单笔亏损=-deals.pnl.min()/100,
                超计划风险笔数=deals.excess.gt(0).sum(), 实亏超权益百分之一=(-deals.pnl*100 > deals.equity).sum())


def _compare(label, signals, states, trades):
    left, right = (signals[signals['mode'].eq(n)].set_index(KEY).sort_index()
                   for n in (DENSE, DIP))
    assert left.index.is_unique and left.index.equals(right.index)
    removed = (left.index.get_level_values('key') == 'C2') & left.weak & ~left.quality
    assert right.accepted.eq(left.accepted & ~removed).all()
    filtered = set(left.index[left.accepted & removed])
    rows = []
    for k in sorted(filtered | trades[DENSE].keys() | trades[DIP].keys()):
        a, b = (trades[n].get(k, (0, 0)) for n in (DENSE, DIP))
        if k not in filtered and a == b:
            continue
        kind = '弱市低吸未过二次强势' if k in filtered else '共同成交股数变化' if a[0] and b[0] else '仓位变化'
        rows.append(dict(区间=label, 信号日=k[0], 代码=k[1], 类型=k[2], 原因=kind,
                         密集择强状态=states[DENSE][k], 低吸确认状态=states[DIP].get(k, '过滤'),
                         密集股数=a[0], 低吸股数=b[0], 密集盈亏=a[1]/100, 低吸盈亏=b[1]/100,
                         差额=(b[1]-a[1])/100))
    return rows


def _history(source):
    saved = json.loads((source / 'results.json').read_bytes())
    accounts, changes, decisions = [], [], []
    for label in LABELS:
        nav = pd.read_csv(source / f'{label}权益.csv', index_col='day')
        assert nav.index.is_unique and nav.index.is_monotonic_increasing
        funds, orders, original, repair = [_read(source, label+k) for k in ('资金', '订单', '原信号', '筛选')]
        signals = pd.concat([original, repair.assign(key='N')])
        states, trades = {}, {}
        for name in MODES:
            ledger = funds[funds['mode'].eq(name)].set_index('day')
            o = orders[orders['mode'].eq(name)]
            states[name] = _signals(name, signals[signals['mode'].eq(name)], o, ledger)
            trades[name] = {(x.signal, x.code, x.key): (x.qty, int(x.pnl)) for x in o.itertuples() if x.qty}
            row = _account(label, name, nav[name], ledger, o, states[name])
            stats = saved[label][name]
            assert row['不足一手'] == stats['counts'].get('不足一手', 0)
            assert row['费用及滑点'] == stats['fees']/100 and row['成交'] == stats['n']
            row['超基准金额'] = (nav[name].iloc[-1]-nav[BASE].iloc[-1])/100
            row['净正且超基准'] = name != BASE and row['净盈亏'] > 0 and row['超基准金额'] > 0
            accounts.append(row)
            decisions.extend(dict(区间=label, 组别=name, 信号日=k[0], 代码=k[1], 类型=k[2], 结果=v)
                             for k, v in states[name].items())
        diff = _compare(label, signals, states, trades)
        assert round(sum(x['差额'] for x in diff)*100) == nav[DIP].iloc[-1]-nav[DENSE].iloc[-1]
        changes.extend(diff)
        if label == '连续':
            continuous = trades
    return pd.DataFrame(accounts), pd.DataFrame(changes), pd.DataFrame(decisions), continuous


def _stability(source, trades, days):
    # 情景没有逐日净值。用委托或遗漏归因核对期末，再用封存回撤、暂停和未结重判。
    capital = _read(source, '整手敏感性')
    grid = _read(source, '整手订单').groupby(['mode', 'capital']).pnl.sum()
    omit = _read(source, '逐笔贡献')
    delay = _read(source, '分时汇总')
    keys = ['mode', 'time', 'policy']
    minutes = _read(source, '分时委托').groupby(keys).pnl.sum()
    fixed = _read(source, '固定委托').groupby(keys).delta.agg(['sum', 'size'])
    rows, summary = [], []

    def record(x, test, item, end, initial=CAP, **details):
        assert end == x.end and pd.notna(x.drawdown)
        rate = 100*((end/initial)**(365.2425/days)-1)
        passed = rate > 5 and x.drawdown <= 5.25 and pd.isna(x.pause) and pd.isna(x.issue)
        rows.append(dict(组别=x.mode, 检查=test, 情景=item, 本金=initial/100, 期末权益=end/100,
                         年化率=rate, 最大回撤=x.drawdown, 暂停日=x.pause, 未结=x.issue, 达标=passed, **details))
        return passed

    for name, filled in trades.items():
        caps = {}
        for x in capital[capital['mode'].eq(name)].itertuples():
            end = x.capital + grid[name, x.capital] + x.floating
            caps[x.capital] = record(x, '本金', f'{x.capital//100}元', end, x.capital, 成交=x.n)
        assert sorted(caps) == list(range(1_500_000, 2_500_001, 100_000))
        hits = sum(caps.values())
        central = all(caps[c] for c in (1_900_000, CAP, 2_100_000))

        skipped = {}
        original = CAP + sum(pnl for qty, pnl in filled.values())
        for x in omit[omit['mode'].eq(name)].itertuples():
            k = (x.signal, x.code, x.key)
            assert k not in skipped and filled[k] == (x.qty, x.pnl)
            end = original - x.lost + x.added + x.common + x.floating
            skipped[k] = record(x, '遗漏一笔', ' '.join(k), end, 原单盈亏=x.pnl/100, 整户变化=(end-original)/100)
        assert skipped.keys() == filled.keys()
        targets = ['无暴露' if k not in skipped else '通过' if skipped[k] else '未过' for k in TARGETS]
        passed = sum(skipped.values())

        slots = {}
        for x in delay[delay['mode'].eq(name)].itertuples():
            key = (name, x.time, x.policy)
            delta, count = fixed.loc[key]
            assert delta == x.fixed_delta and count == x.fixed_n
            ok = record(x, '分时', f'{x.time} {x.policy}', CAP + minutes[key], 成交=x.n,
                        可核信号=x.coverage, 固定委托数=count, 固定委托盈亏变化=delta/100)
            if x.policy in ('开盘预挂', '全部迟到'):
                slots[x.time] = ok
        assert set(slots) == set(TIMES)
        summary.append(dict(组别=name, 本金达标档数=hits, 中间三档全过=central, 本金通过=hits >= 8 and central,
                            遗漏达标数=passed, 路径数=len(skipped), 指定甲=targets[0], 指定乙=targets[1],
                            遗漏通过=100*passed >= 95*len(skipped) and '未过' not in targets,
                            延迟达标数=sum(slots[t] for t in TIMES[1:4]), 延迟通过=all(slots[t] for t in TIMES[1:4])))
    return pd.DataFrame(rows), pd.DataFrame(summary)


def _report(source, accounts, changes, decisions, scenarios, summary):
    full = accounts[accounts.区间.eq('连续')]
    net = accounts.pivot(index='区间', columns='组别', values='净盈亏')
    gap = net[DIP] - net[DENSE]
    diff = changes[changes.区间.eq('连续')]
    cuts = diff[diff.低吸确认状态.eq('过滤')]
    busy = cuts.密集择强状态.str.startswith('持仓占用').sum()
    gates = '、'.join(f'{k[:-2]} {summary[k].sum()}/5' for k in ('本金通过', '遗漏通过', '延迟通过'))
    reset = decisions[decisions.区间.eq('后段') & decisions.组别.eq(DENSE)].set_index(['信号日', '代码', '类型'])
    repair = reset.at[('2024-08-28', 'sz002947', 'N'), '结果']
    lines = [
        '# R21 历史诊断｜低吸确认多赚的钱从哪里来', '',
        f'**已知历史复核。** 2018-01-02 至 2026-12-18，含末尾 25 个停止确认日。'
        f'只读 R20 复验目录 `{source.name}`，每组从 20,000 元起步，金额均为元。', '',
        f'连续账户低吸确认比密集择强多赚 **{gap["连续"]:.2f} 元**。'
        f'三段各自重置后，差额依次是 {gap["早段"]:+.2f}、{gap["前段"]:+.2f}、{gap["后段"]:+.2f} 元。'
        f'前段受益，后段反向。五组中各项稳定性检查的通过组数为{gates}。', '',
        '## 低吸确认筛掉了什么', '',
        f'密集择强的 C2 低吸信号中，确认日处在弱市且未通过二次强势的有 {len(cuts)} 个。'
        f'其中 {busy} 个当时已有持仓。下表同时列出被过滤的信号和后续所有盈亏变化。'
        '日期为信号日，差额按低吸确认减密集择强计算。', '',
        '|信号日|代码|类型|密集择强|低吸确认|差额|', '|---|---|---|---|---|---:|']
    for x in diff.itertuples():
        a = f'{x.密集股数} 股 {x.密集盈亏:+.2f}' if x.密集股数 else x.密集择强状态
        b = f'{x.低吸股数} 股 {x.低吸盈亏:+.2f}' if x.低吸股数 else x.低吸确认状态
        lines.append(f'|{x.信号日}|{x.代码}|{x.类型}|{a}|{b}|{x.差额:+.2f}|')
    lines += ['', '过滤 2022-10-26 的 002045 放弃了一笔盈利，却腾出仓位接到 10-31 的 600008 修复信号。'
              '持有它又避开了 11-02 的 000595 亏损。随后 601939 趋势单多买一手。'
              '前段重置后，600008 少买一手，601939 的股数差也消失了。', '',
              f'后段重置后，密集择强在 2024-08-28 对 002947 的判断是「{repair}」，'
              f'08-30 有空位成交 600839，低吸确认过滤了这笔 {abs(gap["后段"]):.2f} 元盈利。'
              '连续账户当时仍持有 002947。各段独立起算，差额不能相加当连续收益。', '',
              '## 五组连续账户', '',
              '|组别|净盈亏|年化|最大回撤|日均利用率|空仓日（含在途）|纯空仓日|日均可用现金|',
              '|---|---:|---:|---:|---:|---:|---:|---:|']
    for x in full.itertuples():
        lines.append(f'|{x.组别}|{x.净盈亏:.2f}|{x.年化率:.3f}%|{x.最大回撤:.3f}%|{x.利用率:.3f}%|'
                     f'{x.空仓日}|{x.纯空仓日}|{x.日均可用现金:.2f}|')
    lines += ['', f'共 {full.交易日.iloc[0]} 个交易日。利用率取每日收盘持仓市值占权益的比例再平均。'
              '纯空仓排除待成交委托，可用现金扣除冻结预算，回撤按收盘权益相对此前峰值计算。', '',
              '|组别|成本前盈亏|费用及滑点|净盈亏|', '|---|---:|---:|---:|']
    for x in full.itertuples():
        lines.append(f'|{x.组别}|{x.成本前盈亏:.2f}|{x.费用及滑点:.2f}|{x.净盈亏:.2f}|')
    lines += ['',
              '|组别|入选信号|持仓占用|同日已有委托|不足一手|委托|成交|仅一手成交|最大单笔亏损|实亏超权益 1%|',
              '|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for x in full.itertuples():
        lines.append(f'|{x.组别}|{x.入选}|{x.持仓占用}|{x.同日已有委托}|{x.不足一手}|{x.委托}|{x.成交}|{x.仅一手}|'
                     f'{x.最大单笔亏损:.2f}|{x.实亏超权益百分之一} 笔|')
    lines += ['', '按原同日优先级还原，空仓时轮到却未能发单的信号计为不足一手。已委托但未穿价等另计。'
              '计划风险上限为下单权益的 1%，实际亏损可超过它。', '',
              '## 三段重置后是否跑赢灵活单仓', '',
              '灵活单仓是唯一历史基准。第一行是它的净盈亏，其余各行是相对它多赚或少赚的金额。', '',
              '|组别|早段 2018–2020|前段 2021–2023|后段 2024 至 2026-12-18|净正且超基准|',
              '|---|---:|---:|---:|---:|']
    for name in MODES:
        values = net.loc[list(LABELS[1:]), name]
        if name != BASE:
            values = values - net[BASE].loc[values.index]
        hits = accounts.loc[accounts.组别.eq(name) & accounts.区间.ne('连续'), '净正且超基准'].sum()
        lines.append(f'|{name}|' + '|'.join(f'{v:+.2f}' for v in values) + f'|{"基准" if name == BASE else f"{hits}/3"}|')
    lines += ['', '## 不同本金、漏单和迟到', '',
              '各情景要求年化严格超过 5%、最大回撤不超过 5.25%、无暂停和未结。'
              '本金从 15,000 到 25,000 每千元一档，至少 8 档且中间三档全过。'
              '每次漏掉一笔已成交交易并重排整户，至少 95% 路径达标，两个指定信号有成交时也须各自通过。', '',
              '|组别|本金达标|19–21 千全过|漏单达标|漏单达标率|漏 2024-09-05 000948|漏 2025-07-14 002940|',
              '|---|---:|---|---:|---:|---|---|']
    for x in summary.itertuples():
        lines.append(f'|{x.组别}|{x.本金达标档数}/11|{"是" if x.中间三档全过 else "否"}|{x.遗漏达标数}/{x.路径数}|'
                     f'{x.遗漏达标数/x.路径数:.2%}|{x.指定甲}|{x.指定乙}|')
    lines += ['', '分时仅覆盖 R20 共同可核的 735 个信号。下表为整户重排年化，开盘预挂是假设，'
              '全部迟到的前三个时点须全部达标，10:00 仅作压力观察。', '',
              '|组别|开盘|09:35|09:40|09:45|10:00|前三时点达标|', '|---|---:|---:|---:|---:|---:|---:|']
    rates = scenarios.pivot(index='组别', columns='情景', values='年化率')
    for x in summary.itertuples():
        cols = ['开盘 开盘预挂', *(t+' 全部迟到' for t in TIMES[1:])]
        lines.append(f'|{x.组别}|' + '|'.join(f'{v:.3f}%' for v in rates.loc[x.组别, cols]) + f'|{x.延迟达标数}/3|')
    lines += ['', '连续及重置账户按日核算。其他情景以封存委托或遗漏流水核对期末并重算年化，'
              '回撤、暂停和未结取自各情景封存记录。固定委托盈亏变化另列在历史压力明细，不能替代整户重排。'
              '同一历史的重排不增加独立样本。缺失分时、真实排队成交、登记后前向和独立模型复核仍待验证。', '']
    return '\n'.join(lines)


def run(source: Path, dest: Path):
    accounts, changes, decisions, trades = _history(source)
    days = (pd.Timestamp(accounts.结束.iloc[0]) - pd.Timestamp(accounts.开始.iloc[0])).days
    scenarios, summary = _stability(source, trades, days)
    text = _report(source, accounts, changes, decisions, scenarios, summary)
    for title, data in [('历史账户', accounts), ('历史信号去向', decisions), ('历史低吸归因', changes),
                        ('历史压力明细', scenarios), ('历史稳定性', summary)]:
        data.to_csv(dest / f'{title}.csv', index=False, encoding='utf-8-sig', float_format='%.6f')
    (dest / '历史诊断.md').write_text(text, encoding='utf-8')
