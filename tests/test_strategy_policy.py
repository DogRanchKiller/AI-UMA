from copy import deepcopy
from datetime import date, timedelta
import json

import pytest

from ashare import evo_governance, quote_followup, radar, strategy_policy as policy


DAY = '2026-12-26'


def batches(start, n, hold=1, stage='training'):
    rows = []
    for i in range(n):
        day = date.fromisoformat(start) + timedelta(days=(hold + 2) * i)
        rows.append(dict(n=1, start=str(day), end=str(day + timedelta(days=hold+1)),
                         net=1., base=.3, market=.2, stress=.6, drawdown=0.,
                         nav=[1.] * hold + [1.01], filled=1, market_missing=0, marked_locked=0))
        if stage == 'training':
            rows[-1]['codes'] = ['sh600001']
        else:
            rows[-1]['signal'] = dict(stage=stage, day=str(day), at=f'{day}T15:40:00+08:00', codes=['sh600001'])
    return rows


def record(hold=1):
    return dict(version='old', spec={'rule': {'hold': hold}}, registered='2024-12-31',
                training=batches('2022-01-01', 60, hold), independent=batches('2025-01-01', 20, hold, 'independent'),
                forward=batches('2026-01-01', 20, hold, 'forward'), criteria=evo_governance.criteria(),
                paused=False, retired=False, active=False, level=3, reason='最新一期前向净收益未过线')


def test_no_single_veto_or_rewriting():
    v = record()
    v['training'][0].update(nav=[.8, 1.01], drawdown=20.)
    v['forward'][-1].update(net=-1., stress=-1.4, drawdown=1., nav=[1., .99])
    original = deepcopy(v)
    result = policy.assess(v, DAY)
    assert result['evidence']['stages']['training']['stats']['drawdown'] == pytest.approx(20)
    assert result['evidence']['study_fit'] and result['evidence']['passed']
    assert result['health']['latest']['net'] == -1 and result['health']['alerts']
    assert result['original']['reason'] == v['reason'] and v == original
    assert result['account']['status'] == '待核' and not result['formal']


@pytest.mark.parametrize('stage,level', [('training', 1), ('independent', 2), ('forward', 3)])
@pytest.mark.parametrize('change', ['aggregate', 'missing', 'mismatch'])
def test_governance_requires_individual_nav_paths(stage, level, change):
    v = record()
    v.update(owner='研究员', engine='测试引擎', counter='同日市场')
    v['spec'].update(id='case', name='合成', reason='三段验证')
    rows = v[stage]
    if change == 'aggregate':
        rows[0]['n'] = len(rows)
        del rows[1:]
    elif change == 'missing':
        del rows[0]['nav']
    else:
        rows[0]['nav'][-1] = 1.2
    assert evo_governance.assess(v, DAY)['level'] == level


def test_review_requires_current_independent_proof_and_visible_inputs():
    v = record()
    v.update(owner='研究员', engine='测试引擎', counter='同日市场', independent_review=True)
    v['spec'].update(id='case', name='合成', reason='三段验证')
    for stage in policy.MINIMUM:
        for row in v[stage]:
            day = row['start']
            row['invested_ratio'] = .35
            row['signal'] = dict(stage=stage, day=day, codes=['sh600001'], at=day+'T15:40:00+08:00',
                                 universe_at=day+'T15:00+08:00', collected_at=day+'T07:40Z',
                                 listing_status='正常上市', adjustment_at=day+'T15:00+08:00')

    def check():
        return policy.assess(v, DAY, attempted_versions=1)['evidence']

    assert '独立复核待完成' in check()['review_issues']
    v['review'] = dict(version=v['version'], reviewer='独立方', trusted=True, passed=True,
                       reason='已查证', samples=evo_governance.evidence(v), at=DAY)
    result = check()
    assert result['review_ready'] and result['stages']['training']['stats']['cash_occupancy'] == pytest.approx(.35)
    last = v['forward'][-1]
    last['signal']['published_at'] = last['start']+'T07:41Z'
    assert 'forward 含决策后可见资料' in check()['review_issues']
    assert '独立复核待完成' in check()['review_issues']
    last['signal']['published_at'] = last['start']+'T07:39'
    del last['invested_ratio']
    result = check()
    assert 'forward 资料时刻或时区待核' in result['review_issues']
    assert result['stages']['forward']['stats']['cash_occupancy'] is None
    assert result['stages']['forward']['stats']['entry_allocation'] == 1


