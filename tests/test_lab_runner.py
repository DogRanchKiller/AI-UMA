import json
import sys
from datetime import datetime

import pandas as pd
import pytest

from ashare import bars, daily, decision_feed, discover, paths, web_decision
from ashare.lab import __main__ as lab
from helpers import make_bars


def test_feed_after_success_runs_offline_stages_and_isolates_research_failure(tmp_path, monkeypatch):
    days = pd.bdate_range(end='2026-12-16', periods=70).strftime('%Y-%m-%d').tolist()
    day = days[-1]
    data = tmp_path / 'data'
    reports = tmp_path / 'reports'
    monkeypatch.setattr(paths, 'DATA', data)
    monkeypatch.setattr(paths, 'REPORTS', reports)
    monkeypatch.setattr(paths, 'HOME', paths.ROOT)
    bars.save(pd.concat([make_bars(c, [10.] * len(days), days=days) for c in ('sh600001', 'sz000001')]),
              data / 'bars.csv.gz')
    log = []
    monkeypatch.setattr(sys, 'argv', ['decision_feed'])
    monkeypatch.setattr(daily, 'log', log.append)
    monkeypatch.setattr(daily, 'load_info', lambda: None)
    monkeypatch.setattr(discover, 'build', lambda _: {'desk': {'day': day}, 'dates': days})
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(day+'T21:00').replace(tzinfo=tz)
    monkeypatch.setattr(decision_feed, 'datetime', Clock)
    monkeypatch.setattr(lab.paper, '_now', lambda: datetime.fromisoformat(day+'T16:35:00+08:00'))
    monkeypatch.setattr(decision_feed, 'refresh', lambda data, log: {})
    plan = {'day': day, 'target': '2026-12-17', 'rows': []}
    monkeypatch.setattr(web_decision, 'build', lambda data, update: {'day': day, 'stocks': {},
        'simulation': {'plan': plan, 'issue': '', 'sessions': 0}})
    monkeypatch.setattr(web_decision, 'markdown', lambda _: '决策已生成')
    decision_feed.main()
    assert log[-1].startswith('模型研究 '), log
    out = data / 'research' / 'model-lab'
    report = json.loads((out / 'latest.json').read_text(encoding='utf-8'))
    assert len(report['stages']) == 9
    assert report['stages']['9']['metrics']['base']['days'] == 0
    assert report['stages']['8']['metrics']['forward']['days'] == 0
    assert (out / 'blind' / day / 'analyst.json').exists()
    assert '尚无已实现' in (reports / '模型研究.md').read_text(encoding='utf-8')
    html = (reports / '决策.html').read_text(encoding='utf-8')
    assert report['version'][:12] in html and '五日选股对照' in html
    assert '三日选股对照' in html and '尚无留足训练和结算时间' in html
    assert 'case_index' not in html and 'p_net_positive' not in html
    assert not (data / 'decision').exists()
    with pytest.raises(ValueError, match='不一致'):
        lab.refresh(expected_day=days[-2])
    plan['day'] = days[-2]
    decision_feed.main()
    assert '模型研究未更新' in log[-1]
    assert (reports / '决策.md').read_text(encoding='utf-8') == '决策已生成'
    monkeypatch.setattr(sys, 'argv', ['decision_feed', 'offline'])
    decision_feed.main()
    assert log[-1].startswith('D1 ')


def test_only_same_day_readable_research_is_shown(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    data = {'day': '2026-12-11', 'stocks': {}}
    assert '尚未生成研究报告' in web_decision.page(data)
    file = tmp_path / 'research' / 'model-lab' / 'latest.json'
    file.parent.mkdir(parents=True)
    file.write_text('{', encoding='utf-8')
    assert '研究报告读取失败' in web_decision.page(data)
    file.write_text(json.dumps({'day': '2026-12-14', 'stages': {'6': {'summary': '未来结果'}}}), encoding='utf-8')
    page = web_decision.page(data)
    assert '与本页不同' in page and '未来结果' not in page
