import json
import sys
from contextlib import contextmanager
from datetime import datetime

import pandas as pd
import pytest

from ashare import bars, daily, decision_feed, discover, model_checkpoint, paths, resource_guard, web_decision
from ashare.lab import __main__ as lab, environment, learning, strategies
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
    monkeypatch.setattr(decision_feed, 'settle', lambda data, update: {'day': day, 'stocks': {},
        'simulation': {'plan': plan, 'issue': '', 'sessions': 0}})
    monkeypatch.setattr(decision_feed, 'research', lambda *_: None)
    monkeypatch.setattr(web_decision, 'build_from_settlement', lambda data, settled: settled)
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


@pytest.fixture
def model_batch(tmp_path, monkeypatch):
    days = pd.bdate_range(end='2026-12-16', periods=108).strftime('%Y-%m-%d').tolist()
    data = tmp_path / 'data'
    monkeypatch.setattr(paths, 'DATA', data)
    monkeypatch.setattr(paths, 'REPORTS', tmp_path / 'reports')
    monkeypatch.setattr(paths, 'HOME', paths.ROOT)
    monkeypatch.setattr(lab.paper, '_now', lambda: datetime.fromisoformat(days[-1]+'T16:00+08:00'))
    bars.save(pd.concat([make_bars(f'sh60000{k}', [round(12 + i*(k-2)*.01, 2) for i in range(len(days))],
                                   days=days) for k in range(5)]), data / 'bars.csv.gz')
    return lab.sample.load()


def test_resume_exact_report_rechecking_external_stages(model_batch, monkeypatch):
    ctx = model_batch
    root = ctx['out']
    latest, text = root / 'latest.json', paths.REPORTS / '模型研究.md'
    daily._write_text('{"day":"2026-12-15"}', latest)
    daily._write_text('上一批', text)
    calls = []
    active = []

    @contextmanager
    def guard(job):
        active.append(job)
        try:
            yield
        finally:
            active.pop()

    def load():
        assert active == ['model']
        return dict(ctx)

    def trace(name, compute):
        def run(batch):
            calls.append(name)
            if name == 'review' and calls.count(name) == 1:
                raise RuntimeError('中途退出')
            return compute(batch)
        return run

    monkeypatch.setattr(resource_guard, 'heavy', guard)
    monkeypatch.setattr(lab.sample, 'load', load)
    for name in lab.STAGES:
        module = lab.import_module(f'.{name}', lab.__package__)
        monkeypatch.setattr(module, 'run', trace(name, module.run))
    with pytest.raises(RuntimeError, match='中途退出'):
        lab.refresh()
    assert not active and lab.paper._read(latest) == {'day': '2026-12-15'}
    assert text.read_text(encoding='utf-8') == '上一批'
    assert not (root/'blind').exists() and not (root/'versions').exists()
    lab.refresh()
    assert not active and calls[7:] == ['attribution', 'flow_events', 'position', 'review', 'iteration', 'adaptive']
    first = latest.read_bytes(), text.read_bytes()
    report = lab.paper._read(latest)
    assert report['stages']['6']['paired'] and report['stages']['7']['case_index']
    seal = root/'blind'/ctx['day']/'seal.json'
    original = seal.read_bytes()
    # 独立目录冷跑，完整 JSON 和正文均须逐字节一致；封存后再次执行仍重查答卷和前向账。
    with monkeypatch.context() as m:
        m.setattr(lab.sample, 'load', lambda: dict(ctx, out=root/'cold'))
        m.setattr(paths, 'REPORTS', paths.REPORTS/'cold')
        lab.refresh()
        assert ((root/'cold/latest.json').read_bytes(), (paths.REPORTS/'模型研究.md').read_bytes()) == first
    monkeypatch.setattr(lab.paper, '_now', lambda: datetime.fromisoformat(ctx['day']+'T21:30+08:00'))
    lab.refresh()
    assert (latest.read_bytes(), text.read_bytes()) == first and seal.read_bytes() == original
    assert len(lab.paper._read(root/'versions/registry.json')['runs']) == 2
    assert all(calls.count(name) == 2 for name in ('environment', 'strategies', 'learning'))


def test_stage_keys_include_exact_values_runtime_and_code(model_batch, monkeypatch):
    ctx = dict(model_batch, version=lab.version())
    panel = ctx['panel']
    stages = (environment, strategies, learning)

    def check(expected):
        cache = lab.Checkpoints(ctx)
        calls = []
        for module in stages:
            name = module.__name__.split('.')[-1]
            def compute(batch):
                calls.append(name)
                return module.run(batch)
            result = cache.run(name, compute, ctx)
            assert result == module.run(ctx)
        assert calls == expected

    all_three = ['environment', 'strategies', 'learning']
    check(all_three)
    check([])
    panel.loc[0, 'vx'] += 1e-13
    check(['learning'])
    panel.loc[0, 'end1'] = None
    check(['strategies'])
    panel.loc[0, 'y5'] += 1e-12
    check(all_three)
    ctx['calendar'] = ctx['calendar'][1:]
    check(all_three)
    ctx['version'] = 'new'
    check(all_three)
    monkeypatch.setattr(model_checkpoint.challengers, 'available', lambda lines: {})
    monkeypatch.setattr(model_checkpoint, '_models', lambda: ([], {'test': 'changed'}))
    check(['learning'])
    bad = ctx['out']/'checkpoints'/'environment.json'
    saved = lab.paper._read(bad)
    saved['body'] = '{}'
    daily._write_text(json.dumps(saved), bad)
    check(['environment'])


def test_publication_error_or_older_batch_keeps_last_report(model_batch, monkeypatch):
    ctx = model_batch
    latest, text = ctx['out']/'latest.json', paths.REPORTS/'模型研究.md'
    daily._write_text('{"day":"2026-12-15"}', latest)
    daily._write_text('旧版正文', text)
    write = daily._write_text

    def failed(payload, path):
        if path == latest:
            raise OSError('正式结果写入失败')
        write(payload, path)

    monkeypatch.setattr(daily, '_write_text', failed)
    with pytest.raises(OSError, match='正式结果写入失败'):
        lab.refresh()
    assert lab.paper._read(latest) == {'day': '2026-12-15'} and text.read_text(encoding='utf-8') == '旧版正文'
    write('{"day":"2026-12-17"}', latest)
    with pytest.raises(ValueError, match='禁止用旧批次覆盖'):
        lab.refresh()
    assert len(lab.paper._read(ctx['out']/'versions/registry.json')['runs']) == 1
