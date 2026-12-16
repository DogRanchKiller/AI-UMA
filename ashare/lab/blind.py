"""匿名题包与答卷分别限时封存；旧档只能回顾。"""
from datetime import datetime, timedelta
from hashlib import sha256
import json
import math
from statistics import fmean

from .. import exchange_calendar, paper, paths, patterns
from . import review


START = '2026-12-16'
FIELDS = {'r1': '涨跌幅', 'vx': '量比', 'gap_ma5': '距5日线', 'gap_ma20': '距20日线'}
ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError)


def _inside(at, day, start, stop):
    return (at.utcoffset() == timedelta(hours=8) and str(at.date()) == day and
            start <= at.strftime('%H:%M') < stop and exchange_calendar.is_session(at.date()) is True)


def publish(folder, stage, version, now):
    day = folder.name
    if day < START or not _inside(now, day, '15:00', '21:00') or (folder/'seal.json').exists():
        return
    (folder/'answers').mkdir(parents=True, exist_ok=True)
    hashes = {}
    for role in ('analyst', 'challenge'):
        file = folder/f'{role}.json'
        packet = stage['packets'][role]
        if not file.exists():
            paper._write(file, packet, exclusive=True)
        if paper._read(file) != packet:
            raise ValueError('已有题包与本次出题不一致，保留原件')
        hashes[role] = paper._digest(file)
    paper._write(folder/'seal.json', dict(at=now.isoformat(), version=version, packets=hashes,
                                         cases=stage['case_index']), exclusive=True)


def packets(folder):
    day = folder.name
    seal = paper._read(folder/'seal.json') if day >= START else None
    if day >= START and not _inside(datetime.fromisoformat(seal['at']), day, '15:00', '21:00'):
        raise ValueError('题包封存超窗')
    result = {}
    for role in ('analyst', 'challenge'):
        file = folder/f'{role}.json'
        if seal is not None and paper._digest(file) != seal['packets'][role]:
            raise ValueError('题包已变更')
        packet = paper._read(file)
        answers = packet['answers']
        if (len(answers) != len(packet['facts']) or {r['case_id'] for r in answers} != set(packet['facts']) or
                any(r['role'] != role or r['date'] != day or r['horizon'] not in review._HORIZONS for r in answers)):
            raise ValueError('题包错日、角色或题号不符')
        result[role] = packet
    a, b = result.values()
    if a['facts'] != b['facts'] or a['answers'] != [dict(r, role='analyst') for r in b['answers']]:
        raise ValueError('两角色匿名指标或期限不一致')
    if seal is not None:
        cases = seal['cases']
        if set(cases) != set(a['facts']) or any(
                review._case_id(day, cases[r['case_id']]['code'], r['horizon']) != r['case_id'] or
                cases[r['case_id']]['horizon'] != r['horizon'] for r in a['answers']):
            raise ValueError('封存对照不符')
    return result


def validate_checks(rows):
    for r in rows:
        rule = r.get('check')
        if (not isinstance(rule, dict) or rule.get('field') not in FIELDS or rule.get('op') not in ('<', '>')
                or type(rule.get('value')) not in (int, float) or not math.isfinite(rule['value'])):
            raise ValueError('缺可复核的次日失效条件')


def verified(folder, name, packet, *, capture=False):
    day = folder.name
    if not packet['answers']:
        return []
    file = folder/'answers'/f'{name}.json'
    raw = file.read_bytes()
    rows = review.validate_submission(packet, day, name, json.loads(raw))
    if day < START:
        return rows
    validate_checks(rows)
    receipt = folder/'receipts'/f'{name}.json'
    hashes = dict(seal=paper._digest(folder/'seal.json'), answer=sha256(raw).hexdigest())
    if capture and not receipt.exists():
        now = paper._now()
        if not _inside(now, day, '21:00', '21:38'):
            raise ValueError('已过收卷窗口')
        if paths.HOME == paths.ROOT and not _inside(datetime.fromtimestamp(file.stat().st_mtime, now.tzinfo),
                                                     day, '21:00', '21:38'):
            raise ValueError('答卷写入时间不在收卷窗口')
        paper._write(receipt, dict(at=now.isoformat(), **hashes), exclusive=True)
    proof = paper._read(receipt)
    if (not _inside(datetime.fromisoformat(proof['at']), day, '21:00', '21:38') or
            any(proof[k] != v for k, v in hashes.items())):
        raise ValueError('答卷或封存凭据不符')
    return rows


