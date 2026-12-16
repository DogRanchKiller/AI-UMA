"""阶段 7：匿名出题，回填后核对分歧；历史导入只作回顾，不证明事前独立性。"""

from collections import Counter, defaultdict
from datetime import date
import json
from hashlib import sha256
import math
import re
from statistics import fmean

import pandas as pd

from ashare.patterns import COST


_HORIZONS = (1, 3, 5, 20, 60)
_LIMIT = 5
ROLES = {'Birch': 'analyst', 'Cedar': 'analyst', 'Maple': 'challenge'}


def _case_id(day, code, horizon):
    # 方便历史回填直接对齐，不要求审阅者看到代码。这不是事前封存凭据。
    return sha256(f'{day}:{code}:{horizon}'.encode()).hexdigest()[:16]


def _snapshot(row):
    def number(x):
        return round(float(x), 3) if pd.notna(x) and math.isfinite(x) else None

    facts = {key: number(row[key]) for key in ('r1', 'r5', 'r20', 'r60', 'vx')}
    for key in ('ma5', 'ma20', 'ma60', 'high20', 'low20'):
        base = row[key]
        facts[f'gap_{key}'] = number((row.close / base - 1) * 100) if pd.notna(base) and base > 0 else None
    facts['atr_pct'] = number(row.atr / row.close * 100)
    facts['is_limit'] = bool(row.is_limit)
    return facts


def _packets(cases):
    common = (
        '只看本包，不联网、不猜身份、不看其他答卷，不给交易指令。以 date 收盘为界，'
        f'次日开盘至间隔 horizon 个交易日开盘的复权净收益（已扣 {COST:.1%}），'
        '退出遇跌停或停牌最多延 3 日，无法成交不评分。rN 是 N 日涨幅，gap 是收盘相对均线或此前'
        '20 日高低点的偏离，atr_pct 是 14 日 ATR 占收盘比，以上单位 %；vx 是当日量/此前 5 日均量，'
        'is_limit 表示收盘涨停，null 表示缺数。仅返回填好的 answers 数组，保留题号、日期、期限和角色。'
        'reviewer 填唯一代号（1–40 个中英文字、数字、点、下划线或短横线）；evidence 引用题中指标，'
        'risk 写最强反例或数据缺口，invalidate 写可核对的失效条件，三项各 1–500 字。'
        '另填 check 对象，必须与 invalidate 一致，仅检验次交易日收盘时的一项指标（按题包同口径保留三位小数）。'
        'field 选 r1、vx、gap_ma5 或 gap_ma20，op 选 < 或 >，value 填有限数字。例：次日跌破5日线，'
        'check={"field":"gap_ma5","op":"<","value":0}。'
    )
    packets = {'instructions': '把 analyst 单独交给至少两个互不可见的 AI，challenge 单独给另一位反方。'
               '各自用不同代号，收齐后合并 answers 为一个 JSON 数组导入。不要发送本地对照表或旧答卷。'}
    for role, prompt in (
        ('analyst', '独立权衡正反证据。p_net_positive 填净收益严格大于零的主观估计（0–1），证据不足填 null 弃评。'),
        ('challenge', '独立质疑净收益为正的假设，重点检查成交障碍、指标误读和替代解释。p_net_positive 必须为 null。'),
    ):
        packets[role] = {
            'prompt': common + prompt,
            'facts': {key: case['facts'] for key, case in cases.items()},
            'answers': [dict(case_id=key, date=c['date'], horizon=c['horizon'], role=role,
                             reviewer='', p_net_positive=None, evidence='', risk='', invalidate='', check=None)
                        for key, c in cases.items()],
        }
    return packets


