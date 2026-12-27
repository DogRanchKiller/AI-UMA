import json

import pytest

from ashare import minute, paths, quote_followup, radar
from test_minute import A, B, C, DAY, archive, at, quote
from test_radar import seed
from test_sources import qq


def event(hm, on=(4,), received='28'):
    return dict(at=hm+':20', received=hm+':'+received, on=list(on), price=10)


def stage(folder, fixed, rotation, events, through='09:44'):
    (paths.DATA/'info.csv').write_text('code,name\n', encoding='utf8')
    radar._save(dict(day=str(DAY), codes=fixed), folder/'plan.json')
    radar._save(dict(day=str(DAY), groups=[rotation], start=0), folder/'radar-base.json')
    stocks = {c: dict(outside=True, events=es) for c, es in events.items()}
    radar._save(dict(day=str(DAY), through=through, stocks=stocks), folder/'radar.json')


def test_original_batches_and_archives_preserved_with_overflow_and_reuse(archive, qq, monkeypatch):
    fixed = [f'sh600{i:03}' for i in range(59)]
    rotating = [f'sh601{i:03}' for i in range(119)]
    other = 'sz000003'
    stage(archive, fixed, rotating, {other: [event('09:40')], C: [event('09:35')], B: [event('09:30')],
                                     rotating[0]: [event('09:40')], fixed[0]: [event('09:30')]})
    plan = (archive/'plan.json').read_bytes()
    base = (archive/'radar-base.json').read_bytes()
    monkeypatch.setattr(radar, 'update', lambda *_: None)
    batches = [fixed+[B], rotating[:60], rotating[60:]+[C]]
    for batch in batches:
        qq[0].append((200, ''.join(quote(c, '09:45', ask=10.01, ask_vol=2) for c in batch)))
    minute.capture(clock=lambda: at('09:45', 30))
    assert '已留档' in minute.capture(clock=lambda: at('09:45', 35))
    assert qq[1] == batches
    assert (archive/'plan.json').read_bytes() == plan and (archive/'radar-base.json').read_bytes() == base
    assert list(radar._rows(archive, 'slots', '09:45')) == fixed
    assert list(radar._rows(archive, 'radar', '09:45')) == rotating
    samples = radar._rows(archive, 'followup', '09:45')
    assert {c: s['route'] for c, s in samples.items()} == {B: 'fixed', C: 'rotation', other: 'overflow', rotating[0]: 'reuse'}
    assert samples[other]['status'] == '容量不足' and samples[other]['quote'] is None
    assert samples[B]['elapsed_seconds'] == 880 and samples[B]['has_ask']
    assert samples[C]['quote']['ask_volume'] == 2


def test_real_radar_first_event_to_close_and_independent_replay(archive, qq):
    seed()
    for hm in ['14:45', '14:50', '14:55', '15:00']:
        qq[0].extend([(200, quote(A, hm, preclose=10)),
                      (200, quote(B, hm, price=10.2, vol=160, preclose=10, ask=10.21, ask_vol=1))])
        minute.capture(clock=lambda: at(hm, 30))
    assert qq[1] == [[A], [B]] * 4
    result = json.loads((archive/'quote-followup.json').read_bytes())
    assert result == quote_followup.replay(archive)
    assert [(r['delay'], r['minute'], r['route']) for r in result['rows']] == [
        (5, '14:50', 'reuse'), (10, '14:55', 'reuse'), (15, '15:00', 'reuse')]
    assert all(r['exact'] and r['has_ask'] and r['on'] == [4, 7] for r in result['rows'])


