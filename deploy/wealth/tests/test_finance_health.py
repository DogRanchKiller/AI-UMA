import json
from dataclasses import replace
from datetime import datetime

import pytest

from ashare.finance_health import Field, Sample, ready, reconcile, record, select_field


NOW = int(datetime.fromisoformat('2026-12-17T00:48:00+08:00').timestamp())
CLOSE = Field('sh600000', '2026-12-16', 'daily', 'close', '元', '不复权', '日线')
QUOTES = ('qq/quote', 'tdx/g4day')
FLOW = replace(CLOSE, field='net_main', basis='当日累计主力净额')


def test_endpoint_backoff_replay_and_recovery():
    ep = 'push2/api/qt/ulist.np/get'
    other = 'push2/api/qt/stock/fflow/kline/get'
    health = record({}, ep, 'ok', now=NOW)
    now = NOW + 1
    for i, wait in enumerate((120, 240, 480, 960, 1800, 1800)):
        previous = health
        health = record(previous, ep, 'timeout', now=now)
        assert previous[ep]['failures'] == i
        assert health[ep]['last_ok'] == NOW
        assert ready(health, other, now=now)
        health = json.loads(json.dumps(health, allow_nan=False))
        now += wait
        assert not ready(health, ep, now=now - 1)
        assert ready(health, ep, now=now)
    health = record(health, ep, 'ok', now=now)
    assert health[ep]['failures'] == 0 and health[ep]['last_ok'] == now
    assert record(health, ep, 'rate_limited', now=now + 1)[ep]['retry_at'] == now + 121
    with pytest.raises(ValueError):
        record(health, ep, 'error', now=NOW)


def test_denied_needs_verified_recovery():
    health = record({}, 'tf/minute', 'denied', now=NOW)
    assert not ready(health, 'tf/minute', now=NOW + 86400)
    assert ready(health, 'tf/day', now=NOW)
    health = record(health, 'tf/minute', 'timeout', now=NOW + 1)
    assert not ready(health, 'tf/minute', now=NOW + 86400)
    assert ready(record(health, 'tf/minute', 'ok', now=NOW + 2), 'tf/minute', now=NOW + 2)


@pytest.mark.parametrize('status', ['no_data', 'suspended'])
def test_confirmed_absence_is_neither_failure_nor_zero(status):
    health = record({}, QUOTES[0], status, now=NOW)
    assert ready(health, QUOTES[0], now=NOW)
    decision = select_field(CLOSE, QUOTES, [Sample(CLOSE, QUOTES[0], NOW, 0, status)], as_of=NOW)
    assert decision['status'] == status and decision['value'] is None
    assert reconcile({}, [decision]) == {}


@pytest.mark.parametrize('value', [None, float('nan'), float('inf'), False, '', '—'])
def test_field_fallback_only_for_valid_numeric_data(value):
    original = Sample(CLOSE, QUOTES[0], NOW - 2, value)
    alternate = Sample(CLOSE, QUOTES[1], NOW - 1, 10.4)
    result = select_field(CLOSE, QUOTES, [alternate, original], as_of=NOW)
    assert (result['source'], result['value'], result['available_at']) == (QUOTES[1], 10.4, NOW - 1)
    assert result['issues'] == {QUOTES[0]: ['missing']}
    json.dumps(result, allow_nan=False)
    agreed = select_field(CLOSE, QUOTES, [alternate, replace(original, value=10.4)], as_of=NOW)
    assert agreed['source'] == QUOTES[0]


@pytest.mark.parametrize('change, status', [
    ({'code': 'sz000001'}, 'missing'), ({'field': 'open'}, 'missing'),
    ({'day': '2026-12-15'}, 'stale'), ({'time': '11:30:00'}, 'stale'),
    ({'unit': '分'}, 'incompatible'), ({'adjustment': '前复权'}, 'incompatible'),
    ({'basis': '盘后固定价'}, 'incompatible'),
])
def test_incompatible_candidates_cannot_fill(change, status):
    sample = Sample(replace(CLOSE, **change), QUOTES[1], NOW, 10.4)
    result = select_field(CLOSE, QUOTES, [sample], as_of=NOW)
    assert result['status'] == status and result['value'] is None


