"""独立盲评复核。只读原题、封存回执与日线，不进入模型研究的版本登记。"""
from collections import defaultdict
from datetime import date, timedelta
from hashlib import sha256
from math import isfinite
import re
from statistics import fmean

from . import decision_feed, exchange_calendar, paper, trend_company
from .lab import blind, history, review, sample


FIELDS = ('r1', 'r5', 'r20', 'r60', 'vx', 'gap_ma5', 'gap_ma20', 'gap_ma60',
          'gap_high20', 'gap_low20', 'atr_pct', 'is_limit')
ANALYSTS = tuple(k for k, v in review.ROLES.items() if v == 'analyst')
CLAIM = re.compile(r'(?<![a-z0-9_.])(' + '|'.join(FIELDS) + r')\s*[=＝:：]\s*([+−-]?\d+(?:\.\d+)?|true|false)(?![\d.])', re.I)
NUMBER = re.compile(r'([+−-]?\d+(?:\.\d+)?)\s*([%％倍])')
RETURN = re.compile(r'(当|单|60|20|5|1)日(?:涨停)?(?:累计|仅|只|已|仍|并)*(上涨|下跌|涨|跌)(?:幅)?(?:仍|有|达|为)*$')
AVERAGE = re.compile(r'(高出|高于|低于)(5|20|60)日均?线$')


def _phrase(prefix, unit):
    if unit == '倍':
        return ('vx', 1) if prefix.endswith(('5日均量的', '五日均量的', '量比为', '量比')) else (None, 1)
    match = RETURN.search(prefix)
    if match:
        period, verb = match.groups()
        return 'r' + ('1' if period in ('当', '单') else period), -1 if '跌' in verb else 1
    match = AVERAGE.search(prefix)
    if match:
        return 'gap_ma' + match[2], -1 if match[1] == '低于' else 1
    if prefix.endswith(('高出此前20日高点', '超过此前20日高点', '此前20日高点高')):
        return 'gap_high20', 1
    if prefix.endswith(('此前20日高点低', '此前20日高点尚低', '此前20日高点下跌')):
        return 'gap_high20', -1
    if prefix.endswith(('ATR占收盘价', 'ATR占收盘价的')):
        return 'atr_pct', 1
    return None, 1


def check_facts(facts, recomputed):
    extra = facts.keys() - set(FIELDS)
    if extra:
        raise ValueError('未来或未登记字段 ' + '、'.join(sorted(extra)))
    if any(v is not None and (type(v) is not bool if k == 'is_limit' else
           type(v) not in (float, int) or not isfinite(v)) for k, v in facts.items()):
        raise ValueError('题面字段类型不符')
    if facts != recomputed:
        raise ValueError('封存与截断重算不符')


def morning(data, asof, codes):
    """早间复核只取昨收及截止时已见的公司资料，不读取当天收盘快照。"""
    cutoff = decision_feed.batch_time(asof)
    if not cutoff or cutoff.strftime('%H:%M') >= '09:30' or not exchange_calendar.is_session(cutoff.date()):
        raise ValueError('需要已核交易日的盘前时刻')
    previous = _previous(str(cutoff.date()))
    closes = trend_company._market(data, previous)[0] if previous else {}
    firms = trend_company.build(data, asof, codes)
    return {code: dict(asof=asof, date=previous, close=closes.get(code), source=f'daily/{previous}/market.csv#close',
                       company=firms[code]) for code in codes}


