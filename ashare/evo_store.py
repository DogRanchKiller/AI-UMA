"""本机研究账。每个批次只写一次，按变化重放任务、案例和版本。"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile

from . import paths

BJ = timezone(timedelta(hours=8))
AREAS = ('数据', '市场认知', '选股', '策略', '买入', '卖出', '仓位', '风险', '执行', 'AI 模型',
         '知识', '个性化', '软件', '运营')
LIBRARIES = ('成功', '失败', '遗漏', '环境', '策略', '故障')


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':')).encode()).hexdigest()


def case_key(case):
    return digest(case)[:16]


def root():
    return paths.DATA / 'evolution'


@contextmanager
def writer():
    from .daily import reports_only
    if reports_only.get() or not paths.private_jobs():
        raise ValueError('当前环境未开启本机研究写入')
    root().mkdir(parents=True, exist_ok=True)
    with (root() / 'writer.lock').open('a+b') as lock:
        lock.seek(0)
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield Book()


def seal(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            f.write(json.dumps(value, ensure_ascii=False, allow_nan=False).encode())
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.link(temp, path)
    finally:
        temp.unlink(missing_ok=True)


class Book:
    def __init__(self, *, data_root=None, as_of=None):
        self._as_of = as_of
        self.head = ''
        self.tasks, self.cases, self.versions, self.reports = {}, {}, {}, {}
        self.log = []
        self.folder = (root() if data_root is None else data_root/'evolution') / 'runs'
        self._hashes = {}
        if self.folder.is_dir():
            for seq, path in enumerate(sorted(self.folder.glob('*.json')), 1):
                event = json.loads(path.read_bytes())
                stamp = event.pop('digest')
                if (path.name != f'{seq:08}.json' or event['prev'] != self.head or digest(event) != stamp):
                    raise ValueError('进化记录损坏或缺页')
                if as_of is not None and datetime.fromisoformat(event['entry']['at']) > as_of:
                    break
                for name, changes in event['updates'].items():
                    self.tables()[name].update(changes)
                self.log.append(event['entry'])
                self.head = stamp
        self._remember()

    def tables(self):
        return dict(tasks=self.tasks, cases=self.cases, versions=self.versions, reports=self.reports)

    def _remember(self):
        self._hashes = {(name, key): digest(row) for name, table in self.tables().items()
                        for key, row in table.items()}

    def save(self, now, phase, actions, **meta):
        if self._as_of is not None:
            raise ValueError('历史时点只读')
        if self.log and now < datetime.fromisoformat(self.log[-1]['at']):
            raise ValueError('不能向过去补写研究记录')
        updates = {name: {k: v for k, v in table.items() if self._hashes.get((name, k)) != digest(v)}
                   for name, table in self.tables().items()}
        if not any(updates.values()) and not actions:
            return False
        entry = dict(at=now.isoformat(), phase=phase, actions=actions, **meta)
        event = dict(prev=self.head, updates=updates, entry=entry)
        stamp = digest(event)
        seal(self.folder / f'{len(self.log)+1:08}.json', dict(event, digest=stamp))
        self.head = stamp
        self.log.append(entry)
        self._remember()
        return True

    def observe(self, finding, day):
        area = finding['area']
        if not 1 <= area <= len(AREAS) or finding['priority'] not in range(4):
            raise ValueError('研究任务分类无效')
        key = digest([area, finding['title']])[:12]
        old = self.tasks.get(key)
        row = dict(finding, id=key, first=day, last=day, days=1, status='待研究', history=[])
        if old:
            row.update(first=old['first'], days=old['days'] + (old['last'] != day),
                       status=old['status'], history=old['history'])
            if row['status'] in ('已验证', '已否定'):
                if old['detail'] == finding['detail']:
                    row['status'] = old['status']
                else:
                    row['status'] = '待复查'
        if row['days'] >= 3 and row['priority'] > 1:
            row['priority'] -= 1
        self.tasks[key] = row
        return key

    def remember(self, case, day):
        if case['kind'] not in LIBRARIES:
            raise ValueError('经验类别无效')
        self.cases.setdefault(case_key(case), dict(case, day=day))

    def current_proposal(self, version):
        key = version.get('topic')
        if not key:
            return False
        # 同一课题重开后，旧版可以追加证据，不能替新提案结题。
        latest = next((h for h in reversed(self.tasks[key]['history']) if 'model' in h), None)
        return latest is not None and latest['version'] == version['version']

    def conclude(self, key, now, passed, note, source):
        task = self.tasks[key]
        status = '已验证' if passed else '已否定'
        if task['status'] == status:
            return False
        task['status'] = status
        task['history'].append(dict(at=now.isoformat(), note=note, source=source))
        self.remember(dict(kind='成功' if passed else '失败', title=task['title'],
                           detail=note, source=source), str(now.date()))
        return True

    def queue(self):
        return sorted((t for t in self.tasks.values() if t['status'] not in ('已验证', '已否定')),
                      key=lambda t: (t['priority'], -t['days'], t['first'], t['id']))