def test_conflict_including_duplicate_source_and_suspension():
    price = Sample(CLOSE, QUOTES[0], NOW, 10.4)
    for second in (replace(price, value=10.3), Sample(CLOSE, QUOTES[1], NOW, 10.3),
                   Sample(CLOSE, QUOTES[1], NOW, status='suspended')):
        result = select_field(CLOSE, QUOTES, [price, second], as_of=NOW)
        assert result == select_field(CLOSE, QUOTES, [second, price], as_of=NOW)
        assert result['status'] == 'conflict' and result['value'] is None
        assert len(reconcile({}, [result])) == 1


def test_flow_requires_one_source_even_when_the_numbers_look_valid():
    # 12 月 16 日浦发收盘：新浪存档与腾讯历史资金方向相反，单位均为元。
    qq = Sample(FLOW, 'qq/flow', NOW, -5451914)
    sina = Sample(FLOW, 'sina/flow', NOW, 41683949.82)
    with pytest.raises(ValueError):
        select_field(FLOW, [qq.source, sina.source], [qq, sina], as_of=NOW)
    missing = select_field(FLOW, [sina.source], [qq], as_of=NOW)
    assert missing['value'] is None and missing['status'] == 'missing'
    pending = reconcile({}, [missing])
    other = select_field(FLOW, [qq.source], [qq, sina], as_of=NOW)
    assert other['value'] == -5451914 and reconcile(pending, [other]) == pending
    zero = select_field(FLOW, [sina.source], [replace(sina, value=0), qq], as_of=NOW)
    assert zero['value'] == 0 and reconcile(pending, [zero]) == {}


def test_absent_visibility_does_not_poison_other_fields_or_imply_zero():
    unknown = Sample(FLOW, 'sina/flow', None, 0)
    result = select_field(FLOW, [unknown.source], [unknown], as_of=NOW)
    assert result['status'] == 'missing_available_at' and result['value'] is None
    good = Sample(CLOSE, QUOTES[1], NOW, 10.4)
    price = select_field(CLOSE, QUOTES, [replace(good, source=QUOTES[0], available_at=None, value=10), good], as_of=NOW)
    assert price['value'] == 10.4 and price['source'] == QUOTES[1]
    pending = reconcile({}, [result, price])
    assert len(pending) == 1
    fixed = select_field(FLOW, [unknown.source], [replace(unknown, available_at=NOW + 1)], as_of=NOW + 1)
    assert fixed['value'] == 0 and not reconcile(pending, [fixed])


def test_replay_deduplicates_and_only_verified_field_recovery_clears():
    missing = select_field(CLOSE, QUOTES, [], as_of=NOW)
    pending = reconcile({}, [missing, missing])
    recovered = Sample(CLOSE, QUOTES[1], NOW + 5, 10.4)
    for status in ('denied', 'no_data', 'suspended'):
        row = Sample(CLOSE, QUOTES[0], NOW + 1, status=status)
        pending = reconcile(pending, [select_field(CLOSE, QUOTES, [row], as_of=NOW + 1)])
        assert len(pending) == 1 and next(iter(pending.values()))['status'] == status
    early = select_field(CLOSE, QUOTES[::-1], [recovered], as_of=NOW + 4)
    assert early['status'] == 'stale' and early['value'] is None
    pending = json.loads(json.dumps(reconcile(pending, [early]), allow_nan=False))
    assert len(pending) == 1 and next(iter(pending.values()))['first_seen'] == NOW
    verified = select_field(CLOSE, QUOTES, [recovered], as_of=NOW + 5)
    assert reconcile(pending, [verified]) == {}
    assert len(pending) == 1
