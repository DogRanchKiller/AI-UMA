"""真实调用虚构 inbox，使用临时订阅、假时钟和离线传输。"""
import base64
from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from unittest.mock import Mock, patch

import pytest

pytest.importorskip('cryptography')
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from ashare import wealth_trial
from ashare.wealth_push import Subscriptions
from ashare.wealth_push_sender import FakeTransport, Sender
from ashare.wealth_push_trial import deliver_trial


START = int(datetime.fromisoformat('2026-12-17T10:13:00+08:00').timestamp())
ALERT = dict(id='fictional-private-id', kind='计划失效', version=6, at='2026-12-17T10:13',
             until='2026-12-17T10:14', body='fictional-private-body')


def sender(folder):
    return Sender(folder/'claims.sqlite', ec.generate_private_key(ec.SECP256R1()), 'mailto:trial@example.invalid')


@pytest.fixture
def devices(tmp_path):
    registry = Subscriptions(tmp_path/'devices.sqlite')
    public = ec.generate_private_key(ec.SECP256R1()).public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    registry.apply(dict(op='subscribe', subscription=dict(endpoint='https://web.push.apple.com/fictional-one',
                        keys=dict(p256dh=base64.urlsafe_b64encode(public).decode().rstrip('='),
                                  auth=base64.urlsafe_b64encode(bytes(16)).decode().rstrip('=')))))
    return registry


def test_trial_requires_fake_before_reading_or_saving(tmp_path, devices):
    fake = Mock(spec=FakeTransport)
    for kw in [{}, dict(transport=None), dict(transport=fake)]:
        with pytest.raises(TypeError):
            deliver_trial(sender(tmp_path), devices, events=[ALERT], **kw)
    fake.assert_not_called()
    assert deliver_trial(sender(tmp_path), devices, transport=FakeTransport()) == {}


def test_inbox_replay_backoff_deadline_and_privacy(tmp_path, devices):
    events = [dict(ALERT, kind='例行', at='2026-12-17T08:30'), dict(ALERT, kind='普通波动'),
              dict(ALERT, kind='主线变化', ready=False), ALERT, ALERT,
              dict(ALERT, kind='持续故障', at='2026-12-17T10:15', until='2026-12-17T10:30')]
    post = FakeTransport(429, 503, 201)
    with patch('time.time', return_value=START) as clock:
        with patch.object(wealth_trial, 'inbox', wraps=wealth_trial.inbox) as source:
            initial = deliver_trial(sender(tmp_path), devices, events=events, transport=post)
            source.assert_called_once()
        key, = initial
        assert initial[key] == ['retry']
        assert post.requests[0].headers['TTL'] == '60'
        clock.return_value += 4
        changed = dict(ALERT, version=7, until='2026-12-17T11:30')
        assert deliver_trial(sender(tmp_path), devices, events=[changed], transport=post) == initial
        assert len(post.requests) == 1
        for offset, calls, status in [(5,2,'retry'), (14,2,'retry'), (15,3,'accepted'), (59,3,'accepted')]:
            clock.return_value = START + offset
            assert deliver_trial(sender(tmp_path), devices, transport=post) == {key:[status]}
            assert len(post.requests) == calls
        assert post.requests[-1].headers['TTL'] == '45'
        clock.return_value = START + 60
        assert deliver_trial(sender(tmp_path), devices, transport=post) == {}
    raw = (tmp_path/'claims.sqlite').read_bytes()
    for text in [ALERT['id'], ALERT['body'], 'push.apple.com', 'Authorization']:
        assert text.encode() not in raw


def test_withdrawal_replaces_pending_and_expiration_stops_retries(tmp_path, devices):
    post = FakeTransport(503, 429, 201)
    with patch('time.time', return_value=START) as clock:
        original = deliver_trial(sender(tmp_path), devices, events=[ALERT], transport=post)
        cancel = dict(ALERT, id='cancel', kind='撤销', replaces=ALERT['id'], at='2026-12-17T10:13:10')
        clock.return_value += 10
        current = deliver_trial(sender(tmp_path), devices, events=[ALERT, cancel], transport=post)
        assert list(current.values()) == [['retry']]
        assert original.keys().isdisjoint(current)
        clock.return_value = START + 60
        assert deliver_trial(sender(tmp_path), devices, transport=post) == {}
        assert deliver_trial(sender(tmp_path), devices, events=[ALERT, cancel], transport=post) == {}
        assert len(post.requests) == 2


def test_process_crash_in_trial_transport_and_restart_without_source(tmp_path, devices):
    second = devices.targets()[0] | dict(endpoint='https://web.push.apple.com/fictional-two')
    devices.apply(dict(op='subscribe', subscription=second))
    child = '''
import json, os, sys
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric import ec
from ashare.wealth_push import Subscriptions
from ashare.wealth_push_sender import FakeTransport, Sender
from ashare.wealth_push_trial import deliver_trial
sender = Sender(sys.argv[1], ec.generate_private_key(ec.SECP256R1()), 'mailto:trial@example.invalid')
def interrupt(request):
    if request.body and request.headers['TTL'] == '60':
        os._exit(43)
with patch('time.time', return_value=int(sys.argv[3])), patch.object(FakeTransport, '__call__', side_effect=interrupt):
    deliver_trial(sender, Subscriptions(sys.argv[2]), events=[json.loads(sys.argv[4])], transport=FakeTransport())
'''
    proc = subprocess.run([sys.executable, '-B', '-c', child, tmp_path/'claims.sqlite', devices.database,
                           str(START), json.dumps(ALERT)], cwd=Path(__file__).resolve().parents[1], timeout=30)
    assert proc.returncode == 43
    with closing(sqlite3.connect(tmp_path/'claims.sqlite')) as db:
        assert db.execute('SELECT state FROM push_attempts').fetchall() == [('unknown',)]
        assert db.execute('SELECT kind, level, expires_at FROM push_trial').fetchall() == [('risk','high',START+60)]
    post = FakeTransport(201)
    with patch('time.time', return_value=START+1):
        resumed = deliver_trial(sender(tmp_path), Subscriptions(devices.database), transport=post)
        assert sorted(next(iter(resumed.values()))) == ['accepted','unknown']
        assert deliver_trial(sender(tmp_path), devices, events=[ALERT], transport=post) == resumed
    assert len(post.requests) == 1
    assert post.requests[0].headers['TTL'] == '59'
