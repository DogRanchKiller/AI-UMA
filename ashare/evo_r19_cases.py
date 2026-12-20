"""R19 离线案例研究。资金和价格以分计，收益率和回撤以百分数计。"""
from collections import defaultdict
import json
from math import ceil
from pathlib import Path

import pandas as pd

from . import evo_r18 as prev
from . import evo_r19 as r
from .evo_r18_paths import removals


def known_paths(dest, orders, out):
    old = pd.read_csv(r.OLD/'逐笔贡献.csv')
    known = old[old.label.eq('连续') & old['mode'].eq(r.W) & old.cagr.gt(5)]
    assert len(known) == 5 and not known.duplicated(['signal', 'code']).any()
    screen = pd.read_csv(dest/'连续筛选.csv').set_index(['mode', 'signal', 'code'])
    assert screen.index.is_unique
    for x in known.itertuples():
        for name in r.NEW:
            features = screen.loc[(name, x.signal, x.code)]
            group = orders[orders['mode'].eq(name)]
            same_day = group[group.signal.eq(x.signal)]
            target = same_day[same_day.code.eq(x.code) & same_day.key.eq('N')]
            held = group[group.qty.gt(0) & group.day.le(x.signal) & group.end.gt(x.signal)]
            assert len(same_day) <= 1 and len(held) <= 1
            assert target.empty or features.accepted
            reason, related = '', ''
            qty, pnl = 0, None
            if not features.accepted:
                status = '筛除'
            elif not target.empty:
                order = target.iloc[0]
                qty, reason = int(order.qty), order.reason
                status = '成交' if qty else '已委托未成交'
                pnl = int(order.pnl) if qty else None
            elif not held.empty:
                status, related = '保留但占仓', held.iloc[0].code
            elif not same_day.empty:
                status, related = '保留但同日优先委托', same_day.iloc[0].code
            else:
                status = '保留但未下单'
            out['五条事后路径'].append(dict(mode=name, signal=x.signal, code=x.code, **features.to_dict(),
                status=status, reason=reason, related=related, qty=qty, pnl=pnl, r18_pnl=int(x.pnl),
                r18_contribution=int(x.contribution), r18_omit_cagr=x.cagr))


def year_cases(label, name, nav, orders, out):
    # 年度权益含跨年浮动，逐笔净利和去极端按卖出年份归属。
    days = nav.index[nav.index.str.startswith('2025')]
    start = nav.index.get_loc(days[0]) - 1
    values = nav.iloc[start:nav.index.get_loc(days[-1])+1]
    drawdowns = 100*(1-values/values.cummax())
    trough = drawdowns.idxmax()
    peak = values.loc[:trough].max()
    peak_day = values.loc[:trough][values.loc[:trough].eq(peak)].index[-1]
    recovered = nav.loc[trough:][nav.loc[trough:].ge(peak)]
    recovery = recovered.index[0] if len(recovered) else ''
    done = orders[orders.end.str.startswith('2025', na=False)].copy()
    top = done[done.pnl.gt(0)].nlargest(ceil(len(done)/20), 'pnl')
    done['removed_top5'] = done.index.isin(top.index)
    done['over_1pct'] = -100*done.pnl > done.equity
    fields = ['signal','code','key','day','end','qty','entry','sale','reason','fees','pnl',
              'equity','reserved','excess','over_1pct','removed_top5']
    out['2025逐笔研究'].extend(done[fields].assign(label=label, mode=name).to_dict('records'))
    net = int(values.iloc[-1]-values.iloc[0])
    removed = int(top.pnl.sum())
    pnl = int(done.pnl.sum())
    repair = done[done.key.eq('N')]
    out['2025失败研究'].append(dict(label=label, mode=name, start=int(values.iloc[0]), end=int(values.iloc[-1]),
        net_pnl=net, closed_pnl=pnl, carry_delta=net-pnl, repair_n=len(repair), repair_pnl=int(repair.pnl.sum()),
        peak_day=peak_day, peak=int(peak), trough=trough, trough_equity=int(nav[trough]), drawdown=drawdowns.max(),
        recovery=recovery, recovery_days=nav.index.get_loc(recovery)-nav.index.get_loc(trough) if recovery else None,
        recovery_checked_to=nav.index[-1], removed=removed, trimmed_pnl=net-removed, over_1pct=int(done.over_1pct.sum()),
        beyond=int(done.excess.gt(0).sum()), excess=int(done.excess.sum())))


