"""冷备账本只读核验。独立留存的回执摘要和个人账本终点由调用方提供。"""
from datetime import datetime
from hashlib import sha256
import importlib.util
import json
from pathlib import Path


def account_digest(data):
    """沿用停写交接的五账摘要口径，只纳入冷备白名单内的原件。"""
    from ashare import cloud

    patterns = [f'{folder}/{pattern}' for folder in ('paper', 'paper-a2') for pattern in cloud.PAPER]
    patterns.extend(('decision/D1/plans/????-??-??.json', 'decision/D1/book/????-??-??.json',
                     'personal/'+'[0-9]'*8+'.json', 'ai_million/**/*.json'))
    files = {p.relative_to(data).as_posix(): sha256(p.read_bytes()).hexdigest()
             for pattern in patterns for p in data.glob(pattern) if p.is_file()}
    return sha256(json.dumps(files, sort_keys=True).encode()).hexdigest()


def capture(data):
    """在枚举备份清单前，直接记录各账本的原件范围。"""
    proof = dict(accounts_sha256=account_digest(data))
    for key, folder in (('A1', 'paper'), ('A2', 'paper-a2')):
        proof[key] = {p.name[:10]: sha256(p.read_bytes()).hexdigest()
                      for p in (data/folder/'orders').glob('????-??-??.receipt.json')}
    pages = sorted((data/'personal').glob('[0-9]'*8+'.json'))
    proof['personal'] = dict(expected_pages=len(pages),
                             expected_head=sha256(pages[-1].read_bytes()).hexdigest() if pages else None)
    proof['ai_million'] = (data/'ai_million/opened.json').is_file()
    return proof


def check_paper_receipts(root, account, *, expected_receipts=None):
    """root 为 paper 或 paper-a2 目录。expected_receipts 按信号日给出已知回执的文件摘要。"""
    ledger = root/'ledger.json'
    rows = json.loads(ledger.read_bytes()).get('orders', []) if ledger.exists() else []
    by_day = {row['signal_day']: row for row in rows}
    if len(by_day) != len(rows):
        raise ValueError(f'{account} 账本信号日重复')
    orders = {p.stem: p for p in (root/'orders').glob('????-??-??.json')}
    proofs = {p.name[:10]: p for p in (root/'orders').glob('????-??-??.receipt.json')}
    expected = expected_receipts or {}
    missing = (by_day.keys() | proofs.keys() | expected.keys()) - orders.keys()
    if missing:
        raise ValueError(f'{account} {min(missing)} 缺锁单原件')

    unproven = []
    pushed = 0
    for day, path in sorted(orders.items()):
        row = by_day.get(day, {})  # 当晚新单可能尚未进入结算账本。
        record = json.loads(path.read_bytes())
        if (record['order']['signal_day'] != day or
                'received_at' in row and row['received_at'] != record['received_at']):
            raise ValueError(f'{account} {day} 锁单与账本不符')
        if day not in proofs:
            # paper._settle 在回执缺失时也会生成 False、None、False，不能据此证明曾写出回执。
            if day in expected or row.get('pushed') or row.get('commit') or row.get('late_local'):
                raise ValueError(f'{account} {day} 缺预期回执')
            unproven.append(day)
            continue

        raw = proofs[day].read_bytes()
        if day in expected and sha256(raw).hexdigest() != expected[day]:
            raise ValueError(f'{account} {day} 回执摘要不符')
        proof = json.loads(raw)
        if not isinstance(proof, dict) or type(proof.get('pushed')) is not bool:
            raise ValueError(f'{account} {day} 回执状态无效')
        commit = proof.get('commit')
        if (proof['pushed'] and not commit or 'pushed' in row and row['pushed'] is not proof['pushed']
                or 'commit' in row and row['commit'] != commit):
            raise ValueError(f'{account} {day} 回执推送状态或提交号不符')
        if proof.get('local_time'):
            stamp = datetime.fromisoformat(proof['local_time'])
            received = datetime.fromisoformat(record['received_at'])
            late = stamp.tzinfo is not None and stamp >= datetime.fromisoformat(day+'T19:00:00+08:00')
            if (stamp.tzinfo is None or received.tzinfo is None or stamp < received
                    or 'late_local' in row and row['late_local'] is not late):
                raise ValueError(f'{account} {day} 回执时刻不符')
        elif row.get('late_local'):
            raise ValueError(f'{account} {day} 缺晚交回执时刻')
        pushed += proof['pushed']
    return dict(orders=len(orders), receipts=len(proofs), pushed=pushed, unproven=unproven)


def check_personal(data, *, expected_pages=None, expected_head=None):
    """只读结构化账页。缺独立终点时仅证明现存前缀可重放。"""
    if not any((data/'personal').glob('*.json')):
        if expected_pages or expected_head is not None:
            raise ValueError('个人账本缺预期账页')
        return None

    # 源码树含财富覆盖层。构建包和冷备则从同版完整财富树加载，共用主站交易日历。
    deploy = Path(__file__).resolve().parent
    source = deploy/'wealth/ashare/wealth_book.py'
    if not source.is_file():
        source = deploy.parents[1]/'state/data/wt/finance-1217/ashare/wealth_book.py'
    spec = importlib.util.spec_from_file_location('ashare.wealth_book', source)
    book = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(book)
    try:
        events, head = book.load(data, 'personal')
        state = book.replay('personal', events)
    except (ValueError, KeyError, TypeError, AttributeError, ArithmeticError) as exc:
        raise ValueError('个人账页链或账务重放不符') from exc
    if expected_pages is not None and len(events) != expected_pages:
        raise ValueError('个人账页数与独立记录不符')
    if expected_head is not None and head != expected_head:
        raise ValueError('个人账本末页摘要与独立记录不符')
    return dict(pages=len(events), head=head, head_verified=expected_head is not None,
                reconciliation=state['reconciliation'], disputes=len(state['disputes']))
