"""本机研究副报。python -m ashare.audit_report YYYY-MM-DD。"""
import argparse
from collections import defaultdict
import json
from hashlib import sha256
from pathlib import Path
from statistics import fmean

from . import bars, daily, execution_stress, paper, paths, research_audit as audit
from .lab import attribution, blind, review


def build(day, frame, *, open_final=False):
    root = paths.DATA/'research/model-lab'
    days = audit.sessions(blind.START, day)
    protocol = sha256(Path(audit.__file__).read_text(encoding='utf8').encode()).hexdigest()
    lock = root/'audit-protocol.json'
    if open_final:
        if not lock.exists():
            raise ValueError('缺留验事前登记')
        rule = paper._read(lock)
        if len(days) <= 120 or rule['registered'] >= days[120] or rule['protocol'] != protocol or rule['start'] != blind.START:
            raise ValueError('留验未到期或复核规则与事前登记不符')
    cutoff = days[119] if len(days) > 120 and not open_final else day
    cases, issues = audit.archive(paths.DATA, cutoff, frame)
    if cases and len(days) <= 120 and not lock.exists():
        paper._write(lock, dict(protocol=protocol, registered=str(paper._now().date()), start=blind.START), exclusive=True)
    groups, counts = audit.partition(cases, days, open_final=open_final)
    if cutoff < day:
        counts['hidden'] = sum(1 for p in (root/'blind').glob('????-??-??/seal.json') if cutoff < p.parent.name <= day)
    panels = {}
    for label, batch in groups.items():
        panel = audit.evaluate(batch, day)
        panel['cases'] = [{k:v for k,v in c.items() if k != 'answers'} for c in batch]
        panel['offline'] = []
        by_day = defaultdict(list)
        for c in batch:
            by_day[c['date']].append(c)
        for stamp, today in by_day.items():
            packet, links = audit.controls(today)
            if not links:
                continue
            folder = paths.DATA/'review/controls'/stamp
            source = folder/'analyst.json'
            if not source.exists():
                paper._write(source, packet, exclusive=True)
            if paper._read(source) != packet:
                issues.append(f'{stamp} 匿名对照题面变化，保留原件并暂停对照')
                continue
            files = {name:folder/f'{name}.json' for name in audit.ANALYSTS}
            if all(p.exists() for p in files.values()):
                try:
                    replies = {name:review.read_answers(p) for name,p in files.items()}
                    panel['offline'].extend(audit.control_scores(today, packet, links, replies, day))
                except ValueError:
                    issues.append(f'{stamp} 对照答卷与匿名题包不符')
        panels[label] = panel
    return dict(day=day, issues=issues, protocol=protocol, panels=panels, **counts)


