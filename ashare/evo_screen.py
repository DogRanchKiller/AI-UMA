"""按行情环境批量生成四榜候选。历史两段仅用于筛选，独立观察从登记次日开始。"""
from collections import Counter, defaultdict
from datetime import datetime
from itertools import product
import json
from math import nextafter
from pathlib import Path

from . import evo_governance as gates, evo_history as history, evo_trials as trials, patterns, paths
from .evo_store import BJ, Book, digest, root, seal, writer


def proposals(book, tags):
    template = trials.variants(tags)[0]['rule']
    floor = template['ranges']['amount']
    bands = [('普跌', [0, 35]), ('分化', [nextafter(35, 100), nextafter(65, 0)]), ('普涨', [65, 100])]
    ranks = [('amount', '成交额'), ('recovery', '开盘至收盘涨幅')]
    specs = {}
    for i, (pool, (label, band), (rank, title), hold) in enumerate(product(
            patterns.PATTERNS, bands, ranks, (1, 3))):
        rule = dict(pool=pool, ranges=dict(amount=floor, breadth=band), rank=rank, top=template['top'], hold=hold)
        spec = dict(id=f'S{400+i:03}', name=f'{label}·{patterns.PATTERNS[pool]}·{title}·{hold}日',
                    reason=f'在上涨占比 {band[0]:g} 至 {band[1]:g}% 时比较{title}领先组，检验扣费后能否持续超过四榜与主板',
                    rule=rule)
        specs[digest(rule)[:16]] = trials.validate(spec)

    # 固定首轮普涨回调的成交额门槛，分别检验下探、收复开盘价与分散持有的作用。
    for i, ((rank, title), hold, top, shallow, recovered) in enumerate(product(
            ranks, (1, 3), (2, 5), (False, True), (False, True))):
        ranges = dict(amount=[5e8, 1e13], breadth=[65, 100])
        labels = ['普涨回调', title, f'{hold}日', f'最多{top}只']
        if shallow:
            ranges['dip'] = [0, 2]
            labels.append('下探不超2%')
        if recovered:
            ranges['recovery'] = [0, 100]
            labels.append('收盘不低于开盘')
        rule = dict(pool='pullback', ranges=ranges, rank=rank, top=top, hold=hold)
        spec = dict(id=f'S{450+i:03}', name='·'.join(labels), rule=rule,
                    reason='在普涨日的五亿元以上回调股中，检验日内承接与分散持有能否降低两段回撤并保留净收益')
        specs.setdefault(digest(rule)[:16], trials.validate(spec))

    # 只把能用信号日原始价量精确重算的提案扩展到四榜。资金、竞价和开板次数不能用日线替代。
    fields = {'amount', 'pct', 'recovery', 'dip', 'breadth'}
    for v in book.versions.values():
        if v['origin'] != '已配置中转' or v['retired'] or v['paused']:
            continue
        spec = v['spec']
        rule = spec['rule']
        if not (rule['ranges'].keys() | {rule['rank']}) <= fields:
            continue
        for pool, label in patterns.PATTERNS.items():
            variant = dict(rule, pool=pool)
            if variant != rule:
                specs.setdefault(digest(variant)[:16], trials.validate(dict(
                    spec, rule=variant, name=(label + '·' + spec['name'])[:80])))
    return specs


def selections(frame, days, specs):
    eligible = frame.isST.eq(0) & frame.n.ge(patterns.MIN_BARS)
    up = frame.close.gt(frame.preclose)
    breadth = (100 * (up & eligible).groupby(frame.date).sum() / eligible.groupby(frame.date).sum()).to_dict()
    # 环境使用全主板。逐股特征只计算四榜，信号不读取次日行情。
    picks = frame.loc[eligible & frame[list(patterns.PATTERNS)].any(axis=1)]
    index = {day: i for i, day in enumerate(days)}
    selected = defaultdict(dict)
    for day, rows in picks.groupby('date', sort=True):
        snap = history.snapshot(day, rows, [], {}, {}, {})
        snap.environment['breadth'] = breadth[day]
        cache = {}
        for key, spec in specs.items():
            rule = spec['rule']
            low, high = rule['ranges'].get('breadth', (0, 100))
            if not low <= breadth[day] <= high:
                continue
            identity = (rule['pool'], rule['rank'], rule['top'], tuple((k, tuple(v)) for k, v in rule['ranges'].items()))
            if identity not in cache:
                gaps = []
                cache[identity] = trials._select(rule, snap, gaps), gaps
            selected[key][index[day]] = cache[identity]
    return selected


