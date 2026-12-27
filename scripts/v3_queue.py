"""S7 离线研究队列。项目根目录运行；无参数只核对、重放并输出进度。"""
import argparse
import base64
import csv
import hashlib
import json
import math
import re
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from unicodedata import normalize

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ashare import evo_governance as gov, exchange_calendar
from ashare.evo_store import BJ, digest, seal


RELEASE = Path('data/release/v3-1226')
STAGES = ('training', 'independent', 'forward')
LABELS = ('待历史验证', '历史候选', '独立通过', '前向通过待审核')
TERMS = dict(fee_pct=.30, stress_pct=.70, market='同日主板随机', base='同日四榜去重')
RULING = 'a6108e4b2fffccfb3c87d679096ebcddca9792617103036726af4a4770f7e752'
ROUND_TWO = ('S10', 'S11', 'S04')
S02 = 'S02-e344de0d100d9ae7'
S02_PROTOCOL = '69d87b97d41dd189c87be707636236f1e25e88339af30bc51ef2f5c3da50b2cf'
S02_CONCLUSION = '04df6abacb98279aa260c0448d4f1c79efa9321d0c2865574d2ccfb1ff8b914f'
S02_EVENTS = ('8fe4f7cc33b4de33da163106aa87fcb3e1adf43a5549e21d0d5d92d96d491f5e',
              '14f589b6574718fc2a9ee7f60b8b157315912c571ab780e2beabee124f473bd0')
CALENDAR = Path('data/research/m3b-1225/round2-1226/calendar/sessions.json')
CALENDAR_SHA256 = '8442c8952e97e9a74a14693673c8a11ead5468a3b6018464a6bb7122465761ad'
ARCHIVES = (
    ('docs/策略研究登记-2026-12-25.md', '4d7e8d7a03ad1582354568e1c4fbebb708686fac20f990be2bde71b075777338'),
    ('docs/策略研究结论-课题一-2026-12-25.md', '19bac324422fa1871794df4e914e3e9c23e073540742ea45a0bb9d1bb00f79a0'),
    ('data/research/m3-1225/pullback-env/results.json', '7211c5f938cd707e74fe5ea9f994bcbca4d432610b7dcb4cb84d0b0e0051e8c8'),
    ('data/research/m3b-1225/登记-课题二.md', '104cd384d7d7a3f8bd564124a2d6965a06750e80dbe98abfe4c6349294882f10'),
    ('data/research/m3b-1225/结论-课题二.md', 'd0ea1dadfe0a200a2d78779ec93a8a88dfcf973e99cff0477f3b318c20a4ea6e'),
    ('data/research/m3b-1225/calc/results.json', '0742f21078be9dc2fa06841b8d3338baf86ef4ba94e9a78574e0830d517172e2'),
)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def text(obj, key):
    value = obj.get(key)
    require(isinstance(value, str) and value.strip(), f'缺少 {key}')
    return value.strip()


def canonical(value):
    return ''.join(normalize('NFKC', value).casefold().split())


def verify(root, path, expected):
    file = (root / path).resolve()
    require(file.is_relative_to(root) and file.is_file(), f'证据不存在：{path}')
    raw = file.read_bytes()
    require(raw.strip() and hashlib.sha256(raw).hexdigest() == expected, f'证据摘要不符：{path}')
    return raw


def archives(root):
    """只导入已对账的旧结论；两段都已看过，绝不装进独立样本。"""
    files = [verify(root, *pair) for pair in ARCHIVES]
    one, two = json.loads(files[2]), json.loads(files[5])
    require(two['sha256']['登记-课题二.md'] == ARCHIVES[3][1], '课题二登记不匹配')
    items = {}
    for group, rule in [('E1', '主板成交额低于此前20日均额'), ('E2', '涨停家数低于此前5日均数'),
                        ('E3', '昨日涨停股今天平均涨幅小于0'), ('A', '突破日成交均价高于此前20日最高价')]:
        if group == 'A':
            topic, offset = '课题二', 3
            segments = list(two['整日剔除'].values())
            require(all(s['gates'][1] is False and s['trimmed'] < 0 for s in segments), '课题二结论不符')
            rows = [s['batch'] for s in segments]
            reason = '两段差值区间含零，去顶后差值均负，后段控制突破幅度后未过线'
        else:
            topic, offset = '课题一', 0
            require(one['status'][group]['step1'] == '不成立' and not one['status'][group]['both'], '课题一结论不符')
            rows = [one['segments'][part]['step2'][group] for part in ('前', '后')]
            reason = '两段失效日回调均未弱于同日随机，差值区间含零'
        require(all(r['drawdown'] > .10 and r['stress'] < 0 and r['trimmed'] < 0 for r in rows), '逐批结论不符')
        version = f'{topic}-{group}'
        items[version] = dict(version=version, topic=topic, registered='2026-12-25', rule=rule,
                              status='淘汰', reason=reason + '；两段回撤超限、压力和去顶收益均负',
                              history=[{k: r[k] for k in ('n', 'net', 'stress', 'drawdown', 'trimmed', 'random', 'base')}
                                       for r in rows], sources=dict(ARCHIVES[offset:offset+3]))
    return items


