from datetime import date

import pytest

from ashare import sources
from test_sources import ROW


def test_duplicate_after_normalizing_code(monkeypatch):
    rows = [ROW, {**ROW, 'c': int(ROW['c']), 'm': str(ROW['m'])}]
    monkeypatch.setattr(sources, 'POOL_WAIT', 0)
    monkeypatch.setattr(sources, 'get_json', lambda *args: {'rc': 0, 'data': {'qdate': 20261204, 'tc': 2, 'pool': rows}})
    with pytest.raises(sources.PoolError):
        sources.pool('zt', date(2026, 12, 4))


def test_numeric_strings_preserve_price_and_board_count(monkeypatch):
    row = {**ROW, 'p': '11000', 'lbc': '2'}
    monkeypatch.setattr(sources, 'get_json', lambda *args: {'rc': 0, 'data': {'qdate': 20261204, 'tc': 1, 'pool': [row]}})
    _, frame = sources.pool('zt', date(2026, 12, 4))
    assert (frame.close.item(), frame.boards.item()) == (11., 2)
