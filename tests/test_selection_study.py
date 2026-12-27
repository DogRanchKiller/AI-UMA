from datetime import date, datetime
import json

import pandas as pd
import pytest

from ashare import ai_relay, daily_picks, exchange_calendar, paper, paths, pick_rank, selection_study as study


DAY = '2026-12-25'
TARGET = '2026-12-28'
A, B, C = 'sh600001', 'sz000002', 'sh600003'


@pytest.fixture
def home(tmp_path, monkeypatch):
    data = tmp_path/'data'
    monkeypatch.setattr(paths, 'DATA', data)
    monkeypatch.setattr(paths, 'DAILY', data/'daily')
    monkeypatch.setattr(paths, 'BARS', data/'bars.csv.gz')
    monkeypatch.setattr(ai_relay, 'ask', lambda *a: pytest.fail('不应调用模型'))
    monkeypatch.setattr(pick_rank, 'score', lambda *a: {A: .03, B: .02, C: .001})
    monkeypatch.setattr(paper, '_now', lambda: datetime.fromisoformat(DAY+'T19:00+08:00'))
    folder = paths.day_dir(DAY)
    paper._write(folder/'published.txt', '已发布')
    paper._write(folder/'summary.json', dict(day=DAY, mood='一般', holdings='个人资料', hot=[dict(phone='个人资料')]))
    paper._write(folder/'picks.csv', 'list,code,name,close,account\n'
                 f'first,{B},乙股,10,个人资料\nfirst,{A},甲股,10,个人资料\n'
                 f'breakout,{A},甲股,10,个人资料\npullback,{C},丙股,10,个人资料\n'
                 'first,sz300001,丁股,10,个人资料\nfirst,sh600004,ST戊股,10,个人资料\n')
    snap = pd.DataFrame(dict(code=[A, B, C], name=['甲股', '乙股', '丙股'], close=10, amount=500, pct=0, trade_date=DAY))
    snap.to_csv(folder/'market.csv', index=False)
    snap[['code', 'name']].to_csv(data/'info.csv', index=False)
    history = []
    for code in (A, B, C):
        prior = 10
        for d in pd.bdate_range(end=DAY, periods=31).strftime('%Y-%m-%d').tolist() + [TARGET, '2026-12-29', '2026-12-30']:
            opening = 11 if code == B and d == TARGET else prior
            close = {'2026-12-29': 10.5, '2026-12-30': 10.71}.get(d, opening) if code == A else opening
            history.append(dict(code=code, date=d, open=opening, high=max(opening, close), low=min(opening, close),
                                close=close, preclose=prior, adj=1., volume=100, amount=1000))
            prior = close
    pd.DataFrame(history).to_csv(paths.BARS, index=False)
    return tmp_path/'study'


def answer(root, group, codes, signal=DAY, **changes):
    packet = paper._read(root/signal/group/'packet.json')
    path = root.parent/f'{group}.json'
    body = dict(day=signal, group=group, packet_sha256=packet['sha256'], at=signal+'T19:00+08:00', model='测试模型-1',
                decision='pick' if codes else 'cash', codes=codes, reason='有量价依据但资金缺失')
    body.update(changes)
    paper._write(path, dict(body, sha256=daily_picks._seal(body)))
    return path


