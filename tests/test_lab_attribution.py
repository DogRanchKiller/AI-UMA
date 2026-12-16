import json

import pandas as pd

from ashare.lab import attribution


DAYS = ['2026-12-11', '2026-12-14', '2026-12-15', '2026-12-16', '2026-12-17']
A, B, C = 'sh600001', 'sz000001', 'sz000002'


def save(path, **record):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record), encoding='utf-8')


def plan(data, i=0, sealed=None):
    day, target = DAYS[i:i+2]
    rows = [dict(code=A, method='短线接力', action='建仓', qty=100, reason='条件成立'),
            dict(code=B, method='观察', action='等待', qty=0, reason='未满足'),
            dict(code=C, method='波段趋势', action='建仓', qty=100, reason='条件成立')]
    save(data / 'decision/D1/plans' / f'{target}.json', day=day, target=target, version=1,
         sealed=sealed or day+'T21:00:00+08:00', rows=rows)


def book(data, i, trades, results=(), realized=0):
    save(data / 'decision/D1/book' / f'{DAYS[i]}.json', day=DAYS[i], planned=bool(trades),
         trades=trades, results=results, realized=realized, equity=2_000_000+realized)


def run(data, i, rows=(), track=None):
    panel = pd.DataFrame(rows, columns=['date', 'code', 'listed', 'y1', 'end1', 'y3', 'end3'])
    before = panel.copy()
    result = attribution.run(dict(data=data, day=DAYS[i], calendar=DAYS, panel=panel, track=track))
    pd.testing.assert_frame_equal(panel, before)
    json.dumps(result, allow_nan=False)
    return result['metrics']


def test_pending_and_unsealed_or_future_not_scored(tmp_path):
    plan(tmp_path, sealed='2026-12-13T15:06:10+08:00')
    plan(tmp_path, 1)
    book(tmp_path, 1, [dict(code=A, action='建仓', price=1200, fee=501)])
    m = run(tmp_path, 0)
    d1 = m['d1']
    assert d1['pending'][0]['status'] == '未到目标日'
    assert d1['actions'] == {'建仓': 2, '等待': 1}
    assert not d1['settled'] and not m['study'] and not d1['failures']
    assert d1['account']['realized_yuan'] is None and not d1['account']['fills']
    plan(tmp_path, sealed=DAYS[1]+'T08:30:00+08:00')
    assert run(tmp_path, 0)['d1']['invalid'] == ['plans/2026-12-14.json']


def test_missing_book_is_not_an_unfilled_order(tmp_path):
    plan(tmp_path)
    m = run(tmp_path, 2)
    assert m['d1']['pending'][0]['status'] == '缺结算'
    assert m['d1']['failures'] == {} and not m['study']


def test_wrong_time_or_quantity_excludes_attribution_not_book(tmp_path):
    book(tmp_path, 1, [dict(code=A, action='建仓', method='短线接力', trigger='条件成立', qty=200, price=1000, fee=502),
                       dict(code=C, action='建仓', method='波段趋势', trigger='条件成立', qty=100, reason='开盘涨停', fee=0)])
    for stamp in ('2026-12-11T09:00:00+08:00', '2026-12-13T16:01:00+00:00', None):
        plan(tmp_path, sealed=stamp)
        m = run(tmp_path, 1)
        assert m['d1']['invalid'] and not m['d1']['settled'] and not m['study']
        assert m['d1']['account']['fees_yuan'] == 5.02


