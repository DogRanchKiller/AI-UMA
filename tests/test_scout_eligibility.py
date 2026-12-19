from datetime import date, datetime, timedelta

import pytest

from ashare import paths, scout_archive as store, scout_eligibility as gate


DAY, TARGET, CODE = '2026-12-17', '2026-12-18', 'sh603626'
TODAY = date.fromisoformat(TARGET)


def _strategy():
    return dict(id='test', name='测试策略', revision='v1', group='突破', status='active', reason='仅隔离验证',
                owner='甲', criteria='按登记基准检验', expires='2026-12-31T15:00:00+08:00',
                history=dict(start='2025-01-01', end='2025-06-30', n=60, passed=True, report='历史对照'),
                holdout=dict(start='2025-07-01', end='2025-12-31', n=50, passed=True, report='独立留出'),
                forward=dict(start='2026-01-01', end='2026-11-30', n=80, passed=True, report='后续模拟'),
                stress=dict(passed=True, report='滑点与极端行情'), review=dict(passed=True, report='核验记录', reviewer='乙'))


def _slot(hm='09:34', **changes):
    folder = paths.DATA / 'minute' / TARGET / 'slots'
    folder.mkdir(parents=True, exist_ok=True)
    row = dict(quote_at='20261218' + hm.replace(':', '') + '02', collected_at=f'{TARGET}T{hm}:03+08:00',
               name='甲股', price=12.01, preclose=12, limit_up=13.2, ask=12.02, ask_volume=3,
               volume=1000, amount=1200000, issues=[])
    file = folder / (hm.replace(':', '') + '.json')
    file.write_bytes(store._encode(dict(day=TARGET, minute=hm, source='腾讯', rows={CODE: row | changes})))
    return file


@pytest.fixture
def setup(tmp_path, monkeypatch, request):
    monkeypatch.setattr(paths, 'DATA', tmp_path)
    monkeypatch.setattr(paths, 'DAILY', tmp_path / 'daily')
    if getattr(request, 'param', None) == 'formal':
        monkeypatch.setattr(paths, 'HOME', tmp_path)
        for flag in ('formal', 'private_jobs', 'research_jobs', 'relay'):
            (tmp_path / f'{flag}_enabled').touch()
    clock = [datetime.fromisoformat(DAY + 'T14:00:00+08:00')]
    monkeypatch.setattr(store, '_now', lambda: clock[0])
    gate.record('strategy', _strategy())
    stock = dict(name='甲股', industry='电子', current_industry=True, close=12, groups=['突破'], origin='突破',
                 net=500, pm=200, bar_ok=True)
    candidate = dict(code=CODE, name='甲股', group='突破', reason='隔离测试', risk='测试反证', industry='电子')
    scan = dict(day=DAY, universe={CODE: stock}, lists_ok=True, candidates=[candidate], industries=[], gaps=[],
                flow_source='东财', coverage='隔离测试')
    monkeypatch.setattr(store.scout, 'build', lambda day: scan if day == DAY else
                        dict(day=day, universe={}, candidates=[], industries=[], gaps=[], coverage='未完成收盘初筛'))
    d1 = tmp_path / 'decision/D1/plans' / f'{TARGET}.json'
    d1.parent.mkdir(parents=True)
    row = dict(code=CODE, name='甲股', close=1200, why=['测试依据'], against=[], caution=[], missing=[])
    d1.write_bytes(store._encode(dict(day=DAY, target=TARGET, sealed=DAY+'T16:00:00+08:00', rows=[row])))
    clock[0] = clock[0].replace(hour=17)
    version = store.freeze(DAY, 'seal')
    model = dict(model='模型甲')
    answer = dict(day=DAY, version=version, code=CODE, finding='隔离验证', counter='反证', verify='核实',
                  quote='测试依据', verdict='继续研究')
    monkeypatch.setattr(store.ai_relay, 'settings', lambda: model)
    monkeypatch.setattr(store.ai_relay, 'ask', lambda *args: answer)
    store.run(DAY, version, CODE, 'study')
    model['model'] = '模型乙'
    store.run(DAY, version, CODE, 'review')
    clock[0] = datetime.fromisoformat(TARGET + 'T09:34:10+08:00')
    _slot()
    batch = gate.prepare(DAY, version, CODE, 'test')
    batch['plans'][CODE].update(stop=1150, fee=510, rank=1, monitor=False, until=TARGET+'T09:49:10+08:00',
                               fit='处于适用行业', why='相对同行走势', risk=dict(passed=True, reviewer='丙', basis='核对风险'))
    return batch, clock, model, answer


def _read(batch):
    data = store.load(DAY, batch['version'])
    return gate.evaluate(data, store.results(data, TODAY), TODAY)