def round_progress(items):
    first = [v for v in items.values() if v.get('round', 1) == 1]
    second = [v for v in items.values() if v.get('round') == 2]
    ready = (len(first) == 5 and S02 in items and all(v['status'] == '淘汰' for v in first))
    if ready and len(second) < len(ROUND_TWO) and all(v['status'] in ('淘汰', '历史候选') for v in second):
        next_topic = ROUND_TWO[len(second)]
    else:
        next_topic = None
    return dict(first_topics=len({v['topic'] for v in first}), first_attempts=len(first),
                second_topics=[v['topic'] for v in second], second_limit=len(ROUND_TWO),
                next_topic=next_topic, total_attempts=len(items))


def register(items, event, day, root):
    topic = text(event, 'topic')
    require(re.fullmatch(r'S(?:0[1-9]|1[0-9]|2[0-4])', topic), '课题编号应为 S01–S24')
    topics = {v['topic'] for v in items.values()}
    groups = event['groups']
    second = event.get('round') == 2
    require(type(event.get('round', 1)) is int and event.get('round', 1) in (1, 2), '未授权轮次')
    if second:
        require(topic == round_progress(items)['next_topic'] and topic not in topics,
                '第二轮仅按 S10、S11、S04 顺序，前题须完成或有证据淘汰，不得重复')
        require(isinstance(groups, dict) and len(groups) == 1, '第二轮每题仅一组')
        for i, expected in enumerate(S02_EVENTS, 1):
            verify(root, RELEASE / 'queue' / 'events' / f'{i:04}.json', expected)
        name = canonical(text(event, 'name'))
        require(all(event['sha256'] not in v.get('sources', {}).values() and
                    event['sha256'] != v.get('registration_sha256') and
                    name != canonical(v.get('spec', {}).get('name', '')) for v in items.values()),
                '登记原件或课题名称重复')
    else:
        require(topic not in topics and len(topics) < 3, '课题已登记或首轮三个课题名额已满')
        require(topic not in ROUND_TWO, '第二轮课题须按授权顺序登记')
    require(isinstance(groups, dict) and 1 <= len(groups) <= 3, '须一次登记 1–3 组')
    for key in ('owner', 'name', 'reason', 'novelty', 'data', 'counter', 'trade'):
        text(event, key)
    registered = text(event, 'registered')
    require(gov._date(registered) and registered <= day and event.get('prior_confirmed') is True,
            '须核实原稿先于计算且日期有效')
    origin = text(event, 'origin')
    require(origin == '外部导入' or (origin == '本机登记' and registered == day), '本机登记不能回填')
    require(event.get('terms') == TERMS and event['criteria'] == gov.criteria(), '事前对照、费用或门槛不一致')
    mode = 'dual_lots' if topic == 'S02' or second else 'shared'
    require(event.get('mode', mode) == mode, '账户模式与登记不符')
    if second:
        require(registered >= max(v['registered'] for v in items.values()) and items[S02]['spec']['protocol'] == S02_PROTOCOL,
                '第二轮须沿用首轮 S02 交易口径，不得回填至首轮之前')
    elif topic == 'S02':
        hashes = re.findall(r'统一口径\.md\s+SHA-256\s+([a-f0-9]{64})\b', event['data'])
        require(len(hashes) == 1, '缺少唯一的统一口径摘要')
        protocol = Path(event['source']).with_name('统一口径.md')
        require(event['sha256'].encode() in verify(root, protocol, hashes[0]), '统一口径与登记稿不匹配')
        verify(root, protocol.with_name('裁决-01-两档批次.md'), RULING)
    for group in groups:
        rule = text(groups, group)
        require(group.strip() and not any(canonical(v['rule']) == canonical(rule) for v in items.values()),
                '参数组为空或规则重复')
        version = topic + '-' + digest([event, group])[:16]
        spec = dict(id=group, name=event['name'], reason=event['reason'], rule=rule, trade=event['trade'], terms=TERMS)
        if mode == 'dual_lots':
            spec.update(protocol=S02_PROTOCOL if second else hashes[0], ruling=RULING)
        items[version] = dict(topic=topic, version=version, registered=registered, rule=rule, spec=spec, mode=mode,
                              owner=event['owner'], counter=event['counter'], origin=origin, engine=None,
                              registration_sha256=event['sha256'],
                              registration=event['source'], data=event['data'], novelty=event['novelty'],
                              criteria=event['criteria'], training=[], independent=[], forward=[], paused=False,
                              retired=False, limited=False, active=False, status=LABELS[0], reason='等待历史检验')
        if second:
            items[version].update(round=2, reason='待封存全部历史信号日，尚无历史结果')


def number(x):
    return type(x) in (int, float) and math.isfinite(x)


def matches(value, expected):
    return number(value) and math.isclose(value, expected, rel_tol=1e-10, abs_tol=1e-8)


