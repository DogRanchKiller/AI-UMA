import hashlib
import json
from copy import deepcopy
from datetime import datetime, timedelta

import pytest

from ashare.trade_readback import Adapter, CsvAdapter
from ashare.trading import Journal


STAMP = '2026-12-18T10:30:00+08:00'
NOW = datetime.fromisoformat(STAMP)
EARLY = '2026-12-18T10:28:00+08:00'
ACCOUNT = 'acct-TEST'
ERROR = '^交易回读或客户端核对失败$'


@pytest.fixture
def batch():
    def table(*rows):
        return dict(account=ACCOUNT, asof=STAMP, ok=True, complete=True, skipped=False,
                    total=len(rows), rows=[dict(account_id=ACCOUNT, **r) for r in rows])

    # 客户端独立的分值样本。表内顺序与查询不同，成交含一笔卖出税。
    snapshot = dict(
        account=ACCOUNT, asof=STAMP, permissions=['sh', 'sz'], cash=200029, available=100029,
        equity=500029, pnl=-129,
        positions=[dict(code='sh600001', name='样本甲', qty=300, sellable=200, cost=987, mark=1000)],
        orders=[dict(id='O1', code='sh600001', side='buy', price=1000, qty=200, filled=100, status='partial'),
                dict(id='O2', code='sz000001', side='sell', price=1190, qty=100, filled=100, status='filled')],
        fills=[dict(id='F1', order_id='O1', qty=100, price=990, fee=500, tax=0, at=STAMP),
               dict(id='F2', order_id='O2', qty=100, price=1200, fee=500, tax=60, at=STAMP)])
    return dict(
        cash=table(dict(currency=77, nav=5000.29, market_value=3000, available=1000.29, order_frozen=1000)),
        positions=table(dict(symbol='SHSE.600001', side=1, volume=300, volume_today=100, order_frozen=0,
                             available_now=200, vwap='9.870', price=10)),
        orders=table(dict(order_id='O2', symbol='SZSE.000001', side=2, order_business=0, order_type=1,
                          price=11.9, volume=100, status=3, filled_volume=100, filled_amount=1200,
                          filled_commission=5.6, created_at=EARLY),
                     dict(order_id='O1', symbol='SHSE.600001', side=1, order_business=0, order_type=1,
                          price=10, volume=200, status=2, filled_volume=100, filled_amount=990,
                          filled_commission=5, created_at=EARLY)),
        fills=table(dict(order_id='O2', exec_id='F2', symbol='SZSE.000001', side=2, order_business=0,
                         exec_type=15, price=12, volume=100, amount=1200, commission=5.6, created_at=STAMP),
                    dict(order_id='O1', exec_id='F1', symbol='SHSE.600001', side=1, order_business=0,
                         exec_type=15, price=9.9, volume=100, amount=990, commission=5, created_at=STAMP)),
        evidence=dict(account=ACCOUNT, asof=STAMP, cny_currency=77, day_pnl='-1.29', permissions=['sz', 'sh'],
                      names={'SHSE.600001': '样本甲'}, commission_basis='fee+tax',
                      charges={'F1': dict(fee=5, tax=0), 'F2': dict(fee=5, tax='0.60')}),
        client=dict(independent=True, complete=True, snapshot=snapshot))


def export(tmp_path, data):
    path = tmp_path / 'readback.json'
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8-sig')
    return Adapter(path)