def test_same_public_pool_blind_packet_and_first_receipt_only(home):
    assert study.pack(home, DAY)['target'] == TARGET
    rule, ai, joint = [paper._read(home/DAY/g/'packet.json') for g in study.GROUPS]
    assert ai['pool'] == joint['pool'] == rule['pool']
    assert ai['preset'] == joint['preset'] == rule['preset']
    assert ai['version'] == 'selection-3'
    assert ai['mark_preset'] == joint['mark_preset'] == rule['mark_preset']
    assert ai['mark_preset']['version'] == 'decision-mark-d2-1'
    for field in ('anchor', 'stride', 'block_size', 'seats', 'market_min', 'cutoff', 'cost'):
        assert ai['mark_preset'][field] == ai['preset'][field]
    assert ai['preset']['anchor'] == '2026-12-28' and ai['preset']['block_size'] == 20
    assert [r[0] for r in ai['pool']['candidates']] == [A, C, B]
    assert ai['pool']['candidates'][0][2] == ['首板', '突破']
    assert not any(word in json.dumps(ai, ensure_ascii=False) for word in ('chosen', 'score', 'ranking', '个人资料'))
    assert joint['ranking']['chosen'] == [A, B]
    reply = answer(home, 'joint', [B, A])
    assert study.receive(home, DAY, 'joint', reply)['codes'] == [B, A]
    with pytest.raises(FileExistsError):
        study.receive(home, DAY, 'joint', answer(home, 'joint', []))
    with pytest.raises(FileExistsError):
        study.pack(home, DAY)
    assert not (paths.DATA/'ai-runs').exists()


def test_real_prices_paired_by_day_and_period_and_missing_order(home, capsys):
    study.pack(home, DAY)
    study.receive(home, DAY, 'ai', answer(home, 'ai', [C, B]))
    study.main(['report', '--root', str(home), DAY, '2026-12-24'])
    result = json.loads(capsys.readouterr().out)
    night = result['nights'][DAY]
    assert night['groups']['joint']['status'] == '缺单'
    assert night['periods']['d2']['batches']['joint'] is None
    assert night['periods']['d2']['batches']['rule']['counts'] == {'成交': 1, '买不进': 1}
    assert night['periods']['d2']['batches']['rule']['mean'] == pytest.approx(.0235)
    assert night['periods']['d3']['batches']['rule']['mean'] == pytest.approx(.034)
    assert night['periods']['rule']['batches']['rule']['mean'] == pytest.approx(.0235)
    assert night['periods']['d2']['batches']['market']['mean'] == pytest.approx(.044/3)
    pairs = {(r['group'], r['ref']): r for r in result['comparisons']['d2']}
    assert pairs['ai', 'rule']['mean'] == pytest.approx(-.025)
    assert result['primary'] == 'd2'
    assert '配对不完整' in pairs['ai', 'rule']['conclusion']
    assert pairs['ai', 'market']['n'] == 1 and pairs['joint', 'rule']['n'] == 0
    assert '不能判断' in pairs['ai', 'market']['conclusion']
    assert result['nights']['2026-12-24']['groups']['ai']['status'] == '缺单'


def test_outside_nomination_uses_public_prices_and_never_changes_the_three_groups(home):
    picks = paths.day_dir(DAY)/'picks.csv'
    rows = pd.read_csv(picks)
    rows[rows.code != C].to_csv(picks, index=False)
    study.pack(home, DAY)
    original = study.report(home, [DAY])
    assert original['nights'][DAY]['discovery']['status'] == '缺开放研究单'
    path = paths.DATA/'ai_million'/'research'/f'{TARGET}.json'
    stamp = DAY+'T18:00+08:00'
    record = dict(day=DAY, target=TARGET, at=stamp, reviewed_at=stamp, finished_at=stamp, model='隔离模型',
                  status='已有预案', packet=dict(day=DAY, target=TARGET, positions={}, stocks={C:{}, A:{}}),
                  attempts=[dict(call=dict(started_at=stamp, model='隔离模型', returned='隔离模型', response_id='样例'))],
                  ranking=dict(choices=[dict(code=c, entry=True, supporting_sources=2) for c in (A, C)]),
                  reports=[dict(code=c, plan={'action':'买入'}) for c in (A, C)])
    paper._write(path, record)
    result = study.report(home, [DAY])
    outside = result['nights'][DAY]['discovery']
    assert [r['code'] for r in outside['batch']['seats']] == [C]
    assert outside['diffs']['rule'] == pytest.approx(-.0265)
    assert result['comparisons'] == original['comparisons'] and result['decision'] == original['decision']
    record['finished_at'] = TARGET+'T09:15+08:00'
    paper._write(path, record)
    assert '待核' in study.report(home, [DAY])['nights'][DAY]['discovery']['status']


