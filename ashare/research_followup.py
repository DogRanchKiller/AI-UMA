"""只读逐股回执及 R21 前向封存。供私人页面和进化日报共用。"""
from collections import Counter
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json
from math import isfinite
from unicodedata import normalize

from . import board, exchange_calendar as calendar, paths
from .evo_store import BJ

BAD = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError)


def check_preopen(packet, now):
    """核对 hk_preopen.inputs 的程序候选。返回可继续研究的代码，不授予首选资格。"""
    result = dict(status='盘前资料待核', codes=[], missing=[])
    if now.tzinfo is None:
        return result
    now = now.astimezone(BJ)
    try:
        source = date.fromisoformat(packet['source'])
        if (packet['source'] != str(source) or packet['day'] != str(now.date()) or not calendar.is_session(source)
                or calendar.next_session(source) != now.date() or now.time() >= time(9, 25)):
            return dict(result, status='盘前候选已过期或交易日不符')
        if not isinstance(packet['candidates'], list) or not packet.get('market'):
            return result
        for row in packet['candidates']:
            code = row['code']
            if (not board.is_main(('sh' if code.startswith('6') else 'sz') + code)
                    or not isinstance(row['name'], str) or not board.tradable_name(row['name'])
                    or code in result['codes'] + result['missing']):
                raise ValueError
            if (row.get('missing') != [] or not isinstance(row.get('evidence'), list) or not row['evidence']
                    or not all(isinstance(x, str) and x.strip() for x in row['evidence']) or not row.get('trend')
                    or not all(type(row.get(k)) in (int, float) and isfinite(row[k]) and row[k] > 0
                               for k in ('close', 'low', 'high')) or row['low'] > row['high']):
                result['missing'].append(code)
            else:
                result['codes'].append(code)
    except BAD:
        return dict(result, codes=[])
    result['status'] = ('部分或全部资料待核' if result['missing'] else
                        '程序候选待研究' if result['codes'] else '程序未选出候选')
    return result


def _scout(day, now):
    from . import scout_archive
    # 与主动选股页一致，取最早事前版本。不同版本的研究和复核不能拼接。
    seals = []
    for path in (paths.DATA / 'scout' / day).glob('*/scan.json'):
        data = scout_archive.load(day, path.parent.name)
        if data['mode'] == 'seal' and datetime.fromisoformat(data['at']) <= now:
            seals.append(data)
    if not seals:
        return None
    data = min(seals, key=lambda row: (row['at'], row['version']))
    receipts = scout_archive.results(data, now.date())
    if data['changed'] or receipts['invalid']:
        raise ValueError('原件或回执待核')
    universe = data['scan']['universe']
    counts = Counter()
    for code, stock in universe.items():
        if not stock['groups']:
            continue
        counts['candidates'] += 1
        counts['missing'] += bool(scout_archive.packet(data, code)['gaps'])
        state = receipts['states'].get(code)
        if not state:
            continue
        models = {'study': set(), 'review': set()}
        for event in state['history']:
            if datetime.fromisoformat(event['ended']) > now:
                raise ValueError('回执晚于核对时点')
            counts['failed'] += event['status'] != '已返回'
            if event['status'] == '已返回':
                models[event['role']].add(normalize('NFKC', event['model']).strip().casefold())
        independent = any(a != b for a in models['study'] for b in models['review'])
        counts['studied'] += state['studied']
        counts['independent'] += independent
        counts['ready'] += independent and state['ready']
    return dict(day=day, version=data['version'], target=data['target'], scanned=len(universe),
                **{k: counts[k] for k in ('candidates', 'studied', 'independent', 'ready', 'failed', 'missing')})


