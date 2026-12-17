import pandas as pd
import pytest

from ashare import finance_bars as history


DAY = '2026-11-16'
NEXT = '2026-11-17'
ROW = dict(date=DAY, code='sz000001', open=10, high=11, low=9, close=10, preclose=10,
           volume=1.15, amount=1150.50, adj=1.1234567890123457)


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(history, '_STORE', tmp_path / 'output')
    root = tmp_path / 'input'
    for day in (DAY, NEXT):
        (root / 'daily' / day).mkdir(parents=True)
    return root


def _save(data, *rows):
    pd.DataFrame(rows).to_csv(data / 'bars.csv.gz', index=False, float_format='%.17g')


def test_independent_revisions_and_raw_precision(data):
    _save(data, ROW, ROW)
    first, gap = history.build(data, DAY, NEXT)
    assert first['rows'] == 1 and gap['status'] == 'missing_bars'
    original = history.read_day(DAY, first['revision'])
    assert set(original) == {'day', 'code', 'open', 'high', 'low', 'close', 'preclose', 'volume_lots',
                             'volume_shares', 'amount_yuan', 'bars_adj', 'price_basis', 'source', 'revision'}
    row = original.iloc[0]
    assert (row.volume_shares, row.volume_lots, row.amount_yuan) == (115, 1.15, 1150.50)
    assert (row.close, row.bars_adj, row.price_basis) == (10, ROW['adj'], 'unadjusted')
    nxt = dict(ROW, date=NEXT, preclose=5, adj=ROW['adj'] * 2)
    _save(data, nxt, ROW)
    same, added = history.build(data, DAY, NEXT)
    assert same['status'] == 'existing' and same['revision'] == first['revision']
    assert added['status'] == 'added' and added['adj_changed'] == 1 and added['preclose_mismatch'] == 0
    _save(data, dict(ROW, amount=1150.51), nxt)
    changed, unchanged = history.build(data, DAY, NEXT)
    assert changed['revision'] != first['revision'] and unchanged['revision'] == added['revision']
    pd.testing.assert_frame_equal(history.read_day(DAY, first['revision']), original)
    assert not list((data / 'daily').rglob('market.csv'))


def test_comparison_preserves_gaps_and_precision_differences(data):
    sample = dict(ROW, amount=804847060, volume=804847)
    _save(data, sample, dict(ROW, code='sh600255'), dict(ROW, code='sh600000'))
    snap = pd.DataFrame([dict(sample, amount=804847063), dict(ROW, code='sh600000', amount=1150.8, close=9),
                         dict(ROW, code='sz000002')]).rename(columns={'date': 'trade_date'})
    snap.to_csv(data / 'daily' / DAY / 'market.csv', index=False)
    result, = history.build(data, DAY, DAY)
    assert result['status'] == 'compared' and result['common'] == 2
    assert result['market_only'] == ['sz000002'] and result['bars_only'] == ['sh600255']
    assert result['differences']['close'] == 1 and result['differences']['amount'] == 2
    assert result['amount_unexplained'] == 1 and result['amount_delta_fen'] == -330
    assert not history._STORE.exists()


@pytest.mark.parametrize('bad', [dict(high=9), dict(volume=1.111), dict(amount=0), dict(adj=None),
                                 dict(code='sz300001'), dict(close=float('inf'))])
def test_reject_invalid_day(data, bad):
    _save(data, dict(ROW, **bad), dict(ROW, date=NEXT))
    invalid, valid = history.build(data, DAY, NEXT)
    assert invalid['status'] == 'rejected' and valid['status'] == 'added'
    assert not (history._STORE / DAY).exists()


def test_conflict_and_wrong_market_day(data):
    _save(data, ROW, dict(ROW, amount=1200), dict(ROW, date=NEXT))
    pd.DataFrame([ROW]).rename(columns={'date': 'trade_date'}).to_csv(
        data / 'daily' / NEXT / 'market.csv', index=False)
    results = history.build(data, DAY, NEXT)
    assert [r['status'] for r in results] == ['rejected', 'rejected']
    assert not history._STORE.exists()
