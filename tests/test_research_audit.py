import json

import pytest

from ashare import research_audit as audit


def case(day, code, vote, net, end='2026-12-21'):
    answers = [dict(reviewer=name, p_net_positive=vote if role == 'analyst' else None, cost=2,
                    evidence='r1=2.5。量能可能不足。', risk='vx=0.8', invalidate='次日跌破均线')
               for name, role in audit.review.ROLES.items()]
    return dict(case_id=day+code, code=code, task='突破', date=day, horizon=1, answers=answers,
                market='强', version='v', facts=dict(r1=2.5, vx=.8), verified=True, exit=end, net_pct=net)


def test_facts_retract_direction_retry_cost_and_sampling():
    c = case('2026-12-17', 'A', .9, -4)
    a, b, challenge = c['answers']
    a.update(evidence='r1=9。vx=0.8。', risk='无')
    b.update(p_net_positive=.1, evidence='缺少指标')
    c['answers'].append(dict(a, p_net_positive=.1))
    result = audit.evaluate([c], '2026-12-21')
    first, second, counter = result['metrics'].values()
    assert first['total'] == first['errors'] == first['omitted'] == first['wrong'] == 1
    assert first['cost'] == 4 and first['accuracy'] == .5 and first['brier'] == pytest.approx(.81)
    assert second['unsupported'] == 1 and second['wrong'] == counter['abstain'] == 0
    assert result['details'][0]['priority'][:3] == ['高置信错误', '撤回错误事实', '方向分歧']
    assert result['details'][0]['lines'][0]['refs'][0]['value'] == 2.5
    assert sum('随机抽查' in r['priority'] for r in result['details']) == 1
    a['p_net_positive'] = None
    early = audit.evaluate([c], '2026-12-18')
    assert not early['comparisons'] and sum(m['abstain'] for m in early['metrics'].values()) == 1
    assert all(m['brier'] is None for m in early['metrics'].values())


def test_chinese_direction_and_ambiguous_number():
    reply = dict(evidence='5日跌幅2.345%，收盘高出20日均线0.391%。波动2.345%。',
                 risk='成交量为此前5日均量的0.931倍。', invalidate='若跌破5日线')
    lines = audit.sentences(reply, dict(r5=-2.345, gap_ma20=-.391, vx=.931))
    assert [r['status'] for r in lines] == ['事实错误', '待核', '一致', '失效条件']
    assert lines[0]['refs'][0]['status'] == '一致' and lines[0]['refs'][1]['value'] == -.391


def test_same_task_lag_weekend_permutation_and_common_denominator():
    rows = [case('2026-12-18', 'A', .2, None), case('2026-12-18', 'B', .8, None),
            case('2026-12-21', 'A', .8, 4, '2026-12-23'), case('2026-12-21', 'B', .2, -2, '2026-12-23'),
            case('2026-12-21', 'C', .1, 90, '2026-12-23')]
    group = audit.evaluate(rows, '2026-12-23')['comparisons'][0]
    assert group['n'] == 2 and group['means'] == [1, 2, -1, 0]
    assert group['shared'][0]['lag'] == '2026-12-18A' and group['shared'][0]['shuffle'] == '2026-12-21B'
    rows[0]['version'] = 'other'
    assert sum(g['n'] for g in audit.evaluate(rows, '2026-12-23')['comparisons']) == 1


def test_blinded_reanswer_swaps_material_not_horizon_and_drops_abstention():
    rows = [case('2026-12-17', code, .6, 4) for code in ('sh600001', 'sh600002')]
    for i, row in enumerate(rows):
        row.update(horizon=(1, 3)[i], facts=dict.fromkeys(audit.FIELDS, i), previous=dict.fromkeys(audit.FIELDS, 10+i))
    packet, links = audit.controls(rows)
    assert len(packet['answers']) == 6 and 'sh600001' not in json.dumps(packet)
    a, b = links.values()
    assert [packet['facts'][key]['r1'] for key in a['keys']] == [0, 10, 1]
    assert {q['horizon'] for q in packet['answers'] if q['case_id'] in a['keys']} == {1}
    replies = {name:[dict(q, reviewer=name, evidence='依据', risk='反例', invalidate='条件',
                   p_net_positive=None if q['case_id'] == b['keys'][0] else .2 if q['case_id'] == a['keys'][2] else .7)
                   for q in packet['answers']] for name in audit.ANALYSTS}
    assert not audit.control_scores(rows, packet, links, replies, '2026-12-18')
    result = audit.control_scores(rows, packet, links, replies, '2026-12-21')
    assert len(result) == 1 and result[0]['returns'] == [4, 4, 4, 0]


def test_actual_delayed_exit_purges_and_final_is_hidden():
    days = [f'{i:03}' for i in range(150)]
    rows = [dict(date='000', exit='059', horizon=20), dict(date='038', exit='060', horizon=20),
            dict(date='060', exit='121', horizon=60), dict(date='120', exit='145', horizon=20)]
    groups, stats = audit.partition(rows, days)
    assert groups == {'开发': rows[:1], '验证': [], '留验': []} and stats == dict(purged=2, hidden=1)
    assert audit.partition(rows, days, open_final=True)[0]['留验'] == rows[-1:]


def test_future_injection_and_morning_immutable(tmp_path):
    with pytest.raises(ValueError, match='未来'):
        audit.check_facts({'r1':2, 'y20':99}, {'r1':2, 'y20':99})
    with pytest.raises(ValueError, match='截断'):
        audit.check_facts({'r1':2}, {'r1':9})
    code = 'sh600376'
    folder = tmp_path/'daily'/'2026-12-16'
    folder.mkdir(parents=True)
    (folder/'market.csv').write_text('trade_date,code,close,volume\n2026-12-16,sh600376,3.17,120\n')
    first = audit.morning(tmp_path, '2026-12-17 09:00', [code])
    assert first[code]['close'] == 3.17
    (tmp_path/'decision').mkdir()
    late = dict(day='2026-12-17', updated='2026-12-17T16:00', news={code:dict(rows=[dict(day='2026-12-17', title='晚间公告')])},
                reports={code:dict(period='2026-09-30', published='2026-12-17', profit=100000000)})
    (tmp_path/'decision/2026-12-17.json').write_text(json.dumps(late), encoding='utf8')
    assert first == audit.morning(tmp_path, '2026-12-17 09:00', [code])
    assert '晚间公告' in str(audit.trend_company.build(tmp_path, '2026-12-17', [code]))
