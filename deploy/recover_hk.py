"""在新目录复原香港冷备，重建金融索引，核对各运行根的收盘与结算。"""
import argparse
import csv
from datetime import date, datetime
from decimal import Decimal
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory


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


def check_r21(archive_day):
    from ashare import forward_daily

    files = forward_daily.manifest()
    # 暂停期间不要求每日新增，已有的每一份封存都要接得上前一份。
    rows, _ = forward_daily.sealed_chain(datetime.fromisoformat(archive_day+'T23:59:59.999999+08:00'))
    return {'r21_files': len(files), 'r21_through': rows[-1]['day']}


def check_tracking(home, day):
    from ashare import automation, track

    reports = home/'复盘'
    pages = {name: (reports/name).read_text('utf-8') if (reports/name).is_file() else ''
             for name in (f'{day}.html', f'{day}.md', '最新.md')}
    if not any('个名单日' in text for text in pages.values()):
        return None
    covered, detail = automation._tracking_coverage(day)
    if not covered:
        raise ValueError(f'跟踪账与历次名单不符：{detail}')
    count = track.load_picks(home/'data/track.csv').date.nunique()
    for name, text in pages.items():
        if f'当前 {count} 个名单日' not in text:
            raise ValueError(f'{name} 跟踪汇总不符')
    return int(count)