def historical_sessions(root, dates):
    if not any(gov._date(d) and '2018' <= d[:4] <= '2024' and date.fromisoformat(d).weekday() < 5 for d in dates):
        return None
    require(root and (root / CALENDAR).is_file(), '2018–2024 历史交易日未核实，缺已核准的日历')
    days = json.loads(verify(root, CALENDAR, CALENDAR_SHA256))
    require(isinstance(days, list) and len(days) == 1699 and days[0] == '2018-01-02' and days[-1] == '2024-12-31'
            and all(gov._date(d) and date.fromisoformat(d).weekday() < 5 for d in days)
            and days == sorted(set(days)), '历史日历格式或范围不符')
    return frozenset(days)


def history_session(day, sessions):
    d = date.fromisoformat(day)
    if 2018 <= d.year <= 2024 and d.weekday() < 5:
        require(sessions is not None, f'历史交易日未核实：{day}')
        return day in sessions
    result = exchange_calendar.is_session(d)
    require(result is not None, f'历史交易日未核实：{day}')
    return result


def check_signal(row, cutoff, sessions=None):
    days = row['days']
    require(isinstance(days, list) and len(days) >= 2 and gov._date(row['start']) and all(gov._date(d) for d in days)
            and row['start'] < days[0] and days == sorted(set(days)) and days[-1] <= cutoff,
            '逐日估值日期不符')
    first, last = date.fromisoformat(row['start']), date.fromisoformat(days[-1])
    expected = []
    while first <= last:
        if history_session(first.isoformat(), sessions):
            expected.append(first.isoformat())
        first += timedelta(days=1)
    require([row['start'], *days] == expected, '逐日估值漏交易日或含非交易日')
    codes, picks = row['candidates'], row['picks']
    require(isinstance(codes, list) and codes and len(set(codes)) == len(codes)
            and all(re.fullmatch(r'(sh60|sz00)\d{4}', c) for c in codes), '缺完整主板候选')
    chosen = sorted(codes, key=lambda c: hashlib.sha256((c + row['start']).encode()).hexdigest())[:4]
    require([p['code'] for p in picks] == chosen, '必须先按哈希取前四，不补位')


def timeline(signals, rows, name, fee, *, control=False):
    """只沿本账户的占用末日和余额开下一批，不借用另一档的批次。"""
    require(isinstance(rows, list) and rows, f'缺 {name} 批次')
    opening, peak, end, count = 20000., 20000., '', 0
    returns, drawdown = [], 0.
    for row in signals:
        if not control and row['start'] <= end:
            continue
        require(count < len(rows) and rows[count]['start'] == row['start'], f'{name} 漏批、重叠或倒序')
        account = rows[count]
        count += 1
        require(account.get('settled') is True and account.get('confirmed') is True, '批次未结算或未确认')
        require(account.get('fee') == fee, f'{name} 费率不符')
        require(opening > 0 and matches(account.get('start_equity'), opening), f'{name} 开批权益不符')
        picks, days = row['picks'], row['days']
        budget = opening / max(2, len(picks))
        lots = account['lots']
        require(isinstance(lots, list) and len(lots) == len(picks) and all(type(n) is int for n in lots),
                f'{name} 缺逐股成交手数')
        costs = gross = 0.
        pnl = [0.] * len(days)
        end = days[0]
        for p, n in zip(picks, lots):
            if p['reason'] in ('停牌', '转ST', '开盘涨停'):
                require(n == 0, '不可买入的股票须留现金')
                continue
            require(p['reason'] == '可买' and all(number(p[k]) and p[k] > 0 for k in ('buy', 'amount')),
                    '缺开盘原价、成交额或成交条件')
            unit = p['buy'] * 100
            size = min(math.floor(budget / (unit * (1+fee)) + 1e-9), math.floor(.01*p['amount']/unit + 1e-9))
            require(n == size, f'{name} 预算或容量手数不符')
            if not n:
                continue
            require(all(number(p[k]) and p[k] > 0 for k in ('sell', 'buy_factor', 'sell_factor'))
                    and p['sell_day'] in days[1:], '缺实际卖价、复权因子或退出日')
            exit_index = days.index(p['sell_day'])
            marks = p['adj_closes']
            require(isinstance(marks, list) and len(marks) == exit_index and marks[0] is not None,
                    '缺持有期逐日复权收盘')
            end = max(end, p['sell_day'])
            principal = unit * n
            costs += principal * fee
            entry = p['buy'] * p['buy_factor']
            exit_price = p['sell'] * p['sell_factor']
            gross += principal * (exit_price / entry - 1)
            mark = entry
            for i in range(len(days)):
                close = marks[i] if i < exit_index else exit_price
                if close is not None:  # 已确认停牌的持有日沿用前值
                    require(number(close) and close > 0, '复权收盘无效')
                    mark = close
                pnl[i] += principal * (mark / entry - 1)
        require(end == account['end'], f'{name} 批次占用末日不符')
        closing = opening + gross - costs
        require(matches(account.get('cost'), costs) and matches(account.get('gross_pnl'), gross)
                and matches(account.get('end_equity'), closing), f'{name} 费用、复权盈亏或期末权益不符')
        returns.append(closing/opening-1)
        require(matches(account.get('ret'), returns[-1]), f'{name} 批收益不符')
        nav = account['nav']
        require(isinstance(nav, list) and len(nav) == days.index(end) + 1
                and all(matches(value, (opening+x-costs)/opening) for value, x in zip(nav, pnl)), '逐日净值不符')
        for x in pnl[:len(nav)]:
            equity = opening + x - costs
            peak = max(peak, equity)
            drawdown = max(drawdown, 100*(1-equity/peak))
        opening = closing
    require(count == len(rows), f'{name} 多余或重复批次')
    drop = min(math.ceil(count/20), sum(x > 0 for x in returns))
    trimmed = math.prod(1+x for x in sorted(returns)[:count-drop])-1
    return dict(n=count, end_equity=opening, net=100*(opening/20000.-1), drawdown=drawdown, trimmed=100*trimmed)