def capture():
    now = paper._now()
    day = str(now.date())
    if not _inside(now, day, '21:00', '21:38') or paths.HOME != paths.ROOT:
        return '非本机收卷窗口'
    folder = paths.DATA/'research/model-lab/blind'/day
    source = packets(folder)
    result = []
    for name, role in review.ROLES.items():
        try:
            n = len(verified(folder, name, source[role], capture=True))
            result.append(f'{name} {n} 题')
        except ERRORS as exc:
            result.append(f'{name} 待核 {type(exc).__name__}')
    return '，'.join(result)


def load(ctx):
    archive, answers, issues = {}, [], []
    for folder in sorted((ctx['out']/'blind').glob('????-??-??')):
        day = folder.name
        if day > ctx['day']:
            continue
        try:
            source = packets(folder)
        except ERRORS:
            issues.append(f'{day} 缺完整题包或封存不符')
            continue
        archive[day] = source['analyst']
        for name, role in review.ROLES.items():
            try:
                answers.extend(verified(folder, name, source[role]))
            except ERRORS:
                if (folder/'answers'/f'{name}.json').exists() or (folder/'receipts'/f'{name}.json').exists():
                    issues.append(f'{day} {name} 答卷或限时回执待核')
    ctx.update(archive=archive, blind_issues=issues)
    return answers


def _condition(rule, after):
    if not isinstance(rule, dict):
        return '旧卷文字条件，需人工复核'
    field, op, limit = rule['field'], rule['op'], rule['value']
    label = f'次日{FIELDS[field]} {op} {limit}'
    value = after.get(field)
    if value is None:
        return label + '：待核'
    hit = value < limit if op == '<' else value > limit
    return f"{label}，实测 {value}：{'触发失效' if hit else '未触发'}"


def _follow(ctx, case, row, following, bars):
    day, code, h = row.date, row.code, case['horizon']
    calendar = ctx['calendar']
    i = calendar.index(day)
    days = calendar[i+1:i+h+5]
    days = [d for d in days if d <= ctx['day']]
    entry = days[0] if days else None
    after = review._snapshot(following.loc[code]) if code in following.index else {}
    for a in case['answers']:
        a['recheck'] = _condition(a.get('check'), after)
    status = '待次日开盘'
    end, net = row[f'end{h}'], row[f'y{h}']
    trail = dict(entry=entry, after=after, exit=None, net_pct=None)
    if entry:
        bar = bars.get((entry, code))
        if bar is None:
            status = '次日停牌或缺日线，不评分'
        elif bar.open >= patterns.upper_limit(bar.preclose):
            status = f'次日开盘涨停（{bar.open:.2f}），无法进入，不评分'
        elif not row.next_eligible:
            status = '次日资格或行情未核，不评分'
        elif len(days) <= h:
            status = '未到期'
        elif isinstance(end, str) and end in days[h:] and math.isfinite(net):
            trail.update(exit=end, net_pct=float(net))
            status = '按期退出' if end == days[h] else '顺延退出'
        elif len(days) < h+4:
            status = '到期缺结果，仍在顺延期'
        else:
            status = '顺延期满，无法成交或数据不足，不评分'
        if bar is not None:
            trail.update(open=float(bar.open), adj=float(bar.adj))
        if trail['exit']:
            sale = bars[end, code]
            trail.update(exit_open=float(sale.open), exit_adj=float(sale.adj), cost=patterns.COST)
    return dict(trail, status=status)