def sentences(answer, facts):
    """只给明确的字段等式和有方向的指标引用判对错，不据数字巧合判准确。"""
    rows = []
    for section in ('evidence', 'risk', 'invalidate'):
        for text in re.split('[。！？；\n]+', answer[section]):
            if not text.strip():
                continue
            refs = []
            if section == 'invalidate':
                rows.append(dict(section=section, text=text, status='失效条件', check=answer.get('check'), refs=[]))
                continue
            for field, raw in CLAIM.findall(text):
                field = field.lower()
                value = raw.lower() == 'true' if raw.isalpha() else float(raw.replace('−', '-'))
                actual = facts.get(field)
                status = ('缺证' if actual is None else '一致' if value == actual and
                          isinstance(value, bool) == isinstance(actual, bool) else '事实错误')
                refs.append(dict(field=field, value=actual, claimed=raw, status=status))
            prose = CLAIM.sub('', text)
            for match in NUMBER.finditer(prose):
                raw, unit = match.groups()
                if raw == '0.3' and '成本' in text and unit != '倍':
                    refs.append(dict(field='prompt', value='0.3%', claimed=raw, status='待核'))
                    continue
                value = abs(float(raw.replace('−', '-')))
                field, sign = _phrase(prose[:match.start()].rstrip(), unit)
                if field and not raw.startswith(('-', '−')):
                    actual = facts.get(field)
                    status = '缺证' if actual is None else '一致' if actual == value*sign else '事实错误'
                    refs.append(dict(field=field, value=actual, claimed=raw, status=status))
                    continue
                matches = [k for k, v in facts.items() if type(v) in (float, int) and
                           (k == 'vx') == (unit == '倍') and abs(v) == value]
                refs.append(dict(claimed=raw, candidates=matches, status='待核' if matches else '缺证'))
            if '涨停' in text and 'is_limit' not in {r.get('field') for r in refs}:
                refs.append(dict(field='is_limit', value=facts.get('is_limit'), status='待核'))
            status = next((s for s in ('事实错误', '缺证', '待核', '一致') if any(r['status'] == s for r in refs)), '推断待核')
            rows.append(dict(section=section, text=text, status=status, refs=refs))
    return rows


def _previous(day):
    stamp = date.fromisoformat(day) - timedelta(days=1)
    while exchange_calendar.is_session(stamp) is False:
        stamp -= timedelta(days=1)
    return str(stamp) if exchange_calendar.is_session(stamp) else None


def _labels(frame, data, days, cases, issues):
    # 复用原登记的成交、复权和顺延口径。重算时物理截断日线，不能只在全表上挑最终行。
    frame = history._valid(frame[frame.code.isin({c['code'] for c in cases}) & frame.date.isin(days)])
    track = frame.iloc[:0]
    panel, _ = sample._panel(frame, days, track, data/'daily')
    bars = {(r.date, r.code): r for r in frame.itertuples()}
    for day in sorted({c['date'] for c in cases}):
        if day not in days:
            issues.append(f'{day} 无当日日线')
            continue
        end = days.index(day) + 1
        prefix = days[max(0, end-62):end]
        short, _ = sample._panel(frame[frame.date.isin(prefix)], prefix, track, data/'daily')
        previous = short[short.date == _previous(day)].set_index('code')
        short = short[short.date == day].set_index('code')
        current = panel[panel.date == day].set_index('code', drop=False)
        following = panel[panel.date == days[end]].set_index('code') if end < len(days) else panel.iloc[:0].set_index('code')
        for c in cases:
            if c['date'] != day:
                continue
            code = c['code']
            try:
                if code not in current.index or code not in short.index:
                    raise ValueError('缺连续日线')
                row = current.loc[code]
                check_facts(c['facts'], review._snapshot(short.loc[code]))
                check_facts(c['facts'], review._snapshot(row))
            except ValueError as exc:
                issues.append(f"{day} {c['case_id']} {exc}")
                continue
            c.update(blind._follow(dict(day=days[-1], calendar=days), c, row, following, bars), verified=True)
            if code in previous.index:
                c['previous'] = review._snapshot(previous.loc[code])


def sessions(start, day):
    start = date.fromisoformat(start)
    return [str(start + timedelta(days=i)) for i in range((date.fromisoformat(day)-start).days+1)
            if exchange_calendar.is_session(start + timedelta(days=i)) is True]


def archive(data, day, frame):
    root = data/'research/model-lab'
    ctx = dict(out=root, day=day)
    replies = defaultdict(list)
    for row in blind.load(ctx):
        replies[row['case_id']].append(row)
    cases = []
    for stamp, packet in ctx['archive'].items():
        if stamp < blind.START:
            continue
        seal = paper._read(root/'blind'/stamp/'seal.json')
        path = data/'daily'/stamp/'summary.json'
        market = paper._read(path) if path.exists() else {}
        strength = '未知'
        if market.get('day') == stamp and not market.get('partial_snapshot') and all(
                type(market.get(k)) is int for k in ('up', 'down')):
            diff = market['up'] - market['down']
            strength = '强' if diff > 0 else '弱' if diff < 0 else '平'
        for key, spec in seal['cases'].items():
            cases.append(dict(case_id=key, date=stamp, code=spec['code'], horizon=spec['horizon'],
                              task='、'.join(spec['strategies']), version=seal['version'], market=strength,
                              facts=packet['facts'][key], answers=replies[key], verified=False,
                              status='待核', net_pct=None, exit=None))
    if cases:
        dates = frame.loc[frame.date <= day, 'date']
        if dates.empty or dates.max() < day:
            raise ValueError('日线尚未覆盖复核日')
        days = sessions(min(blind.START, dates.min()), day)
        _labels(frame, data, days, cases, ctx['blind_issues'])
    return cases, ctx['blind_issues']