def audit_timelines(event, cutoff, root=None):
    require(event.get('mode') == 'dual_lots' and event.get('terms') == TERMS and 'rows' not in event
            and event.get('ruling') == RULING
            and event.get('complete_signals') is True, '必须按双账户提交完整信号与独立批次，不接收配对表')
    signals = event['signals']
    require(isinstance(signals, list) and signals, '缺全量信号日')
    sessions = historical_sessions(root, (s['start'] for s in signals))
    previous = ''
    for signal in signals:
        check_signal(signal, cutoff, sessions)
        require(previous < signal['start'] and '2018-01-02' <= signal['start'] <= cutoff, '信号重复、倒序或越界')
        previous = signal['start']
    summary = {}
    for name, rate in (('normal', .003), ('stress', .007)):
        rows = event[name]
        require(isinstance(rows, list) and rows and all(gov._date(r['start']) for r in rows)
                and [r['start'] for r in rows] == sorted(r['start'] for r in rows), f'{name} 时间轴无效')
        require(event['checked_dates'][name] == [[r['start'], r['end']] for r in rows], f'{name} 同档独立对账日期不一致')
        summary[name] = {}
        for part, early in (('前段', True), ('后段', False)):
            dates = [s for s in signals if (s['start'] <= '2023-12-20') == early]
            batches = [r for r in rows if (r['start'] <= '2023-12-20') == early]
            if not dates and not batches:
                continue
            result = timeline(dates, batches, name, rate)
            for key in ('base', 'market'):
                controls = [b[key] for b in batches]
                if None in controls:
                    result[key] = None  # 缺候选或未结算，不能拿可比子集替代整段
                    continue
                for b, c in zip(batches, controls):
                    require(c['start'] == b['start'], f'{name} 非同日对照')
                    check_signal(c, cutoff, sessions)
                result[key] = timeline(controls, controls, key, rate, control=True)['net']
            summary[name][part] = result
    return summary


def historical_verdict(summary, gates):
    """裁决 01：只在整段将压力复利交给治理门槛，绝不构造逐批配对。"""
    for part, minimum in (('前段', gates['history_n']), ('后段', gates['holdout_n'])):
        normal = summary['normal'].get(part)
        if not normal or normal['n'] < minimum:
            return '待核', f'{part}普通账户不足 {minimum} 批'
        if normal['market'] is None or normal['base'] is None:
            return '淘汰', f'{part}普通账户缺完整同日对照'
        metrics = dict(normal, stress=summary['stress'][part]['net'])
        if reason := gov._failure(metrics, minimum, gates):
            return '淘汰', part + reason
    return '历史候选', '两段历史通过，等待登记后独立样本；未取得独立或前向资格'


def batch(row, day):
    require(row.get('confirmed') is True and row.get('settled') is True, '批次未经确认或未完整结算')
    require(type(row.get('n')) is int and row['n'] == 1, '只能输入逐批证据')
    start, end = text(row, 'start'), text(row, 'end')
    require(gov._date(start) and gov._date(end) and start < end <= day, '批次日期无效或尚未结束')
    require(row.get('market_day') == row.get('base_day') == start, '缺同日主板随机或规则对照')
    require(row.get('terms') == TERMS, '未确认两档费用或对照口径')
    nav = row.get('nav')
    require(isinstance(nav, list) and nav, '缺逐日净值')
    values = [row[k] for k in ('net', 'stress', 'base', 'market')]
    require(all(map(number, values + nav)) and min(nav) >= 0 and min(values) >= -100, '净值或收益无效')
    require(row.get('mode', 'shared') == 'shared' and 'accounts' not in row, '批次账户模式与登记不符')
    require(number(row.get('filled_ratio')) and 0 <= row['filled_ratio'] <= 1
            and math.isclose(row['net'], (nav[-1]-1)*100, abs_tol=1e-6)
            and math.isclose(row['stress'], row['net'] - .4*row['filled_ratio'], abs_tol=2e-6), '成本或净值不符')
    peak, dd = 1., 0.
    for value in nav:
        peak = max(peak, value)
        dd = max(dd, 100 * (1 - value / peak))
    return dict(row, drawdown=dd)


def plan_summary(manifest, starts):
    return dict(count=len(manifest), first=starts[0], last=starts[-1], sha256=digest(manifest))


