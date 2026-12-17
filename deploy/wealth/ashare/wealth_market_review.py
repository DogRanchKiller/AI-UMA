"""只读 W02 收盘或晚版封存，按原因关联原始快照与重点分钟缺口。"""
import argparse
from collections import defaultdict
import csv
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path

from .wealth_tracking import _sealed


def review(archive, data):
    day = archive.parent.name
    stage = archive.name.split('-', 1)[0]
    if stage not in ('close', 'final'):
        raise ValueError('请指定 W02 收盘或晚版封存')
    report, digest = _sealed(archive, day, stage, '1500')
    blocked = report['blocked_flows']
    samples = {code: {} for code in blocked}
    sources = {}
    for slot in ('midday', 'market'):
        name = f'daily/{day}/{slot}.csv'
        raw = (data / name).read_bytes()
        revision = sha256(raw).hexdigest()
        if revision != report['inputs'].get(name):
            raise ValueError(f'封存输入摘要不符：{name}')
        sources[slot] = dict(path=name, sha256=revision, source=report['daily'][slot]['source_label'])
        for row in csv.DictReader(StringIO(raw.decode('utf-8-sig'))):
            if row['code'] in blocked:
                samples[row['code']][slot] = {k: row[k] or None for k in ('name', 'amount', 'net_main')}

    focus = report['summary']['slots']
    by_reason = defaultdict(list)
    for code, reason in sorted(blocked.items()):
        by_reason[reason].append(dict(code=code, focus=code in focus['symbols'],
                                      groups=[k for k, codes in report['groups'].items() if code in codes],
                                      midday=samples[code].get('midday'), market=samples[code].get('market')))

    gaps = []
    for gap in report['gaps']:
        if gap['channel'] == 'slots':
            key = 'slots/' + gap['minute'].replace(':', '') + '.json'
            gaps.append(dict(**gap, path=f'minute/{day}/{key}', sha256=report['files'].get(key),
                             blocked_flow_reason=blocked.get(gap['code'])))
    return dict(day=day, stage=stage, checked_at=report['checked_at'], archive_sha256=digest,
                issues=report['issues'], revisions=report['revisions'], sources=sources,
                split_counts=report['daily']['splits']['status'], blocked_by_reason=dict(by_reason),
                focus_expected=focus['expected'], focus_valid=focus['valid'], groups=report['groups'],
                quote_source=report['source'], focus_gaps=gaps)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path, help='W02 的 close-*.json.gz 或 final-*.json.gz 文件')
    parser.add_argument('data', type=Path, help='含原始 daily 子目录的数据目录')
    args = parser.parse_args()
    print(json.dumps(review(args.archive, args.data), ensure_ascii=False, indent=2))
