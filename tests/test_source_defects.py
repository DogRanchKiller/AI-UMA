"""已知上游单行缺陷的放行规则：只放行登记过的行，其余仍整条拒绝。"""
import pandas as pd
import pytest

from ashare import datasource as ds


def frame(code='sz002500', days=('2020-06-16', '2020-06-17'), volume=(100.0, 200.0),
          amount=(1000.0, 0.0)):
    return pd.DataFrame({
        'code': [code] * len(days),
        'open': [6.39] * len(days), 'close': [6.39] * len(days),
        'high': [6.39] * len(days), 'low': [6.39] * len(days),
        'volume': list(volume), 'amount': list(amount), 'adj_factor': [1.0] * len(days),
    }, index=pd.DatetimeIndex([pd.Timestamp(d) for d in days], name='date'))


def test_inconsistent_amount_is_rejected_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(ds, 'KNOWN_DEFECTS', tmp_path / 'missing.csv')
    with pytest.raises(ValueError, match='成交量与成交额不匹配'):
        ds._validate_bars(frame(), False)


def test_registered_row_is_tolerated_and_logged(tmp_path, monkeypatch, caplog):
    table = tmp_path / 'defects.csv'
    table.write_text('code,date,field,reason\nsz002500,2020-06-17,amount,上游返回 0\n',
                     encoding='utf-8')
    monkeypatch.setattr(ds, 'KNOWN_DEFECTS', table)
    with caplog.at_level('WARNING'):
        ds._validate_bars(frame(), False)
    assert any('2020-06-17' in record.message for record in caplog.records)


def test_registration_is_per_code_and_date(tmp_path, monkeypatch):
    table = tmp_path / 'defects.csv'
    table.write_text('code,date,field,reason\nsz002500,2020-06-17,amount,上游返回 0\n',
                     encoding='utf-8')
    monkeypatch.setattr(ds, 'KNOWN_DEFECTS', table)
    with pytest.raises(ValueError, match='成交量与成交额不匹配'):
        ds._validate_bars(frame(code='sz000001'), False)   # 同一天、别的证券，不放行
    with pytest.raises(ValueError, match='成交量与成交额不匹配'):
        ds._validate_bars(frame(days=('2020-06-16', '2020-06-18')), False)  # 别的日期，不放行


def test_other_bar_defects_still_fail(tmp_path, monkeypatch):
    table = tmp_path / 'defects.csv'
    table.write_text('code,date,field,reason\nsz002500,2020-06-17,amount,上游返回 0\n',
                     encoding='utf-8')
    monkeypatch.setattr(ds, 'KNOWN_DEFECTS', table)
    bad = frame(volume=(100.0, 200.0), amount=(1000.0, 2000.0))
    bad.loc[pd.Timestamp('2020-06-16'), 'low'] = 99.0     # 最低价高于收盘，属结构性错误
    with pytest.raises(ValueError, match='OHLC 区间矛盾'):
        ds._validate_bars(bad, False)


def test_defect_file_without_required_columns_is_ignored(tmp_path, monkeypatch):
    table = tmp_path / 'defects.csv'
    table.write_text('code,date\nsz002500,2020-06-17\n', encoding='utf-8')
    monkeypatch.setattr(ds, 'KNOWN_DEFECTS', table)
    with pytest.raises(ValueError, match='成交量与成交额不匹配'):
        ds._validate_bars(frame(), False)
