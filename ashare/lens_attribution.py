"""只读 D1 封存和结算。按当时的候选、行业与约束复核，绝不以今日重筛补历史。"""
from collections import Counter, defaultdict
from datetime import date, datetime
from functools import lru_cache
from statistics import mean

from . import board, decision_auto, decision_sim as sim, exchange_calendar
from .lens_validation import _number, _table


# 固定研究起点：此前封存可核对，但不能事后划入新口径的前向样本。
START = '2026-12-15'
RISK = ('同行业已有持仓或预案', '现金、单股或组合限额不足一手', '剩余现金不足一手含费金额',
        '单股仓位超过净值', '组合剩余仓位不足一手', '单股压力损失超过', '组合压力损失超过')


def _groups(plan):
    groups = defaultdict(set)
    rows = {r['code']: r for r in plan['rows']}
    if len(rows) != len(plan['rows']) or rows.keys() & plan['scan'].keys():
        raise ValueError('重复代码')
    for code, r in rows.items():
        if r.get('held'):
            continue
        if r['missing'] or r['action'] == '待核':
            groups['资料待核'].add(code)
            continue
        if r['against'] or r['method'] == '观察':
            groups['基础条件未过'].add(code)
            continue
        groups['原规则'].add(code)
        order = r['action'] == '建仓' and r['qty'] > 0
        risk = r['reason'].startswith(RISK)
        if plan['version'] == 2 and r.get('entry'):
            groups['增强通过' if risk or order else '增强过滤'].add(code)
        if order:
            groups['委托'].add(code)
        elif risk or not r.get('entry'):
            groups['风险限制'].add(code)
    groups['初筛外有形态'] = {c for c, m in plan['scan'].items() if m}
    groups['全板基准'] = {c for c in rows.keys() | plan['scan'].keys() if board.is_main(c)}
    return rows, groups


def _net(entry, exit_price):
    cost, proceeds = entry * 100, exit_price * 100
    return 100 * ((proceeds - decision_auto.fees(proceeds, True)) / (cost + decision_auto.fees(cost)) - 1)


def _outcomes(rows, codes, bars):
    """信号收盘、次日开盘、再隔 1/2/3 日。中间缺日不挪期。"""
    returns = {1: {}, 3: {}, 'late': {}}
    states = {}
    for c in codes:
        signal = bars[0].get(c)
        entry = bars[1].get(c)
        expected = rows[c].get('close') if c in rows else (signal or {}).get('close')
        if not signal or not entry or signal['close'] != expected or entry['prev'] != expected:
            states[c] = '缺价或基准变动'
        elif entry['op'] >= entry['up']:
            states[c] = '开盘涨停'
        elif not expected * 98 <= entry['op'] * 100 <= expected * 102:
            states[c] = '超出区间'
        else:
            states[c] = '区间内'
            prior = entry
            for age, market in enumerate(bars[2:], 1):
                bar = market.get(c)
                if not bar or bar['prev'] != prior['close']:
                    break
                prior = bar
                if age in (1, 3) and bar['op'] > bar['down']:
                    returns[age][c] = _net(entry['op'], bar['op'])
                    if age == 3:
                        late = bars[2][c]
                        if late['op'] < late['up'] and expected * 98 <= late['op'] * 100 <= expected * 102:
                            returns['late'][c] = _net(late['op'], bar['op'])
    return states, returns


def _batch(path, day, market):
    p = sim._read(path)
    stamp = datetime.fromisoformat(p['sealed'])
    if stamp.tzinfo is None:
        raise ValueError('封存时间缺时区')
    stamp = stamp.astimezone(sim.BJ)
    if stamp.date().isoformat() > day:
        return None
    target = sim._seal_target(p, stamp, path.stem)
    rows, groups = _groups(p)
    days = []
    while target and str(target) <= day:
        days.append(str(target))
        if str(target) == day or len(days) == 4:
            break
        target = exchange_calendar.next_session(target)
    states, results = {}, {}
    book = None
    if days:
        states, results = _outcomes(rows, groups['全板基准'], [market(p['day']), *map(market, days)])
        file = sim._root() / 'book' / path.name
        if file.is_file():
            book = sim._read(file)
            if book['day'] != days[0] or not book['planned']:
                raise ValueError('结算批次不符')
            trades = {t['code']: t for t in book['trades']}
            if len(trades) != len(book['trades']) or trades.keys() != {c for c, r in rows.items() if r['qty']}:
                raise ValueError('委托与结算不符')
            for c, t in trades.items():
                r = rows[c]
                if (t['action'], t['qty']) != (r['action'], r['qty']):
                    raise ValueError('委托与结算不符')
                if c in groups['委托']:
                    if t.get('price') and (states.get(c) != '区间内' or t['price'] != market(days[0])[c]['op']
                                           or not r['low'] <= t['price'] <= r['high']):
                        raise ValueError('成交开盘价不符')
                    groups['模拟成交' if t.get('price') else '委托未成'].add(c)
    return p, rows, groups, days, states, results, book


