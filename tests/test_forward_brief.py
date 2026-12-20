from datetime import date
import json

import pytest

from ashare.duel import _digest
from ashare.forward_brief import render


def test_preopen_uses_sealed_public_fields_only(tmp_path):
    root = tmp_path/'research'/'evo-r21'
    (root/'forward').mkdir(parents=True)
    (root/'lock.json').write_text('{}')
    path = root/'forward'/'2026-12-18.json'
    day = date(2026, 12, 21)
    row = dict(day=path.stem, next_day=str(day), at='2026-12-18T19:00:00+08:00', timely=True,
               previous=_digest({}), breadth=.3522, breadth5=.4074, eligible=3052,
               accounts={'private': 999999}, candidates=[dict(key='E1', keep=False, accepted=[],
                                                           peer_missing=True, reason='private')])
    path.write_text(json.dumps(dict(row, digest=_digest(row))))
    with pytest.raises(ValueError, match='对应交易日'):
        render(tmp_path, date(2026, 12, 22))
    text = str(render(tmp_path, day))
    assert '40.74%' in text and '趋势候选未通过' in text and '缺测' in text
    assert 'private' not in text and '999999' not in text
    path.write_text(json.dumps(dict(row, eligible=99, digest=_digest(row))))
    with pytest.raises(ValueError, match='封存不符'):
        render(tmp_path, day)
