"""从每日研究已核验的业务记录生成清单，不重新读取运行配置和原始账本。"""
import re
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from . import exchange_calendar


BJ = timezone(timedelta(hours=8))
MODES = {'seal': '事前封存', 'replay': '事后重演', 'preview': '程序预览'}
CODE = re.compile(r'(sh60|sz00)[0-9]{4}')


def _stamp(raw):
    try:
        stamp = datetime.fromisoformat(raw)
        if stamp.tzinfo is not None:
            return stamp.astimezone(BJ).strftime('%Y-%m-%d %H:%M:%S')
    except (ValueError, TypeError, OverflowError):
        return ''
    return ''


def _local_time(value):
    # web_research 已将收盘和复核时间转为北京时间，未带时区。
    try:
        return datetime.strptime(value, '%Y-%m-%d %H:%M:%S').isoformat(' ') == value
    except (TypeError, ValueError):
        return False


def _text(record, fields):
    return isinstance(record, dict) and all(isinstance(record.get(k), str) and record[k].strip() for k in fields)


def _records(value):
    return value if isinstance(value, list) else []


def _mapping(value):
    return value if isinstance(value, dict) else {}


def _verified(run, target):
    review = run.get('review')
    if (not target or run.get('status') != '已复核' or not isinstance(review, dict)
            or not _local_time(review.get('at')) or review['at'] < target + ' 15:00:00'
            or not all(type(review.get(k)) is int for k in ('up', 'down', 'spread'))
            or min(review['up'], review['down']) < 0 or review['up'] - review['down'] != review['spread']):
        return False
    op, threshold = run['condition'].split()
    hit = review['spread'] < int(threshold) if op == '<' else review['spread'] > int(threshold)
    return review.get('hit') is hit


def _market(day, item, rows, gaps, sources):
    count = 0
    latest = None
    target = item.get('target')
    for run in _records(item.get('runs')):
        if (not _text(run, ('facts', 'summary', 'counter', 'verify', 'condition', 'file', 'at'))
                or not re.fullmatch(r'close-[\w-]+\.json', run['file'])
                or not re.fullmatch(r'[<>] -?[0-9]{1,10}', run['condition']) or type(run.get('prospective')) is not bool):
            gaps.append('收盘回执字段不完整，未引用。')
            continue
        at = run['at']
        early = run['prospective']
        if not _local_time(at):
            gaps.append('收盘时间无效，未引用。')
            continue
        if at[:10] < day or (early and (at[:10] != day or not '15:00' <= at[11:16] < '21:38')):
            gaps.append('收盘时间与事前标记不符，未引用。')
            continue
        count += int(early)
        label = '当日收盘' if early else '补做回顾'
        if not latest or (early, at) > latest[:2]:
            latest = (early, at, f"{label}（{at}）仅收到主板汇总。{run['facts']} "
                                 f"AI 判断为{run['summary']} 反证与局限为{run['counter']}")
        path = f"data/ai-runs/{day}/{run['file']}"
        sources.append(path + ' · packet.facts、answer、at')
        rows.append(dict(title=f'{label} · AI 输入 · {at}', detail=run['facts']))
        rows.append(dict(title=f'{label} · AI 回执与反证 · {at}', detail=(
            f"{run['summary']} 反证与局限：{run['counter']} 待核：{run['verify']} "
            f"失效条件为次交易日上涨家数减下跌家数 {run['condition']} 家。")))
        if not early:
            gaps.append(f'{at} 的回顾不计入 {day} 事前研究。')
            continue
        review = run.get('review')
        if _verified(run, target):
            result = '触发' if review['hit'] else '未触发'
            detail = (f"上涨 {review['up']} 家，下跌 {review['down']} 家，差值 {review['spread']} 家。"
                      f"{result}失效条件。程序于 {review['at']} 核验，只核对家数差。")
            sources.append(path.removesuffix('.json') + '.review · 绑定原件及次交易日')
        else:
            detail = '复核不符，待核。' if run.get('status') != '待复核' else '待复核，缺可核实的复核结果。'
            gaps.append(f'{at} 的判断对照 {target or "次交易日"} 收盘仍待核。')
        rows.append(dict(title=f'事后复核 · {target or "次交易日"} 收盘 · 对应 {at}', detail=detail))
    if not count:
        gaps.append(f'{day} 缺当日 AI 收盘回执。')
    return count, latest[2] if latest else '缺 AI 收盘输入、结论与反证。'