def markdown(report):
    lines = [f"# 盲评与成交复核 · {report['day']}", '',
             '每题按首次答复统计。代号只能识别答卷，实际模型身份和费用须另核凭证。反方不参与方向评分。',
             '明确的字段等式和有方向的指标引用逐条比对。其余数字只列候选字段，推断与反例的充分性留给人工。',
             '从限时封存首日起，开发和验证各 60 个交易日。按实际退出日剔除跨段结果。',
             f"本次剔除 {report['purged']} 题，留验隐藏 {report['hidden']} 个交易日。", '', *report['issues'], *report['notes']]
    if 'stress' in report:
        s = report['stress']
        lines += ['', '## D1 成交压力', '', '原账以开盘价成交。开盘盘口未验证。压力情景假定每只每天共享 100 股，价格向不利方向移一档，余单当日撤销。',
                  f"期末权益从 {s['base']['curve'][-1]['equity']/100:.2f} 元变为 {s['stress']['curve'][-1]['equity']/100:.2f} 元，差额 {s['difference']/100:+.2f} 元。", '',
                  '|日期|代码|委托|原成交|压力成交|撤销|压力费用元|现金元|可卖股|原因|', '|---|---|---|---|---|---|---|---|---|---|']
        for origin, row in zip(s['base']['ledger'], s['stress']['ledger']):
            lines.append(f"|{row['day']}|{row['code']}|{row['action']}{row['qty']}|{origin['filled']}|{row['filled']}|"
                         f"{row['cancelled']}|{row['fee']/100:.2f}|{row['cash']/100:.2f}|{row['available']}|{row['reason']}|")
    for label, panel in report['panels'].items():
        if not panel['cases']:
            continue
        lines += ['', f"## {label} · {len(panel['cases'])} 题", '',
                  '|版本 / 任务 / 日 / 市场 / 代号|有效/总|缺卷|缺证|弃答|已核事实正确/总|事实错卷|反证空缺|方向错/到期|Brier|费用分|',
                  '|---|---|---|---|---|---|---|---|---|---|---|']
        for key, m in panel['metrics'].items():
            score = '—' if m['brier'] is None else f"{m['brier']:.4f}"
            cost = '待核' if m['cost'] is None else m['cost']
            lines.append(f"|{key}|{m['covered']}/{m['total']}|{m['missing']}|{m['unsupported']}|{m['abstain']}|"
                         f"{m['correct']}/{m['checked']}|{m['errors']}|{m['omitted']}|{m['wrong']}/{m['scored']}|{score}|{cost}|")
        lines += ['', '共同样本按原规则、加 AI、同股滞后一交易日、同日换股排列。取两份分析均值大于 0.5 的原入选题，其余留现金。重叠期间收益不相加。', '']
        for group in panel['comparisons']:
            values = '、'.join(f'{v:+.2f}%' for v in group['means']) or '缺同任务、同期限配对或未到期'
            alert = '，错配相近，先核大盘方向影响' if group['similar'] else ''
            lines.append(f"- {group['task']} {group['horizon']} 日，共同 {group['n']}/{group['complete']} 题，{values}{alert}")
        lines += ['', '离线换材料重答仅作回顾。题包在 data/review/controls 的日期目录。', '']
        comparisons = defaultdict(list)
        for r in panel['offline']:
            comparisons[r['version'],r['task'],r['horizon']].append(r['returns'])
        if not comparisons:
            lines.append('尚无两份重答均完整且到期的共同样本。')
        for (version, task, h), samples in comparisons.items():
            means = [fmean(xs) for xs in zip(*samples)]
            values = '、'.join(f'{v:+.2f}%' for v in means)
            alert = '，错配相近，先核大盘方向影响' if abs(means[1]-means[3]) <= .1 else ''
            lines.append(f'- {version} {task} {h} 日，离线共同 {len(samples)} 题，{values}{alert}')
        lines += ['', '### 逐题核查', '']
        index = {c['case_id']: c for c in panel['cases']}
        for row in panel['details']:
            c = index[row['case_id']]
            review = '、'.join(row['priority']) or '常规'
            lines += ['', f"**{c['date']} {c['code']} {c['horizon']} 日 · {row['reviewer']} · {review}**  ",
                      f"`{row['source']}`  ", f"{c['status']}，{row['recheck'] or '未核失效条件'}。", '']
            for item in row['lines']:
                evidence = []
                for ref in item['refs']:
                    for key in ([ref['field']] if 'field' in ref else ref['candidates']):
                        evidence.append(f"{key}={c['facts'].get(key, ref.get('value'))}")
                lines.append(f"- {item['status']}　{item['text']}　{'、'.join(evidence)}")
    return '\n'.join(lines)+'\n'


def write(day, frame=None, *, research=True, decision=True, open_final=False):
    report = dict(day=day, panels={}, issues=[], purged=0, hidden=0)
    notes = []
    if research:
        report = build(day, bars.load() if frame is None else frame, open_final=open_final)
    else:
        notes.append('盲评未启用或原档未核，本次跳过。')
    if decision:
        info, books, _ = attribution._records(paths.DATA, day)
        if not books or info['invalid'] or max(books) != day or any(p['target'] <= day for p in info['pending']):
            report['issues'].append('D1 缺原件或封存不符，暂不比较。')
        else:
            report['stress'] = execution_stress.d1(books)
    else:
        notes.append('D1 未启用或结算未核，本次跳过。')
    report['notes'] = notes
    name = '盲评与成交复核' + ('-留验' if open_final else '')
    daily._write_text(json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2), paths.DATA/'review'/f'{name}.json')
    daily._write_text(markdown(report), paths.REPORTS/f'{name}.md')
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('day')
    parser.add_argument('--open-final', action='store_true')
    args = parser.parse_args()
    print(write(args.day, open_final=args.open_final)['issues'])
