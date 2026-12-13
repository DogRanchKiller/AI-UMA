"""阶段 7：只用合成行情和测试答卷。"""

import json

import pandas as pd

from ashare.lab import review


DAY = '2026-11-02'


def _context(n=1):
    rows, candidates = [], []
    for i in range(n):
        code = f'{600001 + i}'
        rows.append(dict(date=DAY, code=code, close=12, r1=1, r5=2, r20=3, r60=4, vx=float('nan'),
                         ma5=12, ma20=10, ma60=9, high20=11, low20=8, atr=.6, is_limit=True,
                         listed=True, y3=99.999, end3='2026-11-06'))
        candidates.append(dict(code=code, strategy='保密策略', horizon=3, reason='保密原因'))
    return dict(day=DAY, panel=pd.DataFrame(rows), results={'3': {'candidates': candidates}}, reviews=[])


def _answer(template, name, p):
    return dict(template, reviewer=name, p_net_positive=p, evidence='测试依据', risk='测试反例', invalidate='测试条件')


def test_blind_snapshot_is_bounded_repeatable_and_separate_from_local_key():
    ctx = _context(7)
    candidates = ctx['results']['3']['candidates']
    candidates.insert(1, dict(candidates[0], strategy='另一策略'))
    candidates.append(dict(candidates[0], code='601999'))
    panel_before = ctx['panel'].copy()
    result = review.run(ctx)
    pd.testing.assert_frame_equal(ctx['panel'], panel_before)
    assert result['metrics']['tasks'] == 5 and result['metrics']['missing'] == 1
    assert result['checks'] == [] and result['metrics']['scores'] == {}
    packets = result['packets']
    raw = json.dumps(packets, ensure_ascii=False, allow_nan=False)
    for hidden in ('600001', '保密', '99.999', '2026-11-06', 'listed', 'end3', 'y3'):
        assert hidden not in raw
    a = packets['analyst']['answers'][0]
    assert a['reviewer'] == '' and a['p_net_positive'] is None
    assert packets['challenge']['answers'][0] == dict(a, role='challenge')
    assert result['case_index'][a['case_id']]['strategies'] == ['保密策略', '另一策略']
    facts = packets['analyst']['facts'][a['case_id']]
    assert facts['is_limit'] is True and facts['vx'] is None
    assert facts['gap_ma20'] == 20 and facts['atr_pct'] == 5
    ctx['panel']['y3'] = -9
    ctx['panel']['end3'] = None
    ctx['reviews'] = [_answer(a, 'A', .9)]
    current = review.run(ctx)
    assert current['packets'] == packets
    assert current['checks'][0]['net_pct'] is None
    assert current['metrics']['scored'] == 0


def test_cross_check_same_stock_different_horizons_and_rejection_counts():
    ctx = _context()
    candidates = ctx['results']['3']['candidates']
    candidates.append(dict(candidates[0], horizon=1))
    packets = review.run(ctx)['packets']
    a, b = packets['analyst']['answers']
    challenge = packets['challenge']['answers'][0]
    ctx['reviews'] = [
        _answer(a, 'A', .8), _answer(a, 'B', .2), _answer(a, 'C', None), _answer(challenge, '反方', None),
        _answer(b, 'A', .7), _answer(b, 'D', .1), _answer(dict(b, role='challenge'), 'd', None),
        _answer(a, 'X', True), _answer(a, 'Y', float('nan')), _answer(challenge, 'Z', .9),
        _answer(a, 'M', 1.1), dict(_answer(a, 'N', .5), risk=' '), None,
        dict(_answer(a, 'G', .3), date='2026-11-03'), dict(_answer(a, 'H', .3), horizon=5),
    ]
    result = review.run(ctx)
    json.dumps(result, allow_nan=False)
    m = result['metrics']
    assert m['accepted'] == 5 and m['rejected'] == {'invalid': 7, 'unmatched': 1, 'duplicate': 2}
    assert m['opposed'] == m['comparable'] == m['challenged'] == 1
    other, first = result['checks']
    assert first['spread'] == .6 and first['has_challenge'] and first['answers'][-1]['risk'] == '测试反例'
    assert other['spread'] is None and other['opposed'] is None


def test_historical_brier_uses_only_realized_net_and_excludes_missing_or_abstentions():
    ctx = _context(6)
    templates = review.run(ctx)['packets']['analyst']['answers']
    ctx['reviews'] = [_answer(a, 'A', p) for a, p in zip(templates, [.8, .4, .8, .8, .8])]
    ctx['reviews'] += [_answer(templates[0], 'B', None), _answer(templates[1], 'B', .5)]
    ctx['day'] = '2026-11-09'
    ctx['results'] = {}
    ctx['panel']['end3'] = ['2026-11-09', '2026-11-06', '2026-11-10', None, '2026-11-06', DAY]
    ctx['panel']['y3'] = [1, 0, -2, -1, float('nan'), 5]
    result = review.run(ctx)
    json.dumps(result, allow_nan=False)
    m = result['metrics']
    assert m['tasks'] == 0 and m['scored'] == 3
    assert m['scores'] == {'A': {'n': 2, 'brier': .1}, 'B': {'n': 1, 'brier': .25}}
    assert m['comparable'] == 1 and m['opposed'] == 0
    assert [c['net_pct'] for c in result['checks']] == [1, 0, None, None, None]
    assert '不是事前封存' in ''.join(result['lines'])


def test_empty_panel_does_not_create_a_review_or_impute_returns():
    ctx = _context()
    a = review.run(ctx)['packets']['analyst']['answers'][0]
    ctx.update(panel=pd.DataFrame(), reviews=[_answer(a, 'A', .5)])
    result = review.run(ctx)
    assert result['packets']['analyst']['answers'] == []
    assert result['metrics']['rejected']['unmatched'] == result['metrics']['missing'] == 1
    assert not result['checks']
