from concurrent.futures import ThreadPoolExecutor
import os
import shutil

import pytest

from ashare.wealth_book import confirm, load, preview, replay


A = 'sample-demo'
C = 'sh600001'


def test_private_backup_requires_separate_key(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME' if os.name == 'posix' else 'USERPROFILE', str(tmp_path))
    root = tmp_path/'state/data'
    root.mkdir(parents=True)
    for flag in ('formal','independent','personal_book'):
        (root.parent/f'{flag}_enabled').touch()
    event = dict(sample()[0], account='personal')
    with pytest.raises(ValueError, match='缺独立密钥'):
        confirm(root, 'personal', event)
    assert not list((root/'personal').iterdir())
    key = tmp_path/'.config/uma-private/personal.key'
    key.parent.mkdir(parents=True)
    key.write_bytes(os.urandom(32))
    key.chmod(0o600)
    assert confirm(root, 'personal', event) == '已确认'
    restored = tmp_path/'restored/data'
    shutil.copytree(root, restored)
    page = restored/'personal/00000001.json'
    assert b'cash' not in page.read_bytes()
    assert load(restored, 'personal') == load(root, 'personal')
    with pytest.raises(ValueError, match='未启用'):
        confirm(restored, 'personal', dict(sample()[1], account='personal'))
    key.write_bytes(os.urandom(32))
    with pytest.raises(ValueError, match='密文不符'):
        load(restored, 'personal')


def evt(i, kind, **values):
    day = 16 if i < 8 else 17
    time = '15:00:00' if values.get('observation') == '收盘' else f'10:{i:02}:00'
    return dict(account=A, confirmed=True, source='manual', id=str(i), kind=kind,
                at=f'2026-12-{day}T{time}', **values)


def sample():
    return [evt(1, 'open', cash=2000000),
            evt(2, 'order', side='buy', code=C, qty=300, price=10000, fee=500),
            evt(3, 'fill', order='2', deal='a', qty=100, price=9900, fee=250),
            evt(4, 'fill', order='2', deal='b', qty=100, price=9900, fee=250),
            evt(5, 'cancel', order='2'),
            evt(6, 'fee', day='2026-12-16', deal='a', fee=260),
            evt(7, 'mark', prices={C: 10000}, observation='收盘'),
            evt(8, 'order', side='sell', code=C, qty=100, price=11000, fee=600),
            evt(9, 'fill', order='8', deal='c', qty=100, price=11000, fee=600),
            evt(10, 'dividend', code=C, amount=1200, bonus=10, available=False),
            evt(11, 'flow', amount=220000, prices={C: 10000}),
            evt(12, 'flow', amount=-100000, prices={C: 10000}),
            evt(13, 'reconcile', cash=2032090, positions={C: 110}),
            evt(14, 'mark', prices={C: 10000}, observation='收盘')]


# 独立手算，各列依次为现金、委托占款、持有、可卖、累计费用，金额为分。
EXPECTED = [(2000000, 0, 0, 0, 0), (2000000, 300500, 0, 0, 0),
            (1900750, 200250, 100, 0, 250), (1801500, 100000, 200, 0, 500),
            (1801500, 0, 200, 0, 500), (1801490, 0, 200, 0, 510),
            (1801490, 0, 200, 0, 510), (1801490, 0, 200, 100, 510),
            (1910890, 0, 100, 100, 1110), (1912090, 0, 110, 100, 1110),
            (2132090, 0, 110, 100, 1110), (2032090, 0, 110, 100, 1110),
            (2032090, 0, 110, 100, 1110), (2032090, 0, 110, 100, 1110)]


def walkthrough(root):
    source, backup, restored = (root/name for name in ('source', 'backup', 'restored'))
    events = sample()
    for i, event in enumerate(events):
        if i == 2:
            with ThreadPoolExecutor(2) as pool:
                results = list(pool.map(lambda x: confirm(source, A, x), [event, dict(event, id='second')]))
            assert sorted(results) == sorted(['已确认', '重复'])
        else:
            assert confirm(source, A, event) == '已确认'
        if i == 6:
            shutil.copytree(source, backup)
    rows = [dict(events[2], id='bill', fee=260, source='statement'), dict(events[2], deal=''), events[2]]
    checks = preview(events, rows)
    assert [r['status'] for r in checks] == ['重复', '待匹配', '差异']
    assert checks[1]['candidates'] == ['a', 'b']
    assert confirm(source, A, rows[0]) == '重复'
    actual, digest = load(source, A)
    state = replay(A, actual)
    assert [(r['cash'], r['reserved'], r['positions'].get(C, 0), r['sellable'].get(C, 0), r['fees'])
            for r in state['history']] == EXPECTED
    assert state['curve'][-1]['profit'] == 22090 and not state['disputes']
    assert state['curve'][-1]['equity'] == 2142090
    shutil.copytree(backup, restored)
    for event in actual[7:]:
        confirm(restored, A, event)
    assert load(restored, A) == (actual, digest) and replay(A, load(restored, A)[0]) == state
    return dict(expected=EXPECTED, actual=state, concurrent=results, preview=checks, restored_sha256=digest)


def test_recovery(tmp_path):
    walkthrough(tmp_path)


def test_fee_correction_reserves_only_unpaid_estimate():
    events = sample()[:4]
    events[2]['fee'] = 450
    events.append(evt(5, 'fee', day='2026-12-16', deal='a', fee=300))
    state = replay(A, events)
    assert (state['fees'], state['reserved'], state['available']) == (550, 100000, 1701450)
    events.append(evt(6, 'fee', day='2026-12-16', deal='b', fee=100))
    state = replay(A, events)
    assert (state['fees'], state['reserved'], state['available']) == (400, 100100, 1701500)
    assert state['sellable'][C] == 0


def test_dispute_and_correction(tmp_path):
    for e in sample()[:5]:
        confirm(tmp_path, A, e)
    conflict = dict(sample()[2], id='bill', at='2026-12-16T10:05:30', fee=260)
    assert confirm(tmp_path, A, conflict) == '待对账'
    assert confirm(tmp_path, A, conflict) == '重复'
    confirm(tmp_path, A, sample()[5])
    state = replay(A, load(tmp_path, A)[0]+[evt(8, 'mark', prices={C: 9800})])
    assert state['cash'] == 1801490 and state['available'] == state['sellable'][C] == 0
    confirm(tmp_path, A, evt(8, 'reconcile', resolves=['dispute-bill'], cash=1801490, positions={C: 200}))
    assert replay(A, load(tmp_path, A)[0])['sellable'][C] == 200
    assert confirm(tmp_path, A, evt(9, 'reconcile', cash=1801490, positions={C: 199})) == '待对账'
    assert replay(A, load(tmp_path, A)[0])['sellable'][C] == 0


def test_fractional_units_and_missing_marks():
    records = [evt(1, 'open', cash=0, lots=[dict(code=C, qty=2000, cost=2000000, sellable=2000)], prices={C: 10000}),
               evt(2, 'mark', prices={C: 11000}), evt(3, 'flow', amount=220000, prices={C: 11000}),
               evt(4, 'flow', amount=-220000, prices={C: 11000}), evt(5, 'mark', prices={C: 9900}), evt(6, 'mark')]
    curve = replay(A, records)['curve']
    assert [r['units'] for r in curve[1:4]] == ['20000', '22000', '20000']
    assert all((r['gain'], r['drawdown']) == (.1, 0) for r in curve[1:4])
    assert curve[4]['maximum'] == .1 and curve[4]['risk'] == '停止新增'
    assert curve[5]['nav'] is None and curve[5]['risk'] == '待核'


def test_fail_closed(tmp_path):
    for event in sample()[:3]:
        confirm(tmp_path, A, event)
    for patch in [dict(confirmed=False, source='screenshot'), dict(source='simulation'), dict(kind='expired_plan'),
                  dict(account='sample-other'), dict(deal=''), dict(qty=300), dict(price=-1)]:
        with pytest.raises(ValueError):
            confirm(tmp_path, A, dict(sample()[3], **patch))
    with pytest.raises(ValueError, match='可卖'):
        confirm(tmp_path, A, evt(5, 'order', code=C, side='sell', qty=100, price=10100, fee=500))
    assert len(load(tmp_path, A)[0]) == 3


@pytest.mark.parametrize('change', [dict(code='sz000001'), dict(side='sell'), dict(at='2026-12-16T10:04:00')])
def test_conflicting_receipt_preserves_original_position(tmp_path, change):
    events = sample()[:3]
    for item in events:
        confirm(tmp_path, A, item)
    incoming = dict(events[2], id='bill', source='statement', **change)
    assert preview(events, [incoming])[0]['status'] == '差异'
    assert confirm(tmp_path, A, incoming) == '待对账'
    state = replay(A, load(tmp_path, A)[0])
    assert state['positions'] == {C: 100} and state['cash'] == 1900750 and not state['available']


def test_missing_receipt_number_matches_order_identity():
    events = sample()[:3]
    row = dict(events[2], deal='', order='', code=C, side='buy')
    checks = preview(events, [row, dict(row, code='sz000001'), dict(row, side='sell')])
    assert [c['candidates'] for c in checks] == [['a'], [], []]


def test_late_bill_and_partial_cancel(tmp_path):
    for item in sample()[:3]:
        confirm(tmp_path, A, item)
    assert confirm(tmp_path, A, dict(sample()[2], trade_day='2026-12-16', at='2026-12-17T15:10:00',
                                     id='bill', source='statement')) == '重复'
    confirm(tmp_path, A, evt(4, 'cancel', order='2'))
    state = replay(A, load(tmp_path, A)[0])
    assert (state['positions'], state['reserved'], state['available']) == ({C: 100}, 0, 1900750)
    assert state['orders']['2']['status'] == '已撤'
    assert replay(A, sample())['reconciliation'] == '已核对'


def test_pending_fee_and_rounding():
    events = sample()[:2]+[evt(3, 'fill', order='2', deal='x', qty=101, price=9905, fee=250),
                          evt(4, 'fee', day='2026-12-16', deal='x', fee=300)]
    state = replay(A, events)
    assert state['cash'] == 1899659 and state['reserved'] == 199200
    assert replay(A, sample()[:1]+[sample()[1], evt(3, 'reject', order='2')])['available'] == 2000000


def test_partial_sale_fee_corrections_do_not_accumulate_rounding():
    events = [evt(1, 'open', cash=2000000),
              evt(2, 'fill', order='2', deal='x', code=C, side='buy', qty=200, price=10000, fee=500),
              evt(8, 'fill', order='8', deal='x', code=C, side='sell', qty=100, price=11000, fee=500)]
    changes = [evt(i, 'fee', day='2026-12-16', deal='x', fee=fee) for i, fee in [(9, 501), (10, 502)]]
    for corrections in (changes, changes[1:]):
        state = replay(A, events + corrections)
        assert (state['cash'], state['fees'], state['lots'][0]['cost']) == (1908998, 1002, 100251)


def test_order_identity_and_conflicting_late_statement(tmp_path):
    events = sample()[:5]
    for wrong in (dict(code='sz000001'), dict(side='sell')):
        with pytest.raises(ValueError, match='与委托不符'):
            replay(A, events[:2] + [dict(events[2], **wrong)])
    for event in events:
        confirm(tmp_path, A, event)
    conflict = dict(events[2], id='bill', source='statement', code='sz000001')
    assert confirm(tmp_path, A, conflict) == '待对账'
    assert confirm(tmp_path, A, conflict) == '重复'
    saved, _ = load(tmp_path, A)
    d = saved[-1]
    assert d['original'] == '3' and d['code'] == C and d['difference']
    assert d['at'] == events[-1]['at'] and d['reported']['at'] == events[2]['at']
    assert d['reported']['code'] == 'sz000001' and d['reported']['side'] == 'buy'
    assert replay(A, saved)['disputes'] == {'dispute-bill': [C, 'sz000001']}


def test_personal_incremental_restore_after_partial_fill(tmp_path):
    source, restored = tmp_path/'source', tmp_path/'restored'
    events = [dict(e, account='personal') for e in sample()]
    for e in events[:3]:
        assert confirm(source, 'personal', e) == '已确认'
    shutil.copytree(source, restored)
    for e in events[3:]:
        assert confirm(source, 'personal', e) == '已确认'
    saved, head = load(source, 'personal')
    for e in saved[2:]:
        assert confirm(restored, 'personal', e) == ('重复' if e['id']=='3' else '已确认')
    assert load(restored, 'personal') == (saved, head)
    state = replay('personal', saved)
    assert state['cash'] == 2032090 and state['fees'] == 1110 and state['positions'] == {C:110}
    assert state['sellable'] == {C:100} and state['orders']['2']['remaining'] == 0
    assert state['curve'][-1]['profit'] == 22090 and state['reconciliation'] == '已核对'
    page = restored/'personal'/'00000003.json'
    page.write_bytes(page.read_bytes()+b' ')
    with pytest.raises(ValueError, match='摘要不符'):
        load(restored, 'personal')
