from datetime import datetime
import gzip
import json
import socket

import pytest

from ashare import link_flows, link_store, market_readiness as health, paths, sources


DAY = '2026-12-18'


class Clock(datetime):
    stamp = '2026-12-21T08:30:00+08:00'

    @classmethod
    def now(cls, tz=None):
        return cls.fromisoformat(cls.stamp).astimezone(tz)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path/'daily')
    monkeypatch.setattr(health, 'datetime', Clock)
    monkeypatch.setattr(link_flows, 'datetime', Clock)
    monkeypatch.setattr(socket.socket, 'connect', lambda *a: pytest.fail('只读检查不应联网'))


def test_empty_home_no_db_creation_or_zero_substitution(tmp_path, capsys):
    health.main([])
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'degraded' and report['latest_close'] is None
    assert report['close_day'] == DAY and report['overseas']['target'] == '2026-12-21'
    assert report['daily'][0]['flow_covered'] is None and report['daily'][0]['split'] is None
    assert 'gap' in report['links'] and not list(tmp_path.iterdir())


def test_funds_opposite_and_unverified_midday_then_pending_close(tmp_path):
    folder = paths.day_dir(DAY)
    folder.mkdir(parents=True)
    (folder/'market.csv').write_text(
        'code,name,trade_date,close,open,low,high,preclose,amount,volume,net_main,pct\n'
        f'sh600000,浦发银行,{DAY},10,10,10,10,10,100000,100,50,0\n', encoding='utf8')
    (folder/'source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    (folder/'midday_source.txt').write_text(sources.SINA_SOURCE, encoding='utf8')
    (folder/'midday.csv').write_text('code,name,pct,amount,net_main\nsh600000,浦发银行,0,50000,100\n',
                                    encoding='utf8')
    (folder/'summary.json').write_text(json.dumps(dict(day=DAY, flow_source='新浪')), encoding='utf8')
    path = tmp_path/'review/p0-1217/pc-probe.json.gz'
    path.parent.mkdir(parents=True)
    probe = dict(flow=dict(status=200, start='2026-12-19T01:00:00+08:00',
                           rows=[dict(date=DAY, price=10, mainNetIn=-5000)]))
    path.write_bytes(gzip.compress(json.dumps(probe).encode()))
    report = health.build()
    assert report['latest_close'] == DAY and report['daily'][0]['split'] is None
    assert report['flow_comparisons'][DAY][0]['opposite'] == 1
    assert any('方向存在冲突' in gap for gap in report['gaps'])
    (folder/'rebuild_snapshot.pending').touch()
    pending = health.build()
    assert pending['latest_close'] is None and not pending['flow_comparisons']


def test_overseas_local_close_and_peer_asof_are_separate(tmp_path, monkeypatch):
    root = tmp_path/'overseas'
    root.mkdir()
    (root/'us.INX.csv').write_text('date,open,close\n2026-12-17,10,11\n2026-12-18,11,12\n')
    sector = tmp_path/'research/evo-r9/sector.csv'
    sector.parent.mkdir(parents=True)
    sector.write_text('signal,asof,code,peers,relative\n2026-12-17,2026-12-16,sh600000,20,1\n'
                      '2026-12-18,2026-12-18,sh600000,20,1\n2026-12-21,2026-12-18,sz000001,20,2\n')
    current = health.build()
    assert current['overseas']['comparable'] == 1
    assert current['peers']['latest'] == '2026-12-17' and current['peers']['matched'] == 0
    monkeypatch.setattr(Clock, 'stamp', '2026-12-19T05:29:59+08:00')
    early = health.build()['overseas']
    assert early['comparable'] == 0 and early['sources']['us.INX']['latest'] == '2026-12-17'


def test_readonly_trial_sample_replay_and_damaged_evidence(tmp_path, monkeypatch):
    (tmp_path/'info.csv').write_text('code\nsh600000\nsz000001\nsz000002\n')
    folder = tmp_path/'trial'
    file = folder/'links.sqlite'
    monkeypatch.setattr(link_store, 'now', lambda: '2026-12-18T15:10:00+08:00')
    with link_store.database(folder) as db:
        rec = link_store.Recorder(db, DAY)
        quotes = {c: dict(quote_time='15:00:00') for c in ('sh600000', 'sz000001')}
        rec.call('quote/tencent', lambda: list(quotes), requested=2, measure=len)
        snapshot = dict(expected=2, received=2, quotes=quotes, missing=[], conflicts=[])
        for mode in ('live', 'replay'):
            link_store.publish(db, dict(day=DAY, mode=mode, slot='close', snapshot=snapshot,
                                        evidence=rec.evidence, events=rec.events, issues=[]))
    before = file.read_bytes()
    report = health.build(links_db=file)
    assert file.read_bytes() == before and report['latest_close'] is None
    assert report['links']['live']['limited'] and report['links']['replay']['received'] == 2
    assert report['links']['latest_attempts'][0]['received'] == 2
    assert any('部分样本' in gap for gap in report['gaps'])
    with link_store.database(folder) as db:
        with db:
            db.execute('DELETE FROM objects WHERE digest=?', (rec.events[0]['digest'],))
    assert 'gap' in health.build(links_db=file)['links']['live']


def test_later_publication_cannot_hide_last_visible_report_or_attempt(tmp_path, monkeypatch):
    folder = tmp_path/'trial'
    with link_store.database(folder) as db:
        for minute, count in [(10, 2), (20, 1)]:
            monkeypatch.setattr(link_store, 'now', lambda: f'2026-12-18T15:{minute}:00+08:00')
            rec = link_store.Recorder(db, DAY)
            quotes = {c: dict(quote_time='15:00:00') for c in ('sh600000', 'sz000001')[:count]}
            rec.call('quote/tencent', lambda: list(quotes), requested=count, measure=len)
            snapshot = dict(expected=count, received=count, quotes=quotes, missing=[], conflicts=[])
            link_store.publish(db, dict(day=DAY, mode='live', slot='close', snapshot=snapshot,
                                        evidence=rec.evidence, events=rec.events, issues=[]))
    past = health._links(folder/'links.sqlite', datetime.fromisoformat('2026-12-18T07:10:00Z'), 3)
    assert past['live']['received'] == past['latest_attempts'][0]['received'] == 2