def test_research_connects_next_day_valuation_to_sealed_day(setup):
    from ashare import web_research

    batch, *_ = setup
    gate.record('plan', batch)
    days = web_research.build(TODAY)
    e = days[DAY]['scout']['eligibility']
    assert e['accountDay'] == TARGET and e['prices'][CODE] == 1201
    assert e['plans'][CODE]['reasons'] == []
    assert days[TARGET]['scout']['eligibility']['plans'] == {}


@pytest.mark.parametrize('setup', ['local', 'formal'], indirect=True)
def test_complete_flow_read_only_later_upgrade_and_withdrawal(setup):
    batch, clock, *_ = setup
    assert '缺本机' in _read(batch)['reasons'][0]
    gate.record('plan', batch)
    before = {p: p.read_bytes() for p in paths.DATA.rglob('*') if p.is_file()}
    assert _read(batch) == dict(reasons=[], accountDay=TARGET, prices={CODE:1201}, checked=clock[0].isoformat(),
        minute=TARGET+'T09:34:00+08:00', refresh=TARGET+'T09:36:00+08:00', plans={CODE: dict(reasons=[], strategy='测试策略 v1', rank=1,
        price=1202, stop=1150, fee=510, monitor=False, add=False, minutes=15, until=TARGET+'T09:49:10+08:00',
        why='相对同行走势')})
    assert before == {p: p.read_bytes() for p in paths.DATA.rglob('*') if p.is_file()}
    clock[0] += timedelta(seconds=5)
    batch['plans'][CODE]['add_review'] = dict(passed=True, reviewer='丙', basis='另核加仓')
    gate.record('plan', batch)
    assert _read(batch)['plans'][CODE]['add'] is True
    clock[0] += timedelta(seconds=5)
    gate.record('plan', batch | {'plans': {}})
    assert '撤回' in _read(batch)['reasons'][0]


@pytest.mark.parametrize('flags', [(), ('formal', 'publish'), ('private_jobs', 'research_jobs', 'relay'),
                                   ('formal', 'research_jobs'), ('formal', 'private_jobs')])
def test_unauthorized_instance_stops_before_reading_research(tmp_path, monkeypatch, flags):
    monkeypatch.setattr(paths, 'HOME', tmp_path)
    monkeypatch.setattr(paths, 'DATA', tmp_path / 'data')
    for flag in flags:
        (tmp_path / f'{flag}_enabled').touch()
    monkeypatch.setattr(store, '_sources', lambda *args: pytest.fail('提前读取原件'))
    monkeypatch.setattr(store, 'load', lambda *args: pytest.fail('提前读取封存'))
    with pytest.raises(ValueError, match='研究授权'):
        store.freeze(DAY, 'seal')
    for role in ('study', 'review', 'missed'):
        with pytest.raises(ValueError, match='研究授权'):
            store.run(DAY, 'version', CODE, role)
    with pytest.raises(ValueError, match='研究授权'):
        gate.prepare(DAY, 'version', CODE, 'test')
    for kind in ('strategy', 'plan'):
        with pytest.raises(ValueError, match='研究授权'):
            gate.record(kind, {})
    assert gate.evaluate({}, {}, TODAY) == dict(reasons=['当前实例未获研究授权'], plans={})
    assert not paths.DATA.exists()


@pytest.mark.parametrize('field', ['history', 'holdout', 'forward', 'stress', 'review'])
def test_missing_or_failed_stage(setup, field):
    strategy = _strategy()
    strategy[field]['passed'] = False
    with pytest.raises(ValueError, match='未通过'):
        gate.record('strategy', strategy)
    del strategy[field]
    with pytest.raises(ValueError, match='缺报告'):
        gate.record('strategy', strategy)


def test_strategy_overlap_independence_and_newer_suspension(setup):
    batch, clock, *_ = setup
    gate.record('plan', batch)
    s = _strategy()
    s['holdout']['start'] = '2025-06-30'
    with pytest.raises(ValueError, match='独立样本'):
        gate.record('strategy', s)
    s = _strategy()
    s['review']['reviewer'] = ' 甲 '
    with pytest.raises(ValueError, match='不独立'):
        gate.record('strategy', s)
    clock[0] += timedelta(seconds=1)
    gate.record('strategy', _strategy() | {'status': 'paused'})
    blocked = _read(batch)['plans'][CODE]
    assert '暂停' in blocked['reasons'][0]
    assert blocked['price'] == 1202 and blocked['rank'] == 1 and blocked['minutes'] == 15
    assert blocked['strategy'] == '测试策略 v1' and blocked['add'] is False


def test_conflicting_rank_cannot_be_recorded(setup):
    batch, *_ = setup
    batch['plans']['sz000001'] = batch['plans'][CODE].copy()
    with pytest.raises(ValueError, match='顺位冲突'):
        gate.record('plan', batch)