def _scores(records):
    # 各期限单独保留不重叠的完整三方题；弃评不补成中性判断。
    scores = {}
    for h in review._HORIZONS:
        errors, last = [], ''
        for c in records:
            if (c['horizon'] != h or c['date'] < START or c['date'] <= last or c['missing']
                    or c['net_pct'] is None):
                continue
            votes = [a['p_net_positive'] for a in c['answers'] if a['p_net_positive'] is not None]
            if len(votes) != 2:
                continue
            errors.append((fmean(votes) - int(c['net_pct'] > 0)) ** 2)
            last = c['exit']
        score = fmean(errors) if errors else None
        verdict = ('样本不足' if len(errors) < 20 else
                   '未优于中性基准' if score >= .25 else '优于中性基准，继续观察')
        scores[str(h)] = dict(n=len(errors), brier=score, verdict=verdict)
    return scores


def reconcile(ctx, stage):
    panel, archive = ctx['panel'], ctx['archive']
    checks = {c['case_id']: c for c in stage['checks']}
    records, issues = [], ctx['blind_issues']
    if ctx['day'] not in archive:
        issues.append(f"{ctx['day']} 无可核题包，不补发过期题")
    frame = ctx['bars']
    bars = {(r.date, r.code): r for r in frame[frame.date.between(min(archive), ctx['day'])].itertuples()} if archive else {}
    for day, packet in archive.items():
        start, stop = panel.date.searchsorted(day), panel.date.searchsorted(day, side='right')
        batch = panel.iloc[start:stop]
        following = batch.iloc[:0].set_index('code')
        if day in ctx['calendar'] and day < ctx['day']:
            next_day = ctx['calendar'][ctx['calendar'].index(day)+1]
            following = panel.iloc[stop:panel.date.searchsorted(next_day, side='right')].set_index('code')
        for template in packet['answers']:
            key, h = template['case_id'], template['horizon']
            case = checks.get(key)
            code = case['code'] if case else next((c for c in batch.code if review._case_id(day, c, h) == key), None)
            if not code:
                issues.append(f'{day} {h} 日题未对齐日线')
                continue
            if case is None:
                case = dict(date=day, code=code, horizon=h, case_id=key, answers=[])
            case['facts'] = packet['facts'][key]
            case['missing'] = sorted(review.ROLES.keys() - {a['reviewer'] for a in case['answers']})
            case['origin'] = '限时封存' if day >= START else '历史回顾'
            row = batch.loc[batch.code == code].iloc[0]
            case.update(_follow(ctx, case, row, following, bars))
            if review._snapshot(row) != case['facts']:
                case.update(status='原指标与重算不符，暂停评分', net_pct=None)
                issues.append(f'{day} {code} 原指标待核')
            records.append(case)
    stage['omissions'] = [c for c in records if not c['answers']]
    scores = _scores(records)
    m = stage['metrics']
    m.update(forward=scores, unanswered=len(stage['omissions']), missing_answers=sum(len(c['missing']) for c in records),
             tasks=len(archive.get(ctx['day'], {}).get('answers', [])), issues=issues)
    stage['summary'] = (f"累计 {len(records)} 题，{len(checks)} 题有答卷，{m['unanswered']} 题无人作答，"
                        f"缺 {m['missing_answers']} 份逐题答复。事前完整可评 {sum(s['n'] for s in scores.values())} 题。")
    stage['lines'][:0] = [*issues, '限时封存与历史回顾分开。事前评分仅取三方齐全且两人均给出估计的题，按期限去掉重叠，'
                         '两人均值的 Brier 与恒填 0.5（0.25）对照。每期不足 20 题不判效果。',
                         '；'.join(f"{h} 日 {s['n']} 题 {s['verdict']}" + (f"（{s['brier']:.4f}）" if s['n'] else '')
                                  for h, s in scores.items()),
                         '最近题包：' + ('；'.join(f"{d} 缺 {sum(len(c['missing']) for c in records if c['date']==d)} 份"
                                            for d in list(archive)[-5:]) or '无') + '。缺答不作 AI 判断。']


if __name__ == '__main__':
    print(capture())
