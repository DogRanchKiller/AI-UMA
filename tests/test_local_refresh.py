import json
import sys
from datetime import datetime

import pytest

from ashare import (automation, daily, decision_feed, decision_sim, local_refresh, paths,
                    trend_research, web_research, web_study)
from test_discover import archive


refresh_live = daily.refresh_live


def test_missing_research_completes_local_then_rebuilds_version(close_batch,monkeypatch):
    day = close_batch
    monkeypatch.setattr(paths,'SITE_KEY',paths.DATA/'site_key.json')
    paths.SITE_KEY.touch()
    daily._write_text('事后',paths.REPORTS/f'{day}-事后复盘.html')
    daily._write_text('决策',paths.REPORTS/'决策.html')
    if hasattr(daily.brief, 'seal_value'):
        monkeypatch.setattr(daily.brief,'seal_value',lambda *args:None)
    monkeypatch.setattr(daily.brief,'record',lambda *args:None)
    monkeypatch.setattr(paths,'copy_dir',lambda:None)
    assert not refresh_live()
    assert (paths.day_dir(day)/'published.txt').read_text('utf8')=='已发布'
    assert 'AI研究' in daily.status()['online']['msg']
    before = embedded('盘中','page-data')['pages_v']
    pending = paths.DATA/'online_repack.pending'
    pending.unlink()
    web_research.write()
    assert '手机仍待重新打包发布' in (paths.REPORTS/'历史.html').read_text('utf8')
    after = embedded('盘中','page-data')['pages_v']
    assert pending.is_file() and before != after == daily._live_payload()[0]['pages_v']


@pytest.fixture
def close_batch(archive, monkeypatch):
    days, _ = archive
    day = days[-1]
    monkeypatch.setattr(paths, 'HOME', paths.ROOT)
    for name, rel in [('LOG', 'run.log'), ('BARS', 'bars.csv.gz'), ('NOTES', 'notes.json'),
                      ('PICKS', 'picks.csv'), ('TRACK', 'track.csv'), ('PAPER', 'paper')]:
        monkeypatch.setattr(paths, name, paths.DATA / rel)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(day + 'T21:40').replace(tzinfo=tz)

    for module in (daily, web_research, decision_feed):
        monkeypatch.setattr(module, 'datetime', Clock)

    def forbidden(*args, **kwargs):
        pytest.fail('本机刷新不应采集、发布、封存或记账')

    # 财富简报没有主站的估值封存入口。
    if hasattr(daily.brief, 'seal_value'):
        monkeypatch.setattr(daily.brief, 'seal_value', forbidden)
    for module, name in [(daily, 'refresh_live'), (daily.online, 'publish'), (daily.frozen, 'update'),
                         (daily.brief, 'record'), (decision_sim, '_save'),
                         (decision_feed, 'refresh'), (decision_feed.net, 'get_json')]:
        monkeypatch.setattr(module, name, forbidden)
    folder = paths.day_dir(day)
    daily._write_text('list,code,name,close,boards\n', folder / 'picks.csv')
    daily._write_text('等盘中页', folder / 'published.txt')
    for name in (day, '最新'):
        daily._write_text('同一批复盘', paths.REPORTS / f'{name}.html')
    daily._write_text('旧页', paths.REPORTS / '盘中.html')
    return day


def embedded(page, key):
    return automation._embedded((paths.REPORTS / f'{page}.html').read_text('utf-8'), key)


def test_independent_research_scope(close_batch,monkeypatch):
    monkeypatch.setattr(paths,'HOME',paths.DATA)
    (paths.HOME/'private_jobs_enabled').touch()
    assert 'AI研究' not in daily._live_payload()[1]
    (paths.HOME/'research_pages_enabled').touch()
    with pytest.raises(daily.MissingResearch,match='事后复盘'):
        daily._live_payload()
    for name in ('决策','AI研究',f'{close_batch}-事后复盘'):
        daily._write_text(name,paths.REPORTS/f'{name}.html')
    data,pages = daily._live_payload()
    assert data['recoveredDay']==close_batch and set(daily.online.RESEARCH_CHANNELS)<=pages.keys()


