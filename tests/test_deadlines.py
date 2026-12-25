from datetime import datetime
import hashlib
import json
import os
import subprocess
import sys

import pytest

from ashare import automation, deadlines, paper, paths


DAY = '2026-12-14'
ACCOUNTS = ('A1', 'A2')


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    monkeypatch.setattr(paths, 'PAPER', tmp_path / 'paper')
    monkeypatch.setattr(paper, '_now', lambda: datetime.fromisoformat(DAY + 'T18:45:00+08:00'))
    return tmp_path


def publish(day=DAY):
    folder = paths.day_dir(day)
    folder.mkdir(parents=True)
    (folder / 'published.txt').write_text('已发布', encoding='utf-8')
    (folder / 'summary.json').write_text(json.dumps(dict(day=day)), encoding='utf-8')
    (folder / 'market.csv').write_text('trade_date,code,name,pct,amount,close\n'
                                       f'{day},sh600000,浦发银行,1,5000,10\n', encoding='utf-8')
    return folder


def sealed(root):
    folder = root / 'inputs' / DAY
    folder.mkdir(parents=True)
    state = dict(cash=20000, positions=[], signal_close={'sh600000': 10}, rules=dict(top_n=5, max_positions=3))
    (folder / 'state.json').write_text(json.dumps(state), encoding='utf-8')
    (folder / 'picks.csv').write_text('code,name,list\nsh600000,浦发银行,first\n', encoding='utf-8')
    (folder / '复盘.md').touch()
    (folder / 'holdings.csv').touch()
    files = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in folder.iterdir()}
    manifest = folder / 'manifest.json'
    manifest.write_text(json.dumps(dict(files=files)), encoding='utf-8')
    return hashlib.sha256(manifest.read_bytes()).hexdigest()


def submitted(root, **changes):
    draft = dict(signal_day=DAY, action='none', buys=[], sells=[], stops=[], top5=['sh600000'], top5_notes=['观察'])
    draft.update(changes)
    record = dict(order=draft, received_at=DAY + 'T18:30:01+08:00', inputs_sha256=sealed(root),
                  order_sha256=hashlib.sha256(json.dumps(draft).encode()).hexdigest(), code='test', agent={})
    target = root / 'orders' / f'{DAY}.json'
    target.parent.mkdir(parents=True)
    target.write_text(json.dumps(record), encoding='utf-8')
    return target


@pytest.mark.parametrize('day,clock,expected', [
    (DAY, '18:44:59', 'NONE'), (DAY, '18:45:00', 'BOTH'), (DAY, '18:54:59', 'BOTH'),
    (DAY, '18:55:00', 'NONE'), (DAY, '19:45:00', 'NONE'), ('2026-12-13', '18:45:00', 'NONE'),
    ('2026-12-07', '18:45:00', 'NONE'), ('2026-12-11', '18:45:00', 'A1'),
    ('2027-01-04', '18:45:00', 'BOTH'), ('2028-01-03', '18:45:00', 'NONE'),
])
def test_window(local, monkeypatch, capsys, day, clock, expected):
    publish(day)
    monkeypatch.setattr(paper, '_now', lambda: datetime.fromisoformat(f'{day}T{clock}+08:00'))
    deadlines.main()
    assert capsys.readouterr().out == expected + '\n'


def test_publication_and_missing_stages(local):
    assert '未发布' in deadlines.paper_issues(DAY, ('A1',))[0]
    assert deadlines._due() == 'NONE'
    folder = publish()
    marker = folder / 'published.txt'
    marker.write_text('等盘中页', encoding='utf-8')
    assert deadlines._due() == 'NONE'
    marker.write_text('已发布', encoding='utf-8')
    sealed(paths.PAPER)
    issues = deadlines.paper_issues(DAY, ACCOUNTS)
    assert len(issues) == 2 and 'A1' in issues[0] and '已封包' in issues[0]
    assert 'A2' in issues[1] and '未找到当日资料包' in issues[1]
    assert deadlines._due() == 'BOTH'
    (folder / 'summary.json').write_text('{"day":"2026-12-11"}', encoding='utf-8')
    assert deadlines._due() == 'NONE'


def test_submitted_none_and_unfinished_writes(local):
    publish()
    submitted(paper._a2_dir())
    assert deadlines._due() == 'A1'
    assert deadlines.paper_issues(DAY, ('A2',)) == []
    target = submitted(paths.PAPER)
    assert deadlines._due() == 'NONE'
    assert deadlines.paper_issues(DAY, ACCOUNTS) == []
    target.write_text('{', encoding='utf-8')
    assert deadlines._due() == 'NONE'
    assert '订单异常' in deadlines.paper_issues(DAY, ACCOUNTS)[0]
    target.rename(target.parent / 'tmpabcdefgh')
    assert deadlines._due() == 'NONE'
    assert '写入' in deadlines.paper_issues(DAY, ACCOUNTS)[0]


def test_invalid_order_and_bad_pack_do_not_trigger(local):
    publish()
    submitted(paths.PAPER, signal_day='2026-12-11')
    assert deadlines._due() == 'A2'
    submitted(paper._a2_dir(), top5_notes=[])
    issues = deadlines.paper_issues(DAY, ACCOUNTS)
    assert '信号日' in issues[0] and 'top5_notes' in issues[1]
    assert deadlines._due() == 'NONE'
    assert paths.PAPER == local / 'paper'


def test_unverifiable_pack_and_orphan_receipt(local):
    publish()
    sealed(paths.PAPER)
    (paths.PAPER / 'inputs' / DAY / '复盘.md').write_text('changed', encoding='utf-8')
    orders = paper._a2_dir() / 'orders'
    orders.mkdir(parents=True)
    (orders / f'{DAY}.receipt.json').touch()
    assert deadlines._due() == 'NONE'
    issues = deadlines.paper_issues(DAY, ACCOUNTS)
    assert '资料包异常' in issues[0] and '有回执' in issues[1]


def test_deadline_passed_during_check_and_io_error(local, monkeypatch, capsys):
    publish()
    times = iter([datetime.fromisoformat(DAY + 'T18:54:59'), datetime.fromisoformat(DAY + 'T18:55:00')])
    with monkeypatch.context() as patch:
        patch.setattr(paper, '_now', lambda: next(times))
        deadlines.main()
    assert capsys.readouterr().out == 'NONE\n'

    def denied(day):
        raise PermissionError(day)

    monkeypatch.setattr(automation, '_ready', denied)
    deadlines.main()
    assert capsys.readouterr().out == 'NONE\n'
    assert '无法读取' in deadlines.paper_issues(DAY, ACCOUNTS)[0]


def test_module_stdout_and_no_writes(tmp_path):
    proc = subprocess.run([sys.executable, '-X', 'utf8', '-m', 'ashare.deadlines'], cwd=paths.ROOT,
                          env=dict(os.environ, ASHARE_HOME=str(tmp_path)), capture_output=True, check=True, timeout=30)
    assert proc.stdout == b'NONE' + os.linesep.encode('ascii')
    assert not list(tmp_path.iterdir())
