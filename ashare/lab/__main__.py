"""python -m ashare.lab [--reviews 本机盲评.json]。只写研究目录和本机 Markdown。"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

from .. import board, daily, paper, paths, patterns
from ..model_checkpoint import Checkpoints
from . import blind, review, sample, stage_text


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
    checkpoints = Checkpoints(ctx)
    for i, name in enumerate(STAGES, 1):
        compute = import_module(f'.{name}', __package__).run
        ctx['results'][str(i)] = checkpoints.run(name, compute, ctx)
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
    from ..resource_guard import heavy

    with heavy('model'):
        return _refresh(expected_day, review_files)


def _refresh(expected_day, review_files):
    ctx = sample.load()
    if expected_day and expected_day != ctx['day']:
        raise ValueError(f"日线截至 {ctx['day']}，与决策资料 {expected_day} 不一致")
    reviews = ([row for file in review_files for row in review.read_answers(file)]
               if review_files else blind.load(ctx))
    if review_files:
        from . import strategies
        ctx['results'] = {'3': strategies.run(ctx)}
        ctx['reviews'] = reviews
        ctx['results']['7'] = review.run(ctx)
        report = dict(day=ctx['day'], version=version(), start=ctx['panel'].date.min(),
                      days=int(ctx['panel'].date.nunique()), rows=len(ctx['panel']),
                      verified=ctx['verified'], coverage=ctx.get('coverage', {}), stages=ctx['results'])
        target = ctx['out']/'imported.json'
        daily._write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2), target)
        daily._write_text(markdown(report), paths.REPORTS/'模型研究-导入回顾.md')
        return f"仅导入回顾 {report['day']} · 复盘/模型研究-导入回顾.md"
    latest = ctx['out'] / 'latest.json'
    if latest.is_file():
        try:
            previous = paper._read(latest).get('day')
        except (ValueError, AttributeError):
            previous = None  # 损坏的报告允许完整重算修复。
        if isinstance(previous, str) and previous > ctx['day']:
            raise ValueError('已有更新交易日的模型研究，禁止用旧批次覆盖')
    report = evaluate(ctx, reviews)
    folder = ctx['out']/'blind'/ctx['day']
    stage = report['stages']['7']
    blind.publish(folder, stage, report['version'], paper._now())
    if (folder/'seal.json').exists():
        source = blind.packets(folder)
        ctx['archive'][ctx['day']] = source['analyst']
        stage['packets'].update(source)
        stage['case_index'] = paper._read(folder/'seal.json')['cases']
    blind.reconcile(ctx, stage)
    text = markdown(report)
    payload = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2)
    target = paths.REPORTS / '模型研究.md'
    # latest 是正式读入口，最后原子替换；写入失败时恢复与旧版配套的正文。
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as tmp:
        backup = Path(tmp) / target.name
        if target.exists():
            shutil.copy2(target, backup)
        daily._write_text(text, target)
        try:
            daily._write_text(payload, latest)
        except BaseException:
            if backup.exists():
                backup.replace(target)
            else:
                target.unlink()
            raise
    return f"模型研究 {report['day']} · {report['days']} 个信号日 · 复盘/{target.name}"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--reviews', type=Path, nargs='+', help='各自独立的评审答卷，每份为 JSON 列表')
    args = parser.parse_args()
    print(refresh(review_files=args.reviews))


if __name__ == '__main__':
    main()
