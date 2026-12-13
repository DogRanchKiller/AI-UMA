import json
from datetime import datetime

import pandas as pd
import pytest

from ashare import __main__ as cli
from ashare import daily, duel, paths, user_picks, web_history
from test_user_picks import A, B, C, D, DAYS, _day, _lock, inbox, store  # noqa: F401

DAY, NEXT = DAYS[:2]
LISTS = {'ladder': [A, B], 'first': [A, C, D]}


def _at(day, at):
    return datetime.fromisoformat(f'{day}T{at}+08:00')


def _seal(day=DAY, *, seal=200, net=20, hour='16:00'):
    _day(day, LISTS, {'day': day})
    rows = {key: pd.DataFrame([dict(code=c, name='示例' + c[-1], close=10, amount=100, seal_fund=seal,
                                   net_main={A: net, B: 10, C: -1, D: 8}[c], net_pm=-1 if c == B else None)
                               for c in LISTS.get(key, [])], columns=['code', 'name', 'close', 'amount', 'seal_fund',
                                                                     'net_main', 'net_pm']) for key in user_picks.ORDER}
    return duel.prepare({'day': day}, rows, {A: '10:15'}, {}, None, [], _at(day, hour))


def _submit(box, public, picks, at, day=DAY, **kw):
    _lock(box, day, LISTS, picks, at.isoformat(timespec='seconds'), schema=2, duel=public, **kw)


def _collect(box, at):
    return user_picks.collect(print, box, at)


def test_only_commitment_until_both_lock_then_first_reveal_is_final(inbox, monkeypatch):
    public = _seal()
    assert set(public) == {'packet', 'commit', 'at'}
    seed = json.loads((duel._folder(DAY) / (public['commit'] + '.json')).read_text(encoding='utf-8'))
    assert not {'chosen', 'picks', 'reasons'} & seed.keys()
    t = _at(DAY, '19:00')
    assert duel.reveal(print, t) == 0
    assert duel.review(now=t)['nights'][0]['status'] == 'waiting'
    _submit(inbox, public, [B], _at(DAY, '17:00'))
    _submit(inbox, public, [A, C], _at(DAY, '18:00'))
    assert _collect(inbox, t) == 2
    assert _seal(hour='19:30') == public
    waiting = duel.review(now=t)['nights'][0]
    assert waiting['status'] == 'ready' and 'stocks' not in waiting
    assert duel.reveal(print, t) == 1
    n = duel.review(now=t)['nights'][0]
    assert [(s['code'], s['group']) for s in n['stocks']] == [(A, 'both'), (C, 'mine'), (D, 'machine')]
    assert n['status'] == 'pending' and n['rule'] == duel.RULE
    _submit(inbox, public, [D], _at(DAY, '20:00'))
    at = _at(DAY, '21:00')
    _collect(inbox, at)
    assert _seal(net=0, hour='21:00') == {'revealed': True}
    monkeypatch.setattr(duel, '_choose', lambda rows: pytest.fail('揭晓后不能重算机器名单'))
    assert duel.reveal(print, at) == 0
    final = duel.review(now=at)['nights'][0]
    assert final['stocks'] == n['stocks'] and final['extra'] == 1


def test_same_code_new_seal_old_locks_and_tampering_cannot_reveal(inbox):
    public = _seal()
    _submit(inbox, public, [B], _at(DAY, '17:00'))
    revision = _seal(seal=201, hour='18:00')
    assert revision['packet'] != public['packet']
    now = _at(DAY, '20:00')
    _collect(inbox, now)
    assert duel.reveal(print, now) == 0 and duel.review(now=now)['counts'] == {'mismatch': 1}
    _submit(inbox, revision, [B], _at(DAY, '19:00'))
    _collect(inbox, now)
    path = duel._folder(DAY) / (revision['commit'] + '.json')
    seed = json.loads(path.read_text(encoding='utf-8'))
    seed['rows']['ladder'][0]['close'] = 11
    path.write_text(json.dumps(seed), encoding='utf-8')
    assert duel.reveal(print, now) == 0
    n = duel.review(now=now)['nights'][0]
    assert n['status'] == 'invalid' and 'stocks' not in n


def test_cutoff_legacy_empty_missing_and_wrong_seal(inbox):
    first, second, third, fourth, fifth, sixth = DAYS[:6]
    _submit(inbox, _seal(), [A], _at(second, '09:14:59'))
    _submit(inbox, _seal(), [B], _at(second, '09:15:00'))
    _submit(inbox, _seal(second), [C], _at(third, '09:15:00'), second)
    _submit(inbox, _seal(third), [], _at(third, '20:00'), third)
    _seal(fourth)
    _lock(inbox, fourth, LISTS, [C], _at(fourth, '20:10').isoformat())
    _day(fifth, LISTS)
    _submit(inbox, _seal(sixth), [A], _at(fifth, '20:10'), fifth)
    _submit(inbox, {'commit': '错'}, [B], _at(sixth, '18:00'), sixth)
    now = _at(sixth, '21:00')
    assert _collect(inbox, now) == 6 and len(list(inbox.iterdir())) == 1
    assert duel.reveal(print, now) == 2
    nights = duel.review(now=now)['nights']
    assert [n['status'] for n in nights] == ['waiting', 'unsealed', 'absent', 'empty', 'late', 'missing']
    assert nights[-1]['human_at'].endswith('09:14:59+08:00')
    assert not any('stocks' in n for n in nights if n['day'] not in (first, third))