def plan_history(v, event, root):
    manifest = event.get('manifest')
    require('history_plan' not in v and 'timelines' not in v, '历史计划已封存，不能替换')
    if v['mode'] == 'dual_lots':
        second = v.get('round') == 2
        fields = {'signals'} if second else {'signals', 'normal', 'stress'}
        require(isinstance(manifest, dict) and set(manifest) == fields, '缺双档全量计划或含非计划字段')
        signals = manifest['signals']
        require(isinstance(signals, list) and signals and all(gov._date(s) for s in signals)
                and signals == sorted(set(signals)), '缺全量信号日或重复倒序')
        plan = dict(signals=plan_summary(signals, signals))
        if second:
            require('2018-01-02' <= signals[0] and signals[-1] <= min('2026-12-18', v['registered']),
                    '历史信号日越界')
            sessions = historical_sessions(root, signals)
            for day in signals:
                require(history_session(day, sessions), f'历史非交易日：{day}')
            v.update(history_plan=plan, status=LABELS[0],
                     reason=f'已封存 {len(signals)} 个信号日，待两档完整结算和同档独立对账')
            return
        signal_days = set(signals)
        for name in ('normal', 'stress'):
            pairs = manifest[name]
            require(isinstance(pairs, list) and pairs and all(isinstance(p, list) and len(p) == 2
                    and p[0] in signal_days and gov._date(p[1]) and p[0] < p[1] for p in pairs), f'{name} 批计划无效')
            starts = [p[0] for p in pairs]
            require(starts == sorted(set(starts)), f'{name} 批计划重复或倒序')
            plan[name] = plan_summary(pairs, starts)
        v.update(history_plan=plan, reason='双档计划已封存，等待完整历史核验')
        return
    require(isinstance(manifest, list) and manifest, '缺全量历史批清单')
    previous, keys = '', set()
    for entry in manifest:
        require(isinstance(entry, list) and len(entry) == 3, '历史清单须列批号、信号日、结算日')
        key, start, end = entry
        require(isinstance(key, str) and key.strip() and canonical(key) not in keys, '批次不可复用')
        require(gov._date(start) and gov._date(end) and previous < start < end <= v['registered'],
                '历史越界、倒序或重叠')
        keys.add(canonical(key))
        previous = end
    sessions = historical_sessions(root, (d for _, start, end in manifest for d in (start, end)))
    for _, start, end in manifest:
        for day in (start, end):
            require(history_session(day, sessions), f'历史非交易日：{day}')
    v.update(history_plan=plan_summary(manifest, [r[1] for r in manifest]), manifest=manifest,
             history_pending=[], status=LABELS[0],
             reason=f'历史计划已封存，等待全部 {len(manifest)} 批')


def collect_history(v, event, day, used):
    # 不把前缀交给 assess：一个盈利前缀即使达到 60 批，也不能开启独立阶段。
    require('history_pending' in v, '已交齐不能追加')
    require(all(event.get(k) is True for k in ('mechanism_passed', 'counter_checked', 'criteria_met')),
            '须确认原登记各段全样本、机制和反证核对')
    rows = event.get('rows')
    require(isinstance(rows, list) and rows, '缺历史批次')
    pending, manifest = v['history_pending'], v['manifest']
    offset = len(pending)
    checked, additions = [], set()
    for i, raw in enumerate(rows, offset):
        row = batch(raw, day)
        key = canonical(text(row, 'batch'))
        sample = (row['start'], row['end'], tuple(row['nav']), row['stress'], row['base'], row['market'])
        require(key not in used and key not in additions and sample not in used and sample not in additions,
                '批次不可复用')
        require(i < len(manifest) and [row['batch'], row['start'], row['end']] == manifest[i],
                '历史批次与全量清单不符')
        additions.update((key, sample))
        checked.append(dict(row, evidence=event['sha256']))
    used.update(additions)
    pending.extend(checked)
    if len(pending) < len(manifest):
        v['reason'] = f'历史批次未交齐（{len(pending)}/{len(manifest)}），等待其余批次'
        return False
    v['training'] = v.pop('history_pending')
    return True


def verify_engine(root, files, *, snapshot=None):
    require(root is not None and isinstance(files, dict) and files, '缺选股实现文件清单')
    if snapshot is not None:
        require(set(snapshot) == set(files), '封存源码清单与实现不符')
    for path, sha in files.items():
        require(Path(path).suffix == '.py' and not Path(path).is_absolute(), '须提供项目内选股实现源码相对路径')
        if snapshot is None:
            verify(root, path, sha)
        else:
            raw = base64.b64decode(snapshot[path], validate=True)
            require(raw.strip() and hashlib.sha256(raw).hexdigest() == sha, f'封存源码摘要不符：{path}')
    return digest(files)


