from datetime import date, timedelta

import pytest

from ashare import exchange_calendar as calendar


def test_2026_weekday_closures_match_exchange_notices():
    days = [date(2026, 1, 1) + timedelta(days=i) for i in range(365)]
    closed = [d.strftime('%m-%d') for d in days if d.weekday() < 5 and calendar.is_session(d) is False]
    assert closed == [
        '01-01', '01-02', '02-16', '02-17', '02-18', '02-19', '02-20', '02-23',
        '04-06', '05-01', '05-04', '05-05', '06-19', '09-25',
        '10-01', '10-02', '10-05', '10-06', '10-07',
    ]
    assert sum(calendar.is_session(d) is True for d in days) == 242


def test_2027_closures_and_reopenings():
    assert calendar.next_session(date(2026, 12, 31)) == date(2027, 1, 4)
    assert calendar.coverage_warning(date(2026, 12, 24)) == ''
    assert calendar.next_session(date(2027, 2, 4)) == date(2027, 2, 15)
    sessions = set(calendar.confirmed_sessions(date(2027, 1, 1), date(2027, 12, 31)))
    assert len(sessions) == 243
    for day in ('01-31','02-14','05-08','09-26','10-09'):
        assert date.fromisoformat('2027-'+day) not in sessions
    for end, reopen in [('04-02','04-06'),('04-30','05-06'),('06-08','06-10'),('09-14','09-16'),('09-30','10-08')]:
        assert calendar.next_session(date.fromisoformat('2027-'+end)) == date.fromisoformat('2027-'+reopen)


def test_known_new_year_skips_holiday_and_makeup_sunday():
    assert calendar.coverage_warning(date(2025, 12, 31)) == ''
    assert calendar.next_session(date(2025, 12, 31)) == date(2026, 1, 5)


def test_last_covered_december_warns_without_blocking_sessions(monkeypatch):
    monkeypatch.setattr(calendar, 'HOLIDAYS', {2026: calendar.HOLIDAYS[2026]})
    assert calendar.coverage_warning(date(2026, 11, 30)) == ''
    warning = calendar.coverage_warning(date(2026, 12, 1))
    assert '2026-12-31' in warning and '2027 年休市公告' in warning
    assert calendar.next_session(date(2026, 12, 30)) == date(2026, 12, 31)
    with pytest.warns(RuntimeWarning, match='未覆盖 2027 年.*2026-12-31'):
        assert calendar.next_session(date(2026, 12, 31)) is None
    with pytest.warns(RuntimeWarning, match='工作日是否开市待核'):
        assert calendar.is_session(date(2027, 1, 4)) is None
    assert calendar.is_session(date(2027, 1, 2)) is False


def test_lower_boundary_does_not_skip_an_unknown_weekday(monkeypatch):
    monkeypatch.setattr(calendar, 'HOLIDAYS', {2026: calendar.HOLIDAYS[2026]})
    assert '未覆盖 2025 年' in calendar.coverage_warning(date(2025, 12, 30))
    assert calendar.next_session(date(2025, 12, 30)) is None
    assert calendar.next_session(date(2025, 12, 31)) == date(2026, 1, 5)
