from datetime import date, datetime

from ashare import daily, paths, sources
from test_daily import TODAY, HIST, _snap, _pool_has, env


def test_lagging_calendar_backfill_preserves_latest(env, monkeypatch):
    previous = date.fromisoformat(HIST[-1])
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
    monkeypatch.setattr(daily, '_request_refresh', lambda: None)
    for day in (previous, TODAY):
        snap = _snap(day)
        _pool_has(monkeypatch, day, snap)
        monkeypatch.setattr(daily, 'take_snapshot', lambda *a: (snap, '东财'))
        daily.close(now=datetime.combine(day,datetime.min.time()).replace(hour=15,minute=40))
    latest = paths.REPORTS/'最新.md'
    before = latest.read_text(encoding='utf8')
    assert '3月2日' in before.splitlines()[0]
    monkeypatch.setattr(sources, 'trade_days', lambda a,b: sources.TradeDays([previous],previous))
    daily.backfill(1)
    assert latest.read_text(encoding='utf8').splitlines()[0] == before.splitlines()[0]
