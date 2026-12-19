import json

import pytest

from ashare import paths, study_lab


DAY = '2026-12-17'
VERSION = '1234567890abcdef'


@pytest.fixture
def archive(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    root = tmp_path / 'research/model-lab'
    (root / 'versions').mkdir(parents=True)
    history = dict(batches=110, trades=60, net=-0.1, base=-0.3, market=-0.2, stressed=-0.264, drawdown=31)
    lock = dict(at=DAY + 'T16:01:00+08:00', base='sh600000', model=None, universe=['sh600000'])
    entry = dict(cutoff='2026-11-30', registered='2026-12-01', history=history, years=6, wins=2,
                 pending={DAY: lock}, settled={})
    book = dict(latest=DAY, versions={VERSION: entry})
    registry = dict(runs=[dict(day=DAY, at=lock['at'], version=VERSION, replay=False)])
    forward = dict(batches=0, trades=0, net=None, stressed=None, drawdown=None, market=None, base=None)
    gate = dict(registered=entry['registered'], history=history, years=6, wins=2, forward=forward,
                pending=1, history_ok=True, live_ok=True)
    report = dict(day=DAY, version=VERSION, stages={
        '6': dict(paired=[dict(date='2026-12-04', end='2026-12-14', model=1, base=0.8)],
                  metrics=dict(horizon=5, train_days=120, model_pct=1, base_pct=0.8, paired_days=1)),
        '7': dict(omissions=[dict(date=DAY, origin='限时封存', answers=[], private='隐藏内容')],
                  metrics=dict(unanswered=1)),
        '8': dict(metrics=dict(replay=False)),
        '9': dict(gate=gate, metrics=dict(rejected=dict(days=5, trades=5, gains=2, losses=3, trade_pct=-0.2)))})
    return root, report, book, registry


def _build(archive, day=DAY):
    root, report, book, registry = archive
    for name, data in [('latest.json', report), ('versions/three-day.json', book), ('versions/registry.json', registry)]:
        (root / name).write_text(json.dumps(data), encoding='utf-8')
    result = study_lab.build(day)
    text = json.dumps(result, ensure_ascii=False, allow_nan=False)
    assert '隐藏内容' not in text and 'sh600000' not in text
    return result


def test_topics_and_refusal_override_report_flags(archive):
    result = _build(archive)
    assert '拒绝晋级' in result['summary']
    assert len(result['topics']) == 3
    assert all(t['hypothesis'] and t['reject'] for t in result['topics'])
    text = ''.join(row['detail'] for row in result['rows'])
    for phrase in ('31.00%', '双倍成本', '年度 2/6', '前向不重叠 0/30', '错过 2 笔盈利', '避开 3 笔亏损', '无人作答 1 题'):
        assert phrase in text
    assert result['rolling']['days'] == 1
    assert result['audit']['forward']['net'] is None
    assert not result['audit']['history_ok'] and not result['audit']['forward_ok']
    assert any('独立样本' in g for g in result['gaps'])


@pytest.mark.parametrize('day', ['2026-12-16', '2026-12-18'])
def test_never_borrow_other_days(archive, day):
    result = _build(archive, day)
    assert result['gaps'] and not result['rows'] and not result['topics']
    assert VERSION not in str(result)


def test_replay_and_late_run_are_not_prospective(archive):
    _, report, _, registry = archive
    report['stages']['8']['metrics']['replay'] = True
    assert not _build(archive)['rows']
    report['stages']['8']['metrics']['replay'] = False
    registry['runs'][0]['at'] = '2026-12-17T17:00:00+00:00'
    assert not _build(archive)['rows']


def test_isolate_inconsistent_or_nonfinite_evidence(archive):
    _, report, book, _ = archive
    report['stages']['6']['paired'][0]['end'] = '2026-12-18'
    report['stages']['9']['metrics']['rejected']['trade_pct'] = float('nan')
    book['versions'][VERSION]['pending'][DAY]['at'] = DAY + 'T14:59:00+08:00'
    result = _build(archive)
    assert result['rolling'] is None and result['audit'] is None
    assert '拒绝晋级' in result['summary'] and len(result['topics']) == 1
    assert '盲评' in result['topics'][0]['title']


def test_forward_requires_seven_sessions_and_excludes_overlap(archive):
    _, report, book, _ = archive
    entry = book['versions'][VERSION]
    for start, end in [('2026-12-03', '2026-12-14'), ('2026-12-04', '2026-12-15')]:
        lock = dict(entry['pending'][DAY], at=start + 'T16:00:00+08:00', model='sh600000')
        entry['settled'][start] = dict(date=start, end=end, settled=end, lock=lock, model=1, base=1, market=0)
    gate = report['stages']['9']['gate']
    gate['forward'] = dict(batches=1, trades=1, net=1, stressed=0.7, drawdown=0, market=0, base=1)
    result = _build(archive)
    assert result['audit']['forward']['batches'] == 1
    assert not result['audit']['forward_ok']
    entry['settled']['2026-12-04']['end'] = '2026-12-14'
    assert _build(archive)['audit'] is None


def test_no_results_cannot_be_promoted_from_a_summary(archive):
    _, report, _, _ = archive
    report['stages']['9']['gate']['forward']['batches'] = 35
    result = _build(archive)
    assert result['audit'] is None and '拒绝晋级' in result['summary']


def _daily_cases():
    # 第一笔开盘封板，第二笔盈利，第三笔亏损，第四笔无入场价，第五笔退出跌停。
    codes = [f'sh60010{i}' for i in range(5)]
    for i, day in enumerate(('2026-12-11', '2026-12-14', '2026-12-15', '2026-12-16', DAY)):
        folder = paths.DAILY / day
        folder.mkdir(parents=True)
        (folder / 'published.txt').write_text('已发布', encoding='utf-8')
        (folder / 'summary.json').write_text(json.dumps(dict(day=day, down=4, up=1)), encoding='utf-8')
        market = ['code,name,trade_date,open,close,preclose,low,high,volume']
        picks = ['code,list,close']
        for n, code in enumerate(codes):
            prev = 11 if n == 0 and i > 1 else 10
            op = 11 if n == 0 and i else 10
            if i == 4:
                op = [12, 10.8, 9.6, 10, 9][n]
            if not (i == 1 and n == 3):
                market.append(f'{code},示例,{day},{op},{op},{prev},{op},{op},1234')
                picks.append(f'{code},first,{op}')
        (folder / 'market.csv').write_text('\n'.join(market), encoding='utf-8')
        (folder / 'picks.csv').write_text('\n'.join(picks), encoding='utf-8')


def test_extreme_winner_blocked_missing_entry_and_stuck_exit(archive):
    _daily_cases()
    result = _build(archive)
    stress = result['stress']
    assert stress['mature'] == 5 and stress['pending'] == 19
    assert stress['full']['n'] == 3 and stress['blocked'] == stress['missing'] == stress['stuck'] == 1
    assert stress['executable']['mean'] == pytest.approx(1.7)
    assert stress['executable']['trimmed'] == pytest.approx(-4.3)
    assert stress['executable']['cash'] == pytest.approx(-2.15)
    assert stress['cash']['mean'] == pytest.approx(.85)
    assert stress['skip']['mean'] == 0 and stress['skip']['share'] is None
    assert stress['wait']['mean'] > stress['base']['mean']
    assert result['audit']['eligible'] is False
    assert {r['code'] for r in result['rows'] if 'code' in r} >= {'sh600100', 'sh600101', 'sh600102'}


def test_future_quotes_do_not_change_replay_and_bad_dates_do_not_shift_exit(archive):
    _daily_cases()
    before = _build(archive)
    future = paths.DAILY / '2026-12-18'
    future.mkdir()
    (future / 'published.txt').write_text('已发布', encoding='utf-8')
    assert _build(archive) == before
    file = paths.DAILY / DAY / 'market.csv'
    file.write_text(file.read_text(encoding='utf-8').replace(DAY, '2026-12-18'), encoding='utf-8')
    result = _build(archive)
    assert result['stress']['executable']['mean'] is None
    assert result['stress']['stuck'] == 3
    assert any(DAY in gap for gap in result['gaps'])