@pytest.mark.parametrize('problem', ['none', 'empty', 'mixed', 'side', 'fees', 'duplicate', 'status', 'incomplete', 'client'])
def test_scanner_snapshot(batch, tmp_path, problem):
    files = {
        'cash': ('cash.csv', 'account_id,nav,market_val,available,ord_frozen\nacct-TEST,5000.29,3000,1000.29,1000\n'),
        'positions': ('position.csv', 'account_id,symbol,side,volume,vol_today,avl_now,vwap,price\n'
                      'acct-TEST,SHSE.600001,1,300,100,200,9.870,10\n'),
        'orders': ('order_status.csv', 'account_id,order_id,symbol,order_biz,order_type,price,volume,status,'
                   'filled_vol,filled_amt,created_at\n'
                   f'acct-TEST,O2,SZSE.000001,0,1,11.90,100,3,100,1200,{EARLY}\n'
                   f'acct-TEST,O1,SHSE.600001,0,1,10,200,2,100,990,{EARLY}\n'),
        'fills': ('execution_report.csv','account_id,order_id,exec_id,symbol,order_business,exec_type,price,'
                  f'volume,amount,created_at\nacct-TEST,O2,F2,SZSE.000001,0,15,12,100,1200,{STAMP}\n'
                  f'acct-TEST,O1,F1,SHSE.600001,0,15,9.9,100,990,{STAMP}\n'),
    }
    manifest = dict(tables={}, evidence=batch['evidence'], client=batch['client'], frozen={'SHSE.600001':0},
                    directions={'O1':1,'O2':2}, commissions={'F1':5,'F2':'5.60'}, order_commissions={'O1':5,'O2':5.6})
    for part,(name,text) in files.items():
        meta = dict(batch[part])
        meta.pop('rows')
        if part == 'cash' and problem == 'duplicate':
            text = text.replace('market_val,','market_val,market_value,')
        if part == 'fills' and problem == 'status':
            text = text.replace(',15,',',19,')
        if part == 'fills' and problem == 'empty':
            text = text.splitlines()[0]+'\n'
        raw = text.encode('utf-8-sig')
        manifest['tables'][part] = dict(meta,sha256=hashlib.sha256(raw).hexdigest())
        (tmp_path/name).write_bytes(raw)
    if problem == 'mixed':
        with (tmp_path/'execution_report.csv').open('ab') as f:
            f.write(b'\n')
    if problem == 'side':
        manifest['directions']['O1'] = 2
    if problem == 'fees':
        manifest['order_commissions']['O2'] = 5
    if problem == 'client':
        manifest['client']['snapshot']['pnl'] += 1
    if problem == 'incomplete':
        manifest['tables']['positions']['complete'] = False
    path = tmp_path/'manifest.json'
    path.write_text(json.dumps(manifest),encoding='utf8')
    before = {p:p.read_bytes() for p in tmp_path.iterdir()}
    j = Journal(tmp_path/'journal',NOW)
    if problem == 'none':
        j.sync(CsvAdapter(path))
        assert j.state['account'] == batch['client']['snapshot']
        assert j.blockers() == ['账户委托待核']
    else:
        with pytest.raises(ValueError, match='账户核对失败'):
            j.sync(CsvAdapter(path))
        assert j.state['sync_error'] and j.state['account'] is None
    assert all(p.read_bytes() == original for p,original in before.items())


@pytest.mark.parametrize('basis', ['fee', 'fee+tax'])
def test_readback_and_sync_failure_retains_last_account(batch, tmp_path, basis):
    if basis == 'fee':
        batch['evidence']['commission_basis'] = basis
        batch['fills']['rows'][0]['commission'] = batch['orders']['rows'][0]['filled_commission'] = 5
    adapter = export(tmp_path, batch)
    journal = Journal(tmp_path / 'journal', NOW)
    journal.sync(adapter)
    expected = deepcopy(batch['client']['snapshot'])
    assert journal.state['account'] == expected
    assert '账户委托待核' in journal.blockers()
    batch['orders']['rows'].reverse()
    journal.sync(export(tmp_path, batch))
    assert journal.seq == 1
    batch['client']['snapshot']['pnl'] += 1
    with pytest.raises(ValueError, match='账户核对失败'):
        journal.sync(export(tmp_path, batch))
    assert journal.state['account'] == expected and '需重新同步' in journal.blockers()


def test_confirmed_empty_and_skipped_account(batch, tmp_path):
    for part in ('positions', 'orders', 'fills'):
        batch[part].update(total=0, rows=[])
    batch['cash']['rows'][0].update(nav=0, market_value=0, available=0, order_frozen=0)
    batch['evidence'].update(names={}, charges={}, day_pnl=0)
    expected = batch['client']['snapshot']
    expected.update(positions=[], orders=[], fills=[], cash=0, equity=0, available=0, pnl=0)
    assert export(tmp_path, batch).snapshot(NOW) == expected
    for part in ('orders', 'fills'):
        batch[part]['skipped'] = True
        with pytest.raises(ValueError, match=ERROR):
            export(tmp_path, batch).snapshot(NOW)
        batch[part]['skipped'] = False
    batch['cash'].update(total=0, rows=[])
    with pytest.raises(ValueError, match=ERROR):
        export(tmp_path, batch).snapshot(NOW)