@pytest.mark.parametrize('clock, expected', [('09:14:59', '主动空仓'), ('09:15:00', '仅复盘')])
def test_import_uses_local_receipt_cutoff_even_with_earlier_answer(home, monkeypatch, clock, expected):
    study.pack(home, DAY)
    monkeypatch.setattr(paper, '_now', lambda: datetime.fromisoformat(f'{TARGET}T{clock}+08:00'))
    received = study.receive(home, DAY, 'joint', answer(home, 'joint', []))
    assert received['status'] == expected
    batch = study.report(home, [DAY])['nights'][DAY]['periods']['d2']['batches']['joint']
    if expected == '主动空仓':
        assert batch['mean'] == 0 and received['evidence'] == 'internal'
    else:
        assert batch is None and not received['eligible']


@pytest.mark.parametrize('codes,changes', [([A, A], {}), ([A, B, C], {}), (['sh600090'], {}), ([], {'decision': 'pick'}),
                                           ([A], {'packet_sha256': '错包'}), ([A], {'at': DAY+'T18:59+08:00'}),
                                           ([A], {'at': DAY+'T19:01+08:00'}), ([A], {'reason': ''})])
def test_invalid_answer_cannot_take_a_seat(home, codes, changes):
    study.pack(home, DAY)
    with pytest.raises(ValueError):
        study.receive(home, DAY, 'ai', answer(home, 'ai', codes, **changes))
    assert not (home/DAY/'ai'/'receipt.json').exists()


def test_wrong_group_and_tampered_evidence(home):
    study.pack(home, DAY)
    path = answer(home, 'joint', [C])
    with pytest.raises(ValueError):
        study.receive(home, DAY, 'ai', path)
    study.receive(home, DAY, 'joint', path)
    receipt = home/DAY/'joint'/'receipt.json'
    record = paper._read(receipt)
    record['answer']['codes'] = [A]
    paper._write(receipt, record)
    night = study.report(home, [DAY])['nights'][DAY]
    assert night['groups']['joint']['status'] == '原件无效'
    assert night['periods']['d2']['batches']['joint'] is None


def test_gap_in_calendar_and_missing_data_never_become_cash(home):
    study.pack(home, DAY)
    history = pd.read_csv(paths.BARS)
    history[history.date != TARGET].to_csv(paths.BARS, index=False)
    batch = study.report(home, [DAY])['nights'][DAY]['periods']['d2']['batches']['rule']
    assert batch['counts'] == {'停牌或缺目标日行情': 2} and batch['mean'] is None
    paths.BARS.unlink()
    result = study.report(home, [DAY])
    assert '日线缺失' in result['issues'][0]
    assert result['comparisons']['d2'][0]['n'] == 0


def test_history_is_review_only_no_ai_or_receipt(home, monkeypatch):
    monkeypatch.setattr(paper, '_now', lambda: datetime.fromisoformat(TARGET+'T19:00+08:00'))
    with pytest.raises(ValueError, match='历史'):
        study.pack(home, DAY)
    with pytest.raises(ValueError, match='交易日'):
        study.pack(home, '2026-12-26')
    result = study.replay(DAY)
    assert result['mode'] == '仅复盘' and not home.exists()
    assert not any(r['eligible'] for r in result['groups'].values())
    assert result['groups']['ai']['codes'] is result['groups']['joint']['codes'] is None
    assert not any(p['complete'] for period in result['periods'].values() for p in period['pairs'])


def test_only_complete_nonoverlapping_primary_can_win():
    days = pd.bdate_range('2026-03-02', periods=40).strftime('%Y-%m-%d')
    rows = [dict(complete=True, diff=.01, target_day=days[i], end=days[i+1]) for i in range(0, 40, 2)]
    assert study._verdict(rows, 'd2')['conclusion'] == '好过'
    assert study._verdict(rows, 'd20')['interval'] is None
    partial = study._verdict(rows + [dict(complete=False, diff=None)], 'd2')
    assert partial['n'] == 20 and '配对不完整' in partial['conclusion'] and partial['interval'] is None
    rows[0]['end'] = rows[1]['target_day']
    result = study._verdict(rows, 'd2')
    assert '重叠，不判优' in result['conclusion'] and result['interval'] is None


