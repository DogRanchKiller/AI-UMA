"""在新目录复原香港冷备，重建金融索引，核对各运行根的收盘与结算。"""
import argparse
import csv
from datetime import date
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


def check_d1(data, day, *, retired=False):
    from ashare import decision_auto, exchange_calendar, sim_review
    from ashare.lab import attribution

    root = data/'decision/D1'
    latest = max((p.stem for p in (root/'book').glob('????-??-??.json')), default=None)
    if latest and day and latest > day:
        raise ValueError('D1 结算晚于本目录收盘日')
    cutoff = day or latest or date.max.isoformat()
    evidence, books, _ = attribution._records(data, cutoff)
    pending = [p['target'] for p in evidence['pending']]
    required = (latest or '') if retired else cutoff
    if (evidence['invalid'] or any(stamp <= required for stamp in pending)
            or evidence['settled'] != sum(b['planned'] for b in books.values())):
        raise ValueError('D1 日期、封存计划或委托与结算不符')
    if latest and not retired and latest != day:
        raise ValueError('D1 末次结算未到收盘日')
    prior = None
    cash, quantities = decision_auto.CAPITAL, {}
    for stamp, book in books.items():
        session = date.fromisoformat(stamp)
        if (not exchange_calendar.is_session(session) or prior and exchange_calendar.next_session(prior) != session
                or not sim_review.balanced(book, stamp)):
            raise ValueError(f'D1 {stamp} 结算日或持仓权益不符')
        plan = (root/'plans'/f'{stamp}.json').is_file()
        if book['planned'] is not plan or not plan and book['trades']:
            raise ValueError(f'D1 {stamp} 缺匹配的原计划')
        for trade in book['trades']:
            price = trade.get('price')
            if price is None:
                if not trade.get('reason') or trade['fee'] != 0:
                    raise ValueError(f'D1 {stamp} 未成交凭据不符')
                continue
            sell = trade['action'] in ('清仓', '减仓')
            qty = trade['qty']
            if price != trade['opening'] or price <= 0 or qty <= 0 or trade['fee'] != decision_auto.fees(price * qty, sell):
                raise ValueError(f'D1 {stamp} 成交价量或费用不符')
            change = -qty if sell else qty
            code = trade['code']
            quantities[code] = quantities.get(code, 0) + change
            if not quantities[code]:
                del quantities[code]
            cash -= change * price + trade['fee']
        account = book['account']
        if cash != account['cash'] or quantities != {c:p['qty'] for c,p in account['positions'].items()}:
            raise ValueError(f'D1 {stamp} 逐笔现金或持仓不符')
        prior = session
    last = books.get(latest)
    return dict(through=latest, days=len(books), pending=pending,
                equity_cents=last['equity'] if last else None,
                positions=len(last['account']['positions']) if last else None)


def check_disabled(root):
    flag = next(root.rglob('*_enabled'), None)
    if flag is not None:
        raise ValueError(f'恢复目录含授权开关 {flag.relative_to(root)}')


def check_home():
    from ashare import cloud, paths

    if paths.HOME == paths.ROOT:
        raise ValueError('仅在恢复目录核验')
    check_disabled(paths.HOME)
    retired = paths.HOME.name == 'previous'
    if retired and not any(paths.DAILY.glob('????-??-??/published.txt')):
        # 退场取证目录也可能仅保有分钟回执，没有正式复盘批次。
        day = None
    else:
        day = cloud._check_state()['day']
        with (paths.day_dir(day)/'market.csv').open(encoding='utf-8-sig') as f:
            if {row['trade_date'] for row in csv.DictReader(f)} != {day}:
                raise ValueError('行情日期与复盘不符')
    result = {'day': day}
    for key, folder in [('A1', 'paper'), ('A2', 'paper-a2')]:
        root = paths.DATA/folder
        through = day
        if retired:
            if not (root/'ledger.json').exists() and not (root/'settled.csv').exists():
                result[key] = dict(through=None, days=0)
                continue
            through = json.loads((root/'ledger.json').read_bytes())['last_settled']
            if day and through > day:
                raise ValueError(f'{key} 结算晚于退场目录收盘日')
        result[key] = check_book(root, key, through)
    result['D1'] = check_d1(paths.DATA, day, retired=retired)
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
    check_disabled(target)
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