def partition(cases, days, *, open_final=False):
    """从原始登记日算交易日。前两段各 60 日，跨界按真实退出日剔除。"""
    groups = {k: [] for k in ('开发', '验证', '留验')}
    counts = dict(purged=0, hidden=0)
    for c in cases:
        if c['date'] not in days:
            continue
        i = days.index(c['date'])
        if i >= 120 and not open_final:
            counts['hidden'] += 1
            continue
        if i < 120:
            boundary = 60 if i < 60 else 120
            if len(days) > boundary and (not c['exit'] or c['exit'] >= days[boundary]):
                counts['purged'] += 1
                continue
        groups['开发' if i < 60 else '验证' if i < 120 else '留验'].append(c)
    return groups, counts


def controls(cases):
    """固定日期和作答期限，只换题面指标。题号绑定资料内容，不携带证券身份、原答卷和标签。"""
    by_day = defaultdict(dict)
    for c in cases:
        if c['verified']:
            by_day[c['date']][c['code']] = c['facts']
    questions, links = {}, {}
    for c in cases:
        day, code = c['date'], c['code']
        codes = sorted(by_day[day])
        if not c['verified'] or 'previous' not in c or len(codes) < 2:
            continue
        other = codes[(codes.index(code)+1) % len(codes)]
        keys = []
        for mode, facts in enumerate((c['facts'], c['previous'], by_day[day][other])):
            identity = (c['version'], c['case_id'], mode, *(facts[k] for k in FIELDS))
            key = sha256(repr(identity).encode()).hexdigest()[:16]
            questions[key] = dict(date=day, horizon=c['horizon'], facts=facts)
            keys.append(key)
        links[c['case_id']] = dict(keys=keys, other=other, previous=_previous(day))
    packet = review._packets(dict(sorted(questions.items())))['analyst']
    return packet, links


def control_scores(cases, packet, links, replies, through):
    """仅作离线回顾，每位分析者每题只接受一份答卷。"""
    votes = defaultdict(list)
    for name in ANALYSTS:
        rows = review.validate_submission(packet, packet['answers'][0]['date'], name, replies[name])
        for r in rows:
            if r['p_net_positive'] is not None:
                votes[r['case_id']].append(r['p_net_positive'])
    result = []
    for c in cases:
        link = links.get(c['case_id'])
        if not link or not c['exit'] or not c['date'] < c['exit'] <= through or c['net_pct'] is None:
            continue
        groups = [votes[key] for key in link['keys']]
        if all(len(group) == len(ANALYSTS) for group in groups):
            net = c['net_pct']
            result.append(dict(case_id=c['case_id'], task=c['task'], horizon=c['horizon'], date=c['date'],
                               version=c['version'], **link, returns=[net]+[net if fmean(g) > .5 else 0. for g in groups]))
    return result