def test_unequal_sizes_and_cash_are_not_equal_size_picks(home):
    study.pack(home, DAY)
    study.receive(home, DAY, 'ai', answer(home, 'ai', [C]))
    study.receive(home, DAY, 'joint', answer(home, 'joint', []))
    night = study.report(home, [DAY])['nights'][DAY]
    assert {r['cutoff'] for r in night['groups'].values()} == {TARGET+'T09:15:00+08:00'}
    assert len({r['pool_sha256'] for r in night['groups'].values()}) == 1
    pairs = {(p['group'], p['ref']): p for p in night['periods']['d2']['pairs']}
    assert pairs['ai', 'rule']['diff'] is None and '只数不同' in pairs['ai', 'rule']['status']
    assert pairs['ai', 'market']['count'] == 1 and pairs['rule', 'market']['count'] == 2
    assert not pairs['joint', 'market']['complete'] and not pairs['joint', 'rule']['complete']


def test_resealed_different_pool_and_fake_rule_result_rejected(home):
    study.pack(home, DAY)
    packet = home/DAY/'ai'/'packet.json'
    changed = paper._read(packet)
    changed.pop('sha256')
    changed['pool']['candidates'].pop()
    changed['pool_sha256'] = daily_picks._seal(changed['pool'])
    paper._write(packet, study._sealed(**changed))
    with pytest.raises(ValueError, match='候选池'):
        study.receive(home, DAY, 'ai', answer(home, 'ai', [A]))
    rule = home/DAY/'rule'/'packet.json'
    fake = paper._read(rule)
    fake.pop('sha256')
    fake['ranking']['chosen'] = [C]
    paper._write(rule, study._sealed(**fake))
    record = study.report(home, [DAY])['nights'][DAY]['groups']['rule']
    assert not record['eligible'] and '封存分数' in record['reason']


def test_fixed_horizons_adjustment_limit_delay_and_gap(home):
    study.pack(home, DAY)
    history = pd.read_csv(paths.BARS)
    # 第 5 日跨元旦，二拆一后收盘跌停，第 6 日开盘恢复。第 10、20 日均可收盘成交。
    extra = []
    previous = 10.71
    for n, day in enumerate(['2026-12-31', *pd.bdate_range('2027-01-04', periods=16).strftime('%Y-%m-%d')], 4):
        prior = 5 if n == 5 else previous
        opening = {4: 10.71, 5: 4.5, 6: 4.6}.get(n, prior)
        close = {4: 10., 5: 4.5, 6: 4.8, 10: 5., 20: 5.25}.get(n, prior)
        extra.append(dict(date=day, code=A, preclose=prior, open=opening, close=close, high=max(opening, close),
                          low=min(opening, close), volume=100, amount=500, adj=1 if n == 4 else 2))
        previous = close
    full = pd.concat([history, pd.DataFrame(extra)], ignore_index=True)
    full.to_csv(paths.BARS, index=False)
    periods = study.report(home, [DAY])['nights'][DAY]['periods']
    fifth = periods['d5']['batches']['rule']['seats'][0]
    assert fifth['exit_day'] == '2027-01-05' and fifth['net'] == pytest.approx(-.083)
    assert periods['d10']['batches']['rule']['seats'][0]['net'] == pytest.approx(-.003)
    assert periods['d20']['batches']['rule']['seats'][0]['net'] == pytest.approx(.047)
    assert not periods['d5']['pairs'][0]['complete']
    full[full.date <= '2027-01-04'].to_csv(paths.BARS, index=False)
    pending = study.report(home, [DAY])['nights'][DAY]['periods']
    assert pending['d5']['batches']['rule']['status'] == '未结算'
    full[full.date != '2027-01-05'].to_csv(paths.BARS, index=False)
    missing = study.report(home, [DAY])['nights'][DAY]['periods']
    assert missing['d3']['batches']['rule']['mean'] == pytest.approx(.034)
    for period in ('d5', 'd10', 'd20'):
        assert missing[period]['batches']['rule']['status'] == '缺数'
        assert missing[period]['batches']['rule']['mean'] is None