@pytest.mark.parametrize('stage', ['training', 'independent', 'forward'])
def test_minimum_per_stage(stage):
    v = record()
    v[stage].pop()
    result = policy.assess(v, DAY)['evidence']
    assert not result['passed'] and '样本不足' in result['stages'][stage]['issues'][0]


@pytest.mark.parametrize('stage', ['independent', 'forward'])
def test_missing_signal_even_with_twenty_profitable_batches(stage):
    v = record()
    for row in v[stage]:
        row['codes'] = row.pop('signal')['codes']
    with pytest.raises(ValueError, match='signal'):
        policy.assess(v, DAY)


@pytest.mark.parametrize('bad', [dict(codes=[]), dict(codes=['sz000001', 'sz000001']),
                                 dict(codes=['sz300001']), dict(stage='training'), dict(day='2026-01-02'),
                                 dict(at='2026-01-03T09:00:00+08:00')])
def test_reject_invalid_seal(bad):
    v = record()
    v['forward'][0]['signal'].update(bad)
    with pytest.raises(ValueError):
        policy.assess(v, DAY)


def test_settled_signal_only_and_duplicate_codes_and_fills():
    v = record()
    row = v['forward'][0]
    row.update(filled=0, net=0., stress=0., nav=[1., 1.])
    v['forward'][1]['signal']['codes'].append('sz000001')
    v['forward'][1].update(filled=2, codes=['sh600001', 'sz000001'])
    e = policy.assess(v, DAY, attempted_versions=15)['evidence']
    stats = e['stages']['forward']['stats']
    assert e['passed'] and e['attempted_versions'] == 15
    assert (stats['n'], stats['filled'], stats['unfilled_batches']) == (20, 20, 1)
    row['codes'] = ['sz000001']
    with pytest.raises(ValueError, match='代码'):
        policy.assess(v, DAY)
    row.update(codes=['sh600001'], filled=2)
    with pytest.raises(ValueError, match='成交只数'):
        policy.assess(v, DAY)


@pytest.mark.parametrize('key,value,issue', [('stress', 0., '压力'), ('base', 1., '四榜'), ('market', 2., '市场')])
def test_stress_and_controls(key, value, issue):
    v = record()
    for row in v['independent']:
        row[key] = value
    s = policy.assess(v, DAY)['evidence']['stages']['independent']
    assert not s['passed'] and issue in s['issues'][0]


def test_one_winner_cannot_carry_a_stage():
    v = record()
    for row in v['forward'][1:]:
        row.update(net=0., nav=[1., 1.], base=0., market=0., stress=-.01)
    stage = policy.assess(v, DAY)['evidence']['stages']['forward']
    assert stage['stats']['net'] > 0 and stage['stats']['trimmed_n'] == 19
    assert stage['issues'] == ['去顶收益缺失或非正']


def test_horizon_and_cross_stage_reuse():
    v = record(10)
    assert policy.assess(v, DAY)['evidence']['passed']
    v['forward'][0]['start'] = v['independent'][-1]['end']
    with pytest.raises(ValueError, match='重叠'):
        policy.assess(v, DAY)
    v['forward'] = batches('2026-01-01', 20)
    with pytest.raises(ValueError, match='周期'):
        policy.assess(v, DAY)


def test_registration_and_aggregate_boundaries():
    v = record()
    v['registered'] = v['independent'][0]['start']
    with pytest.raises(ValueError, match='独立|independent'):
        policy.assess(v, DAY)
    v = record()
    v['forward'][0]['n'] = 20
    with pytest.raises(ValueError, match='非单批'):
        policy.assess(v, DAY)


