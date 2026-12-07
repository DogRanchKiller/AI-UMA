from datetime import date

import pytest

from ashare import themes


def test_incomplete_first_page_of_enormous_total_stops(monkeypatch):
    pages = []
    def get(endpoint, params):
        pages.append(params['page'])
        if len(pages) > 3:
            pytest.fail(f'短页后仍翻页 {pages}')
        return {'date':'20261204','page':{'total':'90000000'}, 'info':[]}
    monkeypatch.setattr(themes, '_get', get)
    monkeypatch.setattr(themes.time,'sleep',lambda _:None)
    with pytest.raises(themes.ThemeError):
        themes.fetch(date(2026,12,4))
    assert pages == [1]