def test_suspension_does_not_shift_the_planned_exit(home):
    study.pack(home, DAY)
    history = pd.read_csv(paths.BARS)
    history.loc[(history.code == A) & (history.date == '2026-12-29'), 'volume'] = 0
    history.to_csv(paths.BARS, index=False)
    night = study.report(home, [DAY])['nights'][DAY]
    periods = night['periods']
    assert night['mark']['batches']['rule']['mean'] is None
    assert night['mark']['market']['missing'] == {'停牌或持有期缺档': 1}
    assert night['mark']['market']['mean'] is None
    for period in ('d2', 'd3', 'rule'):
        assert periods[period]['batches']['rule']['counts']['停牌或持有期缺档'] == 1
        assert periods[period]['batches']['market']['mean'] is None
        assert periods[period]['pairs'][0]['diff'] is None


@pytest.fixture
def block(home, monkeypatch):
    sessions = [str(d) for d in exchange_calendar.confirmed_sessions(date(2026, 12, 28), date(2027, 3, 3))]
    history = pd.read_csv(paths.BARS)
    rows = []
    for code in (A, B, C):
        prior = 10
        for i, day in enumerate(sessions):
            close = 10.4 if code == C and i % 2 == 0 else 10.
            rows.append(dict(code=code, date=day, open=10., high=close, low=10., close=close, preclose=prior,
                             volume=100, amount=1000, adj=1.))
            prior = close
    pd.concat([history[history.date < TARGET], pd.DataFrame(rows)]).to_csv(paths.BARS, index=False)
    sample = paths.day_dir(DAY)
    for day in sessions[:-2]:
        folder = paths.day_dir(day)
        paper._write(folder/'summary.json', dict(day=day, mood='一般'))
        for name in ('published.txt', 'picks.csv', 'market.csv'):
            paper._write(folder/name, (sample/name).read_text(encoding='utf-8').replace(DAY, day))
        monkeypatch.setattr(paper, '_now', lambda d=day: datetime.fromisoformat(d+'T19:00+08:00'))
        study.pack(home, day)
        for group, picks in [('ai', [C]), ('joint', [])]:
            study.receive(home, day, group, answer(home, group, picks, signal=day))
    monkeypatch.setattr(paper, '_now', lambda: datetime.fromisoformat('2027-03-03T19:00+08:00'))
    return home


def test_full_preset_block_reachable_with_cash_and_different_sizes(block, capsys):
    study.main(['report', '--root', str(block), '--through', '2027-03-03'])
    report = json.loads(capsys.readouterr().out)
    full, partial = report['decision']['blocks']
    assert len(report['nights']) == 41 and len(full['rows']) == 20
    assert [r['day'] for r in full['rows']][:3] == ['2026-12-28', '2026-12-30', '2027-01-04']
    assert full['rows'][-1]['day'] == '2027-03-01' and not full['reasons']
    assert full['rows'][0]['cash_slots'] == {'rule': 0, 'ai': 1, 'joint': 2}
    assert full['rows'][0]['means'] == pytest.approx(dict(rule=-.003, ai=.0185, joint=0, market=.031/3))
    results = {(r['group'], r['ref']): r for r in full['comparisons']}
    assert results['ai', 'rule']['mean'] == pytest.approx(.0215)
    assert results['ai', 'rule']['n'] == 20 and results['ai', 'rule']['interval'][0] > 0
    assert '好过' in results['ai', 'market']['conclusion'] and '偏差' in results['ai', 'market']['conclusion']
    assert all('不能判断' in r['conclusion'] for r in report['comparisons']['d2'])
    assert partial['rows'][0]['day'] == '2027-03-03' and '区块未满（1/20）' in partial['reasons']
    assert all(r['interval'] is None for r in partial['comparisons'])
    marked, short = report['decision']['mark_blocks']
    assert [r['day'] for r in marked['rows']] == [r['day'] for r in full['rows']]
    assert marked['rows'][0]['means'] == full['rows'][0]['means']
    assert marked['rows'][0]['restricted']['joint'] == dict(count=0, marked=0, ratio=None, codes=[])
    assert all('账面估值' in r['conclusion'] and '不可作为实际退出或晋级依据' in r['conclusion']
               for r in marked['comparisons'] + short['comparisons'])
    assert all(r['interval'] is None for r in short['comparisons'])


