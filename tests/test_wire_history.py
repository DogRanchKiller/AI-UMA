from datetime import date

import pandas as pd
import pytest

from ashare import bars, sources


@pytest.mark.parametrize('reply', [{'rc': 102, 'data': None}, {'rc': 0, 'data': {}},
                                   {'rc': 0, 'data': {'klines': ['2026-11-30,10,10,10,10,1,1000,0']}},
                                   {'rc': 0, 'data': {'code': '600002', 'klines': []}},
                                   *[{'rc': 0, 'data': {'klines': ['2026-12-04,'+row]}} for row in (
                                       '--,10,10,10,1,1000,0', '10,10,9,9,1,1000,0',
                                       '10,10,11,11,1,1000,0', '10,10,inf,9,1,1000,0',
                                       '10,10,10,10,1,1000,10')]])
def test_bad_kline_goes_to_baostock(monkeypatch, reply):
    day, code = date(2026, 12, 4), 'sh600001'
    monkeypatch.setattr(sources, 'get_json', lambda *a: reply)
    def fallback(codes, beg, end, log, *, deadline, completed):
        assert codes == [code]
        completed.update(codes)
        return pd.DataFrame({'code': codes, 'date': [day]})
    monkeypatch.setattr(bars, '_baostock_days', fallback)
    done = set()
    got = bars.fetch_days([code], day, day, completed=done)
    assert got.date.tolist() == [day] and done == {code}