def check_million(data, day, archive_day=None):
    root = data/'ai_million'
    if not root.exists() or not any(root.rglob('*.json')):
        return None
    from ashare import ai_million as ai, paths

    if not all((root/name).is_file() for name in ('opened.json', 'account.json')):
        raise ValueError('百万账户缺开户原件或账本')
    config = json.loads((root/'opened.json').read_bytes())
    book = json.loads((root/'account.json').read_bytes())
    if not isinstance(book.get('trades'), list) or not isinstance(book.get('days'), list):
        raise ValueError('百万账户缺流水或日结记录')
    opened = datetime.fromisoformat(config['opened'])
    if opened.tzinfo is None or config != dict(opened=book['opened'], capital=ai.CAPITAL):
        raise ValueError('百万账户开户记录不符')
    opened = opened.astimezone(ai.BJ)
    through = book['days'][-1]['day'] if book['days'] else None
    if day and str(opened.date()) <= day and (not through or through < day):
        raise ValueError('百万账户日结未到收盘日')
    now = max(opened, datetime.fromisoformat(through+'T23:59:59.999999+08:00')) if through else opened
    receipts = {p.name: json.loads(p.read_bytes()) for p in (root/'receipts').glob('*.json')}
    deliveries = {p.name: json.loads(p.read_bytes()) for p in (root/'delivery').glob('*.json')}
    # update 会从渠道记录补写丢失的回执，必须在重放前双向核原件。
    if len(receipts) != len(book['trades']):
        raise ValueError('百万账户流水与回执笔数不符')
    for file in (root/'monitor').glob('*.json'):
        for rows in json.loads(file.read_bytes())['results'].values():
            for row in rows.values():
                if row.get('delivery_state', row.get('status')) != '已受理':
                    continue
                name = sha256(row['message_id'].encode()).hexdigest()+'.json'
                receipt = receipts.get(name)
                if (not receipt or name not in deliveries or receipt['code'] != row['code']
                        or receipt['action'] != row['action'] or datetime.fromisoformat(row['finished_at'])
                        != datetime.fromisoformat(receipt['finish'])):
                    raise ValueError('百万账户分钟受理记录与回执不符')
    for name, delivery in deliveries.items():
        if delivery['status'] == 'accepted' and name not in receipts:
            raise ValueError('百万账户渠道已受理但缺入账回执')
    for name, row in receipts.items():
        stamp = datetime.fromisoformat(row['finish'])
        if (name != sha256(row['message_id'].encode()).hexdigest()+'.json' or row['status'] != 'accepted'
                or stamp.tzinfo is None or stamp < opened):
            raise ValueError('百万账户回执编号、受理状态或时刻不符')
        now = max(now, stamp.astimezone(ai.BJ))
        if 'plan' in row or name in deliveries:
            delivery = deliveries.get(name, {})
            # 微信原始记录必须能证明受理，旧的简式回执只核已有字段。
            wechat = any(k in delivery for k in ('time', 'http', 'has_msgid', 'sha256'))
            if (delivery.get('status') != 'accepted' or delivery.get('message_id', row['message_id']) != row['message_id']
                    or delivery.get('errcode', 0) != 0 or wechat and (type(delivery.get('errcode')) is not int
                    or delivery.get('http') != 200 or delivery.get('has_msgid') is not True)
                    or datetime.fromisoformat(delivery['finish']) != stamp or 'plan' not in row):
                raise ValueError('百万账户缺渠道受理回执或与入账不符')
    if archive_day and str(now.date()) > archive_day:
        raise ValueError('百万账户晚于冷备日')

    # 只在独立 books 进程的临时副本中执行原记账算法，沿用当时留存的估值，禁用补行情。
    with TemporaryDirectory() as tmp:
        work = Path(tmp)/'data/ai_million'
        (work/'receipts').mkdir(parents=True)
        shutil.copyfile(root/'opened.json', work/'opened.json')
        for name in ('plans', 'delivery'):
            for file in (root/name).glob('*.json'):
                (work/name).mkdir(exist_ok=True)
                shutil.copyfile(file, work/name/file.name)
        for file in (root/'settlement').glob('*.json'):
            row = json.loads(file.read_bytes())
            if file.name != f"{row['day']}-{row['code']}.json":
                raise ValueError('百万账户结算原件名称不符')
            ai._settlement(work, row, opened, now)
        for name, row in receipts.items():
            ai._record(work/'receipts', row, opened, now)
            if json.loads((work/'receipts'/name).read_bytes()) != row:
                raise ValueError('百万账户回执与事前指令不符')
        ai._save(work/'account.json', {k: book[k] for k in ('marks', 'bases')})
        original = paths.DATA, paths.DAILY, paths.SEED, paths.REPORTS
        try:
            paths.DATA, paths.DAILY, paths.SEED, paths.REPORTS = work.parent, work.parent/'daily', work.parent/'seed', Path(tmp)/'复盘'
            replay = ai.update(now, online=False)
        finally:
            paths.DATA, paths.DAILY, paths.SEED, paths.REPORTS = original
    for field in ('capital', 'cash', 'positions', 'trades', 'fees', 'realized', 'receivable', 'actions', 'pending', 'marks', 'bases'):
        if book[field] != replay[field]:
            raise ValueError(f'百万账户重放不符：{field}')
    if sorted(book.get('uncertain_delivery', [])) != sorted(replay['uncertain_delivery']):
        raise ValueError('百万账户待核渠道记录不符')
    # 基准指数不属于账户原件，隔离副本不加载外部指数历史。
    for row in book['days'] + replay['days']:
        row.pop('benchmark_return', None)
    if book['days'] != replay['days']:
        raise ValueError('百万账户逐日结算重放不符')
    return dict(through=through, cash_cents=book['cash'], positions=len(book['positions']),
                trades=len(book['trades']), receipts=len(receipts))