@pytest.mark.parametrize(('kind', 'reason'), [('失败', '失败'), ('过时', '过时'), ('同名', '不独立'),
                                            ('存疑', '存疑'), ('更新', '最新研究回执')])
def test_latest_receipt_cannot_borrow_old_success(setup, monkeypatch, kind, reason):
    batch, clock, model, answer = setup
    gate.record('plan', batch)
    now = clock[0]
    clock[0] = datetime.fromisoformat(DAY + 'T21:37:00+08:00')
    if kind == '失败':
        answer['quote'] = '无效引用'
    elif kind == '同名':
        model['model'] = ' 模型甲 '
    elif kind == '存疑':
        answer['verdict'] = '存疑'
    elif kind == '过时':
        def late(*args):
            clock[0] += timedelta(minutes=1)
            return answer
        monkeypatch.setattr(store.ai_relay, 'ask', late)
    store.run(DAY, batch['version'], CODE, 'review')
    clock[0] = now
    data = store.load(DAY, batch['version'])
    result = store.results(data, TODAY)
    if kind != '存疑':
        assert result['states'][CODE]['ready']
    assert reason in gate.evaluate(data, result, TODAY)['plans'][CODE]['reasons'][0]


def test_preview_replay_wrong_day_missing_history_and_changed_source(setup):
    batch, *_ = setup
    gate.record('plan', batch)
    data = store.load(DAY, batch['version'])
    result = store.results(data, TODAY)
    for mode in ('preview', 'replay'):
        assert gate.evaluate(dict(mode=mode), result, TODAY)['reasons']
    assert gate.evaluate(data, result, date.fromisoformat(DAY))['reasons']
    result['states'][CODE]['history'] = []
    assert '缺真实研究' in gate.evaluate(data, result, TODAY)['plans'][CODE]['reasons'][0]
    d1 = paths.DATA / 'decision/D1/plans' / f'{TARGET}.json'
    d1.write_text('{}')
    assert '原始资料' in _read(batch)['reasons'][0]


@pytest.mark.parametrize('changes', [dict(rank=True), dict(fee=-1), dict(price=1201), dict(stop=1202),
                                   dict(monitor=0), dict(why=''), dict(fit=''), dict(risk={'passed': True}),
                                   dict(add_review={'passed': False}), dict(certificate='错误凭证'),
                                   dict(until=TARGET+'T09:35:00+08:00'), dict(until=TARGET+'T10:00:00'),
                                   dict(until=TARGET+'T13:05:00+08:00')])
def test_plan_fields_rejected_at_entry(setup, changes):
    batch, *_ = setup
    batch['plans'][CODE].update(changes)
    with pytest.raises(ValueError):
        gate.record('plan', batch)


@pytest.mark.parametrize('changes', [dict(ask=12.03), dict(ask_volume=0), dict(price=11.50), dict(issues=['停牌']),
                                   dict(preclose=11), dict(name='ST甲股'), dict(volume=0), dict(limit_up=15),
                                   dict(quote_at='20261218093458'), dict(collected_at=TARGET+'T09:36:01+08:00')])
def test_subsequent_invalid_quote_survives_rebound(setup, changes):
    batch, clock, *_ = setup
    gate.record('plan', batch)
    clock[0] += timedelta(minutes=1)
    _slot('09:35', **changes)
    assert _read(batch)['plans'][CODE]['reasons']
    clock[0] += timedelta(minutes=1)
    _slot('09:36')
    assert _read(batch)['plans'][CODE]['reasons']


def test_quote_unavailable_until_received(setup):
    batch, clock, *_ = setup
    gate.record('plan', batch)
    clock[0] += timedelta(minutes=1)
    _slot('09:35', collected_at=TARGET+'T09:35:59+08:00')
    assert '时点' in _read(batch)['plans'][CODE]['reasons'][0]
    clock[0] += timedelta(minutes=1)
    assert not _read(batch)['plans'][CODE]['reasons']


def test_following_minutes_missing_slot_expiry_and_tamper(setup):
    batch, clock, *_ = setup
    digest = gate.record('plan', batch)
    clock[0] += timedelta(minutes=2)
    _slot('09:36')
    assert '缺档' in _read(batch)['plans'][CODE]['reasons'][0]
    _slot('09:35')
    assert not _read(batch)['plans'][CODE]['reasons']
    _slot(volume=999)
    assert '原件' in _read(batch)['plans'][CODE]['reasons'][0]
    clock[0] += timedelta(minutes=13)
    assert '过期' in _read(batch)['plans'][CODE]['reasons'][0]
    file = paths.DATA / 'scout-eligibility' / 'plans' / DAY / batch['version'] / f'{digest}.json'
    file.write_bytes(file.read_bytes() + b' ')
    assert '摘要' in _read(batch)['reasons'][0]