def screen(frame, suspended, specs, criteria):
    prices = history.Prices(frame, suspended)
    selected = selections(frame, prices.days, specs)
    split = len(prices.days) * 2 // 3
    rows = {}
    for key, spec in specs.items():
        result = rows[key] = dict(spec=spec, passed=True)
        for part, start, stop in [('history', 0, split), ('holdout', split, len(prices.days))]:
            stats, baskets = history.replay(prices, selected[key], spec['rule']['hold'], start, stop)
            stats['avg_codes'] = round(sum(len(t['codes']) for t in baskets)/len(baskets), 2) if baskets else None
            stats['missing_base'] = [t['start'] for t in baskets if t['base'] is None]
            stats['missing_market'] = [t['start'] for t in baskets if t['market'] is None]
            if stats['n'] != stats['paired']['n'] or stats['partial']:
                issue = '缺完整信号或对照'
            elif stats['unresolved'] and stats['unresolved'][0]['day'] < prices.days[max(start, stop-1-spec['rule']['hold'])]:
                issue = '段内缺档或延迟退出未结'
            else:
                issue = gates._failure(stats, criteria[part+'_n'], criteria)
            stats['issue'] = issue
            result[part] = stats
            if issue:
                result['passed'] = False
            if part == 'history' and not issue:
                result['training'] = [dict(codes=t['codes'], part=part, **trials._metrics([t])) for t in baskets]
        if not result['passed']:
            result.pop('training', None)
    return dict(start=prices.days[0], split=prices.days[split], end=prices.days[-1], sessions=len(prices.days),
                stocks=len(prices.index), rows=rows)


def run():
    from . import evolution, resource_guard
    book = Book()
    report = book.reports[max(book.reports)]
    if not report['close']:
        raise ValueError('没有可核的收盘日')
    specs = proposals(book, report['tags'])
    criteria = gates.criteria()
    sources = {name: json.loads((history.ROOT/f'{name}.receipt.json').read_bytes())['digest']
               for name in ('daily_bs', 'meta')}
    engine = digest([Path(m.__file__).read_text('utf8') for m in (trials, history, patterns, gates)] +
                    [Path(__file__).read_text('utf8')])
    folder = root()/'screen'/digest([engine, criteria, sources])[:16]
    known = set()
    for file in folder.glob('*.json'):
        batch = json.loads(file.read_bytes())
        if digest(batch) != file.stem:
            raise ValueError('筛选原件与摘要不符')
        known.update(batch['rows'])
    fresh = {k: v for k, v in specs.items() if k not in known}
    if fresh:
        with resource_guard.heavy('screen'):
            frame, suspended = history.load_bars(history.ROOT)
            if frame.date.iat[-1] > report['close']:
                raise ValueError('历史来源晚于可核收盘日')
            result = screen(frame, suspended, fresh, criteria)
            del frame, suspended
            result.update(at=datetime.now(BJ).isoformat(), engine=engine, criteria=criteria, sources=sources)
            seal(folder/(digest(result)+'.json'), result)
    with writer() as book:
        now = datetime.now(BJ)
        actions = []
        for file in sorted(folder.glob('*.json')):
            source = file.relative_to(root()).as_posix()
            if any(c.get('source') == source for c in book.cases.values()):
                continue
            batch = json.loads(file.read_bytes())
            passed = [r for r in batch['rows'].values() if r['passed']]
            reasons = Counter(r['history']['issue'] or r['holdout']['issue'] for r in batch['rows'].values() if not r['passed'])
            for row in passed:
                previous = set(book.versions)
                key = evolution._register(book, row['spec'], report, '历史筛选', now, actions, origin='历史筛选')
                if key not in previous:
                    # 旧历史后段仅作淘汰参考，独立观察和前向记录均从空表起步。
                    v = book.versions[key]
                    v.update(training=row['training'], history=row['history'], holdout=row['holdout'],
                             samples=row['training'], screen=source, gaps=[], overlap=row['history']['overlap'])
                    check = gates.assess(v, str(now.date()))
                    v.update(level=check['level'], reason=check['reason'], training_summary=gates._summary(v['training']),
                             independent_summary=gates._summary([]), summary=check['forward'], reviewed=False)
            text = (f"{batch['start']} 至 {batch['end']}，{len(batch['rows'])} 个候选，历史两段通过 {len(passed)} 个。"
                    + '、'.join(f'{reason} {n} 个' for reason, n in reasons.most_common(4)))
            actions.append(text)
            book.remember(dict(kind='策略', title='四榜分环境历史筛选', detail=text, source=source), str(now.date()))
        book.save(now, '历史筛选', actions)
    return dict(generated=len(specs), reused=len(specs)-len(fresh), new=len(fresh), actions=actions)


if __name__ == '__main__':
    if paths.HOME == paths.ROOT or not paths.research_jobs():
        raise ValueError('仅在启用研究的独立实例运行')
    print(json.dumps(run(), ensure_ascii=False))