def test_known_history_is_not_independent(tmp_path, capsys):
    v = record()
    entry = dict(rule=v['spec']['rule'], level=1, independent=0, forward=0,
                 history=dict(evo_governance._summary(v['training']), gate='回撤超限', drawdown=25),
                 holdout=dict(evo_governance._summary(v['independent']), gate='历史数值过线'))
    path = tmp_path / 'results.json'
    original = json.dumps({'strategies': {'old': entry}})
    path.write_text(original, encoding='utf8')
    policy.main(['--input', str(path), '--day', DAY, '--version', 'old'])
    result, = json.loads(capsys.readouterr().out)
    assert result['original']['gates']['history'] == '回撤超限'
    assert result['evidence']['study_fit'] and not result['evidence']['passed']
    assert 'independent' not in result['evidence']['stages']
    assert path.read_text(encoding='utf8') == original


def plan():
    return dict(capital=2_000_000, equity=2_000_000, peak=2_000_000, cash=200_000, available=100_501,
                price=1000, qty=100, stop=950, stock_risk=0, portfolio_risk=0, paused=False,
                limits_bp=dict(single=50, stock=150, portfolio=200))


def test_cash_fees_lots_and_existing_risk():
    p = plan()
    fit = policy.account_fit(p)
    assert (fit['required'], fit['buy_fee'], fit['sell_fee']) == (100_501, 501, 549)
    assert fit['used']['single'] == 6050 and fit['status'] == '执行待核'
    assert fit['stop_pct'] == 5 and fit['estimated_loss_at_stop'] == 6050
    assert all(k in fit['assumption'] for k in ('跳空', '跌停', 'T+1'))
    p.update(available=100_500, stock_risk=24_000, portfolio_risk=34_000)
    issues = policy.account_fit(p)['issues']
    assert all(any(label in i for i in issues) for label in ('可用资金', '单股累计', '组合'))
    p.update(qty=201)
    issues = policy.account_fit(p)['issues']
    assert any('整手' in i for i in issues) and any('单笔' in i for i in issues)


def test_only_explicit_pause_blocks_account_fit():
    p = plan()
    p.update(equity=1_860_000)
    result = policy.account_fit(p)
    assert result['pause_pct'] is None and not result['paused'] and not result['beyond_target']
    assert result['status'] == '执行待核' and result['drawdown'] == 7
    p.update(equity=1_790_000)
    result = policy.account_fit(p)
    assert result['beyond_target'] and not result['paused']
    p.update(equity=1_940_000, paused=True, manual_resume=False)
    assert policy.account_fit(p)['paused']
    p.update(manual_resume=True)
    assert not policy.account_fit(p)['paused']


def test_execution_is_per_delay_and_does_not_grant_access():
    p = plan()
    p['delays'] = {'5': dict(tradable=True, price=999, depth=100), '10': dict(tradable=True, price=999, depth=99)}
    assert '深度不足' in policy.account_fit(p)['estimates']['10']
    p['delays'].update({'10': p['delays']['5'], '15': p['delays']['5']})
    result = policy.assess(record(), DAY, account=p)
    assert result['account']['status'] == '执行待核' and not result['formal']
    assert not result['account']['observations']


@pytest.fixture
def followup(tmp_path):
    folder = tmp_path / '2026-12-11'
    code = 'sz000001'
    event = dict(at='09:30:20', received='09:30:28', on=[4], price=10)
    radar._save(dict(day=folder.name, codes=['sh600001']), folder/'plan.json')
    radar._save(dict(day=folder.name, groups=[[]], start=0), folder/'radar-base.json')
    radar._save(dict(day=folder.name, through='09:45', stocks={code: dict(outside=True, events=[event])}),
                folder/'radar.json')
    through, due = quote_followup.targets(folder, ['sh600001'])
    for hm, items in due.items():
        quote_followup.allocate(items, ['sh600001'], [], 60)
        q = dict(name='甲', price=9.99, preclose=10, limit_up=11, ask=10.00, ask_volume=3,
                 volume=100, amount=100000, issues=[], quote_at='20261211'+hm.replace(':', '')+'28',
                 collected_at=f'{folder.name}T{hm}:32+08:00')
        quote_followup.save(folder, hm, through, items, {code: q})
    p = dict(plan(), code=code, qty=300, cash=350000, available=340000, stop=980,
             trigger=dict(code=code, day=folder.name, received=event['received']))
    return folder, p


