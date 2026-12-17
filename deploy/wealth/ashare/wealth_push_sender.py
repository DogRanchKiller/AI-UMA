"""离线 Web Push 演练。每个账户独立去重，只接受显式传入的假传输。"""
import base64
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import os
import sqlite3
import struct
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .wealth_push import _endpoint, _key, payload


def _b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def _public(key):
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def _claim(endpoint, message_id):
    return hashlib.sha256(endpoint.encode('ascii') + b'\0' + message_id.encode()).digest()


def _derive(secret, salt, info, length):
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(secret)


def _encrypt(message, keys):
    receiver = base64.urlsafe_b64decode(_key(keys['p256dh'], 65) + '=')
    auth = base64.urlsafe_b64decode(_key(keys['auth'], 16) + '==')
    peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), receiver)
    ephemeral = ec.generate_private_key(ec.SECP256R1())
    sender = _public(ephemeral)
    secret = ephemeral.exchange(ec.ECDH(), peer)
    ikm = _derive(secret, auth, b'WebPush: info\x00' + receiver + sender, 32)
    salt = os.urandom(16)
    cek = _derive(ikm, salt, b'Content-Encoding: aes128gcm\x00', 16)
    nonce = _derive(ikm, salt, b'Content-Encoding: nonce\x00', 12)
    header = struct.pack('!16sIB', salt, 4096, len(sender)) + sender
    return header + AESGCM(cek).encrypt(nonce, message + b'\x02', None)


def _authorization(key, subject, audience, expiration):
    header = _b64(b'{"typ":"JWT","alg":"ES256"}')
    claims = json.dumps({'aud': audience, 'exp': expiration, 'sub': subject}, separators=(',', ':'))
    signed = header + '.' + _b64(claims.encode())
    der = key.sign(signed.encode('ascii'), ec.ECDSA(hashes.SHA256()))
    r, s = utils.decode_dss_signature(der)
    signature = _b64(r.to_bytes(32, 'big') + s.to_bytes(32, 'big'))
    return f'vapid t={signed}.{signature}, k={_b64(_public(key))}'


@dataclass(frozen=True, repr=False)
class PushRequest:
    endpoint: str
    headers: dict
    body: bytes
    deadline: int | None = None


class NotSent(Exception):
    """仅在确定没有发出 POST 时由传输层抛出。"""


class Expired(NotSent):
    """连接建立时已过截止时间。"""


class FakeTransport:
    """按顺序模拟状态码或异常，仅在本次演练内存中保留请求。"""

    def __init__(self, *responses):
        self.responses = iter(responses)
        self.requests = []

    def __call__(self, request):
        self.requests.append(request)
        response = next(self.responses, NotSent())
        if isinstance(response, Exception):
            raise response
        return response


