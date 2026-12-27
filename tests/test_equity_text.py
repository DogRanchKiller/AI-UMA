import json

import pytest

from ashare import day_status, scorecard
from test_day_status import DAY, before_audit, home, write


OLD = '2026-12-23'
STATE = dict(day=DAY, status='正常', missing=[])


@pytest.mark.parametrize('account', [None, {}, dict(equity=20000), dict(equity=20000, curve={}),
                                     dict(equity=None, curve={DAY:None}), dict(equity=20000, curve={DAY:None})])
def test_unverified_equity_is_not_capital(account):
    current, text = scorecard.equity_text(account, DAY)
    assert current is False and '待核' in text and '20,000' not in text


def test_current_and_unvalued_end():
    assert scorecard.equity_text(dict(equity=19639.39, curve={DAY:19639.39}), DAY) == (True, '19,639.39')
    account = dict(equity=None, curve={DAY:None, OLD:19642.39, '2026-12-24':None})
    current, text = scorecard.equity_text(account, DAY)
    assert current is False and '待核' in text and OLD in text and '19,642.39' in text


@pytest.fixture
def card(before_audit):
    folder = before_audit/'scorecard'
    data = json.loads((folder/'scorecard.json').read_bytes())
    data['version'] = 'M1'
    for account in data['accounts'].values():
        account['curve'] = {DAY:20000}
    return folder, data


def test_lagged_account_both_markdowns_and_notice(card):
    folder, data = card
    data['accounts']['D1'].update(equity=19642.39, curve={OLD:19642.39}, cumulative=-.01788, filled=3)
    write(folder/'scorecard.json', data)
    new = scorecard._markdown(data)
    old_row = '|D1|19,642.39|-1.79%|+0.00%|3|0|0|'
    new_row = '|D1|旧值 19,642.39（截至 2026-12-23，当期待核）|—|—|—|—|—|'
    assert new_row in new
    old = new.replace(new_row, old_row)
    assert old == scorecard._markdown(data, legacy=True)
    for md in (old, new):
        write(folder/'成绩单.md', md)
        assert day_status.notice(STATE)[2][2][1] == 'A1 20,000.00、A2 20,000.00、D1 旧值 19,642.39（截至 2026-12-23，当期待核）'
    write(folder/'成绩单.md', old.replace('不能判断', '好过'))
    assert day_status.notice(STATE)[2][-1] == ['模拟权益及成绩单','未取到']


def test_missing_account_and_curve(card):
    folder, data = card
    del data['accounts']['A1']
    del data['accounts']['A2']['curve']
    data['accounts']['D1'] = dict(portfolio=None, reason='原件未取到')
    write(folder/'scorecard.json', data)
    md = scorecard._markdown(data)
    write(folder/'成绩单.md', md)
    text = day_status.notice(STATE)[2][2][1]
    assert '原件未取到' in md and '20,000.00' not in md
    assert text.count('待核') == 3 and '20,000.00' not in text


@pytest.mark.parametrize('problem', ['missing', 'undated', 'null', 'changed', 'invalid_date', 'boolean', 'amount_only'])
def test_simple_card_requires_three_dated_and_matching_amounts(before_audit, problem):
    folder = before_audit/'scorecard'
    data = json.loads((folder/'scorecard.json').read_bytes())
    if problem == 'missing':
        del data['accounts']['A2']
    elif problem == 'undated':
        data['through'] = None
    elif problem == 'null':
        data['accounts']['D1']['equity'] = None
    elif problem == 'invalid_date':
        data['through'] = '2026-02-30'
    elif problem == 'boolean':
        data['accounts']['D1']['equity'] = True
    elif problem == 'amount_only':
        data['accounts'] = {n: dict(equity=20000) for n in scorecard.ACCOUNTS}
    else:
        data['accounts']['D1']['equity'] = 19642.39
    write(folder/'scorecard.json', data)
    if problem != 'changed':
        write(folder/'成绩单.md', scorecard._markdown(data))
    text = day_status.notice(STATE)[2][2][1]
    assert '20,000.00' not in text and '19,642.39' not in text
    if problem == 'changed':
        assert text == '未取到'
    else:
        assert text.count('待核') == 3


def test_a2_none_with_sealed_positions_is_submitted(before_audit):
    root = before_audit/'paper-a2'
    pack = root/'inputs'/DAY
    order_file = root/'orders'/f'{DAY}.json'
    state = json.loads((pack/'state.json').read_bytes())
    manifest = json.loads((pack/'manifest.json').read_bytes())
    record = json.loads(order_file.read_bytes())
    state['positions'] = [dict(code='sh601018'), dict(code='sh603508')]
    manifest['files']['state.json'] = write(pack/'state.json', state)
    record['inputs_sha256'] = write(pack/'manifest.json', manifest)
    write(order_file, record)
    check = day_status.inspect(DAY)['checks']['交单']
    assert check['ok'] and check['detail'] == 'A1 主动空仓；A2 无新委托，仍有持仓'
