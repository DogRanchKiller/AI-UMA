import csv
import json

import pytest

from ashare import evo_trials as evo, paths


DATES = ['2026-12-03', '2026-12-04', '2026-12-07', '2026-12-08', '2026-12-09',
         '2026-12-10', '2026-12-11', '2026-12-14', '2026-12-15', '2026-12-16']
A, B = 'sh600000', 'sz000001'


@pytest.fixture
def daily(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DAILY', tmp_path)
    evo.refresh()
    yield tmp_path
    evo.refresh()


def _csv(file, fields, rows):
    with file.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(fields.split())
        writer.writerows(rows)


def _day(root, i, a=(10, 10, 10), b=(10, 10, 10), flow=50_000_000, zt=False):
    day = DATES[i]
    folder = root / day
    folder.mkdir(exist_ok=True)
    (folder / 'summary.json').write_text(json.dumps({'day': day, 'zt': int(zt)}), encoding='utf-8')
    (folder / 'source.txt').write_text('东财', encoding='utf-8')
    rows = [(A, '甲', *a, 500_000_000, flow, day),
            ('sh600002', '*ST丙', 10, 10, 10, 500_000_000, 200_000_000, day),
            ('sz300001', '丁', 10, 10, 10, 500_000_000, 200_000_000, day)]
    if b:
        rows.append((B, '乙', *b, 500_000_000, -1, day))
    _csv(folder / 'market.csv', 'code name open close preclose amount net_main trade_date', rows)
    _csv(folder / 'picks.csv', 'list code', [('first', A)] if zt else [('pullback', B)])
    _csv(folder / 'zt.csv', 'code boards breaks', [(A, 1, 0)] if zt else [])
    _csv(folder / 'auction.csv', 'code close pct', [(A, 10, 0)])


def test_templates_and_strict_json():
    specs = evo.templates([])
    assert [s['id'] for s in specs] == [f'S001-{x}' for x in 'ABCDEF'] + ['S002']
    assert all(evo.validate(json.loads(json.dumps(s))) == s for s in specs)
    assert evo.templates(['退潮'])[-1]['rule'] != evo.templates(['偏强'])[-1]['rule']
    spec = specs[-1]
    for bad in [{'id': '../x'}, {'exec': 'pass'}, {'name': ' '}, {'rule': []}]:
        with pytest.raises(ValueError):
            evo.validate(spec | bad)
    for change in [{'hold': 0}, {'hold': True}, {'top': 1.5}, {'rank': '__class__'},
                   {'pool': ['first']}, {'expr': '1+1'}, {'ranges': {'pct': [5, 2]}},
                   {'ranges': {'pct': [False, 1]}}, {'ranges': {'net': [0, 20]}},
                   {'ranges': {'pct': [0, float('nan')]}}, {'ranges': {'amount': [0, float('inf')]}}]:
        with pytest.raises(ValueError):
            evo.validate(spec | {'rule': spec['rule'] | change})


def test_cutoff_pool_quality_shared_cache_and_refresh(daily, monkeypatch):
    _day(daily, 0)
    _day(daily, 1, a=(10, 11, 10), zt=True)
    _day(daily, 2)
    seen = []
    load = evo._load

    def observe(folder, previous):
        seen.append(folder.name)
        return load(folder, previous)

    monkeypatch.setattr(evo, '_load', observe)
    specs = evo.templates([])
    results = [evo.evaluate(s, DATES[1]) for s in specs]
    assert seen == DATES[:2]
    assert [r['signals'] for r in results] == [[A], [], [], [], [A], [A], []]
    assert results[0]['history']['net'] is None and results[0]['holdout']['n'] == 0
    folder = daily / DATES[1]
    (folder / 'zt_rebuilt').touch()
    _csv(folder / 'auction.csv', 'code close pct', [(A, 10.1, 1)])
    evo.refresh()
    assert evo.evaluate(specs[0], DATES[1])['signals'] == []
    assert evo.evaluate(specs[4], DATES[1])['signals'] == []
    assert evo.evaluate(specs[5], DATES[1])['signals'] == []
    assert evo.evaluate(specs[-1], DATES[0])['signals'] == [A]
    _day(daily, 0, flow=600_000_000)
    evo.refresh()
    result = evo.evaluate(specs[-1], DATES[0])
    assert not result['signals'] and any('flow_pct' in s for s in result['gaps'])


def test_nonoverlapping_pairs_and_forward_identity(daily):
    for i in range(10):
        _day(daily, i)
    spec = evo.templates([])[-1]
    result = evo.evaluate(spec, DATES[-1])
    assert result['signals'] == [A]
    assert result['holdout_start'] == DATES[6]
    assert [(t['start'], t['end']) for t in result['samples']] == [
        (DATES[0], DATES[2]), (DATES[3], DATES[5]), (DATES[6], DATES[8])]
    assert result['history']['net'] == -.9975
    assert result['history']['drawdown'] == .9975
    assert result['holdout'] == evo.settle(spec, DATES[6], [A], DATES[8])
    assert result['holdout']['cash'] == 0
    assert result['holdout']['stress'] == -.9
    spec['rule']['hold'] = 2
    result = evo.evaluate(spec, DATES[-1])
    assert result['history']['n'] == 1 and result['history']['end'] == DATES[3]
    assert result['holdout']['end'] == DATES[9]


def test_forward_uses_only_sealed_codes_and_observes_t_plus_one(daily):
    _day(daily, 0)
    _day(daily, 1, a=(11, 11, 10), b=(10, 9.5, 10))
    _day(daily, 2, a=(11, 11, 11), b=(9.5, 10.3, 9.5))
    spec = evo.templates([])[-1]
    assert evo.evaluate(spec, DATES[0])['signals'] == [A]
    assert evo.settle(spec, DATES[0], [B], DATES[1]) is None
    one = evo.settle(spec, DATES[0], [B], DATES[2])
    assert one['net'] == one['base'] == 2.5
    assert one['market'] == 1.25 and one['drawdown'] == 5.5
    assert one['start'] == DATES[0] and one['end'] == DATES[2]
    both = evo.settle(spec, DATES[0], [A, B], DATES[2])
    assert both['filled'] == 1 and both['net'] == 1.25 and both['stress'] == 1.05
    assert evo.settle(spec, DATES[0], [A], DATES[2])['net'] == 0
    for codes in ([], [A, A], ['sz300001'], ['sh600002'], [A, 'sz000005']):
        assert evo.settle(spec, DATES[0], codes, DATES[2]) is None


def test_down_limit_delays_until_sellable_open_and_ex_price_links(daily):
    _day(daily, 0)
    _day(daily, 1)
    _day(daily, 2, a=(10, 9, 10))
    _day(daily, 3, a=(8.1, 8.6, 9))
    _day(daily, 4, a=(8.8, 9, 8.6))
    spec = evo.templates([])[-1]
    assert evo.settle(spec, DATES[0], [A], DATES[3]) is None
    result = evo.settle(spec, DATES[0], [A], DATES[4])
    assert result['end'] == DATES[4] and result['net'] == -12.5
    assert result['drawdown'] == 14.5
    _day(daily, 2, a=(5, 5.1, 5))
    evo.refresh()
    assert evo.settle(spec, DATES[0], [A], DATES[2])['net'] == 1.5


def test_no_skipping_holes_or_reweighting_missing_positions(daily):
    _day(daily, 0)
    _day(daily, 2)
    _day(daily, 3)
    spec = evo.templates([])[-1]
    assert evo.settle(spec, DATES[0], [A], DATES[3]) is None
    assert any(DATES[1] in gap for gap in evo.evaluate(spec, DATES[3])['gaps'])
    for i in range(4, 10):
        _day(daily, i)
    result = evo.evaluate(spec, DATES[9])
    assert result['history']['n'] == 0 and result['holdout']['n'] == 1
    _day(daily, 1, b=None)
    evo.refresh()
    assert evo.settle(spec, DATES[0], [A, B], DATES[3]) is None
    assert evo.settle(spec, DATES[0], [A], DATES[3]) is None  # 原四榜对照缺档
    _day(daily, 1)
    (daily / DATES[1] / 'summary.json').write_text('{"day":"2026-12-07"}', encoding='utf-8')
    evo.refresh()
    assert evo.settle(spec, DATES[0], [A], DATES[3]) is None


def _snapshot(root, i, a, b, industry='电子', prior=10):
    _day(root, i)
    day = DATES[i]
    _csv(root / day / 'market.csv', 'code name open close preclose high low amount net_main industry trade_date',
         [(A, '甲', 10, a[0], prior, max(10, a[0]), 9.7, 5e8, a[1], industry, day),
          (B, '乙', 10, b[0], 10, max(10, b[0]), 9.8, 5e8, b[1], industry, day)])


def test_variant_ids_same_source_industry_pairs_and_gaps(daily):
    specs = evo.variants([])
    assert len(specs) == 7
    for s, old in zip(specs, evo.templates([]), strict=True):
        assert s['id'] == old['id'] and s['rule'] != old['rule']
        assert evo.validate(json.loads(json.dumps(s))) == s
    _snapshot(daily, 0, (10, -6e7), (10, 1e7))
    _snapshot(daily, 1, (11, 6e7), (10.2, 1e7))
    folder = daily / DATES[1]
    meta = {'day': DATES[1], 'zt': 1}
    (folder / 'summary.json').write_text(json.dumps(meta), encoding='utf-8')
    _csv(folder / 'zt.csv', 'code boards breaks industry', [(A, 3, 1, '电子')])
    _snapshot(daily, 2, (10, 6e7), (10, 1e7), industry='')
    _csv(daily / DATES[2] / 'picks.csv', 'list code industry', [('pullback', A, '电子')])
    assert evo.groups([A, B], DATES[1]) == ['电子']
    assert evo.groups([A], DATES[2]) == ['电子']
    assert evo.groups([A, B], DATES[2]) == []
    assert evo.evaluate(specs[0], DATES[2])['signals'] == [A]
    assert evo.evaluate(specs[1], DATES[1])['signals'] == [A]
    assert evo.evaluate(specs[4], DATES[1])['signals'] == [A, B]
    (folder / 'source.txt').write_text(evo.sources.SINA_SOURCE, encoding='utf-8')
    (folder / 'summary.json').write_text(json.dumps(meta | {'flow_source': '新浪'}), encoding='utf-8')
    evo.refresh()
    assert evo.evaluate(specs[1], DATES[1])['signals'] == []
    _csv(folder / 'picks.csv', 'list code industry', [('pullback', A, '煤炭')])
    evo.refresh()
    assert evo.groups([A], DATES[1]) == []


def test_new_breakout_and_retest_use_only_signal_day_or_earlier(daily):
    c, d = evo.variants([])[2:4]
    _snapshot(daily, 0, (10.2, 1e7), (10, 1e7))
    _snapshot(daily, 1, (10, 1e7), (10, 1e7), prior=10.2)
    _snapshot(daily, 2, (10.5, 1e7), (10, 1e7))
    folder = daily / DATES[2]
    _csv(folder / 'picks.csv', 'list code', [('breakout', A)])
    assert evo.evaluate(c, DATES[1])['signals'] == []
    assert evo.evaluate(c, DATES[2])['signals'] == [A]
    assert evo.evaluate(d, DATES[2])['signals'] == [A]
    _snapshot(daily, 2, (10.5, 1e7), (10, 1e7), prior=9.6)
    _csv(folder / 'picks.csv', 'list code', [('breakout', A)])
    _csv(folder / 'auction.csv', 'code close pct', [(A, 10, 4.17)])
    evo.refresh()
    assert not evo.evaluate(d, DATES[2])['signals']


def test_sealed_short_label_and_full_same_day_industry(daily):
    _snapshot(daily, 0, (11, 6e7), (10.2, 1e7), industry='汽车零部件')
    folder = daily / DATES[0]
    (folder / 'summary.json').write_text(json.dumps({'day': DATES[0], 'zt': 1}), encoding='utf-8')
    _csv(folder / 'zt.csv', 'code boards breaks industry', [(A, 2, 0, '汽车零部')])
    assert evo.groups([A, B], DATES[0]) == ['汽车零部件']
    assert evo.evaluate(evo.variants([])[4], DATES[0])['signals'] == [A, B]


def test_same_source_flat_and_event_receipt_cutoff(daily):
    event, flat = evo.variants([])[-2:]
    _day(daily, 0)
    _day(daily, 1)
    result = evo.evaluate(event, DATES[1])
    assert result['signals'] == [] and any('企业事件' in g and '待核' in g for g in result['gaps'])
    assert evo.evaluate(flat, DATES[1])['signals'] == [A]
    day = DATES[1]
    folder = daily / day
    for stamp, expected in [('15:01', []), ('14:59', [A])]:
        _csv(folder / 'event_checks.csv', 'code trade_date published_at verified_at status document_id',
             [(A, day, day+'T09:00', day+'T'+stamp, '原文核验通过', '公告01')])
        evo.refresh()
        assert evo.evaluate(event, day)['signals'] == expected
    (folder / 'source.txt').write_text(evo.sources.SINA_SOURCE, encoding='utf-8')
    (folder / 'summary.json').write_text(json.dumps({'day': day, 'flow_source': '新浪'}), encoding='utf-8')
    evo.refresh()
    assert not evo.evaluate(event, day)['signals'] and not evo.evaluate(flat, day)['signals']
    _day(daily, 1, a=(10, 10.4, 10))
    evo.refresh()
    assert not evo.evaluate(flat, day)['signals']


def test_relative_nav_multiple_baskets_and_trim(daily):
    for i in range(10):
        _day(daily, i)
    _day(daily, 2, a=(10, 10.5, 10))
    _day(daily, 5, a=(10, 9.5, 10))
    spec = evo.templates([])[-1]
    first = evo.settle(spec, DATES[0], [A], DATES[2])
    assert first['nav'] == pytest.approx([.995, 1.045])
    assert first['trimmed'] is None and first['trimmed_n'] == 0
    result = evo.evaluate(spec, DATES[-1])['history']
    assert result['nav'] == pytest.approx([.995, 1.045, 1.039775, .987525])
    assert result['net'] == -1.2475 and result['drawdown'] == 5.5
    assert result['trimmed'] == -5.5 and result['trimmed_n'] == 1
    assert evo.evaluate(spec, DATES[0])['history']['nav'] == []
