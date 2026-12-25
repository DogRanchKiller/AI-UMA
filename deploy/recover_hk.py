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
        plan = root/'plans'/f'{stamp}.json'
        if book['planned'] is not plan.is_file() or not book['planned'] and book['trades']:
            raise ValueError(f'D1 {stamp} 缺匹配的原计划')
        if book['trades']:
            orders = {r['code']: r for r in json.loads(plan.read_bytes())['rows'] if r['qty']}
        for trade in book['trades']:
            price = trade.get('price')
            order = orders[trade['code']]
            if order['action'] in ('建仓', '加仓'):
                low, high = order.get('low'), order.get('high')
                if not low or not high or not 0 < low <= high:
                    raise ValueError(f'D1 {stamp} 预案区间无效')
                inside = trade['opening'] is not None and low <= trade['opening'] <= high
                if (price is not None and not inside) or (trade.get('reason') == '开盘超出预案区间' and inside):
                    raise ValueError(f'D1 {stamp} 成交与预案区间不符')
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


def restored_d1(home, day):
    """交接时已暂停的首份预案单列待结。账本及两端的封存各自核对。"""
    from ashare import exchange_calendar

    data = home/'data'
    ref = home.parent/'handover.reference.json'
    if home.name != 'state' or not ref.is_file():
        return check_d1(data, day, retired=home.name == 'previous')
    record = json.loads(ref.read_bytes())
    baseline = record['last']
    root = data/'decision/D1'
    paused = record.get('paused_sessions', [])
    if not paused or day <= baseline or (root/'book'/f'{day}.json').exists():
        return check_d1(data, day)
    first = str(exchange_calendar.next_session(date.fromisoformat(baseline)))
    folder = data/'daily'/first
    if (first not in paused or any((folder/name).exists() for name in ('published.txt','summary.json','market.csv','picks.csv'))
            or any((home/'复盘'/f'{first}.{ext}').exists() for ext in ('md','html'))):
        return check_d1(data, day)
    previous = home.parent/'previous/data'
    current = check_d1(data, day, retired=True)
    old = check_d1(previous, baseline)
    if current != old or current['through'] != baseline or current['pending'] != [first]:
        raise ValueError('D1 待结与退场基线不符')
    for name in ('book', 'plans'):
        for path in (previous/'decision/D1'/name).glob('????-??-??.json'):
            if path.stem <= baseline and path.read_bytes() != (root/name/path.name).read_bytes():
                raise ValueError('D1 已结算原件与退场基线不符')
    # 两端分别封存，时间和零委托候选可能不同。保留各自原件，实际委托必须一致。
    def orders(base):
        plan = json.loads((base/'decision/D1/plans'/f'{first}.json').read_bytes())
        return plan['version'], [r for r in plan['rows'] if r['qty']]

    if orders(data) != orders(previous):
        raise ValueError('D1 暂停日委托与退场基线不符')
    return dict(current, paused_since=first)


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
    result['D1'] = restored_d1(paths.HOME, day)
    if paths.HOME.name == 'state' and (paths.DATA/'research/evo-r21').is_dir():
        from ashare import forward_daily
        result['r21_files'] = len(forward_daily.manifest())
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
    from ashare import backup_store, cloud

    target = target.resolve()
    # 新备份是清单加同目录的 objects，旧备份是整包。
    (backup_store if archive.suffix == '.json' else cloud).restore(archive, target, digest)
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
