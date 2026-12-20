"""多源试验库。每个来源独立提交，查询只读已发布的批次。"""
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import csv
import sqlite3
import time
import zlib

from . import paths


BJ = timezone(timedelta(hours=8))


def now():
    return datetime.now(BJ).isoformat(timespec='seconds')


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(',', ':')).encode()


@contextmanager
def database(folder=None):
    folder = folder or paths.DATA/'market-links'
    folder.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(folder/'links.sqlite')) as db:
        db.row_factory = sqlite3.Row
        db.executescript('''
            CREATE TABLE IF NOT EXISTS objects (digest TEXT PRIMARY KEY, content BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS attempts (
                id INTEGER PRIMARY KEY, day TEXT, endpoint TEXT, completed TEXT, ms INTEGER,
                requested INTEGER, received INTEGER, outcome TEXT, reason TEXT, digest TEXT);
            CREATE INDEX IF NOT EXISTS recent ON attempts(endpoint,id);
            CREATE TABLE IF NOT EXISTS reports (
                id INTEGER PRIMARY KEY, day TEXT, slot TEXT, mode TEXT, published TEXT, digest TEXT UNIQUE);
        ''')
        yield db


def put(db, value):
    raw = encode(value)
    key = hashlib.sha256(raw).hexdigest()
    db.execute('INSERT OR IGNORE INTO objects VALUES(?,?)', (key, zlib.compress(raw)))
    return key


def get(db, digest):
    row = db.execute('SELECT content FROM objects WHERE digest=?', (digest,)).fetchone()
    if row is None:
        raise ValueError('缺少批次原件')
    try:
        raw = zlib.decompress(row[0])
    except zlib.error as exc:
        raise ValueError('批次原件压缩内容损坏') from exc
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError('批次原件摘要不符')
    return json.loads(raw)


def publish(db, report):
    with db:
        key = put(db, report)
        db.execute('INSERT OR IGNORE INTO reports(day,slot,mode,published,digest) VALUES(?,?,?,?,?)',
                   (report['day'], report['slot'], report['mode'], now(), key))
    return key


def read(db, key):
    if not db.execute('SELECT 1 FROM reports WHERE digest=?', (key,)).fetchone():
        raise ValueError('未发布的批次')
    report = get(db, key)
    for digest in report['evidence'].values():
        get(db, digest)
    return report


def health(db):
    result = {}
    for r in db.execute('''SELECT endpoint, COUNT(*) calls, SUM(outcome='ok') complete,
            SUM(outcome='partial') partial, SUM(outcome='observation') observations,
            SUM(outcome='failed') failed, SUM(outcome='missing') missing,
            SUM(outcome='unavailable') unavailable, ROUND(AVG(ms)) average_ms FROM attempts
            WHERE outcome!='paused' GROUP BY endpoint'''):
        result[r['endpoint']] = dict(r, success_rate=round(r['complete']/r['calls'], 4))
    return result


class Recorder:
    def __init__(self, db, day):
        self.db, self.day = db, day
        self.events = []
        self.evidence = {}

    def save(self, label, value):
        with self.db:
            self.evidence[label] = put(self.db, value)

    def call(self, endpoint, fetch, *, requested=None, measure=None, online=False, assess=None, individual=False):
        # 熔断按实际接口隔离，离线回放不参与。到期由下次调用试取。
        started = time.monotonic()
        outcome, reason, value, count, digest = 'ok', '', None, None, None
        if online:
            last = self.db.execute('''SELECT outcome,completed FROM attempts WHERE endpoint=?
                                    AND outcome!='paused' ORDER BY id DESC LIMIT 2''', (endpoint,)).fetchall()
            if (len(last) == 2 and all(r['outcome']=='failed' for r in last)
                    and datetime.fromisoformat(last[0]['completed']) + timedelta(minutes=5) > datetime.now(BJ)):
                outcome, reason = 'paused', '连续两次失败，五分钟后重新核验'
        if outcome != 'paused':
            try:
                value = fetch()
                if measure:
                    count = measure(value)
                    if not count:
                        outcome, reason = 'missing' if individual else 'failed', '没有通过核验的记录'
                    elif requested and count < requested:
                        outcome, reason = 'partial', '覆盖不足'
                if assess and outcome == 'ok':
                    outcome, reason = assess(value)
                self.save(f'{endpoint}/{len(self.events)}', value)
                digest = self.evidence[f'{endpoint}/{len(self.events)}']
            except (OSError, ValueError, LookupError, TypeError, RuntimeError, ImportError,
                    AttributeError, OverflowError, EOFError, csv.Error, zlib.error) as exc:
                # 第三方异常可能含 URL 或鉴权参数，回执只记类别和 HTTP 状态。
                status = getattr(getattr(exc, 'response', None), 'status_code', None)
                reason = type(exc).__name__ + (f' HTTP {status}' if status else '')
                outcome, value = 'failed', None
                if status in (401, 403) or isinstance(exc, (ImportError, FileNotFoundError)):
                    outcome = 'unavailable'
        event = dict(day=self.day, endpoint=endpoint, completed=now(), ms=round((time.monotonic()-started)*1000),
                     requested=requested, received=count, outcome=outcome, reason=reason, digest=digest)
        with self.db:
            self.db.execute('''INSERT INTO attempts(day,endpoint,completed,ms,requested,received,outcome,reason,digest)
                               VALUES(:day,:endpoint,:completed,:ms,:requested,:received,:outcome,:reason,:digest)''', event)
        self.events.append(event)
        return value
