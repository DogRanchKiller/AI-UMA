"""面板级量/额一致性校验：只放行登记过的上游单行缺陷。"""
from __future__ import annotations

import pandas as pd
import pytest

from ashare import datasource as ds
from ashare import factors as fc

DAY = pd.Timestamp('2020-06-17')
CODE = 'sz002500'


def matrices(volume, amount):
    index = pd.DatetimeIndex([DAY])
    out = {field: pd.DataFrame([[value]], index=index, columns=[CODE])
           for field, value in (('open', 6.39), ('high', 6.39), ('low', 6.39), ('close', 6.39),
                                ('adj_factor', 1.105744))}
    out['volume'] = pd.DataFrame([[volume]], index=index, columns=[CODE])
    out['amount'] = pd.DataFrame([[amount]], index=index, columns=[CODE])
    return out


@pytest.fixture
def registry(tmp_path, monkeypatch):
    path = tmp_path / 'known_source_defects.csv'
    monkeypatch.setattr(ds, 'KNOWN_DEFECTS', path)
    monkeypatch.setattr(ds, '_DEFECT_CACHE', {})
    return path


def test_consistent_row_passes(registry):
    fc._validate_matrices(matrices(volume=389453.09, amount=2510123.0))


def test_zero_on_both_sides_passes(registry):
    fc._validate_matrices(matrices(volume=0, amount=0))


def test_unregistered_mismatch_is_rejected(registry):
    with pytest.raises(ValueError, match='amount 与 volume 零值不一致'):
        fc._validate_matrices(matrices(volume=389453.09, amount=0))


def test_registered_defect_is_tolerated(registry):
    registry.write_text(
        'code,date,field,reason\n'
        f'{CODE},2020-06-17,amount,BaoStock 该日 volume 非零但 amount 返回 0\n',
        encoding='utf-8',
    )
    fc._validate_matrices(matrices(volume=389453.09, amount=0))


def test_registration_for_another_field_does_not_apply(registry):
    registry.write_text('code,date,field,reason\nsz002500,2020-06-17,adj_factor,无关登记\n',
                        encoding='utf-8')
    with pytest.raises(ValueError, match='零值不一致'):
        fc._validate_matrices(matrices(volume=389453.09, amount=0))


def test_registration_for_another_day_does_not_apply(registry):
    registry.write_text('code,date,field,reason\nsz002500,2020-06-18,amount,别的日期\n',
                        encoding='utf-8')
    with pytest.raises(ValueError, match='零值不一致'):
        fc._validate_matrices(matrices(volume=389453.09, amount=0))
