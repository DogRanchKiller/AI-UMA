import numpy as np
import pandas as pd
import pytest

from ashare import rank_audit as audit


def test_position_adjustment_history_amount_and_flat_prices():
    b = pd.DataFrame(dict(code=['a'] * 250 + ['b'] * 250 + ['c'] * 250,
                          close=[20., 10.] + [6.] * 248 + [10.] * 500,
                          adj=[1., 1.] + [2.] * 248 + [1.] * 500,
                          amount=50_000_000.))
    b.loc[500, 'close'] = 12.
    b.loc[749, 'amount'] = 49_999_999.
    levels = audit.positions(b, np.array([248, 249, 250, 499, 749]))
    assert levels[1] == pytest.approx(.2)
    assert np.isnan(levels[[0, 2, 3, 4]]).all()


def test_selection_identity_and_buffer_boundary():
    score = np.arange(46) / 50
    flags = np.zeros(46, dtype=int)
    held = np.zeros(46, dtype=bool)
    held[44:] = True
    assert audit.select(score, flags, held, '缓冲45', False).tolist() == [44, *range(29)]
    assert audit.select(score, flags, held, '前30', False).tolist() == list(range(30))
    flags[:2] = [1, -1]
    score[3] = np.nan
    assert audit.select(score, flags, held, '低位20%', False).tolist() == [2, *range(4, 11)]
    assert audit.select(score, flags, held, '低位20%', True).tolist() == [1, 2, *range(4, 11)]


def market():
    prices = np.array([[1., 1.], [10., 5.], [12., 5.], [0., 5.], [8., 5.]])
    return audit.Market(['2021-12-31', '2022-01-04', '2022-01-05', '2022-01-06', '2022-01-07'],
                        pd.Index(['a', 'b']), prices, prices.copy(), prices == 0, prices == 0,
                        np.zeros_like(prices, dtype=int), {0: np.array([.1, .2]), 1: np.array([.5, .7])})


def test_next_open_block_cash_delayed_sale_and_fees():
    m = market()
    m.up[1, 1] = True
    m.down[2, 0] = True
    d, _ = audit.simulate(m, '低位20%', False, .01)
    assert d.held.tolist() == [1, 1, 1, 0]
    assert d.blocked_buys.tolist() == [1, 0, 0, 0]
    assert d.pending_sells.tolist() == [0, 1, 1, 0]
    assert d.nav.tolist() == pytest.approx([.995, 1.095, 1.095, .891])
    assert d.cash.iloc[-1] == pytest.approx(.891)


def test_new_st_is_not_bought_and_existing_position_exits_next_open():
    m = market()
    del m.signals[1]
    m.st[1, 1] = 1
    m.st[2:, 0] = 1
    d, _ = audit.simulate(m, '同池等权', True, 0.)
    assert d.held.tolist() == [1, 1, 1, 0]
    assert d.nav.iloc[-1] == pytest.approx(.9)


def test_year_boundary_keeps_overnight_return_and_first_day_drawdown():
    m = market()
    m.dates[1] = '2022-12-30'
    m.dates[2:] = ['2023-01-03', '2023-01-04', '2023-01-05']
    m.close[1, 0] = 15.
    d, _ = audit.simulate(m, '低位20%', False, 0.)
    r = audit.summarize(d.assign(gross=d.nav), m.dates[0]).set_index('period')
    assert r.loc['2022', 'net'] == pytest.approx(.25)
    assert r.loc['2023', 'net'] == pytest.approx(-.12)
    assert r.loc['2023', 'drawdown'] == pytest.approx(-.12)
    assert r.loc['全期', 'net'] == pytest.approx(.10)


def test_delisted_position_is_written_off_once_after_failed_sale():
    m = market()
    m.down[2, 0] = True
    m.retire = {3: [0]}
    d, _ = audit.simulate(m, '低位20%', False, 0.)
    assert d.retired_loss.iloc[2] == pytest.approx(.6 / 1.1)
    assert d.nav.tolist() == pytest.approx([1., 1.1, .5, .5])
    assert d.pending_sells.iloc[-1] == 0
    recovered, _ = audit.simulate(m, '低位20%', False, 0., recovery=1.)
    assert recovered.nav.tolist() == pytest.approx([1., 1.1, 1.1, 1.1])
    assert recovered.retired_loss.sum() == 0
    _, targets = audit.simulate(m, '低位20%', False, 0., survivors=True)
    assert m.codes[0] not in targets.codes.iloc[0].split()