def test_actual_exits_ledger_pairs_and_hypothetical_results_are_separate(tmp_path):
    plan(tmp_path)
    book(tmp_path, 1, [dict(code=A, action='建仓', method='短线接力', trigger='条件成立', qty=100, price=1000, fee=501),
                       dict(code=C, action='建仓', method='波段趋势', trigger='条件成立', qty=100, reason='开盘涨停', fee=0)])
    book(tmp_path, 2, [dict(code=A, action='清仓', price=980, fee=550, method='短线接力',
                            trigger='触发止损', realized=-3051)], [
        dict(start=DAYS[1], days=1, group='D1 成交', n=1, total=1, net=-3.04),
        dict(start=DAYS[1], days=1, group='等待', n=1, total=1, net=0.5),
        dict(start=DAYS[1], days=1, group='买入未成交', n=0, total=1, net=None),
    ], realized=-3051)
    m = run(tmp_path, 2, [(DAYS[0], A, False, -2.3, DAYS[2], None, None),
                          (DAYS[0], B, False, 0.7, DAYS[2], None, None),
                          (DAYS[0], C, False, None, None, None, None)])
    d1 = m['d1']
    assert d1['failures'] == {'建仓：开盘涨停': 1}
    assert d1['account']['fees_yuan'] == 10.51
    assert d1['account']['realized_yuan'] == -30.51
    assert d1['account']['exits'] == [dict(method='短线接力', reason='触发止损', n=1, losses=1, net_yuan=-30.51)]
    one = m['official']['1']
    assert one['等待']['fill_minus_group_pp'] == -3.54 and one['等待']['paired_days'] == 1
    assert one['买入未成交']['net_pct'] is None and one['买入未成交']['excluded'] == 1
    assert m['official']['3']['D1 成交']['pending'] == 1
    by_label = {r['label']: r for r in m['study'] if r['h'] == 1}
    assert by_label['短线接力']['net_pct'] == -2.3 and by_label['短线接力']['losses'] == 1
    assert by_label['未满足']['excess_pp'] == 1.5
    assert by_label['开盘涨停']['excluded'] == 1 and by_label['开盘涨停']['net_pct'] is None


def test_listed_baseline_equal_dates_end_cutoff_and_separate_paper(tmp_path):
    save(tmp_path / 'paper/ledger.json', last_settled=DAYS[3], blocked=None, agent=dict(undetermined=True),
         verdict=dict(account=dict(n=3, equity=20148.14, vs_capital=148.14, round_trips=0)))
    save(tmp_path / 'paper-a2/ledger.json', last_settled=DAYS[4])
    rows = [(DAYS[0], A, True, 2, DAYS[2], 99, DAYS[4]), (DAYS[0], B, True, 4, DAYS[2], None, None),
            (DAYS[0], C, False, 0, DAYS[2], None, None), (DAYS[1], A, True, -1, DAYS[3], None, None),
            (DAYS[1], B, True, 100, DAYS[4], None, None), (DAYS[1], C, False, 3, DAYS[3], None, None),
            (DAYS[2], A, True, None, None, None, None)]
    m = run(tmp_path, 3, rows)
    assert not m['d1']['account']['sessions'] and list(m['paper']) == ['A1']
    assert m['paper']['A1']['pending'] and m['paper']['A1']['vs_capital_yuan'] == 148.14
    one, three = m['study']
    assert one['group'] == '原名单' and one['n'] == 3 and one['days'] == 2
    assert one['net_pct'] == 1 and one['market_pct'] == 1.5 and one['excess_pp'] == -0.5
    assert one['excluded'] == 1 and one['pending'] == 1
    assert three['pending'] == 5 and three['net_pct'] is None


def test_track_uses_only_membership_and_retains_unmatched_records(tmp_path):
    track = pd.DataFrame([(DAYS[0], A, 'first', 99), (DAYS[0], A, 'breakout', 99),
                          (DAYS[0], B, 'breakout', 99), (DAYS[4], C, 'ladder', 99)],
                         columns=['date', 'code', 'list', 'rule'])
    rows = [(DAYS[0], A, True, -1, DAYS[2], None, None), (DAYS[0], C, False, 3, DAYS[2], None, None)]
    study = run(tmp_path, 2, rows, track)['study']
    groups = {r['label']: r for r in study if r['h'] == 1}
    assert set(groups) == {'去重', '首板', '突破'}
    assert groups['去重']['n'] == 1 and groups['去重']['excluded'] == 1
    assert groups['突破']['excluded'] == 1 and groups['首板']['excess_pp'] == -2