def test_independent_morning_needs_research_authorization(tmp_path, monkeypatch):
    from ashare import premarket
    monkeypatch.setattr(paths, 'HOME', tmp_path)
    monkeypatch.setattr(paths, 'REPORTS', tmp_path/'reports')
    calls = []
    monkeypatch.setattr(automation, '_call', lambda *args: calls.append(args))
    monkeypatch.setattr(premarket.overseas, 'refresh', lambda: calls.append('indices') or {})
    monkeypatch.setattr(daily, 'write_discover_page', lambda log: daily.reports_only.get())
    for key in ('private_jobs', 'research_pages', 'publish'):
        (tmp_path/f'{key}_enabled').touch()
    morning = datetime(2026, 12, 18, 8, 15)
    automation.run('morning', morning)
    assert calls == [('ashare', 'reveal')]
    (tmp_path/'research_jobs_enabled').touch()
    with pytest.raises(RuntimeError, match='未授权'):
        premarket.main()
    assert local_refresh.main() == 1
    (tmp_path/'formal_enabled').touch()
    with monkeypatch.context() as early:
        early.setattr(local_refresh, 'main', lambda: pytest.fail('指数更新不应触发页面生成'))
        assert premarket.main(indices_only=True) == 0 and calls[-1] == 'indices'
    automation.run('morning', morning)
    assert calls[-1] == ('ashare.premarket',)
    assert premarket.main() == 0 and calls[-1] == 'indices'
    assert not daily.reports_only.get()


def test_local_rebuild_only_changes_reports_and_uses_one_close(close_batch):
    day = close_batch

    def files():
        return {f: f.read_bytes() for f in paths.DATA.rglob('*')
                if f.is_file() and not f.is_relative_to(paths.REPORTS)}

    before = files()
    assert local_refresh.main() == 0
    assert files() == before and not daily.reports_only.get()
    assert embedded('发现', 'discover-data')['dates'][-1] == day
    assert embedded('决策', 'desk-data')['day'] == day
    assert embedded('个股分析', 'stock-data')['day'] == embedded('行情问答', 'evidence')['day'] == day
    home = embedded('盘中', 'page-data')
    assert home['day'] == home['brief']['day'] == day
    assert home['brief']['cover']['total'] == 4 and len(home['watchBase']) == 4
    assert home['pages_v'] == daily._live_payload()[0]['pages_v']
    assert day in embedded('AI研究', 'records')
    assert f'data-date="{day}"' in (paths.REPORTS / '专项研究.html').read_text('utf-8')
    assert 'AI研究.html' in (paths.REPORTS / '盘中.html').read_text('utf-8')
    assert '专项研究.html' in (paths.REPORTS / 'AI研究.html').read_text('utf-8')


def test_close_defers_home_and_feed_rebuilds_with_new_valuation(close_batch, monkeypatch):
    day = close_batch
    assert daily.write_discover_page(print)
    assert day in embedded('AI研究', 'records') and (paths.REPORTS / '专项研究.html').exists()
    assert (paths.REPORTS / '盘中.html').read_text('utf-8') == '旧页'
    daily._write_text('已发布', paths.day_dir(day) / 'published.txt')
    feed = dict(day=day, updated=day+'T20:46', reports={}, news={}, funds={}, quotes={'sh600001': {'pe': 15}})
    daily._write_text(json.dumps(feed), paths.DATA / 'decision' / f'{day}.json')
    monkeypatch.setattr(sys, 'argv', ['decision_feed', 'offline'])
    monkeypatch.setattr(trend_research, 'refresh', lambda *_: '已核')
    decision_feed.main()
    assert embedded('行情问答', 'evidence')['updated'] == '20:46'
    assert embedded('盘中', 'page-data')['brief']['cover']['pe'] == 1


def test_rebuild_reports_failure_and_preserves_previous_page(close_batch, monkeypatch, capsys):
    def fail(days):
        raise ValueError('资料损坏')

    old = paths.REPORTS / '专项研究.html'
    daily._write_text('上一版', old)
    monkeypatch.setattr(web_study, 'page', fail)
    assert local_refresh.main() == 1
    assert '专项研究更新失败：ValueError: 资料损坏' in capsys.readouterr().out
    assert old.read_text('utf-8') == '上一版'
    assert close_batch in embedded('AI研究', 'records')
    assert embedded('盘中', 'page-data')['day'] == close_batch
