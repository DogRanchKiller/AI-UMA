from copy import deepcopy

import pytest

from ashare.next_day_plan import build_plan, observation_gate, plan_lines, sellable_before_open

DAY = '2026-11-25'
A, B = 'sh601963', 'sz301399'
OBS = dict(date=DAY, score_date=DAY, score_age=0, gate=True, matches=[dict(code=B)])
BOOK = dict(as_of=DAY, mode='step', queue_state='booked', cash=100, positions=[], pending_signal_date=DAY,
            pending_target=dict(date=DAY, risk_on=True, buy=[dict(code=A, weight_pct=10)]))


@pytest.mark.parametrize('change', [{'gate': None}, {'gate': 1}, {'score_age': 20}, {'score_date':'2026-11-26'}, {'date':'2026-11-24'}])
def test_unknown_or_stale_observation_blocks_actions(change):
    obs = {**OBS, **change}
    assert observation_gate(obs, DAY) == 'unknown'
    assert not build_plan(obs, BOOK)['actions']


def test_only_booked_targets_become_conditional_buys():
    plan = build_plan(OBS, BOOK)
    assert [(a['side'], a['code']) for a in plan['actions']] == [('buy', A)]
    assert plan['execution_date'] is None
    assert '高开' in ''.join(plan_lines(plan))


@pytest.mark.parametrize('queue', ['preview', 'none', None])
def test_no_actions_without_booked_target(queue):
    plan = build_plan(OBS, {**BOOK, 'queue_state': queue, 'mode':'advice'})
    assert plan['actions'] == [] and '只读预演' in ''.join(plan_lines(plan))


def test_closed_and_unknown_do_not_invent_liquidation():
    paper = deepcopy(BOOK)
    paper['positions'] = [dict(code=B,shares=100,entry_date=DAY)]
    gate = {**OBS,'gate':False}
    assert not build_plan(gate,paper)['actions']
    paper['pending_target'].update(risk_on=False,buy=[])
    assert build_plan(gate,paper)['actions'][0]['side'] == 'sell'
    del paper['positions'][0]['entry_date']
    assert build_plan(gate,paper)['actions'][0]['side'] == 'hold'


def test_full_position_and_same_day_sale():
    paper = {**BOOK, 'cash':0, 'positions':[dict(code=A,shares=100,entry_date=DAY)]}
    assert build_plan(OBS,paper)['actions'][0]['side'] == 'hold'
    assert not sellable_before_open(DAY, DAY)
    assert sellable_before_open(DAY, '2026-11-26')
    assert build_plan(None,{})['status'] == 'unavailable'


def test_gate_conflict_consumes_todays_target_without_reversing_yesterdays_fill(monkeypatch):
    from pathlib import Path
    from runpy import run_path
    from ashare.paper import Account

    api = run_path(str(Path(__file__).resolve().parents[1] / 'scripts/16_paper_trade.py'))
    step = api['step']
    prior = '2026-11-24'
    target = dict(date=DAY, risk_on=True, buy=[dict(code=A, weight_pct=100)])
    rows = {d: dict(open='10', close='10', volume='1000', adj_factor='1') for d in (prior, DAY)}
    monkeypatch.setitem(step.__globals__, 'bars', lambda *args: rows)
    monkeypatch.setitem(step.__globals__, 'candidate', lambda *args: (target, '当期信号'))
    state = dict(last_day=prior, pending={**target, 'date': prior}, account=Account(10000, 10000).to_dict())
    result = step(state, None, None, DAY, watch_gate='closed')
    assert [(t['code'], t['signal_date'], t['execution_date']) for t in result['buys']] == [(A, prior, DAY)]
    assert state['pending'] is None and result['positions'][0]['entry_date'] == DAY
    replay = step(state, None, None, DAY, watch_gate='open')
    assert state['pending'] is None and replay['cash'] == result['cash']


@pytest.mark.parametrize('entry', [None, DAY, 'invalid', '2026-11-26'])
def test_actual_exit_requires_prior_buy_date(entry):
    from pathlib import Path
    from runpy import run_path
    from ashare.paper import Account

    settle = run_path(str(Path(__file__).resolve().parents[1] / 'scripts/16_paper_trade.py'))['settle']
    pos = dict(shares=100, cost=10, basis=1000, factor=1, entry_date=entry, benchmark_units=None)
    account = Account(1000, 0, positions={A: pos})
    after, trades, notes = settle(account, dict(date='2026-11-24', risk_on=False, buy=[]),
                                 {A: 10}, {}, {A: 1}, DAY, None)
    assert not trades and after.positions[A]['shares'] == 100 and after.cash == 0
    assert 'T+1' in ''.join(notes)


def test_cli_open_argument_cannot_replace_current_watch(monkeypatch, capsys):
    import json
    from pathlib import Path
    from runpy import run_path

    api = run_path(str(Path(__file__).resolve().parents[1] / 'scripts/16_paper_trade.py'))
    main = api['main']
    observed = []

    def dry_run(day, **kwargs):
        observed.append(kwargs['watch_gate'])
        return {**BOOK, 'as_of': day}

    env = main.__globals__
    monkeypatch.setitem(env, 'run', dry_run)
    args = ['--as-of', DAY, '--advice', '--watch-gate', 'open', '--plan', '--json']
    for history in ([], [{**OBS, 'rule_version': 2, 'date': '2026-11-24'}],
                    [{**OBS, 'rule_version': 2, 'gate': False}], [{**OBS, 'rule_version': 2}]):
        monkeypatch.setitem(env, 'load_history', lambda db: history)
        main(args)
        result = json.loads(capsys.readouterr().out)
        if observed[-1] == 'unknown':
            assert not result['next_day_plan']['actions']
        else:
            assert [a['code'] for a in result['next_day_plan']['actions']] == [A]
    assert observed == ['unknown', 'unknown', 'unknown', 'open']
