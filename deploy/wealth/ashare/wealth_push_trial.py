"""虚构消息中心的离线推送入口。只保存摘要、锁屏枚举和原截止时间。"""
from contextlib import closing
from datetime import datetime
from hashlib import sha256
import os
import sqlite3
from threading import RLock
import time

from cryptography.hazmat.primitives.asymmetric import ec

from . import wealth_trial
from .minute import BJ
from .wealth_push import Subscriptions
from .wealth_push_sender import FakeTransport, Sender, _b64, _claim, _public


# 普通波动、例行报告留在消息中心，锁屏只提示有对应类型的变化。
_ALERTS = {
    '风险变化': ('risk', 'high'), '计划失效': ('risk', 'high'),
    '主线变化': ('opportunity', 'medium'), '持续故障': ('channel', 'high'),
    '日终修订': ('risk', 'medium'), '撤销': ('risk', 'medium'),
}


def _reminders(events, now):
    events = list(events)
    stamp = datetime.fromtimestamp(now, BJ).replace(tzinfo=None).isoformat()
    rows = wealth_trial.inbox(events, stamp)['rows']
    # inbox 按时间排序取首次出现的事件，网页行不含 until。
    deadlines = {}
    for event in events:
        if event['kind'] in _ALERTS:
            deadlines.setdefault((event['at'], event['kind'], event['id']), event['until'])
    for row in rows:
        title = row['title']
        if row['status'] != '仅预览' or title not in _ALERTS:
            continue
        until = datetime.fromisoformat(deadlines[row['at'], title, row['id']])
        if until.tzinfo is None:
            until = until.replace(tzinfo=BJ)
        message_id = sha256(('trial:' + row['key']).encode()).hexdigest()
        yield message_id, *_ALERTS[title], int(until.timestamp()), title


def deliver_trial(sender, subscriptions, *, transport, events=None):
    """传完整虚构事件流刷新当前有效提醒。省略 events 从同账户库恢复，空列表清空。"""
    return _deliver(sender, subscriptions, transport, events, devices=())


def _snapshot_table(db):
    db.execute('CREATE TABLE IF NOT EXISTS push_trial ('
               'message_id TEXT PRIMARY KEY, kind TEXT, level TEXT, expires_at INTEGER, title TEXT)')
    if 'title' not in {r[1] for r in db.execute('PRAGMA table_info(push_trial)')}:
        db.execute('ALTER TABLE push_trial ADD COLUMN title TEXT')


