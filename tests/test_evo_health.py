import hashlib
import json

import pytest

from ashare import evo_health, paths


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)

    def write(name, record):
        path = tmp_path/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False), encoding='utf8')
        return path

    return write


def test_cutoff_and_projection(data):
    day = '2026-12-16'
    row = dict(at=day+'T16:00:00+08:00', prospective=True, config=dict(model='gpt-6.3-astra', relay='不可展示'),
               packet=dict(date=day, facts='不可展示'), answer=dict(date=day, summary='盘面', counter='反证',
                       verify='核对', invalidate=dict(op='<', value=0)))
    path = data(f'ai-runs/{day}/close-1.json', row)
    data(f'ai-runs/{day}/close-1.review', dict(source=hashlib.sha256(path.read_bytes()).hexdigest(),
         at='2026-12-17T16:00:00Z', target='2026-12-17', up=100, down=200, spread=-100, invalidated=True))
    data(f'ai-runs/{day}/close-2.json', dict(row, prospective=False, at='2026-12-18T08:00:00+08:00'))
    stock = dict(code='sh600000', digest='a'*64, recorded='2026-12-18T05:00:00+08:00',
                 finding='不可展示', counter='反证', verify='关注')
    for version in (1, 2):
        data(f'scout-reviews/{day}/sh600000-{version}.json', stock)
    before = evo_health.inspect_day('2026-12-17')
    assert before['models'][0]['次日复核'] == before['models'][0]['回顾'] == 0
    assert '待核' in before['scores']['知识覆盖']
    after = evo_health.inspect_day('2026-12-18')
    model, = after['models']
    assert model['触发失效'] == model['回顾'] == model['事前'] == 1
    assert '1/1' in after['scores']['知识覆盖']
    assert '不可展示' not in json.dumps(after, ensure_ascii=False, allow_nan=False)


def test_blind_cost_and_simulated_stress_are_separate(data):
    day = '2026-12-17'
    metric = dict(total=2, covered=1, missing=0, errors=1, checked=5, correct=4, scored=1, wrong=1, cost=0)
    metrics = {'v1 / 回调 / 3 / 弱 / Birch': metric, 'v1 / 回调 / 3 / 强 / Birch': dict(metric, cost=17),
               'v1 / 回调 / 3 / 弱 / Maple': dict(metric, scored=0, wrong=0, cost=None)}
    order = dict(day=day, action='建仓', qty=200, filled=200, cancelled=0)
    base = dict(curve=[dict(day=day, equity=100000, cash=50000)], ledger=[order], fees=550)
    trial = dict(curve=[dict(day=day, equity=99900)], ledger=[dict(order, filled=100, cancelled=100)], fees=500)
    report = dict(day=day, panels={'开发': dict(metrics=metrics)}, stress=dict(base=base, stress=trial, difference=-100))
    data('review/盲评与成交复核.json', report)
    assert not evo_health.inspect_day('2026-12-16')['models']
    out = evo_health.inspect_day(day)
    analyst, challenge = out['models']
    assert analyst['费用'] == '17 分' and analyst['方向'] == '错 2/2'
    assert challenge['方向'] == '反方不评分' and challenge['费用'] == '待核'
    assert '待核' in out['scores']['盲评费用']
    assert '3.50%' in out['scores']['D1 模拟仓位风险']
    assert '-1.00 元' in out['scores']['D1 模拟执行']
    assert '5.50 元' in out['scores']['模拟交易费用']
    assert all(1 <= r['area'] <= 14 and 0 <= r['priority'] <= 3 for r in out['findings'])
    assert {r['area'] for r in out['findings']} == {7, 9, 10, 14}
    assert {c['kind'] for c in out['cases']} == {'失败', '策略'}
    trial['ledger'][0]['day'] = '2026-12-18'
    data('review/盲评与成交复核.json', report)
    quarantined = evo_health.inspect_day(day)
    assert '待核' in quarantined['scores']['D1 模拟执行']
    assert quarantined['models'] == out['models']


def test_damaged_report_does_not_hide_run_failure(data, tmp_path):
    data('review/盲评与成交复核.json', {'day': '2026-12-17', 'panels': []})
    data('automation/latest.json', dict(day='2026-12-19', checks={'未到期': dict(ok=False)}))
    run = dict(cmd='midday', result='error', msg='不输出错误正文', day='2026-12-17',
               start='2026-12-17 11:35:00', end='2026-12-17 11:36:00')
    records = [run, dict(run, result='skip'), dict(run, result='ok', end='2026-12-19 00:01:00')]
    (tmp_path/'runs.jsonl').write_text('\n'.join(map(json.dumps, records))+'\n{', encoding='utf8')
    files = {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}
    out = evo_health.inspect_day('2026-12-18')
    assert '跳过 1' in out['scores']['运行稳定性'] and '成功 0/1' in out['scores']['运行稳定性']
    assert '待核' in out['scores']['自动巡检'] and '待核' in out['scores']['盲评']
    assert out['cases'][0]['kind'] == '故障'
    assert run['msg'] not in json.dumps(out, ensure_ascii=False)
    assert files == {p: p.read_bytes() for p in tmp_path.rglob('*') if p.is_file()}


def test_no_archives(data):
    out = evo_health.inspect_day('2026-12-20')
    assert not out['models'] and not out['findings'] and not out['cases']
    assert all('待核' in text for text in out['scores'].values())
    with pytest.raises(ValueError):
        evo_health.inspect_day('2026-02-29')
