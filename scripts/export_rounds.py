"""从本机已结案的第三、四轮登记提取工作台只读摘要。"""
import json
from pathlib import Path
import sys

from ashare.evo_governance import criteria
from scripts.release import digest, read, write


def export(root):
    base = root/'data/research/m3b-1225'
    old, folder = base/'round3-1226', base/'round4-1228'
    prior = read(old/'ledger/queue.json')
    reg, plan, result = (read(folder/name) for name in ('registration.json','plan.json','compare.json'))
    if (prior['head'] != reg['prior'] or prior['total_attempts']+1 != reg['total_attempts']
            or reg['criteria'] != criteria() or not reg['version'] == plan['version'] == result['version']
            or plan['registration'] != digest(folder/'registration.json')):
        raise ValueError('研究版本、前序或登记门槛不符')
    for parent, files in [(root, reg['files']), (folder, plan['files']), (folder, result['files'])]:
        for name, sha in files.items():
            if digest(parent/name) != sha:
                raise ValueError('原件不符 '+name)
    for name, sha in read(folder/'implementation.json').items():
        if digest((folder if (folder/name).is_file() else old)/name) != sha:
            raise ValueError('实现不符 '+name)
    # 甲乙两种整理期处理会改变个别对照收益，仅合并相同的账户结果。
    segments = []
    for label in ('前段','后段'):
        row = result['甲'][label]
        if any(row[k] != result['乙'][label][k] for k in ('n','net','dd','stress','gates')):
            raise ValueError('两种情景的账户结果有分歧')
        segments.append(dict(name=label, **{k:row[k] for k in ('n','net','dd','stress')}))
    if not all(r['net'] < 0 and r['stress'] < 0 and r['dd'] > criteria()['max_drawdown']/100 for r in segments):
        raise ValueError('结案原因与回测不符')
    latest = dict(version=reg['version'], at=reg['at'], registration=plan['registration'],
                  result=digest(folder/'compare.json'), name='成交额分散时做放量突破', status='淘汰',
                  reason='两段常规及压力成本下均亏损，最大回撤均超过登记上限。',
                  history=sum(r['n'] for r in segments), independent=result['independent'],
                  forward=result['forward'], segments=segments, terms=reg['terms'])
    return dict(attempt=reg['total_attempts'], latest=latest, previous=[
        {k:r[k] for k in ('version','name','status','reason')} for r in prior['attempts']])


if __name__ == '__main__':
    data = export(Path(sys.argv[1]))
    write(Path('deploy/wealth/ashare/assets/research-rounds.json'), data)
    print(json.dumps(data['latest'], ensure_ascii=False))