def test_cli_replays_quotes_without_claiming_fills(followup, tmp_path, capsys):
    folder, p = followup
    (tmp_path/'account.json').write_text(json.dumps(p), encoding='utf8')
    (tmp_path/'input.json').write_text(json.dumps(record()), encoding='utf8')
    policy.main(['--input', str(tmp_path/'input.json'), '--account', str(tmp_path/'account.json'),
                 '--followup', str(folder), '--day', DAY])
    result, = json.loads(capsys.readouterr().out)
    fit = result['account']
    assert fit['status'] == '限价预算内，成交待核' and not result['formal']
    assert [r['elapsed_seconds'] for r in fit['observations'].values()] == [300, 600, 900]
    assert all((r['price'], r['depth'], r['required']) == (1000, 300, 300503) for r in fit['observations'].values())
    assert policy.account_fit(dict(p, available=300502), followup=folder)['status'] == '不适配'


@pytest.mark.parametrize('second,usable', [(18, True), (28, False)])
def test_followup_uses_first_full_window_and_limits_receipt_time(followup, second, usable):
    folder, p = followup
    code = p['code']
    # 09:30:28 触发，原档早 10 秒。下一分钟恰好轮到该股。
    radar._save(dict(day=folder.name, groups=[[], [code], [], [], []], start=0), folder/'radar-base.json')
    path = folder/'followup/0935.json'
    slot = json.loads(path.read_bytes())
    raw = slot['rows'][code]['quote']
    raw['quote_at'] = '20261211093518'
    radar._save(slot, path)
    later = dict(raw, quote_at='20261211093612', collected_at=f'2026-12-11T09:36:{second:02d}+08:00')
    radar._save(dict(day=folder.name, minute='09:36', source='腾讯', rows={code: later}), folder/'radar/0936.json')
    fit = policy.account_fit(p, followup=folder)
    sample = fit['observations']['5']
    assert ('required' in sample) == usable
    if usable:
        assert (sample['target_minute'], sample['minute'], sample['elapsed_seconds']) == ('09:35', '09:36', 344)
        assert fit['status'] == '限价预算内，成交待核'
    else:
        assert fit['status'] == '执行待核'


@pytest.mark.parametrize('code', [None, 'sz000002'], ids=['missing', 'mismatch'])
def test_followup_requires_explicit_matching_plan_code(followup, code):
    folder, p = followup
    if code is None:
        del p['code']
    else:
        p['code'] = code
    fit = policy.account_fit(p, followup=folder)
    assert fit['status'] == '执行待核' and not fit['observations']
    assert all('待核' in status for status in fit['delays'].values())
    assert any('计划代码' in issue for issue in fit['issues'])


@pytest.mark.parametrize('bad', [dict(code='sz000002'), dict(day='2026-12-10'), dict(received='09:30:27'),
                                 dict(at='09:30:18'), dict(on=[5])])
def test_mismatched_event_cannot_supply_quotes(followup, bad):
    folder, p = followup
    p['trigger'].update(bad)
    fit = policy.account_fit(p, followup=folder)
    assert fit['status'] == '执行待核' and not fit['observations']


@pytest.mark.parametrize('change', [dict(quote_at='20261211093527'), dict(ask_volume=0), dict(ask_volume=True),
                                    dict(ask=10.01), dict(ask_volume=2), dict(ask=0), dict(preclose=None),
                                    dict(limit_up=None), dict(code='sz000002'), dict(backfilled=True)])
def test_only_raw_evidence_can_support_budget(followup, change):
    folder, p = followup
    radar._save(quote_followup.replay(folder), folder/'quote-followup.json')
    path = folder/'followup/0935.json'
    slot = json.loads(path.read_bytes())
    slot['rows']['sz000001']['quote'].update(change)
    radar._save(slot, path)
    p['delays'] = {'5': dict(tradable=True, price=999, depth=500)}
    fit = policy.account_fit(p, followup=folder)
    assert fit['status'] == '执行待核' and 'required' not in fit['observations']['5']
    assert fit['observations']['10']['depth'] == 300 and 'estimates' not in fit