def apply(items, event, day, used, root=None, *, replay=False):
    op = event['op']
    require(event.get('confirmed') is True, '来源和证据须明确确认')
    if op == 'register':
        register(items, event, day, root)
        return
    v = items[event['version']]
    require(v['status'] not in ('淘汰', '正式通过'), '该版本已结案')
    if op == 'conclusion':
        require(event['status'] in ('淘汰', '待核'), '通过只能由逐批证据评估')
        require(event['sha256'] != v['registration_sha256'], '登记稿不能代替结论证据')
        require(event['status'] == '淘汰' or not (v['training'] or 'timelines' in v), '已有逐批评估，不能改回待核')
        if v.get('round') == 2:
            require(event['sha256'] not in {sha for _, sha in ARCHIVES} and
                    event['sha256'] not in {old.get(k) for old in items.values()
                    for k in ('registration_sha256', 'conclusion_sha256', 'timeline_sha256')}
                    and event['sha256'] != S02_CONCLUSION, '结论须为本题独立证据')
            v['conclusion_sha256'] = event['sha256']
        v.update(status=event['status'], reason=text(event, 'reason'), conclusion=event['source'])
        return
    if op == 'implementation':
        if v.get('round') == 2:
            require('timelines' not in v and not v['engine'], '第二轮实现只可在历史结算前封存一次')
        else:
            require(v['mode'] == 'shared' and gov.assess(v, day)['level'] == 2 and not v['engine']
                    and not v['independent'] and 'pending' not in v,
                    '仅可在独立首个信号前封存一次选股实现，变更须另立版本')
        snapshot = None
        if replay:
            path = root / RELEASE / 'queue' / 'implementations' / (v['version'] + '.json')
            require(path.is_file(), '缺少封存源码副本')
            snapshot = json.loads(path.read_bytes())
            require(isinstance(snapshot, dict), '封存源码副本无效')
        engine = verify_engine(root, event.get('files'), snapshot=snapshot)
        v.update(engine=engine, implementation=event['files'], implementation_day=day)
        if v['mode'] == 'shared':
            v.update(reason='选股实现已封存，等待独立信号', samples=gov.evidence(v))
        elif 'history_plan' in v:
            v['reason'] = '信号日和实现已封存，待两档完整结算和同档独立对账'
        return
    if v['engine'] and not replay:
        require(verify_engine(root, v['implementation']) == v['engine'], '选股实现变更须另立版本')
    if op == 'history_plan':
        plan_history(v, event, root)
        return
    if op == 'history':
        require('history_plan' in v and digest(event.get('plan')) == digest(v['history_plan']),
                '须先封存全量历史计划并核对总批数、首末信号日和清单摘要')
    if v['mode'] == 'dual_lots':
        require(op == 'history' and 'timelines' not in v, '双账户仅支持一次完整历史核验，不接收配对或后续阶段')
        if v.get('round') == 2:
            require(v['engine'] and event.get('engine') == v['engine'], '历史评估须绑定封存的选股实现')
        require(all(event.get(k) is True for k in ('mechanism_passed', 'counter_checked', 'criteria_met')),
                '须确认原登记假设、反证及额外标准')
        plan = v['history_plan']
        require(digest([s['start'] for s in event['signals']]) == plan['signals']['sha256'] and
                (v.get('round') == 2 or all(digest(event['checked_dates'][k]) == plan[k]['sha256']
                                            for k in ('normal', 'stress'))),
                '信号或同档批次与全量清单不符')
        summary = audit_timelines(event, min(v['registered'], '2026-12-18'), root)
        status, reason = historical_verdict(summary, v['criteria'])
        v.update(timelines=summary, timeline_source=event['source'], timeline_sha256=event['sha256'],
                 status=status, reason=reason)
        return
    require(v['status'] != '待核' or op == 'history', '待核版本须先提交完整历史证据')
    level = gov.assess(v, day)['level']
    if op in ('signal', 'settle', 'review') and level >= 2:
        require(v['engine'], '须先封存选股实现，变更须另立版本')
    if op == 'history':
        require(level == 1, '须在历史阶段提交全量批次')
        if not collect_history(v, event, day, used):
            return
    elif op == 'review':
        require(level == 4, '尚未通过前向')
        review = event['review']
        require(v['origin'] != '外部导入' and review['trusted'] is True and review['samples'] == gov.evidence(v)
                and review['version'] == v['version'] and review['at'] == day and text(review, 'reason')
                and canonical(text(review, 'reviewer')) != canonical(v['owner']), '独立复核无效或未覆盖最新证据')
        v['review'] = review
        if review.get('passed') is False:
            v.update(status='淘汰', reason='独立审核未过：' + review['reason'])
            return
        require(review.get('passed') is True, '复核未确认')
    else:
        require(1 <= level <= 3, '当前阶段不接收批次')
        stage = STAGES[level-1]
        if op == 'signal':
            require(event.get('engine') == v['engine'], '信号与封存选股实现不符，变更须另立版本')
            require(level > 1 and event['stage'] == stage and event.get('start') == day and text(event, 'selection')
                    and 'pending' not in v and day > v['registered']
                    and exchange_calendar.is_session(date.fromisoformat(day)) is True, '未到新信号阶段或已有待结算信号')
            require(day > max(r['end'] for s in STAGES for r in v[s]), '信号与已有批次重叠')
            key = canonical(text(event, 'batch'))
            signal = (day, canonical(event['selection']))
            require(key not in used and signal not in used, '批次不可复用')
            used.update((key, signal))
            v['pending'] = dict(start=day, batch=event['batch'], stage=stage, signal=event['sha256'], engine=v['engine'])
            return
        require(op == 'settle' and 'pending' in v, '必须先按信号日封存，禁止补录或跨阶段')
        row = event['row']
        require(all(row.get(k) == value for k, value in v['pending'].items()), '结算与封存信号不符')
        row = batch(row, day)
        require(exchange_calendar.is_session(date.fromisoformat(row['end'])) is True, '结算日未核实')
        del v['pending']
        v[stage].append(dict(row, evidence=event['sha256']))
    result = gov.assess(v, day)
    level, reason = result['level'], result['reason']
    require(1 <= level <= 4, reason)
    status = LABELS[level-1]
    if result['reviewed']:
        status, reason = '正式通过', '仅研究审核通过，无启用授权'
    elif level < 4 and len(v[STAGES[level-1]]) >= (v['criteria']['history_n'], v['criteria']['holdout_n'],
                                                v['criteria']['forward_n'])[level-1]:
        status = '淘汰'
    if status == '历史候选' and not v['engine']:
        reason = '等待封存选股实现，尚不能提交独立信号'
    v.update(status=status, reason=reason, samples=gov.evidence(v))


