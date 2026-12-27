import math
from dataclasses import replace

import pytest

from ashare import evo_governance, evo_risk_study as study


def test_high_drawdown_signal_keeps_research_value_only():
    stats = dict(n=61, unresolved=[], net=40, stress=20, trimmed=10, drawdown=30, base=10, market=15)
    assert study.research_result(stats, 60) == '可研究仓位适配'
    assert evo_governance._failure(stats, 60, evo_governance.criteria()) == '回撤超限'
    assert study.research_result(dict(stats, unresolved=['缺价']), 60) == '有未结算'


def test_risk_steps_and_unavailable_volatility():
    assert study.budgets('分级', 19400, 20000, .2, 1)[1] == pytest.approx(194)
    assert study.budgets('分级', 19000, 20000, .2, 1)[1] == pytest.approx(142.5)
    assert study.budgets('综合', 19000, 20000, .2, 4) == (1000, 118.75)
    assert study.budgets('综合', 20000, 20000, math.nan, 2)[0] == 0


def test_order_size_before_open_and_minimum_commission():
    day = '2026-01-06'
    leg = study.Leg('a', 10, 100000, 9., (1., 1.), (1., 1.), '')
    assert study.costs(1000, .003, day) == 12.5
    assert study.size(leg, 10000, 82, .003, day) == 0
    assert study.size(replace(leg, buy=8.), 10000, 82.5, .003, day) == 100
    assert study.size(leg, 10000, 82.5, .003, day) == 100


def test_pause_is_locked_but_delayed_exit_keeps_losing():
    days = [f'2026-01-{i:02d}' for i in range(1, 9)]
    legs = tuple(study.Leg(str(i), 11, 100000, 10., (.9, .81, .75), (.9, .81, .75), '顺延') for i in range(4))
    first = study.Batch(0, legs, .2)
    batches = [first, replace(first, day=4)]
    daily = []
    row = study.replay(days, batches, 0, 8, '原暂停', .003, {}, daily=daily)
    assert row['active'] == 1 and row['pause'] == days[2]
    # 每只三手，合计 12000 元，往返费共 70 元。
    assert row['extra_loss'] == pytest.approx(720.)
    assert daily[2]['held'] == pytest.approx(9720.)
    assert daily[3]['held'] == 0 and daily[3]['cash'] == pytest.approx(16930.)
    assert study.replay(days, batches, 0, 8, '原始信号', .003, {})['active'] == 2
    partial = study.replay(days, batches[:1], 0, 3, '原暂停', .003, {})
    assert partial['open_end'] == 4 and partial['equity'] == pytest.approx(17650.)


def test_identical_calendar_and_gap_stops_before_missing_quote():
    days = [f'2026-01-{i:02d}' for i in range(1, 9)]
    leg = study.Leg('a', 51, 100000, 50., (1., 1.), (.96, .95), '收盘卖')
    batch = study.Batch(0, (leg,), .2)
    gap = study.Batch(3, (replace(leg, path=None, buy=math.nan),), .2)
    schedule = study.schedule([batch, replace(batch, day=2), gap, replace(batch, day=5)], 0, 8)
    assert schedule == [batch, gap]
    row = study.replay(days, schedule, 0, 8, '原暂停', .003, {})
    assert row['skipped'] == 1 and row['missing'] == days[3]
