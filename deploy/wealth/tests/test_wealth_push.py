import base64
import json

import pytest

from ashare.wealth_push import Subscriptions, asset, payload


def synthetic_subscription():
    def key(raw):
        return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()

    return {
        'endpoint': 'https://web.push.apple.com/synthetic-device',
        'expirationTime': None,
        'keys': {'p256dh': key(b'\x04' + bytes(range(64))), 'auth': key(bytes(range(16)))},
    }


def test_manifest_and_assets():
    raw, mime = asset('/wealth-push.webmanifest')
    manifest = json.loads(raw)
    assert mime == 'application/manifest+json'
    assert manifest['display'] == 'standalone'
    assert manifest['id'] == manifest['start_url'] == manifest['scope'] == '/desk.html'
    for path in ('/wealth-push.js', '/wealth-push-sw.js'):
        raw, mime = asset(path)
        assert raw and mime.startswith('text/javascript')
    assert asset('/desk.html') is None


def test_only_enumerated_payload():
    assert json.loads(payload('opportunity', 'medium')) == {'kind': 'opportunity', 'level': 'medium'}
    with pytest.raises(ValueError):
        payload('测试股份', 'high')
    with pytest.raises(ValueError):
        payload('risk', '测试金额')


def test_subscribe_replace_reopen_and_revoke(tmp_path):
    path = tmp_path / 'synthetic.sqlite'
    registry = Subscriptions(path)
    sub = synthetic_subscription()
    request = {'op': 'subscribe', 'subscription': sub}
    assert registry.apply(request) is None
    sub['keys']['auth'] = 'AQEBAQEBAQEBAQEBAQEBAQ'
    registry.apply(request)
    registry = Subscriptions(path)
    assert registry.targets() == [{'endpoint': sub['endpoint'], 'keys': sub['keys']}]
    for _ in range(2):
        registry.apply({'op': 'unsubscribe', 'endpoint': sub['endpoint']})
    assert registry.targets() == []


@pytest.mark.parametrize('field,value', [
    ('endpoint', 'https://invalid.example/test'), ('endpoint', 'http://web.push.apple.com/test'),
    ('endpoint', 'https://web.push.apple.com.invalid.example/test'),
    ('endpoint', 'https://user@web.push.apple.com/test'), ('endpoint', 'https://web.push.apple.com:9000/test'),
    ('auth', None), ('auth', 'a'), ('p256dh', 'A' * 87),
])
def test_invalid_subscription_is_not_saved(tmp_path, field, value):
    registry = Subscriptions(tmp_path / 'synthetic.sqlite')
    sub = synthetic_subscription()
    (sub if field == 'endpoint' else sub['keys'])[field] = value
    with pytest.raises(ValueError):
        registry.apply({'op': 'subscribe', 'subscription': sub})
    assert registry.targets() == []
