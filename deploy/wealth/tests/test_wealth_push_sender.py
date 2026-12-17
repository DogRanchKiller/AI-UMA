"""仅生成临时密钥，在内存中扮演订阅端，不调用推送服务。"""
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import hashlib
import hmac
from importlib.util import find_spec
import json
from pathlib import Path
import sqlite3
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

if find_spec('cryptography'):
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec, utils
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from ashare.wealth_push import Subscriptions
    from ashare.wealth_push_sender import FakeTransport, NotSent, Sender


def encode(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


def decode(value):
    return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))


@unittest.skipUnless(find_spec('cryptography'), '运行发送端专测需使用已有 cryptography 的解释器')
class SenderTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.database = Path(folder.name) / 'fixture.sqlite'
        self.clock = patch('ashare.wealth_push_sender.time.time', return_value=1000).start()
        self.addCleanup(patch.stopall)
        self.vapid = ec.generate_private_key(ec.SECP256R1())
        self.receiver = ec.generate_private_key(ec.SECP256R1())
        public = self.receiver.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.auth = bytes(range(16))
        self.sub = {'endpoint': 'https://web.push.apple.com/synthetic', 'keys': {'p256dh': encode(public), 'auth': encode(self.auth)}}
        self.kw = dict(message_id='fictional-risk-1', expires_at=1060, kind='risk', level='high')
        self.subject = 'mailto:test@example.invalid'
        self.sender = Sender(self.database, self.vapid, self.subject)
        self.book = Subscriptions(self.database.with_name('devices.sqlite'))
        self.book.apply({'op': 'subscribe', 'subscription': self.sub})

    def replay(self, transport, **options):
        sender = Sender(self.database, self.vapid, self.subject)
        return sender.send_all(self.book, transport=transport, **(self.kw | options))

    def test_process_exit_before_and_during_transport(self):
        child = '''
import json, os, sys
from unittest.mock import patch
from cryptography.hazmat.primitives.asymmetric import ec
from ashare.wealth_push import Subscriptions
from ashare.wealth_push_sender import FakeTransport, Sender
sender = Sender(sys.argv[1], ec.generate_private_key(ec.SECP256R1()), 'mailto:test@example.invalid')
book = Subscriptions(sys.argv[2])
kw = json.loads(sys.argv[3])
with patch('time.time', return_value=1000):
    if sys.argv[4] == 'prepare':
        if sender.prepare(book.targets()[0], **kw):
            os._exit(41)
    else:
        with patch.object(FakeTransport, '__call__', side_effect=lambda request: os._exit(42)):
            sender.send_all(book, transport=FakeTransport(), **kw)
'''
        for stage, code, expected in [('prepare', 41, 'accepted'), ('transport', 42, 'unknown')]:
            args = self.kw | {'message_id': stage}
            result = subprocess.run([sys.executable, '-B', '-c', child, self.database, self.book.database,
                                     json.dumps(args), stage], cwd=Path(__file__).resolve().parents[1], timeout=15)
            self.assertEqual(result.returncode, code)
            post = FakeTransport(201)
            for _ in range(2):
                self.assertEqual(self.replay(post, **args), [expected])
            self.assertEqual(len(post.requests), int(stage == 'prepare'))

    def test_prepare_lease_and_old_claim(self):
        self.assertIsNotNone(self.sender.prepare(self.sub, **self.kw))
        self.clock.return_value = 1006
        self.assertIsNotNone(self.sender.prepare(self.sub, **self.kw))
        digest = hashlib.sha256(self.sub['endpoint'].encode() + b'\0legacy').digest()
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('INSERT INTO push_claims VALUES (?)', (digest,))
        post = FakeTransport(201)
        self.assertEqual(self.replay(post, message_id='legacy'), ['unknown'])
        self.assertFalse(post.requests)

    def test_explicit_failure_retries_only_until_accepted(self):
        post = FakeTransport(429, 503, 201)
        for now, outcome, calls in [(1000,'retry',1), (1004,'retry',1), (1005,'retry',2),
                                    (1014,'retry',2), (1015,'accepted',3), (1016,'accepted',3)]:
            self.clock.return_value = now
            self.assertEqual(self.replay(post), [outcome])
            self.assertEqual(len(post.requests), calls)

    def test_gateway_without_upstream_confirmation(self):
        for code in (502, 504):
            post = FakeTransport(code)
            for _ in range(2):
                self.assertEqual(self.replay(post, message_id=str(code)), ['unknown'])
            self.assertEqual(len(post.requests), 1)

    def test_existing_subscriptions_survive_upgrade(self):
        old = self.database.with_name('existing.sqlite')
        with closing(sqlite3.connect(old)) as db, db:
            db.execute('CREATE TABLE subscriptions (endpoint TEXT PRIMARY KEY, p256dh TEXT NOT NULL, auth TEXT NOT NULL)')
            db.execute('INSERT INTO subscriptions VALUES (?, ?, ?)',
                       (self.sub['endpoint'], self.sub['keys']['p256dh'], self.sub['keys']['auth']))
        self.assertEqual(Subscriptions(old).targets(), [self.sub])
        self.assertEqual(Subscriptions(old).targets(), [self.sub])

    def test_bad_device_does_not_block_another(self):
        bad = self.sub | {'endpoint': self.sub['endpoint'] + '-bad',
                          'keys': self.sub['keys'] | {'p256dh': encode(b'\x04' + bytes(64))}}
        self.book.apply({'op': 'subscribe', 'subscription': bad})
        post = FakeTransport(201)
        self.assertCountEqual(self.replay(post), ['accepted', 'invalid'])
        self.assertEqual(len(post.requests), 1)

    def test_concurrent_restarts_two_devices(self):
        second = self.sub | {'endpoint': self.sub['endpoint'] + '-2'}
        self.book.apply({'op': 'subscribe', 'subscription': second})
        post = FakeTransport(201, 201)
        with ThreadPoolExecutor(max_workers=6) as workers:
            list(workers.map(self.replay, [post] * 6))
        self.assertCountEqual([r.endpoint for r in post.requests], [self.sub['endpoint'], second['endpoint']])
        self.assertEqual(self.replay(post), ['accepted', 'accepted'])
        self.assertEqual(len(post.requests), 2)

    def test_one_device_unknown_another_retries(self):
        second = self.sub | {'endpoint': self.sub['endpoint'] + '-2'}
        self.book.apply({'op': 'subscribe', 'subscription': second})

        post = FakeTransport(TimeoutError('synthetic'), 503)
        self.assertCountEqual(self.replay(post), ['unknown', 'retry'])
        self.clock.return_value = 1005
        again = FakeTransport(201)
        self.assertCountEqual(self.replay(again), ['unknown', 'accepted'])
        self.assertEqual(len(again.requests), 1)
        self.assertEqual(again.requests[0].endpoint, post.requests[1].endpoint)

    def test_expired_subscription_and_message(self):
        self.book.apply({'op': 'subscribe', 'subscription': self.sub | {'expirationTime': 1000000}})
        post = FakeTransport(201)
        self.assertEqual(self.replay(post), [])
        self.book.apply({'op': 'subscribe', 'subscription': self.sub | {'expirationTime': 1010000}})
        self.assertEqual(self.replay(post, expires_at=1000), ['expired'])
        self.assertFalse(post.requests)
        self.assertEqual(self.replay(post), ['accepted'])
        self.assertEqual(post.requests[0].headers['TTL'], '10')
        self.clock.return_value = 1010
        self.assertEqual(Subscriptions(self.book.database).targets(), [])

    def test_invalid_subscription_status_and_concurrent_renewal(self):
        for code in (404, 410):
            self.book.apply({'op': 'subscribe', 'subscription': self.sub})
            self.assertEqual(self.replay(FakeTransport(code), message_id=str(code)), ['gone'])
            self.assertEqual(Subscriptions(self.book.database).targets(), [])
        self.book.apply({'op': 'subscribe', 'subscription': self.sub})
        fresh = self.sub | {'keys': self.sub['keys'] | {'auth': encode(b'x' * 16)}}

        def renew(request):
            self.book.apply({'op': 'subscribe', 'subscription': fresh})
            return 410

        with patch.object(FakeTransport, '__call__', side_effect=renew):
            self.assertEqual(self.replay(FakeTransport()), ['gone'])
        self.assertEqual(self.book.targets(), [fresh])

    def test_only_fake_transport_and_not_sent(self):
        other = Mock(return_value=201)
        with self.assertRaises(TypeError):
            self.replay(other)
        other.assert_not_called()
        post = FakeTransport(NotSent(), 201)
        self.assertEqual(self.replay(post), ['retry'])
        self.clock.return_value = 1005
        self.assertEqual(self.replay(post), ['accepted'])
        self.assertEqual(len(post.requests), 2)
        self.assertNotIn(b'"risk"', post.requests[-1].body)
        self.assertIn('Authorization', post.requests[-1].headers)

    def test_timeout_after_write_or_redirect_never_resends(self):
        post = FakeTransport(TimeoutError(), 307)
        for name in ('timeout', 'redirect'):
            for _ in range(2):
                self.assertEqual(self.replay(post, message_id=name), ['unknown'])
        self.assertEqual(len(post.requests), 2)

    def test_expired_before_transport(self):
        post = FakeTransport(201)
        self.clock.side_effect = [1000, 1000, 1000, 1060]
        self.assertEqual(self.replay(post), ['expired'])
        self.assertFalse(post.requests)

    def test_decrypt_as_receiver(self):
        request = self.sender.prepare(self.sub, **self.kw)
        self.assertEqual(request.endpoint, self.sub['endpoint'])
        self.assertEqual(request.headers['Content-Encoding'], 'aes128gcm')
        salt, rs, length = struct.unpack('!16sIB', request.body[:21])
        self.assertEqual((rs, length), (4096, 65))
        raw_public, encrypted = request.body[21:86], request.body[86:]
        ephemeral = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw_public)
        shared = self.receiver.exchange(ec.ECDH(), ephemeral)
        # 独立按 RFC 8291 §3.4 展开，不使用发送端 HKDF 实现。
        extract = hmac.digest(self.auth, shared, 'sha256')
        info = b'WebPush: info\0' + decode(self.sub['keys']['p256dh']) + raw_public
        ikm = hmac.digest(extract, info + b'\x01', 'sha256')
        prk = hmac.digest(salt, ikm, 'sha256')
        cek = hmac.digest(prk, b'Content-Encoding: aes128gcm\x00\x01', 'sha256')[:16]
        nonce = hmac.digest(prk, b'Content-Encoding: nonce\x00\x01', 'sha256')[:12]
        plain = AESGCM(cek).decrypt(nonce, encrypted, None)
        self.assertEqual(plain, b'{"kind":"risk","level":"high"}\x02')
        with self.assertRaises(InvalidTag):
            AESGCM(cek).decrypt(nonce, encrypted[:-1] + bytes([encrypted[-1] ^ 1]), None)
        next_request = self.sender.prepare(self.sub, **(self.kw | {'message_id': 'fictional-risk-2'}))
        self.assertNotEqual(next_request.body[:16], salt)
        self.assertNotEqual(next_request.body[21:86], raw_public)

    def test_vapid_signature_audience_and_expiration(self):
        for deadline in (1015, 999999):
            with self.subTest(deadline=deadline):
                request = self.sender.prepare(self.sub, **(self.kw | {'message_id': str(deadline), 'expires_at': deadline}))
                authorization = request.headers['Authorization']
                self.assertTrue(authorization.startswith('vapid t='))
                token, key = authorization[len('vapid t='):].split(', k=')
                a, b, sig = token.split('.')
                self.assertEqual(json.loads(decode(a))['alg'], 'ES256')
                expiration = min(deadline, 87400)
                self.assertEqual(json.loads(decode(b)), {'aud': 'https://web.push.apple.com', 'exp': expiration, 'sub': self.subject})
                self.assertEqual(request.headers['TTL'], str(expiration - 1000))
                public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), decode(key))
                self.assertEqual(public.public_numbers(), self.vapid.public_key().public_numbers())
                raw = decode(sig)
                self.assertEqual(len(raw), 64)
                der = utils.encode_dss_signature(int.from_bytes(raw[:32], 'big'), int.from_bytes(raw[32:], 'big'))
                public.verify(der, (a + '.' + b).encode(), ec.ECDSA(hashes.SHA256()))
                self.assertNotEqual(decode(key), request.body[21:86])

    def test_expired_at_or_before_now(self):
        for deadline in (999, 1000):
            self.assertIsNone(self.sender.prepare(self.sub, **(self.kw | {'expires_at': deadline})))
        self.clock.side_effect = [1000, 1060]
        self.assertIsNone(self.sender.prepare(self.sub, **self.kw))

    def test_duplicate_per_endpoint_across_restarts_and_workers(self):
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = [pool.submit(self.sender.prepare, self.sub, **self.kw) for _ in range(3)]
            self.assertEqual(sum(f.result() is not None for f in futures), 1)
        reopened = Sender(self.database, self.vapid, self.subject)
        self.assertIsNone(reopened.prepare(self.sub, **self.kw))
        other = self.sub | {'endpoint': 'https://web.push.apple.com/synthetic-other'}
        self.assertIsNotNone(reopened.prepare(other, **self.kw))

    def test_invalid_inputs_do_not_consume_claim(self):
        bad_point = encode(b'\x04' + bytes(64))
        bad = self.sub | {'keys': self.sub['keys'] | {'p256dh': bad_point}}
        with self.assertRaises(ValueError):
            self.sender.prepare(bad, **self.kw)
        with self.assertRaises(ValueError):
            self.sender.prepare(self.sub, **(self.kw | {'level': '模拟持仓'}))
        self.assertIsNotNone(self.sender.prepare(self.sub, **self.kw))