def directions(root, items, progress):
    path = root / RELEASE / 'directions.csv'
    rows = []
    if path.exists():
        with path.open(encoding='utf-8-sig', newline='') as f:
            rows = list(csv.DictReader(f))
        require(len(rows) == 24 and {r['id'] for r in rows} == {f'S{i:02}' for i in range(1, 25)}, '候选表缺号或重复')
    topics = {v['topic'] for v in items.values()}
    choices, busy = [], []
    for row in rows:
        code, state = row['id'], row['status']
        require(state in ('可审题', '待数据', '已覆盖', '审题中'), '未知候选状态')
        advice = {'待数据': '补齐当时可得数据前不立项', '已覆盖': '不换参数重试',
                  '审题中': '等原团队，不重复立项', '可审题': '仅可提案查重'}[state]
        if code in topics:
            advice = '已登记：' + '、'.join(v['status'] for v in items.values() if v['topic'] == code)
        elif code in ROUND_TWO:
            advice = '第二轮下一题，先查重再登记' if code == progress['next_topic'] else '第二轮已授权，等待前题'
        elif state == '审题中':
            busy.append(code)
        elif state == '可审题':
            file, _, line = row['evidence'].partition('#L')
            ref = (root / file).resolve()
            if not (row['reason'].strip() and ref.is_relative_to(root) and ref.is_file() and ref.stat().st_size
                    and (not line or 0 < int(line) <= len(ref.read_text('utf-8-sig').splitlines()))):
                advice = '依据待核，不能提案'
            else:
                choices.append(code)
        row['advice'] = advice
    if progress['next_topic']:
        action = f"第二轮下一题 {progress['next_topic']}：先查重，再按原标准登记一组"
    elif len(progress['second_topics']) == len(ROUND_TWO):
        action = '第二轮名额已满，不再新增尝试'
    elif progress['second_topics']:
        action = '等待当前题完成历史核验或有证据结案，暂不开下一题'
    elif len(topics) >= 3:
        action = '首轮名额已满，第二轮尚未开放'
    elif not rows:
        action = '缺候选表，不能建议新提案'
    elif busy:
        action = '等待 ' + '、'.join(busy) + ' 原团队登记及结果；目前不另立项'
    elif choices:
        action = '先查重 ' + '、'.join(choices) + '；新机制、当时可得数据及反证设计确认后才可登记'
    else:
        action = '没有证据充分的下一提案，等待新数据'
    return rows, action