def _history(day, scan, code, state, at):
    events = []
    roles = set()
    history = _records(state.get('history'))
    if scan.get('changed') or scan.get('invalid'):
        return '原件或回执待核', ['此版本回执不计入事前进度。'], False
    if scan['mode'] == 'preview':
        return '未封存', [], False
    identity = (day, code, scan['version'])
    for event in history:
        if not isinstance(event, dict) or event.get('role') not in ('study', 'review'):
            continue
        started, ended = _stamp(event.get('started')), _stamp(event.get('ended'))
        role = event['role']
        title = '研究' if role == 'study' else '反方复核'
        if event.get('status') != '已返回':
            status = event['status'] if event.get('status') in ('过时返回', '模型调用失败', '回执字段或引用不符') else '回执待核'
            events.append(f'{ended} {title}{status}。')
            continue
        answer = event.get('answer')
        if (not at <= started <= ended or (scan['mode'] == 'seal' and ended >= day + ' 21:38:00')
                or (event.get('day'), event.get('code'), event.get('version')) != identity
                or not _text(answer, ('quote', 'finding', 'counter', 'verify'))
                or answer.get('verdict') not in ('继续研究', '存疑', '否决')
                or (answer.get('day'), answer.get('code'), answer.get('version')) != identity
                or answer['quote'] not in _records(_mapping(event.get('packet')).get('evidence'))):
            events.append(f'{title}回执时间、引用或归属待核。')
            continue
        if scan['mode'] == 'seal':
            roles.add(role)
        events.append(f"{ended} {title}回执，{answer['verdict']}。引用：{answer['quote']}。"
                      f"判断：{answer['finding']}。反证：{answer['counter']}。待核：{answer['verify']}。")
    if 'study' not in roles:
        progress = '无可核事前研究回执'
    elif 'review' not in roles:
        progress = '事前已研究，待复核'
    elif state.get('independent') is not True:
        progress = '事前已复核，缺不同模型复核'
    else:
        progress = '事前已有不同模型复核'
    missed = _stamp(_mapping(scan.get('missed')).get(code))
    if missed[:10] > day and missed >= at:
        events.append(f'事后于 {missed} 登记错过。')
    return progress, events, 'study' in roles