def _records(now):
    """只核登记和逐日摘要链，历史行情复算由 R21 原入口完成。"""
    root = paths.DATA / 'research/evo-r21'
    files = sorted((root / 'forward').glob('????-??-??.json'))
    if not files:
        return
    from .duel import _digest
    from .forward_daily import FIRST, VERSION
    locks = json.loads((root / 'lock.json').read_bytes())
    reg = (root / 'registration.json').read_bytes()
    registration = 'data/research/evo-r21/registration.json'
    if locks.get(registration, locks.get(registration.replace('/', '\\'))) != sha256(reg).hexdigest():
        raise ValueError('登记不符')
    previous = _digest(locks)
    if previous != VERSION:
        raise ValueError('执行锁与首日不符')
    last = datetime.fromisoformat(json.loads(reg)['at'])
    for file in files:
        if file.stem > str(now.date()):
            break
        row = json.loads(file.read_bytes())
        stamp = row.pop('digest')
        if ((previous == VERSION and stamp != FIRST) or stamp != _digest(row)
                or row['previous'] != previous or row['day'] != file.stem):
            raise ValueError('前向记录与封存不符')
        at = datetime.fromisoformat(row['at'])
        if at > now:
            break
        day = date.fromisoformat(row['day'])
        target = calendar.next_session(day)
        timely = bool(target and at < datetime.combine(target, time(9, 15), BJ))
        if (not calendar.is_session(day) or at < max(last, datetime.combine(day, time(15), BJ))
                or row['next_day'] != (str(target) if target else None) or row['timely'] is not timely):
            raise ValueError('前向记录日期不符')
        previous, last = stamp, at
        yield row


def _forward(now):
    signals, cases, totals = {}, [], Counter()
    latest = None
    observed = set()
    for row in _records(now):
        day = row['day']
        source = f'data/research/evo-r21/forward/{day}.json'
        latest = dict(day=day, observed=row['observed'], timely=row['timely'], candidates=None,
                      omitted=None, declined=None, peer_missing=None, source=source)
        if row['timely']:
            totals['sealed'] += 1
            candidates = row['candidates']
            latest.update(candidates=len(candidates), omitted=0, declined=0,
                          peer_missing=sum(c['peer_missing'] for c in candidates))
            for c in candidates:
                code, key = c['code'], c['key']
                if not board.is_main(code) or key not in ('E1', 'C2', 'N') or not isinstance(c['accepted'], list):
                    raise ValueError('候选字段待核')
                signals[day, code, key] = c
                if not c['accepted']:
                    latest['omitted'] += 1
                    cases.append(dict(kind='策略', title=f'R21 程序放弃 · {code} {key}', source=source,
                                      detail=f"{day} 各方案均未选入。{c['reason']}。后续走势单列。"))
            # 每份影子账包含历次决定，只取信号当日的放弃，避免跨日重计。
            for mode, account in row['accounts'].items():
                for d in account['decisions']:
                    if d['signal'] == day and d['action'] == '放弃':
                        latest['declined'] += 1
                        cases.append(dict(kind='策略', title=f"R21 影子方案放弃 · {d['code']} {d['key']}",
                                          detail=f"{day} {mode}，{d['reason']}。", source=source))
        else:
            totals['late'] += 1
        totals['skipped'] += len(row['skipped'])
        for item in row['tracked']:
            signal, code, key = item['signal'], item['code'], item['key']
            original = signals[signal, code, key]
            horizon, change = item['horizon'], item['change']
            expected = date.fromisoformat(signal)
            if type(horizon) is not int or not 1 <= horizon <= 3:
                raise ValueError('观察期不符')
            for _ in range(horizon):
                expected = calendar.next_session(expected)
            event = signal, code, key, horizon
            if (not expected or str(expected) != item['day'] or item['day'] > day or event in observed
                    or item['accepted'] != original['accepted']):
                raise ValueError('候选与原始封存不符')
            observed.add(event)
            if item['status'] != '可核' or type(change) not in (int, float) or not isfinite(change):
                totals['missing'] += 1
                continue
            chosen = bool(original['accepted'])
            totals['checked'] += 1
            if chosen and change >= 0:
                continue
            kind, label = (('失败', '入选后下跌') if chosen else
                           ('遗漏', '放弃后上涨') if change > 0 else ('策略', '放弃后未涨'))
            totals['lost' if chosen else 'missed' if change > 0 else 'counter'] += 1
            cases.append(dict(kind=kind, title=f'R21 {label} · {code} {key}', source=source,
                              detail=f"{signal} {original['reason']}。D+{horizon} {item['day']} 收盘变化 {change:+.2f}%，"
                                     '未扣费，成交与判断对错待核。'))
    if latest is None:
        return None, []
    latest.update({k: totals[k] for k in ('sealed', 'late', 'skipped', 'checked', 'missing', 'lost', 'missed', 'counter')})
    return latest, cases


