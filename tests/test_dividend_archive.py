import pandas as pd
import pytest

from ashare.dividend_archive import cash_events, read_gbbq


def test_tax_before_per_share_and_ex_date():
    rows = pd.DataFrame([
        (1, '600519', 20240619, 1, 308.76),
        (1, '600519', 20241220, 1, 238.82),
        (1, '600519', 20261218, 1, 256),
        (0, '000001', 20261211, 1, 2.49),
        (0, '000001', 20181228, 1, 1.2),
        (0, '000001', 20241101, 5, 500000),
        (0, '000002', 20240517, 1, 0),
        (1, '510880', 20240123, 1, 1.31),
    ], columns=['market', 'symbol', 'day', 'category', 'cash10'])
    rows.cash10 = rows.cash10.astype('float32')
    listed = pd.DataFrame({'code': ['sh600519', 'sz000001', 'sz000002', 'sh510880'],
                           'ipoDate': '2005-01-01', 'outDate': ''})
    assert cash_events(rows, listed).values.tolist() == [
        ['sh600519', '2024-06-19', pytest.approx(30.876)],
        ['sh600519', '2024-12-20', pytest.approx(23.882)],
        ['sz000001', '2026-12-11', pytest.approx(0.249)],
    ]


def test_listing_intervals_and_duplicate_keys():
    rows = pd.DataFrame([
        (2, '920000', 20210608, 1, 1),
        (2, '920001', 20220608, 1, 1),
        (2, '920001', 20230608, 1, 1),
        (1, '600087', 20260527, 1, 0.27),
        (1, '600001', 20260527, 1, 1),
    ], columns=['market', 'symbol', 'day', 'category', 'cash10'])
    listed = pd.DataFrame([
        ('bj920000', '2020-12-23', ''), ('bj920001', '2022-12-27', ''),
        ('sh600087', '1997-06-12', '2014-06-05'),
    ], columns=['code', 'ipoDate', 'outDate'])
    assert cash_events(rows, listed).values.tolist() == [['bj920001', '2023-06-08', 0.1]]
    with pytest.raises(ValueError, match='重复键'):
        cash_events(pd.concat([rows, rows]), listed)


def test_truncated_archive():
    with pytest.raises(ValueError, match='行数'):
        read_gbbq(b'\x01\x00\x00\x00' + bytes(28), bytes(4176))
