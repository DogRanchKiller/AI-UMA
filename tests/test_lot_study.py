import pandas as pd
import pytest

from ashare import lot_study as lots
from ashare.lot_study import Quote


DAYS = ['2024-03-29', '2024-04-01', '2024-04-02', '2024-04-03', '2024-04-08']


def test_round_lot_sized_at_signal_cash_and_minimum_commission():
    quotes = {DAYS[0]: {'a': Quote(10., 10., 10.), 'b': Quote(101., 101., 101.)},
              DAYS[1]: {'a': Quote(9.5, 10., 10.), 'b': Quote(99., 100., 101.)}}
    daily, ledger = lots.replay(DAYS[:2], quotes, {}, {DAYS[0]: ['a', 'b']})
    assert daily.too_small.tolist() == [1]
    assert daily.held.tolist() == [1]
    assert ledger.loc[ledger.event == '买', 'shares'].tolist() == [1000]
    assert daily.fees.iloc[0] == pytest.approx(9.85)
    assert daily.cash.iloc[0] == pytest.approx(10490.15)
    assert daily.equity.iloc[0] == pytest.approx(20490.15)


def test_stress_resizes_and_no_negative_cash():
    quotes = {d: {'a': Quote(99.90, 99.90, 99.90)} for d in DAYS[:2]}
    daily, t = lots.replay(DAYS[:2], quotes, {}, {DAYS[0]: ['a']}, stress=2)
    assert t.shares.tolist() == [100]
    assert daily.short.iloc[0] == 1
    assert daily.cash.iloc[0] > 0
    assert lots.replay(DAYS[:2], quotes, {}, {DAYS[0]: ['a']})[1].shares.tolist() == [200]
    assert lots.charges('2022-04-28', 10000, True, False, 1) == (5., .2, 10., 5.)
    assert lots.charges('2023-08-28', 10000, True, False, 1) == (5., .1, 5., 5.)


def test_limit_st_stale_pending_and_write_off():
    quotes = {d: {c: Quote(10, 10, 10) for c in 'abc'} for d in DAYS}
    quotes[DAYS[1]].update(b=Quote(11, 11, 10), c=Quote(10, 10, 10, 1))
    quotes[DAYS[2]]['a'] = Quote(9., 9., 10., 1)
    quotes[DAYS[3]].pop('a')
    quotes[DAYS[4]].pop('a')
    daily, _ = lots.replay(DAYS, quotes, {DAYS[-1]: ['a']}, {DAYS[0]: list('abc')})
    assert daily.blocked_buys.tolist() == [2, 0, 0, 0]
    assert daily.held.tolist() == [1, 1, 1, 0]
    assert daily.pending_sells.tolist() == [0, 0, 1, 0]
    assert daily.stale.tolist() == [0, 0, 1, 0]
    assert daily.retired_loss.tolist() == [0, 0, 0, 5400]


def test_delayed_sale_after_down_limit_and_stock_distribution():
    quotes = {d: {c: Quote(10, 10, 10) for c in 'ab'} for d in DAYS}
    quotes[DAYS[2]]['a'] = Quote(8.1, 8.1, 9.)
    quotes[DAYS[3]]['a'] = Quote(8., 8., 8.1)
    daily, ledger = lots.replay(DAYS, quotes, {}, {DAYS[0]: ['a'], DAYS[1]: ['b']})
    assert daily.dividend.tolist() == [0, 1900, 0, 0]
    assert daily.pending_sells.tolist() == [0, 1, 0, 0]
    assert daily.sells.tolist() == [0, 0, 15200, 0]
    assert daily.buys.tolist() == [19000, 0, 0, 0]
    assert ledger.loc[ledger.event == '卖', 'shares'].tolist() == [0, 1900]


def test_fund_payout_goes_to_record_date_holder_once():
    quotes = {d: {'a': Quote(10, 10, 10)} for d in DAYS}
    quotes[DAYS[2]]['a'] = Quote(9., 9., 9., dividend=1., pay=DAYS[4])
    daily, _ = lots.replay(DAYS, quotes, {}, {DAYS[0]: ['a']}, etf=True)
    assert daily.due.tolist() == [0, 1900, 1900, 0]
    assert daily.dividend.tolist() == [0, 0, 0, 1900]
    assert daily.equity.iloc[1] == daily.equity.iloc[0]
    assert daily.cash.iloc[3] == daily.cash.iloc[0] + 1900


def test_sector_selection_preserves_original_rank_and_ignores_later_snapshot(tmp_path, monkeypatch):
    codes = [f'sh60{i:04d}' for i in range(30)]
    pd.DataFrame([dict(scope='已核非ST', method='低波30', signal=DAYS[0], trade=DAYS[1],
                       codes=' '.join(codes))]).to_csv(tmp_path / 'plans.csv', index=False)
    root = tmp_path / 'research/model-lab/sources/csrc'
    root.mkdir(parents=True)
    table = pd.DataFrame(dict(code=codes, industry=['66', '66', '01', '02', '03', '04'] + ['05']*24))
    table.to_csv(root / '2024-01-01.csv', index=False)
    table.assign(industry='66').to_csv(root / '2024-03-29.csv', index=False)
    monkeypatch.setattr(lots, 'ROOT', tmp_path)
    monkeypatch.setattr(lots.paths, 'DATA', tmp_path)
    schedules, _, _ = lots.plans()
    assert schedules['低波分行业5'][DAYS[0]] == [codes[0], *codes[2:6]]
    assert schedules['低波前5'][DAYS[0]] == codes[:5]