def report(root, items, day):
    progress = round_progress(items)
    ideas, action = directions(root, items, progress)
    pending = [v for v in items.values() if v['status'] not in ('淘汰', '正式通过')]
    counts = {k: sum(v['status'] == k for v in items.values()) for k in (*LABELS, '待核', '淘汰', '正式通过')}
    if pending:
        first = max(pending, key=lambda v: (bool(v.get('pending')), v['status'] in ('待历史验证', '待核')))
        action = first['version'] + '：' + ('等已封存信号结算' if first.get('pending') else first['reason']) + '。' + action
    summary = (f"首轮 {progress['first_topics']}/3 课题，{progress['first_attempts']} 次尝试。"
               f"第二轮 {len(progress['second_topics'])}/3 课题（S10 → S11 → S04，各一组），累计 {len(items)} 次尝试。") + '，'.join(
        f'{k} {n}' for k, n in counts.items())
    lines = [f'# {day} 持续研发 · 离线', '', summary, '', '**下一步**：' + action, '',
             '正式通过仅指研究审核，不是启用授权。旧报告前后段均为回看；独立、前向只认登记后分开封存的新信号。',
             '', '## 待验证', '']
    if not pending:
        lines.append('无待验证版本。')
    for v in pending:
        if v['mode'] == 'dual_lots':
            lines.append(f"- {v['version']}：{v['status']}；{v['reason']}；独立 0 批、前向 0 批")
            continue
        nums = '/'.join(str(len(v[s])) for s in STAGES)
        if 'history_pending' in v:
            nums = f"{len(v['history_pending'])}（计划 {len(v['manifest'])}）/0/0"
        lines.append(f"- {v['version']}：{v['status']}，历史/独立/前向 {nums} 批；{v['reason']}" +
                     ('；有待结算信号' if v.get('pending') else ''))
    lines.extend(['', '## 全部尝试', ''])
    for v in items.values():
        lines.append(f"- {v['version']} · {v['rule']}：{v['status']}。{v['reason']}")
        if v.get('round') == 2:
            signals = v.get('history_plan', {}).get('signals')
            state = f"{signals['count']} 日（{signals['first']} 至 {signals['last']}）" if signals else '未封存'
            lines.append('  - 第二轮 · 信号计划：' + state + '；实现：' + ('已封存' if v['engine'] else '未封存')
                         + '；独立 0 批、前向 0 批')
            if 'timelines' not in v:
                lines.append('  - 队列未核算双档历史，不能据此认定通过')
            if 'timelines' in v and 'conclusion' in v:
                lines.append('  - ' + v['conclusion'])
        if 'history' in v:
            lines.append('  - 前/后段：' + '；'.join(f"{r['n']} 批，净 {r['net']:+.2%}，压力 {r['stress']:+.2%}，"
                                               f"回撤 {r['drawdown']:.2%}，去顶 {r['trimmed']:+.2%}" for r in v['history']))
            lines.append('  - ' + list(v['sources'])[1])
        elif 'timelines' in v:
            for name, rate in (('normal', '0.30%'), ('stress', '0.70%（只判整段净收益）')):
                for part, metrics in v['timelines'][name].items():
                    values = '，'.join(label + ('缺失' if metrics[k] is None else f'{metrics[k]:.2f}%')
                                       for k, label in [('net', '净'), ('drawdown', '回撤'), ('trimmed', '去顶'),
                                                        ('market', '随机'), ('base', '四榜')])
                    lines.append(f"  - {part} {rate}：{metrics['n']} 批，{values}")
            lines.append('  - ' + v['timeline_source'])
        else:
            lines.append('  - ' + v.get('conclusion', v['registration']))
    lines.extend(['', '## 提案备选（仅查重，不占名额）', ''])
    for row in sorted(ideas, key=lambda r: r['advice'] != '仅可提案查重'):
        lines.append('- {id} {name} · {status}：{advice}。{reason}（{evidence}）'.format(**row))
    data = dict(day=day, counts=counts, progress=progress, next=action, waiting=[v['version'] for v in pending],
                attempts=list(items.values()), directions=ideas)
    return data, '\n'.join(lines) + '\n'


def run(root, day, incoming=None):
    folder = root / RELEASE / 'queue'
    items = archives(root)
    seen, used = set(), set()
    previous = ''
    events = sorted((folder / 'events').glob('*.json'))
    for i, file in enumerate(events, 1):
        entry = json.loads(file.read_bytes())
        stamp = entry.pop('digest')
        require(file.name == f'{i:04}.json' and digest(entry) == stamp and previous <= entry['day'] <= day,
                '事件缺页、修改或日期异常')
        previous = entry['day']
        event = entry['event']
        seen.add(digest(event))
        verify(root, event['source'], event['sha256'])
        apply(items, event, previous, used, root, replay=True)
    for v in items.values():
        if v.get('engine') and v['status'] not in ('淘汰', '正式通过'):
            require(verify_engine(root, v['implementation']) == v['engine'], '活动选股实现变更须另立版本')
    new = incoming is not None and digest(incoming) not in seen
    if new:
        raw = verify(root, text(incoming, 'source'), text(incoming, 'sha256'))
        if incoming['op'] not in ('register', 'conclusion'):
            payload = {k: v for k, v in incoming.items() if k not in ('source', 'sha256')}
            require(digest(json.loads(raw)) == digest(payload), '逐批/复核输入与证据文件不一致')
        apply(items, incoming, day, used, root)
    data, markdown = report(root, items, day)
    if new:
        if incoming['op'] == 'implementation':
            path = folder / 'implementations' / (incoming['version'] + '.json')
            copy = {p: base64.b64encode(verify(root, p, sha)).decode('ascii') for p, sha in incoming['files'].items()}
            seal(path, copy)
        entry = dict(day=day, event=incoming)
        seal(folder / 'events' / f'{len(events)+1:04}.json', dict(entry, digest=digest(entry)))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'queue.json').write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False), 'utf-8')
    for name in ('进度.md', day + '.md'):
        (folder / name).write_text(markdown, 'utf-8')
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('event', nargs='?', type=Path)
    args = parser.parse_args()
    try:
        event = None
        if args.event:
            raw = args.event.read_bytes()
            event = json.loads(raw)
            if event['op'] not in ('register', 'conclusion'):
                event.update(source=args.event.resolve().relative_to(Path.cwd()).as_posix(),
                             sha256=hashlib.sha256(raw).hexdigest())
        result = run(Path.cwd(), datetime.now(BJ).date().isoformat(), event)
        print(len(result['attempts']), '次尝试；', result['next'])
        for v in result['attempts']:
            if 'spec' in v:
                print(v['version'], v['spec']['id'], v['status'], v['reason'])
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.error(str(exc))


if __name__ == '__main__':
    main()
