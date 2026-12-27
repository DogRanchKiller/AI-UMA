from hashlib import sha256
import json

import pytest

from deploy.hk_book_proof import check_paper_receipts, check_personal


DAY = '2026-12-16'
RECEIVED = DAY+'T18:20:00+08:00'


def write(file, obj):
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(json.dumps(obj), encoding='utf8')
    return sha256(file.read_bytes()).hexdigest()


def snapshot(root):
    return {p: (p.stat().st_mtime_ns, p.read_bytes()) for p in root.rglob('*') if p.is_file()}


@pytest.fixture(params=['A1','A2'])
def paper(tmp_path, request):
    key = request.param
    root = tmp_path/('paper' if key == 'A1' else 'paper-a2')
    write(root/'orders'/f'{DAY}.json', dict(order=dict(signal_day=DAY, action='none'), received_at=RECEIVED))
    row = dict(signal_day=DAY, received_at=RECEIVED, pushed=False, commit=None, late_local=False)
    write(root/'ledger.json', dict(orders=[row]))
    return root, key, row, root/'orders'/f'{DAY}.receipt.json'


def test_unpushed_and_missing_are_distinct(paper):
    root, key, _, receipt = paper
    digest = write(receipt, dict(pushed=False, commit=None, error='没开备份', local_time=RECEIVED))
    before = snapshot(root)
    result = check_paper_receipts(root, key, expected_receipts={DAY:digest})
    assert result == dict(orders=1, receipts=1, pushed=0, unproven=[])
    assert snapshot(root) == before
    receipt.unlink()
    assert check_paper_receipts(root, key)['unproven'] == [DAY]
    with pytest.raises(ValueError, match=key+'.*缺预期回执'):
        check_paper_receipts(root, key, expected_receipts={DAY:digest})
    write(receipt, dict(pushed=False, local_time=RECEIVED))
    with pytest.raises(ValueError, match='摘要不符'):
        check_paper_receipts(root, key, expected_receipts={DAY:digest})


@pytest.mark.parametrize('pushed,commit,late', [(True,'abc',False),(False,'abc',False),(False,None,True)])
def test_proven_receipt_missing_or_inconsistent(paper, pushed, commit, late):
    root, key, row, receipt = paper
    row.update(pushed=pushed, commit=commit, late_local=late)
    write(root/'ledger.json', dict(orders=[row]))
    with pytest.raises(ValueError, match='缺预期回执'):
        check_paper_receipts(root, key)
    stamp = DAY+'T19:00:00+08:00' if late else RECEIVED
    proof = dict(pushed=pushed, commit=commit, local_time=stamp)
    write(receipt, proof)
    assert check_paper_receipts(root, key)['receipts'] == 1
    for change in (dict(pushed=not pushed), dict(commit='edited'), dict(local_time=DAY+'T18:19:00+08:00')):
        write(receipt, dict(proof, **change))
        with pytest.raises(ValueError, match='回执'):
            check_paper_receipts(root, key)


def test_old_ledger_and_new_order_not_settled(paper):
    root, key, _, receipt = paper
    write(root/'ledger.json', {})
    assert check_paper_receipts(root, key)['unproven'] == [DAY]
    write(receipt, dict(pushed=True, commit='abc'))
    assert check_paper_receipts(root, key)['pushed'] == 1
    (root/'orders'/f'{DAY}.json').unlink()
    with pytest.raises(ValueError, match='缺锁单'):
        check_paper_receipts(root, key)


@pytest.fixture
def personal(tmp_path):
    head = None
    events = [dict(kind='open', cash=2000000),
              dict(kind='order', code='sh600001', side='buy', qty=200, price=10000, fee=500),
              dict(kind='fill', order='2', deal='a', qty=100, price=9900, fee=250),
              dict(kind='reconcile', cash=1900750, positions={'sh600001':100})]
    for n, item in enumerate(events, 1):
        event = dict(item, id=str(n), account='personal', confirmed=True, source='manual', at=DAY+f'T10:0{n}:00')
        head = write(tmp_path/'personal'/f'{n:08d}.json', dict(previous=head, event=event))
    return tmp_path, head


def test_personal_read_only_and_truncated_tail(personal):
    data, head = personal
    before = snapshot(data)
    assert check_personal(data, expected_pages=4, expected_head=head) == dict(
        pages=4, head=head, head_verified=True, reconciliation='已核对', disputes=0)
    assert before == snapshot(data)
    (data/'personal/00000004.json').unlink()
    partial = check_personal(data)
    assert partial['pages'] == 3 and not partial['head_verified'] and partial['reconciliation'] == '待对账'
    with pytest.raises(ValueError, match='页数'):
        check_personal(data, expected_pages=4)
    with pytest.raises(ValueError, match='末页摘要'):
        check_personal(data, expected_head=head)


def test_personal_dispute_is_a_valid_event(personal):
    data, head = personal
    tail = data/'personal/00000004.json'
    entry = json.loads(tail.read_bytes())
    entry['event']['cash'] += 1
    write(tail, entry)
    result = check_personal(data)
    assert result['disputes'] == 1 and result['reconciliation'] == '待对账'
    with pytest.raises(ValueError, match='末页摘要'):
        check_personal(data, expected_head=head)


@pytest.mark.parametrize('issue', ['gap','chain','wrong_account','unconfirmed','overfill'])
def test_personal_page_or_replay_failure(personal, issue):
    data, _ = personal
    page = data/'personal/00000003.json'
    entry = json.loads(page.read_bytes())
    if issue == 'gap':
        page.unlink()
    elif issue == 'chain':
        write(page, dict(entry, previous='0'*64))
    else:
        entry['event'].update({'wrong_account':dict(account='sample-demo'), 'unconfirmed':dict(confirmed=False),
                               'overfill':dict(qty=300)}[issue])
        digest = write(page, entry)
        tail = data/'personal/00000004.json'
        write(tail, dict(json.loads(tail.read_bytes()), previous=digest))
    before = snapshot(data)
    with pytest.raises(ValueError, match='个人账页'):
        check_personal(data)
    assert snapshot(data) == before


def test_absent_personal_and_retired_accounts(tmp_path):
    assert check_personal(tmp_path) is None
    assert check_paper_receipts(tmp_path/'paper', 'A1')['orders'] == 0
    with pytest.raises(ValueError, match='缺预期账页'):
        check_personal(tmp_path, expected_pages=1)