@pytest.mark.parametrize('size', [0, 60, 120])
def test_no_new_batch_when_empty_or_full(archive, qq, monkeypatch, size):
    fixed = [f'sh600{i:03}' for i in range(size)]
    rotation = [f'sh601{i:03}' for i in range(size)]
    stage(archive, fixed, rotation, {B: [event('09:30')]})
    monkeypatch.setattr(radar, 'update', lambda *_: None)
    qq[0].extend([(200, quote(A, '09:45'))] * (size//60*2))
    minute.capture(clock=lambda: at('09:45', 30))
    assert qq[1] == [codes[i:i+60] for codes in (fixed, rotation) for i in range(0, size, 60)]
    assert radar._rows(archive, 'followup', '09:45')[B]['status'] == '容量不足'


def test_first_known_condition_only_skips_missing_future_alias_and_retrigger(archive):
    stage(archive, [A], [], {A: [event('09:30')], B: [dict(at='09:30', on=[]), event('09:31', [6]),
          event('09:32', received='10'), event('09:33', [1, 7]), event('09:40')], C: [event('09:45')]})
    rows = quote_followup.replay(archive)['rows']
    assert [(r['code'], r['minute'], r['status']) for r in rows] == [
        (B, '09:38', '缺采样档'), (B, '09:43', '缺采样档'), (B, '09:48', '未到档')]
    assert not any(r['exact'] for r in rows)


def test_comparisons_require_same_codes_and_full_delay_from_receipt(archive):
    codes = [A, B, C, 'sz000003', 'sz000004']
    stage(archive, [], codes, {c: [event('09:30')] for c in codes}, '09:45')
    for hm in ('09:35', '09:40', '09:45'):
        rows = {}
        for code in codes:
            if (code, hm) in [(codes[3], '09:40'), (codes[4], '09:45')]:
                continue
            # 触发报价 20 秒，收到 28 秒。27 秒的目标报价仍差 1 秒，28 秒刚好足额。
            sec = '27' if (code == B and hm == '09:35') or code == codes[3] else '28'
            stamp = '20261211'+hm.replace(':', '')+sec
            text = quote(code, hm, stamp=stamp, ask=10, ask_vol='' if code == C and hm == '09:45' else 1)
            rows[code] = minute._quote(code, [text.split('="')[1].split('~')], at(hm, 35), at(hm, 0))
        radar._save(dict(day=str(DAY), minute=hm, source='腾讯', rows=rows), archive/'radar'/(hm.replace(':', '')+'.json'))
    data = quote_followup.replay(archive)
    assert data['scope'] == '榜外轮巡' and data['start_basis'] == '雷达触发报价接收时间'
    assert data['notified_at'] is None and data['notification_status'] == '送达未采集'
    assert data['comparison_scope'] == '仅同日同股三档交集'
    assert data['intersections']['exact'] == {'count': 3, 'codes': [A, B, C]}
    assert data['intersections']['full_delay_with_ask'] == {'count': 1, 'codes': [A]}
    assert [data['summary'][str(d)]['short_delay'] for d in (5, 10, 15)] == [2, 0, 1]


def test_lunch_and_close_use_wall_minutes_and_keep_denominators(archive):
    stage(archive, [A], [], {B: [event('11:25')], C: [event('14:50')]}, '15:00')
    data = quote_followup.replay(archive)
    assert [(r['minute'], r['status']) for r in data['rows']] == [
        ('11:30', '缺采样档'), ('11:35', '午休'), ('11:40', '午休'),
        ('14:55', '缺采样档'), ('15:00', '缺采样档'), ('15:05', '闭市')]
    assert data['summary']['15']['total'] == 2 and data['summary']['15']['due'] == 0
    assert all(group == {'count': 0, 'codes': []} for group in data['intersections'].values())
    assert all(group['short_delay'] == 0 for group in data['summary'].values())


def test_quote_quality_and_replay_rechecks_raw_time(archive, qq, monkeypatch):
    codes = [f'sz00000{i}' for i in range(1, 7)]
    stage(archive, [A], [], {c: [event('09:30')] for c in codes})
    monkeypatch.setattr(radar, 'update', lambda *_: None)
    hm = '09:45'
    qq[0].append((200, quote(A, hm) + quote(codes[0], hm, ask=10.01, ask_vol=3)
                  + quote(codes[1], hm, ask=10.01) + quote(codes[2], hm, ask_vol=1)
                  + quote(codes[3], hm, ask=0, ask_vol=0) + quote(codes[4], '09:44', ask=10.01, ask_vol=2)))
    minute.capture(clock=lambda: at(hm))
    assert qq[1] == [[A, *codes]]
    samples = radar._rows(archive, 'followup', hm)
    assert [samples[c]['status'] for c in codes] == ['有卖一价量', '缺卖一量', '缺卖一价', '无正卖一价量', '过期报价', '缺报价']
    radar_path = archive/'radar.json'
    radar._save(dict(json.loads(radar_path.read_bytes()), through=hm), radar_path)
    summary = quote_followup.replay(archive)['summary']['15']
    assert (summary['due'], summary['exact'], summary['has_ask']) == (6, 4, 1)
    path = archive/'followup/0945.json'
    saved = json.loads(path.read_bytes())
    saved['rows'][B]['quote']['quote_at'] = '20261211094559'
    radar._save(saved, path)
    assert quote_followup.replay(archive)['summary']['15']['exact'] == 3


def test_late_rotation_skipped_and_bad_radar_does_not_block_original(archive, qq, monkeypatch):
    fixed = [f'sh600{i:03}' for i in range(60)]
    stage(archive, fixed, [C], {B: [event('09:30')]})
    monkeypatch.setattr(radar, 'update', lambda *_: None)
    qq[0].extend([(200, quote(A, '09:45')), (200, quote(A, '09:46')), (200, quote(C, '09:46'))])
    minute.capture(clock=lambda: at('09:45', 42))
    assert radar._rows(archive, 'followup', '09:45')[B]['status'] == '缺报价'
    radar._save(dict(day='2026-12-10'), archive/'radar.json')
    minute.capture(clock=lambda: at('09:46'))
    assert qq[1] == [fixed, fixed, [C]]
    assert '雷达' in (archive.parent/'error.log').read_text(encoding='utf8')


def test_next_minute_fills_only_leftovers_after_all_primary_slots(archive, qq, monkeypatch):
    fixed = [f'sh600{i:03}' for i in range(58)]
    rotation = [f'sh601{i:03}' for i in range(59)]
    primary, five = 'sz000003', 'sz000004'
    stage(archive, fixed, rotation, {B: [event('09:30')], C: [event('09:35')], five: [event('09:40')],
          primary: [event('09:41')], rotation[0]: [event('09:30')]}, '09:45')
    monkeypatch.setattr(radar, 'update', lambda *_: None)
    groups = [fixed+[primary, B], rotation+[C]]
    for group in groups:
        qq[0].append((200, ''.join(quote(c, '09:46', ask=10.01, ask_vol=2) for c in group)))
    minute.capture(clock=lambda: at('09:46', 32))
    assert qq[1] == groups and all(len(g) == 60 for g in qq[1])
    assert list(radar._rows(archive, 'slots', '09:46')) == fixed
    assert list(radar._rows(archive, 'radar', '09:46')) == rotation
    saved = json.loads((archive/'followup/0946.json').read_bytes())
    assert list(saved['rows']) == [primary]
    assert {c: x['route'] for c, x in saved['supplement'].items()} == {
        B: 'fixed', C: 'rotation', five: 'overflow', rotation[0]: 'reuse'}
    path = archive/'radar.json'
    radar._save(dict(json.loads(path.read_bytes()), through='09:46'), path)
    data = quote_followup.replay(archive)
    assert [r['code'] for r in data['rows'] if r['exact']] == [primary]
    assert {r['code'] for r in data['full_delay_rows'] if r['usable']} == {B, C, rotation[0]}
    assert data['full_delay_summary']['15']['supplement_routes'] == {'fixed': 1, 'reuse': 1}


def test_short_or_missing_uses_next_minute_but_full_time_without_ask_is_locked(archive, qq, monkeypatch):
    stage(archive, [A], [], {B: [event('09:30')], C: [event('09:30')]}, '09:46')
    monkeypatch.setattr(radar, 'update', lambda *_: None)
    for hm in ('09:35', '09:36', '09:40', '09:41', '09:45', '09:46'):
        stamp = '20261211'+hm.replace(':', '')
        text = quote(A, hm)
        if hm != '09:40':
            text += quote(B, hm, stamp=stamp+'27', ask=10.01, ask_vol=1)
        if hm[-1] in '05':
            text += quote(C, hm, stamp=stamp+'28', ask=0, ask_vol=0)
        qq[0].append((200, text))
        minute.capture(clock=lambda: at(hm, 35))
    assert qq[1] == [[A, B, C], [A, B]] * 3
    data = quote_followup.replay(archive)
    assert len(data['full_delay_rows']) == len(data['rows']) == 6
    assert [r['elapsed_seconds'] for r in data['full_delay_rows'] if r['code'] == B] == [359, 659, 959]
    assert all(r['minute'] == r['target_minute'] and r['usable'] and not r['has_ask']
               for r in data['full_delay_rows'] if r['code'] == C)
    assert data['intersections']['full_delay_with_ask']['codes'] == []
    assert data['intersections']['full_delay_window_with_ask'] == {'count': 1, 'codes': [B]}
    assert data['summary']['5']['short_delay'] == 1 and data['summary']['10']['exact'] == 1
    assert data['full_delay_summary']['5']['usable'] == 2


@pytest.mark.parametrize('case,reason', [('upper', '已超出足时窗口'), ('old', '报价或接收时间不符'),
                                         ('wrong_target', '采样记录不符'), ('wrong_route', '采样记录不符')])
def test_supplement_replay_checks_raw_window_and_identity(archive, qq, monkeypatch, case, reason):
    stage(archive, [A], [], {B: [event('09:44')]}, '10:01')
    monkeypatch.setattr(radar, 'update', lambda *_: None)
    qq[0].append((200, quote(A, '10:00') + quote(B, '10:00', ask=10.01, ask_vol=3)))
    minute.capture(clock=lambda: at('10:00', 35))
    path = archive/'followup/1000.json'
    slot = json.loads(path.read_bytes())
    sample = slot['supplement'][B]
    if case == 'upper':
        sample['quote']['quote_at'] = '20261211100028'
    elif case == 'old':
        sample['quote']['quote_at'] = '20261211095959'
    elif case == 'wrong_target':
        sample['target_minute'] = '09:58'
    else:
        sample['route'] = 'reuse'
    radar._save(slot, path)
    row = quote_followup.replay(archive)['full_delay_rows'][-1]
    assert (row['target_minute'], row['minute']) == ('09:59', '10:00')
    assert not row['usable'] and not row['has_ask'] and row['status'] == reason
    assert row['elapsed_seconds'] == (960 if case == 'upper' else None)


def test_no_supplement_across_lunch_or_close_or_second_minute(archive, qq, monkeypatch):
    stage(archive, [A], [], {B: [event('11:15')], C: [event('14:45')]}, '15:00')
    monkeypatch.setattr(radar, 'update', lambda *_: None)
    for hm in ('11:30', '13:00', '14:52', '15:00'):
        qq[0].append((200, quote(A, hm)+quote(B, hm)+quote(C, hm)))
        minute.capture(clock=lambda: at(hm, 35))
    assert qq[1] == [[A, B], [A], [A], [A, C]]
    rows = quote_followup.replay(archive)['full_delay_rows']
    assert [(r['minute'], r['status']) for r in rows if r['delay'] == 15] == [
        ('11:30', '原档未满目标秒数，午休'), ('15:00', '原档未满目标秒数，闭市')]
    assert all(not r['usable'] for r in rows)