def _valid(r, day):
    if not isinstance(r, dict) or not isinstance(r.get('date'), str):
        return False
    try:
        if date.fromisoformat(r['date']).isoformat() != r['date'] or r['date'] > day:
            return False
    except ValueError:
        return False
    if (type(r.get('horizon')) is not int or r['horizon'] not in _HORIZONS
            or r.get('role') not in ('analyst', 'challenge') or 'p_net_positive' not in r):
        return False
    for key, pattern in (('case_id', r'[a-f0-9]{16}'), ('reviewer', r'[\w.-]{1,40}')):
        if not isinstance(r.get(key), str) or not re.fullmatch(pattern, r[key]):
            return False
    for key in ('evidence', 'risk', 'invalidate'):
        if not isinstance(r.get(key), str) or not r[key].strip() or len(r[key]) > 500:
            return False
    p = r['p_net_positive']
    return p is None or (r['role'] == 'analyst' and type(p) in (int, float) and 0 <= p <= 1)


def read_answers(path):
    rows = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(rows, list):
        raise ValueError('须为 JSON 列表')
    return rows


def submitted(path):
    folder = path.parent.parent
    day, name = folder.name, path.stem
    role = ROLES[name]
    packet = json.loads((folder / f'{role}.json').read_text(encoding='utf-8-sig'))
    return validate_submission(packet, day, name, read_answers(path) if packet['answers'] else [])


def validate_submission(packet, day, name, rows):
    role = ROLES[name]
    expected = {(r['case_id'], r['horizon']) for r in packet['answers']}
    if len(expected) != len(packet['answers']) or any(r['date'] != day or r['role'] != role for r in packet['answers']):
        raise ValueError('题包错日或角色不符')
    if not expected:
        return []
    if (not isinstance(rows, list) or len(rows) != len(expected) or not all(_valid(r, day) and r['date'] == day and r['role'] == role
            and r['reviewer'] == name for r in rows) or {(r['case_id'], r['horizon']) for r in rows} != expected):
        raise ValueError('答卷与题包不符')
    return rows


def _match(panel, day, cases, reviews, archive=None):
    valid = [r for r in reviews if _valid(r, day)]
    rejected = Counter(invalid=len(reviews) - len(valid), duplicate=0)
    counts = Counter((r['case_id'], r['reviewer'].casefold()) for r in valid)
    by_period = defaultdict(dict)
    for r in valid:
        if counts[r['case_id'], r['reviewer'].casefold()] > 1:
            rejected['duplicate'] += 1  # 同一人同题多份连同跨角色都不取，不能择优保留。
            continue
        group = by_period[r['date'], r['horizon']]
        group.setdefault(r['case_id'], []).append(r)

    matched = []
    for (when, h), pending in sorted(by_period.items()):
        if panel.empty:
            break
        start, stop = panel.date.searchsorted(when), panel.date.searchsorted(when, side='right')
        for i, code in panel.code.iloc[start:stop].items():
            code = str(code)
            key = _case_id(when, code, h)
            if key not in pending or (when == day and key not in cases):
                continue
            net = None
            if when < day and (archive is None or _snapshot(panel.loc[i]) == archive[when]['facts'][key]):
                end = panel.at[i, f'end{h}']
                if pd.notna(end) and when < end <= day:
                    value = panel.at[i, f'y{h}']
                    if pd.notna(value) and math.isfinite(value):
                        net = float(value)
            matched.append((key, code, net, pending.pop(key)))
            if not pending:
                break
    rejected['unmatched'] = sum(len(v) for group in by_period.values() for v in group.values())
    return matched, dict(rejected)


def _audit(matched):
    checks, errors = [], defaultdict(list)
    for key, code, net, rows in matched:
        estimates, answers = [], []
        for r in rows:
            p = r['p_net_positive']
            if p is not None:
                estimates.append(p)
                if net is not None:
                    errors[r['reviewer']].append((p - int(net > 0)) ** 2)
            answers.append({k: r.get(k) for k in ('reviewer', 'role', 'p_net_positive', 'evidence', 'risk', 'invalidate', 'check')})
        comparable = len(estimates) >= 2
        checks.append({
            'case_id': key, 'date': rows[0]['date'], 'code': code, 'horizon': rows[0]['horizon'],
            'net_pct': net, 'answers': answers, 'has_challenge': any(r['role'] == 'challenge' for r in rows),
            'spread': round(max(estimates) - min(estimates), 6) if comparable else None,
            'opposed': min(estimates) < .5 < max(estimates) if comparable else None,
        })
    scores = {name: {'n': len(values), 'brier': round(fmean(values), 6)} for name, values in sorted(errors.items())}
    return checks, scores