@pytest.mark.parametrize(('part', 'field', 'value'), [
    ('cash', 'currency', 78), ('cash', 'nav', '5000.291'), ('cash', 'order_frozen', 999),
    ('cash', 'available', True), ('cash', 'market_value', 'NaN'), ('cash', 'account_name', 'private'),
    ('positions', 'available_now', 201), ('positions', 'volume_today', 0), ('positions', 'order_frozen', 1),
    ('positions', 'side', 2), ('positions', 'symbol', 'SZSE.600001'), ('positions', 'vwap', '9.871'),
    ('orders', 'symbol', 'SZSE.０００００１'), ('orders', 'symbol', 'sz000001'), ('orders', 'order_type', 2),
    ('orders', 'order_business', 1), ('orders', 'status', 99), ('orders', 'status', True),
    ('orders', 'filled_amount', 1199), ('orders', 'filled_commission', 5), ('orders', 'filled_volume', 0),
    ('orders', 'created_at', '2026-12-17T14:00:00+08:00'), ('orders', 'order_id', 'O1'),
    ('fills', 'exec_type', 17), ('fills', 'exec_type', 1), ('fills', 'side', 1), ('fills', 'exec_id', 'F1'),
    ('fills', 'order_id', 'O1'), ('fills', 'amount', 1201), ('fills', 'commission', 5),
    ('fills', 'symbol', 'SZSE.000002'), ('fills', 'created_at', '2026-12-18T10:27:59+08:00'),
    ('evidence', 'names', {}), ('evidence', 'commission_basis', 'unknown'), ('evidence', 'charges', {}),
    ('client', 'complete', 1), ('client', 'independent', False),
])
def test_bad_source_or_missing_evidence(batch, tmp_path, part, field, value):
    row = batch[part] if part in ('evidence', 'client') else batch[part]['rows'][0]
    row[field] = value
    with pytest.raises(ValueError, match=ERROR):
        export(tmp_path, batch).snapshot(NOW)


@pytest.mark.parametrize('part', ['cash', 'positions', 'orders', 'fills'])
def test_per_account_receipts_and_duplicates(batch, tmp_path, part):
    table = batch[part]
    for key, value in [('ok', 1), ('complete', False), ('total', True), ('total', 3),
                       ('account', 'acct-OTHER'), ('asof', EARLY), ('skipped', None)]:
        batch[part] = {**table, key: value}
        with pytest.raises(ValueError, match=ERROR):
            export(tmp_path, batch).snapshot(NOW)
    batch[part] = table
    table['rows'][0]['account_id'] = 'acct-OTHER'
    with pytest.raises(ValueError, match=ERROR):
        export(tmp_path, batch).snapshot(NOW)
    table['rows'][0]['account_id'] = ACCOUNT
    table['rows'].append(table['rows'][0])
    table['total'] += 1
    with pytest.raises(ValueError, match=ERROR):
        export(tmp_path, batch).snapshot(NOW)


@pytest.mark.parametrize(('status', 'label'), [(5, 'cancelled'), (6, 'unknown'), (0, 'unknown')])
def test_partial_execution_survives_status_changes(batch, tmp_path, status, label):
    batch['orders']['rows'][1]['status'] = status
    expected = batch['client']['snapshot']
    expected['orders'][0]['status'] = label
    assert export(tmp_path, batch).snapshot(NOW) == expected


@pytest.mark.parametrize('change', ['account', 'asof', 'sellable', 'duplicate', 'tax', 'missing', 'stale'])
def test_independent_client_and_freshness(batch, tmp_path, change):
    client = batch['client']['snapshot']
    if change == 'account':
        client['account'] = 'acct-OTHER'
    elif change == 'asof':
        client['asof'] = '2026-12-18T10:30:01+08:00'
    elif change == 'sellable':
        client['positions'][0]['sellable'] = 199
    elif change == 'duplicate':
        client['fills'].append(client['fills'][0])
    elif change == 'tax':
        client['fills'][1].update(tax=0, fee=560)
    elif change == 'missing':
        del batch['client']
    with pytest.raises(ValueError, match=ERROR):
        export(tmp_path, batch).snapshot(NOW + timedelta(seconds=121 if change == 'stale' else 1))


def test_no_float_rounding_duplicate_key_or_private_error_context(batch, tmp_path):
    adapter = export(tmp_path, batch)
    text = adapter.path.read_text('utf-8-sig')
    for invalid in (text.replace('5000.29', '5000.2900000000000000000000001'),
                    text.replace('"ok":', '"ok":false, "ok":'), 'private-value'):
        adapter.path.write_text(invalid, encoding='utf-8')
        with pytest.raises(ValueError, match=ERROR) as exc:
            adapter.snapshot(NOW)
        assert exc.value.__context__ is None