def test_equal_weight_per_night_common_codes_cash_and_incomplete_exits(inbox):
    for day, picks in zip(DAYS, [[A, C], [B], [D, A], [C]]):
        _submit(inbox, _seal(day), picks, _at(day, '19:00'), day, plans={picks[0]: {'price': 8}})
    now = _at(DAYS[4], '18:00')
    assert _collect(inbox, now) == 4 and duel.reveal(print, now) == 4
    # 晚一：我 5%，机器 1%；晚二：我 -2%，机器 2%；晚三：名单相同；晚四：有停牌。
    rows = [(DAY, A, .02), (DAY, A, .02), (DAY, C, .08), (DAY, D, '开盘涨停，买不进'),
            (NEXT, A, .03), (NEXT, D, .01), (NEXT, B, -.02),
            (DAYS[2], A, -.02), (DAYS[2], D, .04),
            (DAYS[3], A, .03), (DAYS[3], D, .02), (DAYS[3], C, '次日停牌，买不进')]
    t = pd.DataFrame([dict(date=d, code=c, buy=int(isinstance(v, float)), exit=v if isinstance(v, str) else '',
                           day1=.01, d2=v if isinstance(v, float) else None, d3=None) for d, c, v in rows])
    result = duel.review(t, now)
    score = result['d2']
    assert score['count'] == 3 and score['ties'] == 1 and score['diff'] == pytest.approx(0)
    assert score['mine']['mean'] == pytest.approx(.04 / 3) and score['mine']['win_rate'] == .6
    assert score['machine']['n'] == 6 and score['machine']['wins'] == 4
    assert score['mine']['ahead'] == score['machine']['ahead'] == 1
    assert result['day1']['count'] == 3 and result['d3']['count'] == 0
    assert result['nights'][0]['scores'] == {} and result['nights'][1]['scores']['d2']['diff'] == 0
    assert result['nights'][-1]['stocks'][-1]['cash']
    t.loc[(t.date == DAY) & (t.code == C), 'd2'] = None
    assert duel.review(t, now)['d2']['count'] == 2


def test_machine_can_decline_all_and_no_preclose_or_backfill_round(inbox):
    assert _seal(hour='14:59') is None
    assert duel.prepare({'day': DAY}, {}, {}, {}, None, [], _at(NEXT, '09:15')) is None
    assert not duel._folder(DAY).exists()
    rows = {k: pd.DataFrame({'code': v, 'name': ['测试'] * len(v), 'close': 10, 'amount': 200, 'net_main': None})
            for k, v in ((k, LISTS.get(k, [])) for k in user_picks.ORDER)}
    public = duel.prepare({'day': DAY}, rows, {}, {}, None, [], _at(DAY, '16:00'))
    now = _at(DAY, '18:00')
    _submit(inbox, public, [A], now)
    _collect(inbox, now)
    assert duel.reveal(print, now) == 1
    n = duel.review(now=now)['nights'][0]
    assert n['machine'] == 0 and n['status'] == 'empty'


def test_reveal_command_writes_local_comparison_only(inbox, monkeypatch, tmp_path):
    public = _seal()
    monkeypatch.setattr(user_picks, '_downloads', lambda: inbox)
    monkeypatch.setattr(paths, 'TRACK', tmp_path / 'track.csv')
    monkeypatch.setattr(daily, 'history_rows', lambda: [])
    monkeypatch.setenv('ASHARE_REPORT_COPY_DIR', str(tmp_path / 'shared'))
    path = paths.REPORTS / '历史.html'
    assert cli.main(['reveal']) == 0
    text = path.read_text(encoding='utf-8')
    assert '主力净额占成交额' not in text and '仅机器' not in text
    _submit(inbox, public, [A, B], _at(DAY, '20:00'))
    assert cli.main(['reveal']) == 0
    local = path.read_text(encoding='utf-8')
    assert all(t in local for t in ('已揭晓', '仅机器', '仅我', '共同', '主力净额占成交额'))
    assert not (tmp_path / 'shared').exists()
    daily.write_history_page()
    shared = (tmp_path / 'shared' / '历史.html').read_text(encoding='utf-8')
    assert shared.split('</nav>', 1)[1] == daily._pages()['历史'].split('</nav>', 1)[1]
    assert '仅机器' not in shared and 'id="mine"' in shared and 'href="模拟.html"' not in shared
    assert cli.main(['reveal']) == 0 and duel.review()['nights'][0]['extra'] == 0


def test_paired_averages_change_sign_with_sides_and_price_does_not_move_returns():
    t = pd.DataFrame([dict(code=A, buy=1, d2=.01), dict(code=B, buy=1, d2=-.02)])
    rows = {(DAY, r.code): r for r in t.itertuples()}
    for mine, other, gap in [([A], [B], .03), ([B], [A], -.03), ([A], [A], 0)]:
        n = {'day': DAY}
        machine = dict(names={A: '示例甲', B: '示例乙'}, picks=other, reasons={}, rule='测试', plans={A: {'price': 7}})
        duel._match(n, machine, dict(picks=mine, plans={A: {'price': 8}}), rows, True)
        assert n['scores']['d2']['diff'] == gap
    n.update(human_at='2026-11-16T17:00', machine_at='2026-11-16T16:00', revealed_at='2026-11-16T18:00', extra=0)
    assert '参考价：我 8.00，机器 7.00' in web_history._duel_night(n, True)