def run(ctx: dict) -> dict:
    day, panel = ctx['day'], ctx['panel']
    candidates = ctx['results'].get('3', {}).get('candidates', [])
    today = panel.iloc[panel.date.searchsorted(day):panel.date.searchsorted(day, side='right')] if not panel.empty else panel
    today = today.set_index('code') if not today.empty else today
    cases = {}
    missing = 0
    for c in candidates:
        code, h = c['code'], c['horizon']
        if h not in _HORIZONS or code not in today.index:
            missing += 1
            continue
        key = _case_id(day, code, h)
        if key not in cases and len(cases) < _LIMIT:
            cases[key] = dict(date=day, code=code, horizon=h, strategies=[], facts=_snapshot(today.loc[code]))
        if key in cases and c['strategy'] not in cases[key]['strategies']:
            cases[key]['strategies'].append(c['strategy'])

    reviews = ctx.get('reviews', [])
    archive = ctx.get('archive', {}).get(day)
    matched, rejected = _match(panel, day, archive['facts'] if archive else cases, reviews, ctx.get('archive'))
    if 'archive' in ctx:
        from .blind import START
        checks, _ = _audit(matched)
        _, scores = _audit([item for item in matched if item[3][0]['date'] < START])
    else:
        checks, scores = _audit(matched)
    comparable = [c for c in checks if c['spread'] is not None]
    opposed = [c for c in comparable if c['opposed']]
    n = sum(s['n'] for s in scores.values())
    accepted = len(reviews) - sum(rejected.values())
    challenged = sum(c['has_challenge'] for c in checks)
    lines = [
        f'阶段 3 共 {len(candidates)} 项，缺当日数据或期限不支持 {missing} 项；按原顺序取前 {_LIMIT} 个不同的股票和期限组合。'
        '两份分析和一份反方分别作答。核对依据、反例和失效条件，投票不参与排序。',
        f'导入 {len(reviews)} 份，格式或日期无效 {rejected["invalid"]}，同人同题重复剔除 {rejected["duplicate"]}，'
        f'无法对齐 {rejected["unmatched"]}。共 {len(checks)} 题有回填，{challenged} 题有反方；'
        f'{len(comparable)} 题有至少两份有效估计，其中 {len(opposed)} 题分处 0.5 两侧。反方与弃评不参与评分。',
    ]
    if comparable:
        lines.append('分歧最大的题（估计极差）：' + '；'.join(
            f"{c['date']} {c['code']} / {c['horizon']} 日 {c['spread']:.1%}"
            for c in sorted(comparable, key=lambda c: -c['spread'])[:_LIMIT]))
    lines.append('以下只回顾旧卷或手动导入。导入记录不是事前封存，无法验证独立性、历史入选或是否看过结果。只按截至研究日已知的净收益是否严格为正评分，'
                 '未到期、缺数或无法成交不计。Brier 为估计与实际 0/1 的均方误差，越低越好，恒填 0.5 为 0.25；样本可能不同，不排名。')
    if scores:
        lines.append('|审阅代号|可评份数|Brier|\n|---|---:|---:|\n' + '\n'.join(
            f"|{name}|{s['n']}|{s['brier']:.4f}|" for name, s in scores.items()))
    else:
        lines.append('暂无可评分的历史审阅。')
    return {
        'title': '独立盲评与反方核对',
        'summary': f'当日生成 {len(cases)} 道盲评题，累计有效回填 {accepted} 份，可回顾评分 {n} 份。',
        'lines': lines,
        'metrics': dict(tasks=len(cases), missing=missing, accepted=accepted, rejected=rejected,
                        comparable=len(comparable), opposed=len(opposed), challenged=challenged,
                        scored=n, scores=scores),
        'packets': _packets(cases),
        'case_index': {key: {k: v for k, v in c.items() if k != 'facts'} for key, c in cases.items()},
        'checks': checks,
    }