def test_omitted_days_late_receipt_and_legacy_batch_cannot_disappear(block):
    (block/'2026-12-30'/'ai'/'receipt.json').unlink()
    late = block/'2027-01-04'/'joint'/'receipt.json'
    body = paper._read(late)
    body.pop('sha256')
    body['received_at'] = '2027-01-05T09:15:00+08:00'
    paper._write(late, study._sealed(**body))
    original = block/TARGET/'rule'/'packet.json'
    packet = paper._read(original)
    packet['preset']['market_min'] = .5
    packet.pop('sha256')
    paper._write(original, study._sealed(**packet))
    result = study.report(block, ['2027-03-01'])
    full, = result['decision']['blocks']
    assert len(result['nights']) == 39 and len(full['rows']) == 20
    assert '2026-12-30 ai 缺单' in full['reasons'] and '2027-01-04 joint 仅复盘' in full['reasons']
    assert '2026-12-28 rule 原件无效' in full['reasons']
    assert full['rows'][1]['means']['ai'] is None and full['rows'][1]['cash_slots']['ai'] is None
    assert all('整块不判优' in r['conclusion'] and r['interval'] is None for r in full['comparisons'])
    marked, = result['decision']['mark_blocks']
    assert '2026-12-30 ai 缺单' in marked['reasons'] and '2027-01-04 joint 仅复盘' in marked['reasons']
    assert marked['rows'][1]['means']['ai'] is None and marked['rows'][1]['restricted']['ai'] is None
    assert all(r['interval'] is None for r in marked['comparisons'])


def test_scheduled_overlap_and_missing_price_invalidate_whole_block(block):
    history = pd.read_csv(paths.BARS)
    history.loc[(history.code == C) & (history.date == '2026-12-30'), ['open', 'high', 'low', 'close']] = 9.
    history = history[~((history.code == A) & (history.date == '2027-01-07'))]
    history.to_csv(paths.BARS, index=False)
    full, = study.report(block, through='2027-03-01')['decision']['blocks']
    assert '2026-12-28 ai 顺延退出与下次买入重叠' in full['reasons']
    assert '2027-01-06 rule 选股行情缺数' in full['reasons']
    assert all('不判优' in r['conclusion'] for r in full['comparisons'])


def test_old_packet_is_strict_only(home, monkeypatch):
    monkeypatch.setattr(paper, '_now', lambda: datetime.fromisoformat(TARGET+'T19:00+08:00'))
    sample = paths.day_dir(DAY)
    for name in ('published.txt', 'picks.csv', 'market.csv', 'summary.json'):
        paper._write(paths.day_dir(TARGET)/name, (sample/name).read_text(encoding='utf-8').replace(DAY, TARGET))
    pool, ranking = study._prepare(TARGET)
    at = paper._now().isoformat()
    packets = study._packets(pool, ranking, at, 'selection-1')
    for group, packet in packets.items():
        paper._write(home/TARGET/group/'packet.json', packet)
    receipt = study._sealed(packet_sha256=packets['rule']['sha256'], received_at=at, decision='pick', codes=[A, B])
    paper._write(home/TARGET/'rule'/'receipt.json', receipt)
    result = study.report(home, through=TARGET)
    assert result['nights'][TARGET]['groups']['rule']['eligible']
    assert '2026-12-28 rule 未事前绑定新版口径' in result['decision']['blocks'][0]['reasons']


