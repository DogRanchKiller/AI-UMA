"""本机服务的虚构设备、离线后台调用和脱敏回执。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from unittest.mock import Mock, patch

import pytest

pytest.importorskip('cryptography')
from ashare.wealth_push_sender import FakeTransport, NotSent
from ashare.wealth_push_trial import TrialDelivery


START = int(datetime.fromisoformat('2026-12-17T09:30:00+08:00').timestamp())
EVENT = dict(id='private-event-id', kind='风险变化', version=1, at='2026-12-17T09:30',
             until='2026-12-17T09:31', body='private-event-body')


@pytest.fixture
def clock():
    with patch('time.time', return_value=START) as now:
        yield now


def test_only_fake_and_positive_device_numbers(tmp_path):
    folder = tmp_path / 'courier'
    fake = Mock(spec=FakeTransport)
    with pytest.raises(TypeError):
        TrialDelivery(folder, fake)
    fake.assert_not_called()
    assert not folder.exists()
    delivery = TrialDelivery(folder, FakeTransport())
    for invalid in (0, -2, True, 3.0, '1', None):
        with pytest.raises(ValueError):
            delivery.bind(invalid)
        with pytest.raises(ValueError):
            delivery.revoke(invalid)
    assert delivery.devices() == delivery.status() == []


def test_closed_page_due_retry_revoke_and_restart(tmp_path, clock):
    post = FakeTransport(429, 503, 201)
    delivery = TrialDelivery(tmp_path, post)
    delivery.bind(12)
    delivery.bind(2)
    delivery.bind(12)
    assert delivery.devices() == [2, 12]
    delivery.tick([EVENT, EVENT])
    rows = {r['device']: r for r in delivery.status()}
    assert rows[12] == dict(device=12, title='风险变化', status='等待重试',
                            reason='模拟通道限流（429）', retry='2026-12-17 09:30:05')
    assert '503' in rows[2]['reason']
    delivery.revoke(12)
    delivery.revoke(12)
    assert delivery.devices() == [2]
    clock.return_value += 4
    delivery.tick()
    assert len(post.requests) == 2
    clock.return_value += 1
    delivery.tick()
    assert len(post.requests) == 3
    assert post.requests[-1].endpoint == post.requests[1].endpoint
    assert post.requests[-1].headers['TTL'] == '55'
    assert post.requests[-1].headers['Content-Encoding'] == 'aes128gcm'
    assert b'"risk"' not in post.requests[-1].body
    restarted = TrialDelivery(tmp_path, FakeTransport(201))
    assert restarted.devices() == [2]
    rows = {r['device']: r for r in restarted.status()}
    assert rows[12]['status'] == '已停发' and not rows[12]['retry']
    assert rows[2]['status'] == '模拟已受理' and not rows[2]['retry']
    again = FakeTransport(201)
    restarted = TrialDelivery(tmp_path, again)
    restarted.bind(2)
    restarted.tick()
    restarted.tick([dict(EVENT, version=2)])
    assert not again.requests


def test_restart_keeps_deadline_backoff_and_drops_expired(tmp_path, clock):
    delivery = TrialDelivery(tmp_path, FakeTransport(NotSent()))
    delivery.bind(1)
    delivery.tick([EVENT])
    post = FakeTransport(503, 201)
    restarted = TrialDelivery(tmp_path, post)
    assert '未发出' in restarted.status()[0]['reason']
    clock.return_value += 4
    restarted.tick()
    assert not post.requests
    clock.return_value += 1
    restarted.tick([dict(EVENT, until='2026-12-17T10:00')])
    assert post.requests[0].headers['TTL'] == '55'
    assert restarted.status()[0]['retry'] == '2026-12-17 09:30:15'
    clock.return_value = START + 60
    restarted.tick()
    restarted.tick([EVENT])
    TrialDelivery(tmp_path, post).tick([dict(EVENT, until='2026-12-17T10:00')])
    restarted.revoke(1)
    assert len(post.requests) == 1
    row, = restarted.status()
    assert row['status'] == '已过期' and not row['retry']


def test_replacement_disables_retry_even_on_reopen(tmp_path, clock):
    post = FakeTransport(503, 201, 201)
    delivery = TrialDelivery(tmp_path, post)
    delivery.bind(8)
    delivery.tick([EVENT])
    clock.return_value += 5
    replacement = dict(EVENT, kind='计划失效', id='new', replaces=EVENT['id'], at='2026-12-17T09:30:05')
    delivery.tick([replacement, EVENT])
    TrialDelivery(tmp_path, post).tick()
    delivery.revoke(8)
    assert len(post.requests) == 2
    rows = {r['title']: r for r in delivery.status()}
    assert rows['计划失效']['status'] == '模拟已受理'
    assert '替代' in rows['风险变化']['reason'] and not rows['风险变化']['retry']


def test_unknown_gone_and_redaction(tmp_path, clock):
    post = FakeTransport(TimeoutError('private-diagnostic'), 504, 410)
    delivery = TrialDelivery(tmp_path, post)
    for number in (1, 2, 3):
        delivery.bind(number)
    delivery.tick([EVENT])
    clock.return_value += 20
    restarted = TrialDelivery(tmp_path, post)
    restarted.tick()
    restarted.tick([EVENT])
    assert restarted.devices() == [1, 2]
    assert len(post.requests) == 3
    rows = {r['device']: r for r in restarted.status()}
    assert rows[1]['status'] == rows[2]['status'] == '结果未知'
    assert '504' in rows[2]['reason'] and '410' in rows[3]['reason']
    assert all(not r['retry'] for r in rows.values())
    raw = (tmp_path / 'claims.sqlite').read_bytes() + str(rows).encode()
    for private in [EVENT['body'], EVENT['id'], 'private-diagnostic', 'push.apple.com', 'Authorization']:
        assert private.encode() not in raw


def test_concurrent_calls_share_one_subscription_and_attempt(tmp_path, clock):
    post = FakeTransport(201, 201)
    delivery = TrialDelivery(tmp_path, post)
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(delivery.bind, [3] * 6))
        list(pool.map(delivery.tick, [[EVENT]] * 6))
        assert all(rows == delivery.status() for rows in pool.map(lambda _: delivery.status(), range(6)))
        list(pool.map(delivery.revoke, [3] * 6))
    delivery.tick([dict(EVENT, id='other')])
    assert not delivery.devices()
    assert len(post.requests) == 1
