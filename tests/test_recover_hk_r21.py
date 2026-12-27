import json

import pytest

from deploy import recover_hk
from test_forward_daily import book, daily, market


def test_restore_checks_later_seals_even_while_paused(book, tmp_path):
    source = market(tmp_path/'delta', ['2026-12-21'])
    assert daily.main(['--source', str(source)]) == 0
    path = daily.FORWARD/'2026-12-21.json'
    raw = path.read_bytes()
    assert recover_hk.check_r21('2026-12-26')['r21_through'] == '2026-12-21'
    assert path.read_bytes() == raw
    row = json.loads(raw)
    row['observed'] = 99
    path.write_text(json.dumps(row))
    with pytest.raises(ValueError, match='封存链'):
        recover_hk.check_r21('2026-12-26')
