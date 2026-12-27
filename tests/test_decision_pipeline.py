import json
import sys
from datetime import datetime
from unittest.mock import patch

import pytest

from ashare import (company, daily, day_status, decision_feed, decision_sim, discover, paths,
                    strategy_review, trend_research, web_decision)
from ashare.lab import __main__ as lab
from test_discover import archive


@pytest.fixture
def batch(archive, monkeypatch):
    days, info = archive
    day, code = days[-1], 'sh600001'
    root = paths.DATA / 'decision'
    monkeypatch.setattr(paths, 'HOME', paths.DATA)
    monkeypatch.setattr(paths, 'LOG', paths.DATA / 'run.log')
    (paths.HOME / 'private_jobs_enabled').touch()
    daily._write_text(f'list,code\nbreakout,{code}\n', paths.day_dir(day) / 'picks.csv')
    feed = dict(day=day, updated=day+'T20:46', reports={}, news={code: dict(rows=[])},
                funds={}, quotes={code: dict(pe=15, pb=2)})
    daily._write_text(json.dumps(feed), root / f'{day}.json')

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(day+'T20:55+08:00').astimezone(tz)

    monkeypatch.setattr(decision_feed, 'datetime', Clock)
    monkeypatch.setattr(decision_sim, 'datetime', Clock)
    monkeypatch.setattr(trend_research, 'refresh', lambda *_: '已核')
    return day, info, root


@pytest.mark.parametrize('mode', ['normal', 'core', 'gap'])
def test_refresh_reuses_d1_even_when_lab_redraws(batch, monkeypatch, mode):
    from ashare import automation, dialogue

    day, _, root = batch
    if mode == 'core':
        (paths.HOME / 'core_only_enabled').touch()
        monkeypatch.setattr(day_status, 'close_check', lambda _: (True, ''))
    elif mode == 'gap':
        for flag in ('formal', 'research_jobs'):
            (paths.HOME / f'{flag}_enabled').touch()
        pending = root / 'D1/plans/2025-12-31.json'
        prior = dict(day='2025-12-30', target='2025-12-31', version=2, rows=[], sealed='2025-12-30T21:00+08:00')
        daily._write_text(json.dumps(prior), pending)
        monkeypatch.setattr(decision_feed, '_seal_scan', lambda *_: None)
    monkeypatch.setattr(sys, 'argv', ['decision_feed'])
    monkeypatch.setattr(decision_feed, 'refresh', lambda *_: decision_feed.read(day))
    monkeypatch.setattr(automation, '_audit', lambda *_: [])
    monkeypatch.setattr(dialogue, 'refresh', lambda: None)
    monkeypatch.setattr(lab, 'refresh', lambda **kw: '模型研究完成')
    with (patch.object(decision_sim, 'report', wraps=decision_sim.report) as report,
          patch.object(web_decision, 'page', wraps=web_decision.page) as page):
        decision_feed.main()
    assert report.call_count == 1 and report.call_args.kwargs['update'] == (mode != 'gap')
    assert page.call_count == (1 if mode == 'core' else 2)
    saved = json.loads((root / 'research' / f'{day}.json').read_bytes())
    plan, = (root / 'D1/plans').glob('*.json')
    rendered = page.call_args.args[0]
    if mode == 'gap':
        assert '2025-12-31 待结算' in rendered['simulation']['issue']
        assert plan == pending and json.loads(plan.read_bytes()) == prior
        assert not (root / 'D1/book').exists()
    else:
        assert rendered['simulation']['plan'] == json.loads(plan.read_bytes())
    assert rendered['autoResearch'] == saved


def test_display_failure_preserves_research_and_offline_rebuild_is_read_only(batch, monkeypatch):
    day, info, root = batch

    def fail(*args):
        raise ValueError('公司展示资料损坏')

    monkeypatch.setattr(sys, 'argv', ['decision_feed', 'settle'])
    with monkeypatch.context() as m, patch.object(decision_sim, 'report', wraps=decision_sim.report) as report:
        m.setattr(web_decision, 'build', lambda *a, **kw: pytest.fail('主命令绕回兼容入口'))
        m.setattr(company, 'build', fail)
        with pytest.raises(ValueError, match='公司展示资料损坏'):
            decision_feed.main()
        assert report.call_count == 1 and report.call_args.kwargs['update']

    plan, = (root / 'D1/plans').glob('*.json')
    saved = json.loads((root / 'research' / f'{day}.json').read_bytes())
    assert saved['source'] == json.loads(plan.read_bytes())['dataTime'] == day+'T20:46'
    assert saved['count'] == saved['checked'] == 1
    assert set(saved['groups']) == set(strategy_review.METHODS)
    assert 'D1 ' + day in paths.LOG.read_text('utf8')

    original = {p: p.read_bytes() for p in root.rglob('*.json')}
    monkeypatch.setattr(sys, 'argv', ['decision_feed', 'offline'])
    monkeypatch.setattr(strategy_review, 'save', lambda *_: pytest.fail('只读重建写研究'))
    monkeypatch.setattr(decision_sim, '_save', lambda *_: pytest.fail('只读重建写 D1'))
    decision_feed.main()
    preview = web_decision.build(discover.build(info))
    assert preview['autoResearch'] == saved
    assert (paths.REPORTS / '决策.md').read_text('utf8') == web_decision.markdown(preview)
    assert {p: p.read_bytes() for p in root.rglob('*.json')} == original
