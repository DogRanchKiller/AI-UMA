"""在新目录复原香港冷备，重建金融索引，核对各运行根的收盘与结算。"""
import argparse
import csv
from decimal import Decimal
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys


def check_book(folder, account, day):
    from ashare.sim_review import settled

    ledger = json.loads((folder/'ledger.json').read_bytes())
    if not settled(ledger, account, day):
        raise ValueError(f'{account} 结算日、指纹或权益不符')
    with (folder/'settled.csv').open(encoding='utf-8-sig') as f:
        rows = list(csv.DictReader(f))
    if [r['day'] for r in rows] != ledger['days']:
        raise ValueError(f'{account} 结算日期序列不符')
    values = {r['day']: Decimal(r['equity']) for r in rows}
    changes = folder/'corrections.csv'
    if changes.exists():
        with changes.open(encoding='utf-8-sig') as f:
            for row in csv.DictReader(f):
                values[row['day']] = Decimal(row['now'])
    if list(values.values()) != [Decimal(str(x)) for x in ledger['agent']['equity']]:
        raise ValueError(f'{account} 逐日权益不符')
    return {'through': ledger['last_settled'], 'days': len(rows)}


def check_home():
    from ashare import cloud, paths

    if paths.PUSH_ENABLED or (paths.DATA/'backup_enabled').exists():
        raise ValueError('恢复目录不应带发布或私库开关')
    day = cloud._check_state()['day']
    with (paths.day_dir(day)/'market.csv').open(encoding='utf-8-sig') as f:
        if {row['trade_date'] for row in csv.DictReader(f)} != {day}:
            raise ValueError('行情日期与复盘不符')
    result = {'day': day}
    for key, folder in [('A1', 'paper'), ('A2', 'paper-a2')]:
        result[key] = check_book(paths.DATA/folder, key, day)
    print(json.dumps(result))


def rebuild():
    from ashare import finance_db as db, finance_lookup

    _, original = db._current()
    if finance_lookup._V2 not in original:
        raise ValueError('缺 V2 资金批次')
    db.rebuild()
    batches = []
    for key in original:
        batch = db.read_batch(key)
        batches.append({'day': batch['day'], **{k: len(v) for k,v in batch['data'].items()}})
    print(json.dumps(batches))


def recover(archive, digest, target, finance_python):
    from ashare import cloud

    target = target.resolve()
    cloud.restore(archive, target, digest)
    result = {'archive': digest, 'homes': {}}
    if not (target/'state').is_dir():
        raise ValueError('缺正式存档')
    for name in ('state', 'previous', 'continuation'):
        home = target/name
        if home.is_dir():
            out = subprocess.check_output([sys.executable, '-I', '-B', __file__, 'books'],
                                          cwd=target/'app', env=dict(os.environ, ASHARE_HOME=str(home)), timeout=300)
            result['homes'][name] = json.loads(out.splitlines()[-1])
    finance = target/'state/data/wt/finance-1217'
    # 旧冷备使用服务器的绝对路径。只在已验摘要的新副本安装可迁移版本。
    module = Path(__file__).parent/'wealth/ashare/finance_db.py'
    dest = finance/'ashare/finance_db.py'
    if module.read_bytes() != dest.read_bytes():
        shutil.copyfile(module, dest)
        result['updated'] = dest.relative_to(target).as_posix()
    out = subprocess.check_output([finance_python, '-B', __file__, 'finance'], cwd=finance, timeout=300)
    result['finance'] = json.loads(out.splitlines()[-1])
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    if sys.argv[1:] in (['books'], ['finance']):
        sys.path.insert(0, str(Path.cwd()))
        (check_home if sys.argv[1] == 'books' else rebuild)()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('archive', type=Path)
        parser.add_argument('sha256')
        parser.add_argument('target', type=Path)
        parser.add_argument('--finance-python', type=Path, default=Path(sys.executable))
        args = parser.parse_args()
        recover(args.archive, args.sha256, args.target, args.finance_python.absolute())
