"""预先按买入日从早到晚保留不重叠批次。两个口径共用同一套去重规则。"""
from collections import Counter


def compare(rows, verdict):
    gaps = Counter()
    groups = {'strict': [], 'estimated': []}
    skipped = Counter()
    for row in sorted(rows, key=lambda r: (r['target_day'], r['signal_day'])):
        uncertain = False
        for side in ('left', 'right'):
            batch = row[side] or {}
            counts = batch.get('counts', {})
            missing = counts.get('缺数', 0)
            pending = max(counts.get('未结算', 0), batch.get('provisional', 0))
            gaps[side + '_missing'] += missing
            gaps[side + '_pending'] += pending
            if not batch or missing or pending or batch.get('partial'):
                uncertain = True
        if not row['complete'] or not row.get('end'):
            continue
        for name, group in groups.items():
            if name == 'strict' and uncertain:
                continue
            if group and group[-1]['end'] >= row['target_day']:
                skipped[name] += 1
                continue
            group.append(row)
    strict, estimated = (verdict(g) for g in groups.values())
    reversal = bool(strict['mean'] and estimated['mean'] and strict['mean'] * estimated['mean'] < 0)
    conclusion = '证据不足，暂估与严格结果方向相反' if reversal else strict['conclusion']
    return dict(strict=strict, estimated=estimated, gaps=dict(gaps), skipped=dict(skipped),
                total=len(rows), reversal=reversal, conclusion=conclusion)


def summary(rows, pct):
    lines = []
    for row in rows:
        if 'paired_study' not in row:
            continue
        s = row['paired_study']
        a, b, gaps = s['strict'], s['estimated'], s['gaps']
        lines.append(f"|{row['source']} / {row['control']}|{a['n']}/{s['total']} · {pct(a['mean'])}|"
                     f"{b['n']}/{s['total']} · {pct(b['mean'])}|{gaps.get('left_missing',0)}/{gaps.get('right_missing',0)}|"
                     f"{gaps.get('left_pending',0)}/{gaps.get('right_pending',0)}|{s['conclusion']}|")
    if not lines:
        return []
    return ['', '## 剔除重叠后的配对复核', '', '从最早买入日开始，上一批退出后再取下一批。严格列排除两侧缺数和暂估。下方原口径留作历史对照。', '',
            '|组别|严格批数与均差|含暂估批数与均差|缺数 本组/对照|未结算 本组/对照|复核结论|',
            '|---|---:|---:|---:|---:|---|', *lines, '']