@pytest.mark.parametrize('missing,reason,expected', [(1, '停牌或持有期缺档', -.01), (2, '停牌或持有期缺档', None),
                                                    (1, '未结算', None)])
def test_coverage_threshold_and_pending_are_separate(missing, reason, expected):
    counts = {'成交': 99-missing, '买不进': 1, reason: missing}
    market = study._covered_market(dict(counts=counts, mean=None, observed_mean=-.01, exit_day='2026-12-30'))
    assert market['total'] == 100 and market['known'] == 100-missing
    assert market['missing'] == {reason: missing} and market['mean'] == expected
    marked = study._covered_market(dict(counts={'受限估值': 1, '已估值': 98-missing, '买不进': 1, reason: missing},
                                        mean=None, observed_mean=-.01, restricted={}), mark=True)
    assert marked['mean'] == expected and marked['known'] == 100-missing


@pytest.mark.parametrize('name', ['*ST甲股', '退市甲股', '   ', None])
def test_candidate_must_have_eligible_signal_day_name(home, name):
    path = paths.day_dir(DAY)/'market.csv'
    snap = pd.read_csv(path)
    snap.loc[snap.code == A, 'name'] = name
    snap.to_csv(path, index=False)
    with pytest.raises(ValueError, match='当日名称'):
        study.pack(home, DAY)
    assert not (home/DAY).exists()


def test_missing_identity_stays_in_denominator_despite_current_roster(home):
    study.pack(home, DAY)
    path = paths.day_dir(DAY)/'market.csv'
    snap = pd.read_csv(path)
    snap[snap.code != C].to_csv(path, index=False)
    night = study.report(home, [DAY])['nights'][DAY]
    for market in (night['covered_market'], night['mark']['market']):
        assert market['missing'] == {'缺信号日身份': 1}
        assert market['total'] == 3 and market['known'] == 2 and market['mean'] is None
    assert not night['periods']['d2']['pairs'][0]['complete']
    snap.loc[snap.code == C, 'name'] = 'ST丙股'
    snap.to_csv(path, index=False)
    market = study.report(home, [DAY])['nights'][DAY]['mark']['market']
    assert market['known'] == market['total'] == 2
    snap['trade_date'] = TARGET
    snap.to_csv(path, index=False)
    market = study.report(home, [DAY])['nights'][DAY]['mark']['market']
    assert market['known'] == 0 and market['missing'] == {'缺信号日身份': 3} and market['mean'] is None


def test_market_only_limit_does_not_block_mark_comparison(block):
    other = 'sh600005'
    history = pd.read_csv(paths.BARS)
    extra = history[history.code == A].copy()
    extra['code'] = other
    extra.loc[extra.date == '2026-12-30', ['open', 'high', 'low', 'close']] = 9.
    pd.concat([history, extra]).to_csv(paths.BARS, index=False)
    info = pd.read_csv(paths.DATA/'info.csv')
    info.loc[len(info)] = [other, '戊股']
    info.to_csv(paths.DATA/'info.csv', index=False)
    for path in paths.DAILY.glob('*/market.csv'):
        snap = pd.read_csv(path)
        snap.loc[len(snap)] = [other, '戊股', 10, 500, 0, path.parent.name]
        snap.to_csv(path, index=False)
    report = study.report(block, through='2027-03-01')
    actual, = report['decision']['blocks']
    marked, = report['decision']['mark_blocks']
    assert not actual['reasons'] and '2026-12-28 主板顺延退出与下次买入重叠' in actual['market_reasons']
    assert all(r['interval'] is None for r in actual['comparisons'] if r['ref'] == 'market')
    assert not marked['reasons'] and not marked['market_reasons']
    assert all(r['n'] == 20 for r in marked['comparisons'])
    first = marked['rows'][0]
    assert first['restricted']['market'] == dict(count=1, marked=4, ratio=.25)
    assert first['means']['market'] == pytest.approx((-.003-.003+.037-.103)/4)
    assert all(not first['restricted'][g]['codes'] for g in study.GROUPS)


