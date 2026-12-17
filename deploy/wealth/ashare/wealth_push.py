"""私人单用户服务的 iPhone 推送接入口。订阅库位于服务端私有目录。"""
import base64
from contextlib import closing
import json
import re
import sqlite3
import time
from pathlib import Path


_ASSETS = Path(__file__).with_name('assets')
_MIME = {
    '/wealth-push.webmanifest': 'application/manifest+json',
    '/wealth-push-sw.js': 'text/javascript; charset=utf-8',
    '/wealth-push.js': 'text/javascript; charset=utf-8',
}
_ENDPOINT = re.compile(r'https://(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+push\.apple\.com/[A-Za-z0-9._~/%+=-]+')


def asset(path):
    """允许的 GET 路径返回 (bytes, MIME)，其余返回 None。"""
    if path in _MIME:
        return (_ASSETS / path[1:]).read_bytes(), _MIME[path]
    return None


def payload(kind, level):
    """发送方应只把此结果交给加密层，不传原始消息中心记录。"""
    if kind not in ('risk', 'opportunity', 'channel') or level not in ('low', 'medium', 'high'):
        raise ValueError('未知推送类型或风险等级')
    return json.dumps({'kind': kind, 'level': level}, separators=(',', ':')).encode()


def _endpoint(value):
    if not isinstance(value, str) or len(value) > 2048 or not _ENDPOINT.fullmatch(value):
        raise ValueError('需要 Apple HTTPS 推送订阅地址')
    return value


def _key(value, length):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', value) or len(value) != (length * 8 + 5) // 6:
        raise ValueError('订阅密钥格式错误')
    raw = base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))
    if base64.urlsafe_b64encode(raw).rstrip(b'=').decode() != value or (length == 65 and raw[0] != 4):
        raise ValueError('订阅密钥编码错误')
    return value


class Subscriptions:
    """每个私人账户使用独立库，调用方负责其目录权限、会话及 Origin 验证。"""

    def __init__(self, database):
        self.database = database
        with closing(sqlite3.connect(database)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('CREATE TABLE IF NOT EXISTS subscriptions (endpoint TEXT PRIMARY KEY, p256dh TEXT NOT NULL, auth TEXT NOT NULL)')
            if 'expiration_ms' not in {row[1] for row in db.execute('PRAGMA table_info(subscriptions)')}:
                db.execute('ALTER TABLE subscriptions ADD COLUMN expiration_ms INTEGER')

    def apply(self, request):
        """接收已解析的 JSON。重复登记或注销均幂等，成功不回显订阅。"""
        if not isinstance(request, dict):
            raise ValueError('订阅请求格式错误')
        if request.get('op') == 'subscribe':
            subscription = request.get('subscription')
            if not isinstance(subscription, dict) or not isinstance(subscription.get('keys'), dict):
                raise ValueError('订阅缺少必要字段')
            endpoint = _endpoint(subscription.get('endpoint'))
            keys = subscription['keys']
            expiry = subscription.get('expirationTime')
            if expiry is not None and (type(expiry) is not int or not 0 <= expiry < 2**63):
                raise ValueError('订阅截止时间须为 Unix 毫秒或空值')
            values = endpoint, _key(keys.get('p256dh'), 65), _key(keys.get('auth'), 16), expiry
            sql = 'INSERT OR REPLACE INTO subscriptions (endpoint, p256dh, auth, expiration_ms) VALUES (?, ?, ?, ?)'
        elif request.get('op') == 'unsubscribe':
            values = (_endpoint(request.get('endpoint')),)
            sql = 'DELETE FROM subscriptions WHERE endpoint = ?'
        else:
            raise ValueError('未知订阅操作')
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute(sql, values)

    def discard(self, subscription):
        """只删除发出请求时的订阅，保留并发换钥或续期的设备。"""
        keys = subscription['keys']
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('DELETE FROM subscriptions WHERE endpoint=? AND p256dh=? AND auth=? AND expiration_ms IS ?',
                       (subscription['endpoint'], keys['p256dh'], keys['auth'], subscription.get('expirationTime')))

    def targets(self):
        """仅供本账户受信发送进程读取，不作 HTTP 响应或日志内容。"""
        with closing(sqlite3.connect(self.database)) as db, db:
            db.execute('DELETE FROM subscriptions WHERE expiration_ms <= ?', (int(time.time() * 1000),))
            rows = db.execute('SELECT endpoint, p256dh, auth, expiration_ms FROM subscriptions')
            return [dict(endpoint=endpoint, keys={'p256dh': public, 'auth': auth},
                         **({'expirationTime': expiry} if expiry is not None else {}))
                    for endpoint, public, auth, expiry in rows]