def check_home(*, stopped_sha256=None):
    from ashare import cloud, exchange_calendar, paths
    if __package__:
        from .hk_book_proof import account_digest, check_paper_receipts, check_personal
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from hk_book_proof import account_digest, check_paper_receipts, check_personal

    if paths.HOME == paths.ROOT:
        raise ValueError('仅在恢复目录核验')
    check_disabled(paths.HOME)
    proof = paths.HOME/'book-proof.json'
    expected = json.loads(proof.read_bytes()) if proof.is_file() else {}
    accounts = account_digest(paths.DATA)
    if stopped_sha256 is not None and accounts != stopped_sha256:
        raise ValueError('五账原件与独立停写摘要不符')
    if 'accounts_sha256' in expected and accounts != expected['accounts_sha256']:
        raise ValueError('五账原件与备份采集摘要不符')
    retired = paths.HOME.name == 'previous'
    if retired and not any(paths.DAILY.glob('????-??-??/published.txt')):
        # 退场取证目录也可能仅保有分钟回执，没有正式复盘批次。
        day = None
    else:
        day = cloud._check_state()['day']
        with (paths.day_dir(day)/'market.csv').open(encoding='utf-8-sig') as f:
            if {row['trade_date'] for row in csv.DictReader(f)} != {day}:
                raise ValueError('行情日期与复盘不符')
    result = dict(day=day, accounts_sha256=accounts, stopped_verified=stopped_sha256 is not None)
    if day:
        tracking = check_tracking(paths.HOME, day)
        if tracking is not None:
            result['tracking_days'] = tracking
    if paths.HOME.name == 'state':
        manifest = json.loads((paths.HOME.parent/'manifest.json').read_bytes())
        archived = date.fromisoformat(manifest['day'])
        closed = date.fromisoformat(day)
        reference = paths.HOME.parent/'handover.reference.json'
        paused = json.loads(reference.read_bytes()).get('paused_sessions', []) if reference.exists() else []
        if (closed > archived or exchange_calendar.is_session(closed) is not True
                or any(d > closed and str(d) not in paused
                       for d in exchange_calendar.confirmed_sessions(closed, archived))):
            raise ValueError(f'正式收盘日 {day} 与冷备日 {archived} 不符')
        result['archive_day'] = str(archived)
    million = check_million(paths.DATA, day, result.get('archive_day'))
    if expected.get('ai_million') and million is None:
        raise ValueError('百万账户原件缺失')
    if million is not None:
        result['ai_million'] = million
    personal = check_personal(paths.DATA, **expected.get('personal', {}))
    if personal is not None:
        # 采集前可能已缺末页，只有独立停写记录能证明当时的终点。
        personal['head_verified'] = result['stopped_verified']
        result['personal'] = personal
    for key, folder in [('A1', 'paper'), ('A2', 'paper-a2')]:
        root = paths.DATA/folder
        receipts = check_paper_receipts(root, key, expected_receipts=expected.get(key))
        if stopped_sha256 is not None and receipts['unproven']:
            raise ValueError(f"{key} {receipts['unproven'][0]} 回执未证，不能确认移交")
        through = day
        if retired:
            if not (root/'ledger.json').exists() and not (root/'settled.csv').exists():
                result[key] = dict(through=None, days=0)
                if receipts['orders']:
                    result[key]['proof'] = receipts
                continue
            through = json.loads((root/'ledger.json').read_bytes())['last_settled']
            if day and through > day:
                raise ValueError(f'{key} 结算晚于退场目录收盘日')
        result[key] = check_book(root, key, through)
        result[key]['proof'] = receipts
    result['D1'] = restored_d1(paths.HOME, day)
    if paths.HOME.name == 'state' and not result['D1']['through']:
        raise ValueError('缺正式 D1 账页')
    if paths.HOME.name == 'state' and (paths.DATA/'research/evo-r21').is_dir():
        result.update(check_r21(result['archive_day']))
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
    if sys.argv[1:2] == ['books']:
        sys.path.insert(0, str(Path.cwd()))
        parser = argparse.ArgumentParser(description='核对恢复副本。移交时另传停写端独立留存的五账摘要。')
        parser.add_argument('--stopped-sha256')
        check_home(stopped_sha256=parser.parse_args(sys.argv[2:]).stopped_sha256)
    elif sys.argv[1:] == ['finance']:
        sys.path.insert(0, str(Path.cwd()))
        rebuild()
    else:
        parser = argparse.ArgumentParser(description=__doc__)
        parser.add_argument('archive', type=Path)
        parser.add_argument('sha256')
        parser.add_argument('target', type=Path)
        parser.add_argument('--finance-python', type=Path, default=Path(sys.executable))
        args = parser.parse_args()
        recover(args.archive, args.sha256, args.target, args.finance_python.absolute())