def build(data, desk):
    day = desk['day']
    following = exchange_calendar.next_session(date.fromisoformat(day))
    market = lru_cache(maxsize=6)(sim._market)
    batches, reasons, comparisons, filters, examples, peers, timing, trades, notes = [], [], [], [], [], [], [], [], []
    paired = defaultdict(list)
    fills = mature = 0
    latest = ''
    for path in sorted((sim._root() / 'plans').glob('????-??-??.json'), reverse=True):
        if path.stem > day and path.stem != str(following):
            continue
        try:
            batch = _batch(path, day, market)
        except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError):
            notes.append(f'{path.stem} 的封存、结算或行情不符，整批待核。')
            continue
        if not batch:
            continue
        p, rows, g, days, states, results, book = batch
        v2 = p['version'] == 2
        prospect = p['day'] >= START
        label = f"{p['target']} V{p['version']}" + ('前向' if prospect else '回看')
        status = ('待开盘' if not days else '待结算' if not book else '待首次可卖' if len(days) == 1
                  else '已到 1 日' if len(days) < 4 else '已到 3 日')
        if not batches and v2:
            latest = (f"{p['target'][5:]} 预案：原规则 {len(g['原规则'])} 只，增强过滤 {len(g['增强过滤'])} 只，"
                      f"风险限制 {len(g['风险限制'])} 只，委托 {len(g['委托'])} 只。")
        for group in ('增强过滤', '风险限制', '资料待核'):
            counts = Counter(rows[c]['reason'] for c in sorted(g[group]))
            reasons.extend([reason, n, group, label] for reason, n in counts.most_common())
        fills += len(g['模拟成交'])
        batches.append([label, status, len(g['原规则']), len(g['增强通过']) if v2 else '—', len(g['风险限制']),
                        len(g['委托']), len(g['模拟成交']) if book else '—', len(g['资料待核']), p['market']['label']])
        if not days:
            continue
        if book:
            for t in book['trades']:
                trades.append([p['target'], t['code'], t['action'], t['qty'], t['trigger'],
                               f"{t['price']/100:.2f}" if t.get('price') else t['reason'], f"{t['fee']/100:.2f}",
                               f"{t['realized']/100:+.2f}" if 'realized' in t else '—'])
        keys = ['原规则'] + (['增强通过'] if v2 else []) + (['模拟成交'] if book else []) + ['全板基准']
        for group in keys:
            counts = Counter(states.get(c, '缺价或基准变动') for c in g[group])
            comparisons.append([label, group, len(g[group]), counts['区间内'], counts['开盘涨停'], counts['超出区间'],
                                counts['缺价或基准变动']])
        mature += len(days) >= 2
        for age in (1, 3):
            if len(days) <= age:
                continue
            net = results[age]
            means = {}
            for key in keys:
                codes = g[key] & net.keys()
                if codes:
                    means[key] = mean(net[c] for c in codes)
            if v2 and {'原规则', '增强通过', '全板基准'} <= means.keys():
                paired[prospect, age].append(means)
            for key in ('增强过滤', '风险限制', '基础条件未过', '初筛外有形态', '资料待核', '委托未成'):
                if not g[key]:
                    continue
                codes = sorted(g[key] & net.keys(), key=lambda c: (-net[c], c))
                win = sum(net[c] > 0 for c in codes)
                lost = sum(net[c] < 0 for c in codes)
                filters.append([label, age, key, f'{len(codes)}/{len(g[key])}', win if codes else '—', lost if codes else '—',
                                _number(mean(net[c] for c in codes) if codes else None)])
                for c in dict.fromkeys(codes[:1] + codes[-1:]):
                    examples.append([label, age, key, c, _number(net[c]), rows[c]['reason'] if c in rows else p['scan'][c]])
            for key in keys:
                valid = g[key] & net.keys()
                group_gap = []
                if key != '全板基准':
                    for c in valid:
                        sector = rows[c].get('sector')
                        others = [net[x] for x in rows.keys() & net.keys() if x != c and sector and rows[x].get('sector') == sector]
                        if len(others) >= 5:
                            group_gap.append(net[c] - mean(others))
                gap = means[key] - means['全板基准'] if key in means and key != '全板基准' else None
                peers.append([label, age, key, f'{len(valid)}/{len(g[key])}', _number(means.get(key)), _number(gap, ' 点'),
                              _number(mean(group_gap) if group_gap else None, ' 点'), len(group_gap) if key != '全板基准' else '—'])
                if age == 3 and key != '全板基准':
                    later = valid & results['late'].keys()
                    early = valid & results[1].keys()
                    timing.append([label, key, len(later), _number(mean(results['late'][c]-net[c] for c in later) if later else None, ' 点'),
                                   len(early), _number(mean(results[1][c]-net[c] for c in early) if early else None, ' 点')])
    summary = []
    for (prospect, age), pairs in sorted(paired.items(), reverse=True):
        base, enhanced, all_stocks = [mean(m[k] for m in pairs) for k in ('原规则', '增强通过', '全板基准')]
        summary.append(['前向' if prospect else '回看', age, len(pairs), _number(base), _number(enhanced), _number(all_stocks),
                        _number(enhanced-base, ' 点'), _number(enhanced-all_stocks, ' 点')])
    forward = len(paired[True, 1])
    title = ('暂无可核封存' if not batches else '尚未到首次可卖日' if not mature and fills else
             '暂无前向配对结果' if not forward else f'已有 {forward} 个前向配对日')
    return dict(title=title, summary=latest + f'截至 {day} 日终，D1 封存 {len(batches)} 批，模拟新建仓 {fills} 笔。'
                + ('前向样本不足，不能判断增强筛选是否有效。' if forward < 20 else '仅展示配对差值，未检验统计显著性。'),
                metrics=[['已到 1 日', f'{mature} 批'], ['前向配对 · 1 日', f'{forward} 批']], tables=[
        _table('每批有多少只进入下一步', ['目标开盘', '进度', '原规则', '增强通过', '风险限制', '委托', '成交', '待核', '市场判断'], batches,
               '只看新仓。原规则指当晚方法成立、资料齐全且无反证。V2 再核位置和盈亏比；风险限制含市场、仓位、行业与预算。V1 未做增强。'),
        _table('为什么没有委托', ['封存理由', '只数', '环节', '目标开盘'], reasons,
               '逐只按原版记录归类，资料待核不视为风险过滤。'),
        _table('开盘能否进入', ['目标开盘', '组别', '总数', '区间内', '涨停', '区间外', '缺价或变基准'], comparisons,
               '统一检查相对信号收盘 ±2% 且未开盘涨停。区间内只表示价格可比，资金和仓位按模拟账本另核。'),
        _table('增强判断与原规则 · 同日配对', ['样本', '隔日数', '共同日', '原规则', '增强', '全板', '增强减原规则', '增强减全板'], summary,
               f'从 {START} 信号起计前向。仅 V2 三组都有结果的日期，组内等权，再按日等权。持有期可能重叠，不累乘。'),
        _table('方向与选股 · 逐批比较', ['目标开盘', '隔日数', '组别', '可核/总数', '净均', '较全板', '较同行', '同行可核'], peers,
               '全板取当晚封存的主板扫描范围。同行用当晚详评中同业、同窗口可核的其他股票，至少 5 只。各组均按一手计双边 D1 费用，隔 1 或 3 个交易日开盘退出。缺日、昨收不连贯或出口跌停不计，不顺延。'),
        _table('过滤后错过的上涨与避开的亏损', ['目标开盘', '隔日数', '原因', '可核/总数', '净赚', '净亏', '净均'], filters,
               '假设放开对应筛选，但保留相同价格区间和费用。初筛外仅统计当晚扫描有形态、未进详评的股票。待核单列，不把缺数当成判断错误。'),
        _table('遗漏举例 · 每组最高与最低', ['目标开盘', '隔日数', '原因', '股票', '净收益', '封存依据'], examples,
               '事后对照，不能据此断定当时有预算或能成交。点击代码查看个股。'),
        _table('择时与退出 · 同股配对', ['目标开盘', '组别', '入场配对', '晚买一天', '退出配对', '早卖两天'], timing,
               '以原开盘买、隔 3 日开盘卖为参照。晚买沿用原价区间、同日卖；早卖改隔 1 日卖、同日买。正值表示改动后净收益更高。'),
        _table('模拟实际执行与退出', ['日期', '股票', '动作', '股数', '原始理由', '成交价或未成原因', '费用（元）', '已实现（元）'], trades,
               '按账本实际股数及成交费用，区别于一手对照。未卖出的浮动盈亏不算已实现。')], notes=notes)