def replacement_checks(px, a, b, books, orders, nav, out):
    # 首跑后追加的解释性诊断。比较实际委托和整条曲线，避免仅凭相同期末认定路径一致。
    reference = orders[orders['mode'].eq(r.W) & orders.qty.gt(0)]
    original = {(x.signal, x.code, x.key) for x in reference.itertuples()}
    for name in r.NEW:
        group = orders[orders['mode'].eq(name) & orders.qty.gt(0)]
        lookup = {(px.days[s.i], px.codes[s.j], s.key): s for g in books[name].values() for s in g}
        for row in group.itertuples():
            key = row.signal, row.code, row.key
            if key in original:
                continue
            alt = prev.replay(px, books[name], a, b, r.W, omit={lookup[key]})[0]
            out['替代成交遗漏'].append(dict(mode=name, signal=row.signal, code=row.code, key=row.key,
                pnl=row.pnl, contribution=int(nav[name].iloc[-1])-alt['end'],
                **{k:alt[k] for k in ('end','cagr','drawdown','pause','issue')}))
    matches = {}
    for row in out['五条事后路径']:
        if row['accepted']:
            continue
        name, day = row['mode'], row['signal']
        if day not in matches:
            s = next(s for s in books[r.W][px.days.index(day)] if s.key=='N')
            matches[day] = prev.replay(px, books[r.W], a, b, r.W, omit={s})[1:3]
        curve, trades = matches[day]
        row['same_nav'] = bool((curve==nav[name].to_numpy()).all())
        row['same_orders'] = trades==prev.replay(px, books[name], a, b, r.W)[2]


def run(dest: Path):
    r.check(dest)
    stats = json.loads((dest/'results.json').read_bytes())
    px = prev.base.Panel(*prev.study.history.load_bars(prev.study.history.ROOT))
    out = defaultdict(list)
    for label in ('连续', '后段'):
        nav = pd.read_csv(dest/f'{label}权益.csv', index_col='day')
        a, b = px.days.index(nav.index[0]), px.days.index(nav.index[-1])+1
        assert px.days[a:b] == nav.index.tolist()
        _, _, _, books = r.books(px, label, a, b)
        orders = pd.read_csv(dest/f'{label}订单.csv')
        orders = orders[orders.case.eq('常规')]
        if label == '连续':
            known_paths(dest, orders, out)
            replacement_checks(px, a, b, books, orders, nav, out)
        for name in r.MODES:
            group = orders[orders['mode'].eq(name)]
            st = stats[label][name]
            assert not st['issue'] and st['end'] == nav[name].iloc[-1]
            year_cases(label, name, nav[name], group, out)
            # R18 的 removals 内部调用 prev.replay，交易规则名和输出方案名分别处理。
            paths = defaultdict(list)
            removals(px, name if name in r.CONTROLS else r.W, label, books[name], a, b, group, st, paths)
            for table in ('逐笔贡献', '占仓阻挡', '路径变化', '集中度'):
                for row in paths[table]:
                    row['mode'] = name
                    out[table].append(row)
            for row in paths['逐笔贡献']:
                if row['pnl'] * row['contribution'] < 0:
                    kind = '盈利却拖累' if row['pnl'] > 0 else '亏损却有益'
                    out['贡献反例'].append(dict(row, kind=kind))
    for table, rows in out.items():
        frame = pd.DataFrame(rows)
        for field in ('pnl','alt_pnl','alternate','added','lost','common','sale','fees','reserved','excess'):
            if field in frame:
                frame[field] = frame[field].astype('Int64')
        prev.save_csv(dest, table, frame)
