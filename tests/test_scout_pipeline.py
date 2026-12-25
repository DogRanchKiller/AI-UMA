import json
from datetime import datetime, timedelta

import pytest

from ashare import (ai_relay, paths, review_receipts, scout_archive as store,
                    scout_eligibility as gate, scout_pipeline as pipeline)
from test_scout_eligibility import _strategy
from test_scout_independent import A, DAY, TARGET, market


@pytest.fixture
def sealed(market, monkeypatch):
    discovery, clock = market
    (paths.HOME / 'relay_enabled').touch()
    gate.record('strategy', _strategy() | {'group': '首板'})
    clock[0] += timedelta(seconds=1)
    discovery['desk']['stocks'][A]['r60'] = -2
    version = store.freeze(DAY, 'seal', discovery=discovery)
    grant = dict(id='test', version=version, analyst='Birch', challenger='Maple',
                 study='甲模型', review='乙模型', allow_cost=True)
    calls, changes = [], {}
    models = {'Birch': '甲模型', 'Maple': '乙模型'}
    monkeypatch.setattr(ai_relay, 'settings', lambda *, reviewer: dict(model=models[reviewer]))

    def relay(instruction, packet, *, reviewer, receipt, timeout):
        calls.append((reviewer, packet))
        model = models[reviewer]
        meta = dict(model=model, actual_model=model, model_version='1', id=reviewer, context_id=reviewer)
        answer = dict(day=DAY, code=A, version=version, finding='当日放量', counter='同行不足',
                      quote='首板 · 首板', verdict='继续研究', verify='复查成交量')
        if reviewer == 'Maple':
            meta.update(changes.get('meta', {}))
            answer.update(quote='近 60 日仍下跌', counter='长期趋势偏弱')
            answer.update(changes.get('answer', {}))
        review_receipts.record_response(receipt, meta)
        return answer

    monkeypatch.setattr(ai_relay, '_ask', relay)
    return grant, calls, changes, clock


def _minute(clock):
    clock[0] = datetime.fromisoformat(TARGET + 'T09:34:10+08:00')
    folder = paths.DATA / 'minute' / TARGET / 'slots'
    folder.mkdir(parents=True)
    row = dict(name='甲', quote_at='20261224093402', collected_at=TARGET+'T09:34:03+08:00',
               price=10, ask=10.01, ask_volume=3, volume=1000, amount=1000000, issues=[], preclose=10, limit_up=11)
    (folder / '0934.json').write_bytes(store._encode(dict(day=TARGET, minute='09:34', source='腾讯', rows={A: row})))


def test_close_and_minute_require_matching_approvals(sealed, market):
    from ashare import decision_feed, scout_minute

    grant, calls, _, clock = sealed
    discovery, _ = market
    decision_feed._seal_scan(DAY, lambda _: None, discovery)
    assert not calls
    folder = paths.HOME/'scout-approvals'/grant['version']
    folder.mkdir(parents=True)
    (folder/'grants.json').write_bytes(store._encode({A: grant}))
    decision_feed._seal_scan(DAY, lambda _: None, discovery)
    assert len(calls) == 2
    _minute(clock)
    slot = clock[0].replace(second=0)
    plan = dict(day=TARGET, codes=[A], reconstructed=False)
    scout_minute.include(plan, {A:'甲'}, 60)
    scout_minute.publish(plan, slot)
    assert not scout_minute.read(DAY, grant['version'])['plans']
    draft = json.loads(next(paths.DATA.rglob('plan-*.json')).read_bytes())['drafts'][A]
    draft.update(fee=530, stop=960, monitor=True, until=TARGET+'T09:49:10+08:00',
                 risk=dict(passed=True, reviewer='复核人', basis='核对盘口和成本'))
    (folder/'20261224-0934.json').write_bytes(store._encode({A:draft}))
    scout_minute.publish(plan, slot)
    value = scout_minute.read(DAY, grant['version'])
    assert not value['reasons'] and not value['plans'][A]['reasons']
    assert len(calls) == 2


