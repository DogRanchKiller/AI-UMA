import json

import pandas as pd
import pytest

from ashare import frozen, lens_validation as lens, paths


DAY = '2026-12-11'


def save(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')


def test_missing_and_future_study_leave_gaps(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    desk = dict(day=DAY, study=dict(version=1, end='2026-12-12', methods=[{}, {}, {}]))
    result = lens.build({'dates': [DAY, '2026-12-12'], 'market': {DAY: {'rows': {'a': []}}}}, desk)
    assert result['title'] == '研究证据暂缺'
    assert result['tables'] == []
    assert dict(result['metrics'])['近期可核行情快照'] == '1/1 个市场日'


def test_method_stress_and_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    t = dict(days=1, last=DAY, n=4, done=2, blocked=1, pending=1, gap=.15, net=.25, base=.10,
             trimmed=None, spaced=.15)
    study = dict(version=1, end=DAY, cost=.3, methods=[dict(choices=[1, 2], total=t)] * 3)
    result = lens.build({}, dict(day=DAY, study=study))
    assert result['tables'][0]['rows'][0][2:] == ['2/4', '1/1', '+0.25%', '+0.10%', '+0.15 点', '—', '+0.15 点', '-0.05 点']
    assert result['title'] == '尚无可确认通过的策略或模型'


@pytest.fixture
def model(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(lens, 'model_version', lambda: 'v1')
    root = tmp_path / 'research' / 'model-lab'
    registered = '2026-11-30'
    comparison = dict(name='岭回归', days=20, model_pct=.1, base_pct=-1, universe_pct=.2, vs_universe_pp=-.1)
    report = dict(day=DAY, start=registered, version='v1', coverage={'identity_rows': 2}, rows=10, stages={
        '6': {'metrics': dict(slots=10, model_known=9, base_known=8), 'comparison': [comparison]},
        '8': {'metrics': dict(registered=registered, replay=False, version='v1')},
        '9': {'gate': dict(registered=registered)}})
    lock = {'at': '2026-12-01T15:30:00+08:00', 'model': ['a'], 'base': ['b']}
    raw = dict(model=1., base=.2, lock=lock, end='2026-12-07', settled=DAY)
    five = dict(registered=registered, forward={'2026-12-01': raw,
                '2026-12-02': dict(raw, model=100., settled='2026-12-12')})
    three = dict(registered=registered, cutoff=registered, years=4, wins=1, history={'batches': 100}, settled={})
    save(root / 'latest.json', report)
    save(root / 'versions' / 'registry.json', {'versions': {'v1': five}})
    save(root / 'versions' / 'three-day.json', {'versions': {'v1': three}})
    return root, report


def test_forward_only_counts_visible_locks(model):
    result = lens.build({}, {'day': DAY})
    coverage, history, forward = result['tables']
    assert '20.00%' in coverage['rows'][0][1]
    assert history['rows'][0][-2:] == ['-0.10 点', '+0.00 点']
    assert forward['rows'] == [['五日岭回归', '观察不足', '1/20', '+1.00%', '+0.80 点'],
                               ['三日环境选择', '暂停晋级，历史未达标', '0/30（成交 0/20）', '—', '—']]


def test_changed_version_future_registration_and_bad_lock(model, monkeypatch):
    root, _ = model
    path = root / 'versions' / 'registry.json'
    book = json.loads(path.read_text(encoding='utf-8'))
    entry = book['versions']['v1']
    entry['forward']['2026-12-01']['lock']['at'] = '2026-12-02T15:30:00+08:00'
    save(path, book)
    assert '待核' in lens.build({}, {'day': DAY})['tables'][-1]['rows'][0][1]
    entry['registered'] = '2026-12-13'
    save(path, book)
    assert lens.build({}, {'day': DAY})['tables'][-1]['rows'][0][1] == '截至当日尚未登记'
    monkeypatch.setattr(lens, 'model_version', lambda: 'v2')
    assert lens.build({}, {'day': DAY})['tables'] == []


def test_frozen_cutoff_and_unapproved_change(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    save(tmp_path / 'frozen_rules.json', dict(date='2026-12-06', history_through='2026-12-04',
         evaluation=frozen.EVALUATION, rules=[dict(id=1, stable=False)]))
    fingerprint = frozen._fingerprint()
    save(tmp_path / 'frozen_impl.json', dict(written_at='2026-12-07T16:00:00', amendment=frozen.AMENDMENT, **fingerprint))
    rows = [dict(date='2026-12-07', id=0, side='calendar', status='已观察')]
    rows.extend(dict(date='2026-12-07', id=1, side=side, code=code, sold=DAY, ret=ret, status='已结算')
                for side, code, ret in [('all', 'b', .01), ('list', 'a', .02)])
    pd.DataFrame(rows, columns=frozen.FIELDS).to_csv(tmp_path / 'frozen_track.csv', index=False)
    table = lens.build({}, {'day': DAY})['tables'][0]
    assert table['rows'][0] == ['规则 1', '未通过', '1/20', '1/50', '+1.00 点', '—', '收集中']
    assert lens.build({}, {'day': '2026-12-10'})['tables'] == []
    fingerprint['code']['rules.buy'] = '未经登记'
    monkeypatch.setattr(frozen, '_fingerprint', lambda: fingerprint)
    assert '指纹未核准' in lens.build({}, {'day': DAY})['tables'][0]['rows'][0][-1]
