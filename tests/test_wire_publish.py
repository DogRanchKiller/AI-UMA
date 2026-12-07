import json

import pytest

from ashare import daily, paths
from test_daily import _at, _pool_has, _snap, env, TODAY


def test_upgrade_after_info_lock_rebuilds_summary(env, monkeypatch):
    snap = _snap()
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **k: None)
    _pool_has(monkeypatch, TODAY, snap)
    monkeypatch.setattr(daily, 'take_snapshot', lambda *a: (snap.assign(net_main=float('nan')), '腾讯（无主力资金、无行业）'))
    daily.close(now=_at(TODAY, 15, 40))
    path = paths.day_dir(TODAY) / 'summary.json'
    assert json.loads(path.read_text('utf-8'))['net_main'] is None
    monkeypatch.setattr(daily, 'take_snapshot', lambda *a: (snap, '东财'))
    with daily.INFO.open('rb'), pytest.raises(PermissionError):
        daily.close(now=_at(TODAY, 18))
    assert daily._read_csv(path.with_name('market.csv')).net_main.notna().all()
    daily.close(now=_at(TODAY, 18, 10))
    assert json.loads(path.read_text('utf-8'))['net_main'] is not None