def evaluate(cases, through):
    metrics, details, cohorts = {}, [], defaultdict(list)
    for c in cases:
        if c['date'] > through or not c['verified']:
            continue
        net = c['net_pct'] if c['exit'] and c['date'] < c['exit'] <= through else None
        answers = {}
        for a in c['answers']:
            answers.setdefault(a['reviewer'], a)
        votes = {name: answers[name]['p_net_positive'] for name in ANALYSTS if name in answers
                 and answers[name]['p_net_positive'] is not None}
        opposed = bool(votes and min(votes.values()) < .5 < max(votes.values()))
        key = (c['version'], c['task'], c['horizon'])
        for name, role in review.ROLES.items():
            group = ' / '.join(map(str, (*key, c['market'], name)))
            m = metrics.setdefault(group, dict(total=0, missing=0, abstain=0, unsupported=0, errors=0,
                omitted=0, cited=0, checked=0, correct=0, covered=0, scored=0, wrong=0, loss=0., cost=0))
            m['total'] += 1
            if name not in answers:
                m['missing'] += 1
                continue
            a = answers[name]
            # 重试不增加题数，实际发生的费用仍逐次计入。无费用凭证不能填零。
            for attempt in c['answers']:
                if attempt['reviewer'] == name:
                    fee = attempt.get('cost')
                    m['cost'] = m['cost'] + fee if m['cost'] is not None and type(fee) is int and fee >= 0 else None
            lines = sentences(a, c['facts'])
            refs = [r for line in lines for r in line['refs']]
            checked = [r for r in refs if r['status'] in ('一致', '事实错误')]
            errors = any(r['status'] == '事实错误' for r in checked)
            unsupported = not any(line['refs'] for line in lines if line['section'] == 'evidence') or any(
                r['status'] == '缺证' for r in refs)
            risk = a['risk'].strip()
            omitted = risk in ('', '无', '无反证', '暂无', '不详', '无风险')
            p = votes.get(name)
            m['abstain'] += role == 'analyst' and p is None
            m['unsupported'] += unsupported
            m['errors'] += errors
            m['omitted'] += omitted
            m['cited'] += len(refs)
            m['checked'] += len(checked)
            m['correct'] += sum(r['status'] == '一致' for r in checked)
            m['covered'] += bool(checked) and not (errors or unsupported or omitted) and (p is not None or role == 'challenge')
            wrong = None
            if net is not None and p is not None:
                m['scored'] += 1
                m['loss'] += (p - int(net > 0))**2
                wrong = (p > .5) != (net > 0) if p != .5 else None
                m['wrong'] += bool(wrong)
            priority = []
            if errors:
                priority.append('撤回错误事实')
            if opposed:
                priority.append('方向分歧')
            if p is not None and (p >= .8 or p <= .2) and (wrong or errors):
                priority.insert(0, '高置信错误')
            details.append(dict(case_id=c['case_id'], date=c['date'], reviewer=name, priority=priority, group=group,
                                source=f"blind/{c['date']}/{role}.json#facts/{c['case_id']}", lines=lines,
                                wrong=wrong, omitted=omitted, unsupported=unsupported, p=p, recheck=a.get('recheck')))
        if len(votes) == len(ANALYSTS) and set(answers) == set(review.ROLES):
            cohorts[key].append((c, fmean(votes.values()), net))
    for m in metrics.values():
        loss = m.pop('loss')
        m['brier'] = loss / m['scored'] if m['scored'] else None
        m['accuracy'] = m['correct'] / m['checked'] if m['checked'] else None
        if m['missing']:
            m['cost'] = None
    # 固定散列抽查与错误优先队列独立，保留可复核的普通样本。
    if details:
        draw = min(details, key=lambda r: sha256((r['case_id'] + r['reviewer']).encode()).digest())
        draw['priority'].append('随机抽查')
    return dict(metrics=metrics, details=sorted(details, key=lambda r: (not bool(r['priority']),
                '高置信错误' not in r['priority'])), comparisons=_compare(cohorts))


def _compare(cohorts):
    result = []
    for (version, task, h), batch in cohorts.items():
        pool = {(c['date'], c['code']): (c, vote, net) for c, vote, net in batch}
        dates = defaultdict(list)
        for day, code in sorted(pool):
            dates[day].append(code)
        shared = []
        for (day, code), (c, vote, net) in sorted(pool.items()):
            codes = dates[day]
            lag = pool.get((_previous(day), code))
            if net is None or len(codes) < 2 or not lag:
                continue
            other = pool[day, codes[(codes.index(code)+1) % len(codes)]]
            # 原技术规则已选入。AI 仅按严格过半过滤，未通过按留现金处理。
            values = [net, net if vote > .5 else 0., net if lag[1] > .5 else 0., net if other[1] > .5 else 0.]
            shared.append(dict(case_id=c['case_id'], lag=lag[0]['case_id'], shuffle=other[0]['case_id'],
                               date=day, exit=c['exit'], returns=values))
        means = [fmean(xs) for xs in zip(*(r['returns'] for r in shared))]
        result.append(dict(version=version, task=task, horizon=h, complete=len(batch), n=len(shared),
                           means=means, shared=shared, similar=bool(means and abs(means[1]-means[3]) <= .1)))
    return result