def _deliver(sender, subscriptions, transport, events, devices):
    if type(transport) is not FakeTransport:
        raise TypeError('离线演练必须显式传入 FakeTransport')
    with closing(sqlite3.connect(sender.database)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        _snapshot_table(db)
        now = int(time.time())
        if events is not None:
            # 先原子替换快照，防止撤销、被替代或待核的消息在重启后继续重试。
            snapshot = db.execute('SELECT * FROM push_trial ORDER BY rowid').fetchall()
            previous = {row[0]:row[3] for row in snapshot}
            # 快照移除过期消息后，同一提醒重新入流仍受首个截止时间约束。
            if devices:
                for key, expiry in db.execute('SELECT message_id,min(expires_at) FROM trial_receipts GROUP BY message_id'):
                    previous[key] = min(expiry, previous.get(key, expiry))
            refreshed = [(key, kind, level, min(expiry, previous.get(key, expiry)), title)
                         for key, kind, level, expiry, title in _reminders(events, now)
                         if previous.get(key, expiry) > now]
            if refreshed != snapshot:
                db.execute('DELETE FROM push_trial')
                db.executemany('INSERT INTO push_trial VALUES (?, ?, ?, ?, ?)', refreshed)
        db.execute('DELETE FROM push_trial WHERE expires_at <= ?', (now,))
        pending = db.execute('SELECT message_id, kind, level, expires_at, title FROM push_trial ORDER BY rowid').fetchall()
        # 发送前提交摘要和显示字段，传输过程中断也能找到对应的 unknown 记录。
        for number in devices:
            db.executemany('INSERT INTO trial_receipts VALUES (?, ?, ?, ?, ?) ON CONFLICT(claim) '
                           'DO UPDATE SET expires_at=excluded.expires_at WHERE expires_at>excluded.expires_at',
                           ((_claim(_endpoint(number), key), str(number), key, title or '消息提醒', expiry)
                            for key, _, _, expiry, title in pending))
    results = {}
    for key, kind, level, expiry, _ in pending:
        results[key] = sender.send_all(subscriptions, message_id=key, expires_at=expiry,
                                       kind=kind, level=level, transport=transport)
    return results


_PREFIX = 'https://trial.push.apple.com/fictional-'
_LOCK = RLock()


def _endpoint(number):
    if type(number) is not int or number <= 0:
        raise ValueError('设备编号须为正整数')
    return _PREFIX + str(number)


def _result(state, code, due, expiry, current, active, now):
    if state == 'accepted':
        return '模拟已受理', '虚构通道已受理，未验证手机实收', ''
    if state == 'unknown':
        reason = f'网关返回 {code}' if code in (502, 504) else '传输中断或响应无法确认'
        return '结果未知', reason + '，不自动重发', ''
    if state == 'gone':
        return '订阅失效', f'模拟通道返回 {code}，已移除订阅', ''
    if state == 'expired' or expiry <= now:
        return '已过期', '提醒已超过截止时间', ''
    if not current:
        return '已停发', '提醒已撤销、被替代或不再有效', ''
    if not active:
        return '已停发', '设备订阅已撤销', ''
    if code == 429:
        reason = '模拟通道限流（429）'
    elif code:
        reason = f'模拟通道返回错误（{code}）'
    else:
        reason = '模拟传输确认未发出'
    if due >= expiry:
        return '已停发', reason + '，下次重试已到或超过截止时间', ''
    return '等待重试', reason, datetime.fromtimestamp(due, BJ).strftime('%Y-%m-%d %H:%M:%S')


class TrialDelivery:
    """本机虚构设备投递。后台和登录请求在同一进程中串行使用专属目录。"""

    def __init__(self, folder, transport):
        if type(transport) is not FakeTransport:
            raise TypeError('离线演练必须显式传入 FakeTransport')
        with _LOCK:
            folder.mkdir(parents=True, exist_ok=True)
            self._transport = transport
            self._subscriptions = Subscriptions(folder / 'devices.sqlite')
            self._sender = Sender(folder / 'claims.sqlite', ec.generate_private_key(ec.SECP256R1()),
                                  'mailto:trial@example.invalid')
            with closing(sqlite3.connect(self._sender.database)) as db, db:
                _snapshot_table(db)
                db.execute('CREATE TABLE IF NOT EXISTS trial_receipts ('
                           'claim BLOB PRIMARY KEY, device TEXT, message_id TEXT, title TEXT, expires_at INTEGER)')

    def bind(self, number):
        with _LOCK:
            endpoint = _endpoint(number)
            if number not in self.devices():
                public = _public(ec.generate_private_key(ec.SECP256R1()))
                keys = dict(p256dh=_b64(public), auth=_b64(os.urandom(16)))
                self._subscriptions.apply(dict(op='subscribe', subscription=dict(endpoint=endpoint, keys=keys)))

    def revoke(self, number):
        with _LOCK:
            self._subscriptions.apply(dict(op='unsubscribe', endpoint=_endpoint(number)))

    def devices(self) -> list[int]:
        with _LOCK:
            return sorted(int(sub['endpoint'].removeprefix(_PREFIX)) for sub in self._subscriptions.targets())

    def tick(self, events=None):
        """传完整事件流刷新快照，省略时只恢复原快照中到点的投递。"""
        with _LOCK:
            return _deliver(self._sender, self._subscriptions, self._transport, events, self.devices())

    def status(self) -> list[dict]:
        with _LOCK, closing(sqlite3.connect(self._sender.database)) as db:
            active = set(self.devices())
            now = int(time.time())
            rows = []
            for device, title, state, code, due, expiry, current in db.execute(
                'SELECT r.device, r.title, a.state, a.response_code, a.lease_until, r.expires_at, '
                't.message_id IS NOT NULL FROM trial_receipts r JOIN push_attempts a USING(claim) '
                'LEFT JOIN push_trial t USING(message_id) ORDER BY r.rowid DESC'
            ):
                status, reason, retry = _result(state, code, due, expiry, current, int(device) in active, now)
                rows.append(dict(device=int(device), title=title, status=status, reason=reason, retry=retry))
            return rows
