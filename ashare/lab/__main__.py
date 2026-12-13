"""python -m ashare.lab [--reviews 本机盲评.json]。只写研究目录和本机 Markdown。"""
from __future__ import annotations

import argparse
import hashlib
import json
from importlib import import_module
from pathlib import Path

from .. import board, daily, paths, patterns
from . import review, sample, stage_text


STAGES = ('attribution', 'environment', 'strategies', 'flow_events', 'position', 'learning', 'review', 'iteration', 'adaptive')


def version():
    digest = hashlib.sha256()
    files = sorted(Path(__file__).parent.glob('*.py')) + [Path(m.__file__) for m in (board, patterns)]
    for file in files:
        digest.update(file.name.encode())
        digest.update(file.read_text(encoding='utf-8').encode())
    return digest.hexdigest()[:16]


def evaluate(ctx, reviews):
    ctx.update(version=version(), results={}, reviews=reviews)
    for i, name in enumerate(STAGES, 1):
        result = import_module(f'.{name}', __package__).run(ctx)
        json.dumps(result, allow_nan=False)
        ctx['results'][str(i)] = result
    p = ctx['panel']
    return {'day': ctx['day'], 'version': ctx['version'], 'start': p.date.min(),
            'days': int(p.date.nunique()), 'rows': len(p), 'verified': ctx['verified'],
            'coverage': ctx.get('coverage', {}), 'stages': ctx['results']}


def markdown(report):
    lines = [f"# 模型研究 · {report['day']} 收盘", '',
             f"版本 `{report['version']}` · 本机离线对照。按收盘时点研究，不自动替换 D1、A1 或 A2。", '',
             '## 先看结果', '']
    for number, stage in report['stages'].items():
        lines.append(f"{number}. **{stage['title']}**：{stage['summary']}")
    verified = [d for d in report['verified'] if d >= report['start']]
    lines.extend(['', '## 数据能说明什么', '',
                  f"- 共用日线样本从 {report['start']} 至 {report['day']}，共 {report['days']} 个信号日、"
                  f"{report['rows']:,} 个股票日。沪深主板，要求连续 61 日有效。",
                  f"- 有 {len(verified)} 个信号日可核当日名称并排除 ST。早期缺名称时未用最新名称回填，"
                  '可能混入历史 ST；缺退市股、涨跌停规则差异和无法退出都会影响对照。',
                  '- 共用收益：信号后次日开盘进入，开盘涨停或停牌不买；持有期满开盘退出，跌停或停牌最多顺延 3 个交易日。'
                  f'按复权价扣往返 {patterns.COST:.1%}，没有结果不记零。账户与仓位试算单列实际采用的成本和成交规则。',
                  '- 各节对照组不同。收益差单位为百分点，重叠持有期不能相加；短期样本中的领先不足以证明长期有效。'])
    lines.extend('- ' + note for note in report['coverage'].get('lines', []))
    for number, stage in report['stages'].items():
        lines.extend(['', f"## {number}. {stage['title']}", '', stage_text(stage)])
    return '\n'.join(lines) + '\n'


def refresh(*, expected_day=None, review_files=None):
    ctx = sample.load()
    if expected_day and expected_day != ctx['day']:
        raise ValueError(f"日线截至 {ctx['day']}，与决策资料 {expected_day} 不一致")
    blind = ctx['out'] / 'blind'
    reviews = []
    files = review_files if review_files else sorted(blind.glob('????-??-??/answers/*.json'))
    for file in files:
        if review_files:
            reviews.extend(review.read_answers(file))
            continue
        try:
            reviews.extend(review.submitted(file) if file.stem in review.ROLES else review.read_answers(file))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            daily.log(f'盲评跳过 {file.relative_to(blind)} {type(exc).__name__}')
    report = evaluate(ctx, reviews)
    text = markdown(report)
    daily._write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2), ctx['out'] / 'latest.json')
    folder = blind / ctx['day']
    (folder / 'answers').mkdir(parents=True, exist_ok=True)
    for role in ('analyst', 'challenge'):
        packet = report['stages']['7']['packets'][role]
        target = folder / f'{role}.json'
        if not target.exists():
            daily._write_text(json.dumps(packet, ensure_ascii=False, allow_nan=False, indent=2), target)
    target = paths.REPORTS / '模型研究.md'
    daily._write_text(text, target)
    return f"模型研究 {report['day']} · {report['days']} 个信号日 · 复盘/{target.name}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reviews', type=Path, nargs='+', help='各自独立的评审答卷，每份为 JSON 列表')
    args = parser.parse_args()
    print(refresh(review_files=args.reviews))


if __name__ == '__main__':
    main()