def test_preflight_and_no_retroactive_strategy(sealed, monkeypatch):
    grant, calls, _, clock = sealed
    monkeypatch.setattr(ai_relay, 'settings', lambda **_: pytest.fail('未授权时不得读取配置'))
    for args in ({}, dict(grants={A: grant | {'allow_cost': False}}), dict(grants={A: grant | {'review': '甲模型'}}),
                 dict(grants={A: grant | {'id': 'missing'}})):
        result = pipeline.review(DAY, **args)
        assert result['stocks'][A]['reasons'] and result['stocks'][A]['status'] == '待核'
    clock[0] += timedelta(seconds=2)
    gate.record('strategy', _strategy() | {'group': '首板'})
    assert '晚于封存' in pipeline.review(DAY, grants={A: grant})['stocks'][A]['reasons'][0]
    with pytest.raises(ValueError, match='双模型授权'):
        store.run(DAY, grant['version'], A, 'review')
    assert not calls and not list(paths.DATA.rglob('event-*.json'))
    assert json.loads(next(paths.DATA.rglob('review-*.json')).read_bytes())['stocks'][A]['reasons']


@pytest.mark.parametrize('changes', [dict(meta=dict(actual_model='甲模型')), dict(meta=dict(context_id='Birch')),
                                     dict(meta=dict(id='Birch')), dict(meta=dict(model_version='')),
                                     dict(answer=dict(quote='首板 · 首板')), dict(answer=dict(counter='同行不足')),
                                     dict(answer=dict(verdict='存疑'))])
def test_insufficient_receipts_cannot_qualify_or_trigger_retry(sealed, changes):
    grant, calls, patch, clock = sealed
    patch.update(changes)
    for _ in range(2):
        assert pipeline.review(DAY, grants={A: grant})['stocks'][A]['reasons']
    assert len(calls) == 2
    assert not store.results(store.first_seal(DAY), clock[0].date())['states'][A]['ready']
    _minute(clock)
    assert not pipeline.plan(DAY)['drafts']
    with pytest.raises(ValueError):
        gate.prepare(DAY, grant['version'], A, 'test')


def test_review_rechecks_original_strategy_without_backdating_suspension(sealed):
    grant, _, _, clock = sealed
    pipeline.review(DAY, grants={A: grant})
    strategy = next(gate._strategy_dir('test').glob('*.json'))
    _minute(clock)
    gate.record('strategy', _strategy() | {'group': '首板', 'status': 'paused'})
    data = store.first_seal(DAY)
    assert store.results(data, clock[0].date())['states'][A]['ready']
    assert not pipeline.plan(DAY)['drafts']
    strategy.rename(strategy.with_suffix('.missing'))
    state = store.results(data, clock[0].date())['states'][A]
    assert not state['ready'] and '缺本机策略准入凭证' in state['reasons']


def test_market_plan_binds_latest_quote_and_real_risk_review(sealed):
    grant, calls, _, clock = sealed
    assert pipeline.review(DAY, grants={A: grant})['stocks'][A]['status'] == '事前复核通过'
    assert calls[0][1] == calls[1][1] and 'answer' not in calls[1][1]
    assert pipeline.plan(DAY)['reasons']
    _minute(clock)
    report = pipeline.plan(DAY)
    assert report['stocks'][A]['reasons'] and 'digest' not in report
    draft = report['drafts'][A]
    assert draft['price'] == 1001 and draft['rank'] == 1 and '长期趋势偏弱' in draft['fit']
    check = draft | dict(fee=530, stop=960, monitor=True, until=TARGET+'T09:49:10+08:00',
                         risk=dict(passed=True, reviewer='专人', basis='核对盘口和成本'))
    for change in [dict(quote='过期'), dict(stop=930), dict(fee=0), dict(risk=dict(passed=False))]:
        assert 'digest' not in pipeline.plan(DAY, checks={A: check | change})
    assert not list(gate._plan_dir(store.first_seal(DAY)).glob('*.json'))
    assert pipeline.plan(DAY, checks={A: check})['digest']
    data, today = store.first_seal(DAY), clock[0].date()
    result = gate.evaluate(data, store.results(data, today), today)
    assert not result['reasons'] and not result['plans'][A]['reasons'] and not result['plans'][A]['add']
    assert pipeline.plan(DAY, checks={A: check})['reasons'] and len(calls) == 2