class Sender:
    def __init__(self, database, vapid_key, subject):
        if not isinstance(vapid_key, ec.EllipticCurvePrivateKey) or not isinstance(vapid_key.curve, ec.SECP256R1):
            raise ValueError('VAPID 需要 P-256 私钥对象')
        contact = urlsplit(subject)
        if not ((contact.scheme == 'mailto' and '@' in contact.path) or (contact.scheme == 'https' and contact.hostname)):
            raise ValueError('需要 mailto 或 HTTPS 联系地址')
        self.database = database
        self.key = vapid_key
        self.subject = subject
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS push_claims (claim BLOB PRIMARY KEY NOT NULL)')
            db.execute('CREATE TABLE IF NOT EXISTS push_attempts ('
                       'claim BLOB PRIMARY KEY NOT NULL, state TEXT NOT NULL, lease_until INTEGER NOT NULL, '
                       'failures INTEGER NOT NULL DEFAULT 0, response_code INTEGER)')
            if 'response_code' not in {r[1] for r in db.execute('PRAGMA table_info(push_attempts)')}:
                db.execute('ALTER TABLE push_attempts ADD COLUMN response_code INTEGER')

    def prepare(self, subscription, *, message_id, expires_at, kind, level):
        """离线构造请求，短期去重。实际投递统一用 send_all，避免绕开发送记录。"""
        _, request, _ = self._reserve(subscription, message_id, expires_at, kind, level, sending=False)
        return request

    def _reserve(self, subscription, message_id, expires_at, kind, level, *, sending):
        if not isinstance(message_id, str) or not message_id or type(expires_at) is not int:
            raise ValueError('需要稳定消息 ID 和整数截止时间')
        endpoint = _endpoint(subscription['endpoint'])
        claim = _claim(endpoint, message_id)
        if subscription.get('expirationTime') is not None:
            expires_at = min(expires_at, subscription['expirationTime'] // 1000)
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            now = int(time.time())
            if expires_at <= now:
                return claim, None, 'expired'
            # 旧版只存摘要，无法证明尚未投递。保留原表，旧记录禁止重发。
            if db.execute('SELECT 1 FROM push_claims WHERE claim=?', (claim,)).fetchone():
                return claim, None, 'unknown'
            row = db.execute('SELECT state, lease_until FROM push_attempts WHERE claim=?', (claim,)).fetchone()
            if row:
                state, until = row
                if state == 'retry':
                    if not sending or until > now:
                        return claim, None, state
                elif state != 'prepared' or (not sending and until > now):
                    return claim, None, state
            body = _encrypt(payload(kind, level), subscription['keys'])
            now = int(time.time())
            if expires_at <= now:
                return claim, None, 'expired'
            deadline = min(expires_at, now + 86400)
            audience = 'https://' + urlsplit(endpoint).netloc
            headers = {
                'Authorization': _authorization(self.key, self.subject, audience, deadline),
                'Content-Encoding': 'aes128gcm', 'Content-Type': 'application/octet-stream',
                'TTL': str(deadline - now),
            }
            # 真正发送可立即接管 prepared。先提交 unknown，进程中断后不能假定请求未到达。
            state = 'unknown' if sending else 'prepared'
            db.execute('INSERT INTO push_attempts (claim, state, lease_until) VALUES (?, ?, ?) '
                       'ON CONFLICT(claim) DO UPDATE SET state=excluded.state, lease_until=excluded.lease_until, '
                       'response_code=NULL',
                       (claim, state, 0 if sending else now + 5))
            return claim, PushRequest(endpoint, headers, body, deadline), state

    def send_all(self, subscriptions, *, message_id, expires_at, kind, level, transport):
        """逐设备返回模拟状态，重启时以相同 ID 和截止时间重放。"""
        if type(transport) is not FakeTransport:
            raise TypeError('离线演练必须显式传入 FakeTransport')
        results = []
        for sub in subscriptions.targets():
            try:
                claim, request, state = self._reserve(sub, message_id, expires_at, kind, level, sending=True)
            except ValueError:
                results.append('invalid')
                continue
            if request is not None:
                code = None
                try:
                    if request.deadline <= int(time.time()):
                        raise Expired
                    status = transport(request)
                except Expired:
                    state = 'expired'
                except NotSent:
                    state = 'retry'
                except Exception:
                    # 传输异常可能发生于 POST 写入之后，不能回显含端点的错误或自动重发。
                    state = 'unknown'
                else:
                    if type(status) is int and 100 <= status < 600:
                        code = status
                    if isinstance(status, int) and 200 <= status < 300:
                        state = 'accepted'
                    elif status in (404, 410):
                        state = 'gone'
                        subscriptions.discard(sub)
                    # 上游响应损坏或网关超时，不能断定上游没有接收。
                    elif isinstance(status, int) and 400 <= status < 600 and status not in (502, 504):
                        state = 'retry'
                with closing(sqlite3.connect(self.database)) as db, db:
                    if state == 'retry':
                        # 每台设备独立退避 5、10、20…秒，最长 5 分钟。重启沿用原时钟。
                        db.execute("UPDATE push_attempts SET state='retry', response_code=?, failures=failures+1, "
                                   'lease_until=? + min(300, 5 << min(failures, 6)) WHERE claim=?',
                                   (code, int(time.time()), claim))
                    else:
                        db.execute('UPDATE push_attempts SET state=?, response_code=? WHERE claim=?',
                                   (state, code, claim))
            results.append(state)
        return results