def test_mark_uses_adjusted_close_even_if_next_open_changes_or_never_arrives(block):
    history = pd.read_csv(paths.BARS)
    # 最后一次估值时已拆股且收盘跌停。日线先只给到估值日，再加一笔顺延成交。
    last = (history.code == C) & (history.date == '2027-03-03')
    history.loc[last, ['preclose', 'open', 'high', 'low', 'close', 'adj']] = [5., 4.8, 4.8, 4.5, 4.5, 2.]
    history.to_csv(paths.BARS, index=False)
    before = study.report(block, through='2027-03-01')
    marked, = before['decision']['mark_blocks']
    assert not marked['reasons'] and not marked['market_reasons']
    assert '2027-03-01 ai 选股行情未结算' in before['decision']['blocks'][0]['reasons']
    row = marked['rows'][-1]
    assert row['mark_day'] == '2027-03-03' and row['means']['ai'] == pytest.approx(-.0515)
    assert row['restricted']['ai'] == dict(count=1, marked=1, ratio=1., codes=[C])
    assert row['restricted']['market']['ratio'] == pytest.approx(1/3)
    assert 'exit_day' not in json.dumps(before['nights']['2027-03-01']['mark'])
    future = history[last].copy()
    future.loc[:, ['date', 'open', 'high', 'low', 'close', 'preclose']] = ['2027-03-04', 4.7, 4.7, 4.7, 4.7, 4.5]
    pd.concat([history, future]).to_csv(paths.BARS, index=False)
    after = study.report(block, through='2027-03-01')
    assert after['decision']['mark_blocks'] == [marked]
    assert '2027-03-01 ai 顺延退出与下次买入重叠' in after['decision']['blocks'][0]['reasons']
    assert after['decision']['blocks'][0]['rows'][-1]['means']['ai'] == pytest.approx(-.0315)


def test_missing_mark_price_cannot_use_later_price(block):
    history = pd.read_csv(paths.BARS)
    history.loc[(history.code == A) & (history.date == '2026-12-30'), 'close'] = float('nan')
    history.to_csv(paths.BARS, index=False)
    report = study.report(block, through='2027-03-01')
    marked, = report['decision']['mark_blocks']
    assert '2026-12-28 rule 选股行情缺数' in marked['reasons']
    assert marked['rows'][0]['means']['rule'] is None and marked['rows'][0]['means']['market'] is None
    assert report['nights'][TARGET]['mark']['market']['known'] == 2
    assert all(r['interval'] is None for r in marked['comparisons'])


def test_v2_packet_preserves_exit_only_and_cannot_supply_marks(home, monkeypatch):
    monkeypatch.setattr(paper, '_now', lambda: datetime.fromisoformat(TARGET+'T19:00+08:00'))
    for name in ('published.txt', 'picks.csv', 'market.csv', 'summary.json'):
        paper._write(paths.day_dir(TARGET)/name, (paths.day_dir(DAY)/name).read_text(encoding='utf-8').replace(DAY, TARGET))
    pool, ranking = study._prepare(TARGET)
    at = paper._now().isoformat()
    packets = study._packets(pool, ranking, at, 'selection-2')
    for group, packet in packets.items():
        assert packet['preset']['version'] == 'decision-d2-1' and 'mark_preset' not in packet
        paper._write(home/TARGET/group/'packet.json', packet)
    receipt = study._sealed(packet_sha256=packets['rule']['sha256'], received_at=at, decision='pick', codes=[A, B])
    paper._write(home/TARGET/'rule'/'receipt.json', receipt)
    for group in ('ai', 'joint'):
        study.receive(home, TARGET, group, answer(home, group, [C], signal=TARGET))
    result = study.report(home, through=TARGET)
    assert result['decision']['blocks'][0]['reasons'] == ['区块未满（1/20）']
    marked, = result['decision']['mark_blocks']
    for group in study.GROUPS:
        assert f'{TARGET} {group} 未事前绑定账面估值口径' in marked['reasons']
        assert marked['rows'][0]['means'][group] is None
        assert paper._read(home/TARGET/group/'packet.json') == packets[group]