def build(day: str, item: dict) -> dict:
    rows, gaps, sources = [], [], []
    try:
        current = date.fromisoformat(day)
    except (ValueError, TypeError):
        current = None
    if (not current or str(current) != day or not isinstance(item, dict)
            or exchange_calendar.is_session(current) is not True):
        return dict(summary='研究日期或输入无效，待核。', rows=[], gaps=['缺有效的当日研究记录。'], sources=[])
    target = exchange_calendar.next_session(current)
    if item.get('target', '') not in ('', str(target) if target else ''):
        return dict(summary='次交易日与研究日不符，待核。', rows=[], gaps=['记录日期不匹配。'], sources=[])
    market, headline = _market(day, item, rows, gaps, sources)
    for field, label in [('invalid', '收盘原件'), ('rejected', '初筛版本'), ('unverified', '个股回顾')]:
        if type(item.get(field)) is int and item[field] > 0:
            gaps.append(f'{label}有 {item[field]} 份未通过核验，未计入。')

    notes = [r for r in _records(item.get('reviews')) if _text(r, ('name', 'code', 'finding', 'counter', 'verify'))
             and CODE.fullmatch(r['code']) and r.get('day') == day and _stamp(r.get('recorded'))[:10] > day]
    for note in notes:
        rows.append(dict(code=note['code'], title=f"{note['name']} · 事后回顾 · {_stamp(note['recorded'])}",
                         detail=f"{note['finding']} 反证：{note['counter']} 待核：{note['verify']} 不计入当日研究。"))
    if notes:
        sources.append(f'data/scout-reviews/{day}/ · 按代码和登记时间查个股回执，时间均为北京时间。')

    candidates, studied, modes = set(), set(), set()
    horizons = []
    for i in range(1, 4):
        current = exchange_calendar.next_session(current) if current else None
        horizons.append(f'D+{i} {current} ' if current else f'D+{i} 交易日历待核')
    versions = [item.get('scout', {}), *_records(item.get('older'))]
    for scan in versions:
        if not scan:
            continue
        if not isinstance(scan, dict) or scan.get('day') != day or scan.get('mode') not in tuple(MODES):
            gaps.append('初筛记录与研究日不符，未计入。')
            continue
        mode = scan['mode']
        at = _stamp(scan.get('at'))
        if (mode == 'seal' and (at[:10] != day or not '15:00' <= at[11:16] < '21:38')
                or mode == 'replay' and at[:10] <= day):
            gaps.append('初筛封存或重演时间不符，未引用。')
            continue
        label = MODES[mode]
        version = scan.get('version', '')
        if mode != 'preview' and (not isinstance(version, str) or not re.fullmatch('[0-9a-f]{64}', version)):
            gaps.append('初筛版本无效，未引用。')
            continue
        if mode != 'preview':
            label += f' · {version[:8]}'
            sources.append(f'data/scout/{day}/{version}/scan.json · 同目录 event-*.json 为逐股回执。')
        else:
            sources.append(f'data/daily/{day}/market.csv · 程序预览所需的收盘档，未封存。')
        if scan.get('changed') or scan.get('invalid'):
            reason = '原件有变化' if scan.get('changed') else '回执未通过核验'
            gaps.append(f'{label} {reason}，此版本不计入事前进度。')
        grouped = defaultdict(list)
        for candidate in _records(scan.get('candidates')):
            if (_text(candidate, ('code', 'name', 'group', 'reason')) and CODE.fullmatch(candidate['code'])
                    and isinstance(candidate.get('risk'), str)):
                grouped[candidate['code']].append(candidate)
        if not grouped:
            gaps.append(f'{label} 缺可展示的候选记录。')
            gaps.extend(g for g in _records(scan.get('gaps')) if isinstance(g, str) and '收盘' in g)
            continue
        modes.add(mode)
        candidates.update(grouped)
        rows.append(dict(title=f'{label} · {at or "未封存"}',
                         detail=f'程序筛出 {len(grouped)} 只候选，按代码合并。只有当日封存且按时返回的研究才计入事前进度。'))
        tracking = _mapping(_mapping(scan.get('tracking')).get('stocks'))
        states = _mapping(scan.get('states'))
        for code in sorted(grouped, key=lambda c: c not in states):
            matches = grouped[code]
            progress, events, early = _history(day, scan, code, _mapping(states.get(code)), at)
            if early:
                studied.add(code)
            evidence = [f"{r['group']}，{r['reason']}。风险：{r['risk'] or '待核'}。" for r in matches]
            # 跟踪行把原价和试算拼在一起。仅保留有交易日序号的行情段。
            prices = [re.split(r'模拟|扣费', line, maxsplit=1)[0].rstrip('。 ')
                      for line in _records(tracking.get(code)) if isinstance(line, str) and line.startswith(tuple(horizons))]
            trail = '。'.join(prices) or '缺后续行情记录'
            rows.append(dict(code=code, title=f"{matches[0]['name']} · {label} · {progress}",
                             detail='程序依据：' + ' '.join(evidence + events) + f' 事后轨迹：{trail}。'))
    if candidates:
        sources.append('data/daily/对应交易日/market.csv · 事后价格相对研究日收盘，未复权。时间均为北京时间。')
        if not studied:
            gaps.append('缺有效个股事前研究回执，程序筛选和事后回顾均单列。')
    summary = (f'{day} 当日 AI 收盘回执 {market} 份，个股事前研究 {len(studied)} 只，'
               f'事后个股回顾 {len(notes)} 份。')
    if candidates:
        scope = '、'.join(label for mode, label in MODES.items() if mode in modes)
        summary += f'程序初筛（{scope}）去重后有 {len(candidates)} 只候选。'
    else:
        summary += '个股初筛范围待核。'
    return dict(summary=summary + headline, rows=rows, gaps=gaps, sources=sources)
