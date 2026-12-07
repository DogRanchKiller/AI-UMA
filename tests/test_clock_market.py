from datetime import date, datetime

import pandas as pd
import pytest

from ashare import daily, paths, sources
from test_daily import _snap, env


def test_current_qq_beats_complete_previous_em(env, monkeypatch):
    fri, mon = date(2026, 12, 4), date(2026, 12, 7)
    monkeypatch.setattr(sources, 'snapshot', lambda: _snap(fri))
    monkeypatch.setattr(sources, 'snapshot_qq', lambda codes: _snap(mon).assign(net_main=float('nan')))
    frame, _ = daily.take_snapshot(mon)
    assert daily._data_day(frame) == mon


@pytest.mark.parametrize('warm', [False, True])
def test_backfill_without_calendar(env, monkeypatch, warm):
    monkeypatch.setattr(sources, 'trade_days', lambda *a: sources.TradeDays([], None))
    monkeypatch.setattr(daily, 'take_snapshot', lambda *a: pytest.fail('日历不可用仍然取数'))
    if warm:
        monkeypatch.setattr(daily, 'load_info', lambda: _snap())
    with pytest.raises((daily.Skip, ValueError), match='日历'):
        daily.backfill()
