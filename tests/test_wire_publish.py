import json
import os

import pandas as pd
import pytest

from ashare import daily, paths
from test_daily import _at, _pool_has, _snap, env, TODAY


def test_live_pack_requires_consistent_files_and_recovers(env, monkeypatch):
    snap = _snap(pct=(10., 10., -1.))
    _pool_has(monkeypatch, TODAY, snap)
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
    monkeypatch.setattr(daily, 'take_snapshot', lambda *a: (snap, '东财'))
    published = []
    monkeypatch.setattr(daily.online, 'publish', lambda data, log, pages: published.append(data) or True)
    daily.close(now=_at(TODAY, 15, 40))
    d = paths.day_dir(TODAY)
    old = (paths.REPORTS/'盘中.html').read_bytes()
    picks, summary = d/'picks.csv', d/'summary.json'
    frame, saved = daily._read_csv(picks), summary.read_bytes()
    published.clear()
    for bad in (frame.iloc[:1], frame.iloc[::-1], pd.concat([frame, frame]), frame.assign(close=float('inf')),
                frame.assign(boards=float('inf')), frame.assign(name=None)):
        daily._write_csv(bad, picks)
        assert not daily.refresh_live()
    daily._write_csv(frame, picks)
    for text in ('{', '[]', '{"day":"2000-01-01"}'):
        daily._write_text(text, summary)
        assert not daily.refresh_live()
    assert not published and (paths.REPORTS/'盘中.html').read_bytes() == old
    summary.write_bytes(saved)
    assert daily.refresh_live() and len(published) == 1
    assert [r['code'] for r in published[0]['lists']] == frame.code.tolist()


def test_interrupted_recap_holds_note_until_same_batch(env, monkeypatch):
    snap = _snap()
    _pool_has(monkeypatch, TODAY, snap)
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
    monkeypatch.setattr(daily, 'take_snapshot', lambda *a: (snap, '东财'))
    published = []
    monkeypatch.setattr(daily.online, 'publish', lambda data, log, pages: published.append(data) or True)
    daily._write_text('旧页', paths.REPORTS/'最新.html')
    with monkeypatch.context() as m:
        m.setattr(daily, 'write_doc_pages', lambda *_: (_ for _ in ()).throw(OSError('中断')))
        with pytest.raises(OSError):
            daily.close(now=_at(TODAY, 15, 40))
    daily.add_note('close', '本轮点评', now=_at(TODAY, 15, 50))
    assert not published and daily._notes()['items'][0]['text'] == '本轮点评'
    marker = paths.day_dir(TODAY)/'published.txt'
    daily._write_text('等盘中页', marker)
    assert not daily.refresh_live() and not published
    daily.close(now=_at(TODAY, 18))
    assert published[-1]['notes'] == daily._notes() and marker.read_text('utf-8') == '已发布'
    before = len(published)
    read_data = daily.live_data
    def change_during_pack(pages):
        data = read_data(pages)
        daily._write_text('待发布', marker)
        return data
    monkeypatch.setattr(daily, 'live_data', change_during_pack)
    assert not daily.refresh_live() and len(published) == before


def test_upgrade_after_info_lock_rebuilds_summary(env, monkeypatch):
    snap = _snap()
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **k: None)
    _pool_has(monkeypatch, TODAY, snap)
    monkeypatch.setattr(daily, 'take_snapshot', lambda *a: (snap.assign(net_main=float('nan')), '腾讯（无主力资金、无行业）'))
    daily.close(now=_at(TODAY, 15, 40))
    path = paths.day_dir(TODAY) / 'summary.json'
    assert json.loads(path.read_text('utf-8'))['net_main'] is None
    monkeypatch.setattr(daily, 'take_snapshot', lambda *a: (snap, '东财'))
    with monkeypatch.context() as m, daily.INFO.open('rb'), pytest.raises(PermissionError):
        if os.name != 'nt':
            # POSIX 允许替换打开的文件，只在实际提交 info.csv 时模拟拒写。
            replace = os.replace
            def deny_info(src, dst):
                if dst == daily.INFO:
                    raise PermissionError(dst)
                return replace(src, dst)
            m.setattr(os, 'replace', deny_info)
        daily.close(now=_at(TODAY, 18))
    assert daily._read_csv(path.with_name('market.csv')).net_main.notna().all()
    daily.close(now=_at(TODAY, 18, 10))
    assert json.loads(path.read_text('utf-8'))['net_main'] is not None


def test_evening_snapshot_failure_uses_same_day_archive_to_repair_pool(env, monkeypatch):
    snap = _snap().assign(net_main=float('nan'))
    monkeypatch.setattr(daily, '_catch_up', lambda *a, **kw: None)
    monkeypatch.setattr(daily, 'take_snapshot', lambda *a: (snap, daily.sources.QQ_SOURCE))
    _pool_has(monkeypatch, TODAY, snap)
    pool = daily.sources.pool
    with monkeypatch.context() as m:
        def partial(kind, day):
            if kind == 'zb':
                raise daily.sources.PoolError('离线')
            return pool(kind, day)
        m.setattr(daily.sources, 'pool', partial)
        daily.close(now=_at(TODAY, 15, 40))
    directory = paths.day_dir(TODAY)
    assert 'zb' in json.loads((directory/'summary.json').read_text('utf-8'))['pool_missing']
    def down(*a):
        raise OSError('报价断线')
    monkeypatch.setattr(daily, 'take_snapshot', down)
    assert daily.close(now=_at(TODAY, 18)) == TODAY
    assert 'zb' not in json.loads((directory/'summary.json').read_text('utf-8'))['pool_missing']
    assert '升级快照失败' in paths.LOG.read_text('utf-8')
    daily._write_csv(snap.assign(trade_date='2001-01-01'), directory/'market.csv')
    with pytest.raises(OSError, match='报价断线'):
        daily.close(now=_at(TODAY, 18))