def snapshot(now=None):
    """按北京时间只读汇总。缺档返回 None，绝不回退到更早的盘前名单。"""
    if now is not None and now.tzinfo is None:
        raise ValueError('需要带时区的核对时点')
    now = datetime.now(BJ) if now is None else now.astimezone(BJ)
    day = now.date() if now.hour >= 15 else now.date() - timedelta(days=1)
    while calendar.is_session(day) is False:
        day -= timedelta(days=1)
    result = dict(scout=None, forward=None, scores={}, findings=[], cases=[], gaps=[])
    scores, gaps = result['scores'], result['gaps']
    try:
        result['scout'] = _scout(str(day), now) if calendar.is_session(day) else None
    except BAD:
        gaps.append('逐股原件或回执异常，覆盖待核。')
    scout = result['scout']
    if scout:
        text = (f"{day} 程序扫描 {scout['scanned']} 只，候选 {scout['candidates']} 只。逐股 AI 研究 {scout['studied']} 只，"
                f"不同模型复核 {scout['independent']} 只，研究通过 {scout['ready']} 只。资料缺口 {scout['missing']} 只，"
                f"无效返回 {scout['failed']} 次。")
        if scout['missing'] or scout['failed']:
            gaps.append('逐股研究存在缺资料或无效返回，需按原版本复核。')
    else:
        text = f'{day} 缺可核的事前逐股封存，程序候选和 AI 覆盖待核。'
        gaps.append(text)
    scores['主动选股事前核对'] = text
    if not scout or scout['ready'] < scout['candidates'] or scout['failed']:
        result['findings'].append(dict(area=10, priority=1, title='核对逐股研究资料与独立回执',
                                       source=f'data/scout/{day}', detail=text))
    try:
        result['forward'], result['cases'] = _forward(now)
    except BAD:
        gaps.append('R21 登记、封存链或观察记录异常，暂停引用。')
    f = result['forward']
    if not f:
        text = 'R21 暂无可核前向封存。'
        gaps.append(text)
    else:
        text = (f"截至 {f['day']}，登记后行情 {f['observed']} 天，按时封存 {f['sealed']} 日。"
                f"D+1 至 D+3 可核 {f['checked']} 条，缺价或停牌 {f['missing']} 条，入选后下跌 {f['lost']} 条，"
                f"放弃后上涨 {f['missed']} 条、未涨 {f['counter']} 条。收盘变化未扣费，观察期重叠。")
        if f['timely']:
            text += f"末日候选 {f['candidates']} 条，全部方案未选 {f['omitted']} 条，影子方案放弃 {f['declined']} 次。"
        if f['day'] != str(day) or f['late'] or f['skipped'] or f['peer_missing']:
            gaps.append(f"R21 应核至 {day}，实际至 {f['day']}，超时或日历缺失 {f['late']} 日，漏封 {f['skipped']} 日，"
                        f"末日同业缺失 {f['peer_missing'] if f['timely'] else '待核'}。")
    scores['R21 前向观察'] = text
    result['findings'].append(dict(area=3, priority=2, title='复核 R21 放弃、遗漏与下跌反例', detail=text,
                                   source=f['source'] if f else 'data/research/evo-r21/forward', local_only=True))
    return result
