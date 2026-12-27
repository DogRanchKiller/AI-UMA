"""合成验证只进 pytest 临时目录，既有研究原件只读。"""
from datetime import date
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from scripts import v3_queue as q


DAY = '2026-12-25'
R2_DAY = '2026-12-26'
SESSIONS = [d.isoformat() for d in q.exchange_calendar.confirmed_sessions(date(2025, 1, 1), date(2026, 12, 24))]


def plan(**fields):
    event = dict(op='register', topic='S24', origin='本机登记', registered=DAY, owner='甲', name='合成测试',
                 reason='合成机制', novelty='合成查重', trade='合成交易规则', data='合成行情', counter='合成反证',
                 prior_confirmed=True, confirmed=True, groups={'G': '合成规则'}, terms=q.TERMS,
                 source='plan.md', sha256=hashlib.sha256(b'fixture').hexdigest(), criteria=q.gov.criteria())
    return dict(event, **fields)


def sample(i, start=None, end=None, net=1.):
    start = start or SESSIONS[2*i]
    end = end or SESSIONS[2*i+1]
    return dict(n=1, start=start, end=end, batch=f'b{i}', market_day=start, base_day=start,
                net=net, stress=net-.4, nav=[1+net/100], market=.2, base=.3, filled_ratio=1.,
                confirmed=True, settled=True, terms=q.TERMS)


@pytest.fixture
def archive_root(tmp_path):
    root = next((p for p in Path(q.__file__).parents if (p / q.ARCHIVES[0][0]).exists()
                 and (p / q.ARCHIVES[-1][0]).exists()), None)
    if not root:
        pytest.skip('本地旧研究证据未随代码分发')
    for path, _ in q.ARCHIVES:
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(root / path, tmp_path / path)
    return root


def test_real_cli_import_and_replay(tmp_path, archive_root):
    (tmp_path / 'plan.md').write_bytes(b'fixture')
    folder = tmp_path / q.RELEASE / 'queue'

    def cli(event=None, error=''):
        cmd = [sys.executable, '-X', 'utf8', '-B', q.__file__]
        if event:
            (tmp_path / 'input.json').write_text(json.dumps(event), 'utf8')
            cmd.append('input.json')
        proc = subprocess.run(cmd, cwd=tmp_path, capture_output=True, encoding='utf8')
        assert proc.returncode == (2 if error else 0), proc.stderr
        assert error in proc.stderr
        return json.loads((folder / 'queue.json').read_bytes())

    data = cli()
    assert len(data['attempts']) == data['counts']['淘汰'] == 4 and not data['waiting']
    assert data['attempts'][0]['history'][0]['n'] == 127
    assert data['attempts'][-1]['history'][1]['n'] == 226
    assert '无待验证版本' in (folder / '进度.md').read_text('utf8')
    event = plan(origin='外部导入')
    cli(dict(event, prior_confirmed=False), '核实原稿')
    cli(dict(event, groups=dict(A='合成', B=' 合 成 ')), '规则重复')
    cli(dict(event, groups={str(i): str(i) for i in range(4)}), '1–3 组')
    version = cli(event)['waiting'][0]
    assert len(cli(event)['attempts']) == 5
    cli(dict(event, topic='S11'), '名额已满')
    conclusion = dict(op='conclusion', version=version, confirmed=True, reason='合成原因',
                      source='plan.md', sha256=event['sha256'], status='淘汰')
    cli(dict(conclusion, status='正式通过'), '逐批证据')
    cli(conclusion, '登记稿不能代替结论')
    (tmp_path / 'result.md').write_bytes(b'result')
    conclusion.update(source='result.md', sha256=hashlib.sha256(b'result').hexdigest())
    assert cli(conclusion)['counts']['淘汰'] == 5
    assert len(list((folder / 'events').glob('*.json'))) == 2
    (tmp_path / 'plan.md').write_bytes(b'changed')
    cli(error='证据摘要不符')


def manifest(rows):
    return [[r['batch'], r['start'], r['end']] for r in rows]


@pytest.fixture
def trial(tmp_path):
    items, used = {}, set()
    q.apply(items, plan(), DAY, used)
    v, = items.values()

    def send(op, day=DAY, **kwargs):
        event = dict(op=op, version=v['version'], confirmed=True, source='test', sha256=q.digest(kwargs), **kwargs)
        if op == 'history':
            event.update(mechanism_passed=True, counter_checked=True, criteria_met=True)
        q.apply(items, event, day, used, tmp_path)
    return v, send


@pytest.mark.parametrize('change,reason', [
    ({'confirmed': False}, '未经确认'), ({'settled': False}, '未完整结算'),
    ({'batch': 'B0'}, '不可复用'), ({'n': 60}, '逐批'), ({'market_day': None}, '对照'),
    ({'stress': 1.}, '成本'), ({'terms': {}}, '费用'), ({'nav': []}, '净值'),
    ({'end': '2026-12-26'}, '尚未结束'), ({'base': None}, '收益无效'),
])
def test_invalid_history(trial, change, reason):
    v, send = trial
    send('history_plan', manifest=manifest([sample(0), sample(1)]))
    with pytest.raises(ValueError, match=reason):
        send('history', plan=v['history_plan'], rows=[sample(0), dict(sample(1), **change)])
    assert not v['history_pending']


@pytest.mark.parametrize('change,reason', [
    ({'market': 1.}, '未跑赢市场'), ({'base': 1.}, '未跑赢基准'),
    ({'nav': [.88, 1.01]}, '回撤超限'), ({'net': .4, 'stress': 0., 'nav': [1.004]}, '压力测试'),
    ({'net': 0., 'stress': -.4, 'nav': [1.]}, '净收益'),
])
def test_failures(trial, change, reason):
    v, send = trial
    rows = [dict(sample(i), **change) for i in range(60)]
    send('history_plan', manifest=manifest(rows))
    send('history', plan=v['history_plan'], rows=rows)
    assert v['status'] == '淘汰' and reason in v['reason']


def test_trim(trial):
    v, send = trial
    rows = [sample(i, net=20. if i < 3 else -.01) for i in range(60)]
    send('history_plan', manifest=manifest(rows))
    send('history', plan=v['history_plan'], rows=rows)
    assert v['status'] == '淘汰' and '极端盈利' in v['reason']


def test_cannot_rename_same_history_across_versions():
    items, used = {}, set()
    q.apply(items, plan(groups={'A': '合成甲', 'B': '合成乙'}), DAY, used)
    a, b = items
    for version, row in ((a, sample(1)), (b, dict(sample(1), batch='新名字'))):
        q.apply(items, dict(op='history_plan', version=version, confirmed=True, manifest=manifest([row])), DAY, used)
    event = dict(op='history', version=a, confirmed=True, sha256='fixture', rows=[sample(1)], plan=items[a]['history_plan'],
                 mechanism_passed=True, counter_checked=True, criteria_met=True)
    q.apply(items, event, DAY, used)
    with pytest.raises(ValueError, match='不可复用'):
        q.apply(items, dict(event, version=b, plan=items[b]['history_plan'], rows=[row]), DAY, used)


def test_partial_history_never_qualifies(trial):
    v, send = trial
    rows = [sample(i, net=1. if i < 60 else -3.) for i in range(120)]
    with pytest.raises(ValueError, match='先封存'):
        send('history', rows=rows[:60])
    send('history_plan', manifest=manifest(rows))
    p = v['history_plan']
    assert p == dict(count=120, first=rows[0]['start'], last=rows[-1]['start'], sha256=q.digest(manifest(rows)))
    for change in ({'count': 60}, {'first': rows[1]['start']}, {'last': rows[59]['start']}, {'sha256': '0'*64}):
        with pytest.raises(ValueError, match='清单摘要'):
            send('history', plan=dict(p, **change), rows=rows[:60])
    with pytest.raises(ValueError, match='全量清单'):
        send('history', plan=p, rows=rows[:30]+rows[31:])
    send('history', plan=p, rows=rows[:60])
    assert v['status'] == '待历史验证' and '60/120' in v['reason'] and not v['training']
    with pytest.raises(ValueError, match='不能替换'):
        send('history_plan', manifest=manifest(rows[:60]))
    with pytest.raises(ValueError, match='独立首个信号前'):
        send('implementation', files={})
    with pytest.raises(ValueError, match='新信号'):
        send('signal', '2026-12-28', start='2026-12-28', batch='b120', stage='independent', selection='x')
    send('history', plan=p, rows=rows[60:])
    assert v['status'] == '淘汰' and '回撤超限' in v['reason'] and len(v['training']) == 120


@pytest.mark.parametrize('start,end,reason', [
    ('2024-01-06', '2024-01-07', '非交易日'), ('2024-01-08', '2024-01-09', '未核实'),
    ('2025-01-27', '2025-01-28', '非交易日'), ('2025-10-01', '2025-10-09', '非交易日'),
])
def test_history_calendar(trial, start, end, reason):
    v, send = trial
    with pytest.raises(ValueError, match=reason):
        send('history_plan', manifest=[['x', start, end]])
    assert v['status'] == '待历史验证' and 'history_plan' not in v


@pytest.mark.parametrize('lose_last', [False, True])
def test_sequence_and_review(trial, tmp_path, lose_last):
    v, send = trial
    rows = [sample(i) for i in range(60)]
    send('history_plan', manifest=manifest(rows))
    send('history', plan=v['history_plan'], rows=rows[:59])
    assert v['status'] == '待历史验证'
    send('history', plan=v['history_plan'], rows=rows[59:])
    assert v['status'] == '历史候选'
    with pytest.raises(ValueError, match='先封存选股实现'):
        send('signal', '2026-12-28', start='2026-12-28', stage='independent', batch='x', selection='x')
    code = tmp_path / 'select.py'
    code.write_bytes(b'picks = [1]')
    files = {code.name: hashlib.sha256(code.read_bytes()).hexdigest()}
    with pytest.raises(ValueError, match='证据摘要不符'):
        send('implementation', files={code.name: '0'*64})
    send('implementation', files=files)
    assert v['engine'] == q.digest(files) != v['registration_sha256']
    with pytest.raises(ValueError, match='另立版本'):
        send('implementation', files=files)
    with pytest.raises(ValueError, match='必须先'):
        send('settle', row=sample(60))
    days = iter(q.exchange_calendar.confirmed_sessions(date(2026, 12, 28), date(2027, 6, 30)))
    for i in range(40):
        start, end = next(days).isoformat(), next(days).isoformat()
        fields = dict(start=start, selection='合成信号', stage='independent' if i < 20 else 'forward', batch=f'b{60+i}',
                      engine=v['engine'])
        if i == 0:
            for wrong_day in (DAY, '2026-12-27'):
                with pytest.raises(ValueError, match='新信号'):
                    send('signal', wrong_day, **dict(fields, start=wrong_day))
            with pytest.raises(ValueError, match='新信号'):
                send('signal', start, **dict(fields, stage='forward'))
            with pytest.raises(ValueError, match='不可复用'):
                send('signal', start, **dict(fields, batch='b1'))
        if i in (0, 20):
            with pytest.raises(ValueError, match='选股实现不符'):
                send('signal', start, **dict(fields, engine='0'*64))
            code.write_bytes(b'picks = [2]')
            with pytest.raises(ValueError, match='证据摘要不符'):
                send('signal', start, **fields)
            code.write_bytes(b'picks = [1]')
        send('signal', start, **fields)
        row = dict(sample(60+i, start, end, net=-.1 if lose_last and i == 39 else 1.), **v['pending'])
        if i == 0:
            for key in ('signal', 'engine'):
                with pytest.raises(ValueError, match='封存信号不符'):
                    send('settle', end, row=dict(row, **{key: '0'*64}))
        send('settle', end, row=row)
        if i == 39 and lose_last:
            assert v['status'] == '淘汰' and '最新一期前向' in v['reason']
            return
        if i in (18, 19, 38, 39):
            assert v['status'] == {18: '历史候选', 19: '独立通过', 38: '独立通过', 39: '前向通过待审核'}[i]
    review = dict(trusted=True, passed=True, version=v['version'], samples=v['samples'], reviewer='乙', at=end, reason='复核')
    for bad in ({'samples': '旧证据'}, {'reviewer': ' 甲 '}, {'trusted': False}):
        with pytest.raises(ValueError, match='独立复核'):
            send('review', end, review=dict(review, **bad))
    send('review', end, review=review)
    assert v['status'] == '正式通过' and not v['active'] and not v['limited']


@pytest.fixture
def dual():
    # 99.50 元：普通档够一手，压力档不够。第二个信号只有压力档可开，受容量限制只买两手。
    a = dict(start='2025-01-06', days=['2025-01-07', '2025-01-08', '2025-01-09'], candidates=['sh600000'],
             picks=[dict(code='sh600000', reason='可买', buy=99.5, amount=2000000, sell_day='2025-01-09',
                         sell=50.25, buy_factor=1., sell_factor=2., adj_closes=[99.5, None])])
    b = dict(start='2025-01-08', days=['2025-01-09', '2025-01-10'], candidates=['sz000001'],
             picks=[dict(code='sz000001', reason='可买', buy=10, amount=200000, sell_day='2025-01-10',
                         sell=10.5, buy_factor=1., sell_factor=1., adj_closes=[10.])])
    common = dict(start_equity=20000., settled=True, confirmed=True, base=None, market=None)
    normal = dict(common, fee=.003, start=a['start'], end='2025-01-09', lots=[1], cost=29.85, gross_pnl=100.,
                  end_equity=20070.15, ret=.0035075, nav=[.9985075, .9985075, 1.0035075])
    cash = dict(common, fee=.007, start=a['start'], end='2025-01-07', lots=[0], cost=0., gross_pnl=0.,
                end_equity=20000., ret=0., nav=[1.])
    filled = dict(common, fee=.007, start=b['start'], end='2025-01-10', lots=[2], cost=14., gross_pnl=100.,
                  end_equity=20086., ret=.0043, nav=[.9993, 1.0043])
    return dict(op='history', confirmed=True, complete_signals=True, mechanism_passed=True, counter_checked=True,
                criteria_met=True, mode='dual_lots', ruling=q.RULING, terms=q.TERMS, signals=[a, b],
                normal=[normal], stress=[cash, filled], checked_dates={'normal': [['2025-01-06', '2025-01-09']],
                'stress': [['2025-01-06', '2025-01-07'], ['2025-01-08', '2025-01-10']]})


def test_shared_replay_in_sandbox(tmp_path, archive_root):
    (tmp_path / 'plan.md').write_bytes(b'fixture')
    version = q.run(tmp_path, DAY, plan())['waiting'][0]

    def submit(op, day=DAY, **data):
        event = dict(op=op, version=version, confirmed=True, **data)
        raw = json.dumps(event).encode()
        name = op + '.json'
        (tmp_path / name).write_bytes(raw)
        event.update(source=name, sha256=hashlib.sha256(raw).hexdigest())
        return q.run(tmp_path, day, event)['attempts'][-1]

    rows = [sample(i) for i in range(60)]
    p = submit('history_plan', manifest=manifest(rows))['history_plan']
    submit('history', plan=p, rows=rows, mechanism_passed=True, counter_checked=True, criteria_met=True)
    code = tmp_path / 'pick.py'
    code.write_bytes(b'picks = []')
    engine = submit('implementation', files={code.name: hashlib.sha256(code.read_bytes()).hexdigest()})['engine']
    day = '2026-12-28'
    submit('signal', day, engine=engine, selection='x', batch='x', start=day, stage='independent')
    assert q.run(tmp_path, day)['attempts'][-1]['pending']['engine'] == engine
    code.write_bytes(b'picks = [1]')
    with pytest.raises(ValueError, match='证据摘要不符'):
        q.run(tmp_path, day)
    code.write_bytes(b'picks = []')
    (tmp_path / 'end.md').write_bytes(b'end')
    closed = dict(op='conclusion', version=version, confirmed=True, source='end.md',
                  sha256=hashlib.sha256(b'end').hexdigest(), status='淘汰', reason='合成淘汰')
    q.run(tmp_path, day, closed)
    code.write_bytes(b'picks = [1]')
    assert q.run(tmp_path, day)['counts']['淘汰'] == 5
    copy = tmp_path / q.RELEASE / 'queue/implementations' / (version + '.json')
    copy.write_text(json.dumps({'pick.py': 'YQ=='}), 'utf8')
    with pytest.raises(ValueError, match='封存源码摘要不符'):
        q.run(tmp_path, day)


@pytest.fixture
def s02(tmp_path, archive_root):
    root = archive_root
    source = Path('data/research/m3b-1225/rolling-1226')
    (tmp_path / source).mkdir(parents=True)
    for name in ('登记-S02.md', '统一口径.md', '裁决-01-两档批次.md'):
        shutil.copyfile(root / source / name, tmp_path / source / name)
    original = root / q.RELEASE / 'queue/events/0001.json'
    target = tmp_path / q.RELEASE / 'queue/events/0001.json'
    target.parent.mkdir(parents=True)
    shutil.copyfile(original, target)
    return original, target


@pytest.fixture
def round_two(tmp_path, archive_root, s02):
    original, target = s02
    conclusion = original.with_name('0002.json')
    copied = target.with_name('0002.json')
    shutil.copyfile(conclusion, copied)
    path = json.loads(copied.read_bytes())['event']['source']
    shutil.copyfile(archive_root / path, tmp_path / path)
    shutil.copyfile(archive_root / q.RELEASE / 'directions.csv', tmp_path / q.RELEASE / 'directions.csv')
    result = q.run(tmp_path, R2_DAY)
    assert result['counts']['淘汰'] == 5 and not result['waiting']
    assert copied.read_bytes() == conclusion.read_bytes()
    return result


def test_dual_replay_in_sandbox(tmp_path, s02, dual):
    original, target = s02
    source = Path('data/research/m3b-1225/rolling-1226')
    day = R2_DAY
    v = q.run(tmp_path, day)['attempts'][-1]
    assert v['mode'] == 'dual_lots' and v['spec']['ruling'] == q.RULING
    assert v['version'] == 'S02-e344de0d100d9ae7'
    schedule = dict(op='history_plan', confirmed=True, version=v['version'],
                    manifest=dict(dual['checked_dates'], signals=[s['start'] for s in dual['signals']]))
    raw = json.dumps(schedule).encode()
    (tmp_path / 'schedule.json').write_bytes(raw)
    schedule.update(source='schedule.json', sha256=hashlib.sha256(raw).hexdigest())
    v = q.run(tmp_path, day, schedule)['attempts'][-1]
    event = dict(dual, version=v['version'], plan=v['history_plan'])
    with pytest.raises(ValueError, match='全量清单'):
        q.apply({v['version']: v}, dict(event, signals=dual['signals'][:1], stress=dual['stress'][:1],
                checked_dates=dict(dual['checked_dates'], stress=dual['checked_dates']['stress'][:1])), day, set())
    raw = json.dumps(event).encode()
    (tmp_path / 'synthetic.json').write_bytes(raw)
    event.update(source='synthetic.json', sha256=hashlib.sha256(raw).hexdigest())
    q.run(tmp_path, day, event)
    result = q.run(tmp_path, day)['attempts'][-1]
    assert result['status'] == '待核' and not result['training']
    normal, stress = (result['timelines'][k]['后段'] for k in ('normal', 'stress'))
    assert normal['n'] == 1 and normal['net'] == pytest.approx(.35075)
    assert stress['n'] == 2 and stress['net'] == pytest.approx(.43)
    assert target.read_bytes() == original.read_bytes()
    for name in ('统一口径.md', '裁决-01-两档批次.md'):
        path = tmp_path / source / name
        saved = path.read_bytes()
        path.write_bytes(saved + b'!')
        with pytest.raises(ValueError, match='证据摘要不符'):
            q.run(tmp_path, day)
        path.write_bytes(saved)


def register_r2(root, topic, **changes):
    raw = (topic + ' synthetic research').encode()
    name = topic + '.md'
    (root / name).write_bytes(raw)
    event = plan(round=2, topic=topic, registered=R2_DAY, groups={'A': topic + ' 规则'}, name=topic + ' 课题',
                 source=name, sha256=hashlib.sha256(raw).hexdigest())
    return q.run(root, R2_DAY, dict(event, **changes))


def submit_r2(root, version, op, **fields):
    event = dict(version=version, op=op, confirmed=True, **fields)
    raw = json.dumps(event).encode()
    sha = hashlib.sha256(raw).hexdigest()
    name = sha[:16] + '.json'
    (root / name).write_bytes(raw)
    return q.run(root, R2_DAY, dict(event, source=name, sha256=sha))


def test_second_round_order_quota_and_progress(tmp_path, round_two, s02):
    assert round_two['progress'] == dict(first_topics=3, first_attempts=5, second_topics=[], second_limit=3,
                                         next_topic='S10', total_attempts=5)
    assert 'S10' in round_two['next'] and '停止新立项' not in round_two['next']
    for topic in ('S11', 'S04', 'S02', 'S01'):
        with pytest.raises(ValueError, match='顺序'):
            register_r2(tmp_path, topic)
    for changes, error in [({'groups': {'A': '甲', 'B': '乙'}}, '仅一组'), ({'mode': 'shared'}, '模式'),
                           ({'criteria': dict(q.gov.criteria(), history_n=59)}, '门槛'),
                           ({'groups': {'A': ' 主板成交额低于此前２０日均额 '}}, '规则重复'),
                           ({'round': 1}, '名额已满'), ({'round': 3}, '未授权')]:
        with pytest.raises(ValueError, match=error):
            register_r2(tmp_path, 'S10', **changes)
    for i, topic in enumerate(('S10', 'S11', 'S04')):
        if i:
            with pytest.raises(ValueError, match='规则重复'):
                register_r2(tmp_path, topic, groups={'A': 'Ｓ１０ 规 则'})
            with pytest.raises(ValueError, match='名称重复'):
                register_r2(tmp_path, topic, name=' S10课题 ')
        data = register_r2(tmp_path, topic)
        v = data['attempts'][-1]
        assert v['mode'] == 'dual_lots' and v['spec']['protocol'] == q.S02_PROTOCOL
        assert data['progress']['total_attempts'] == 6+i and data['progress']['next_topic'] is None
        assert data['attempts'][:5] == round_two['attempts']
        assert register_r2(tmp_path, topic)['progress'] == data['progress']
        with pytest.raises(ValueError, match='顺序'):
            register_r2(tmp_path, topic, name='重登记')
        if i == 0:
            submit_r2(tmp_path, v['version'], 'conclusion', status='待核', reason='待核')
            with pytest.raises(ValueError, match='顺序'):
                register_r2(tmp_path, 'S11')
            with pytest.raises(ValueError, match='逐批证据'):
                submit_r2(tmp_path, v['version'], 'conclusion', status='历史候选', reason='声称成功')
            with pytest.raises(ValueError, match='证据不存在'):
                q.run(tmp_path, R2_DAY, dict(op='conclusion', confirmed=True, version=v['version'], source='absent.md',
                                           sha256='0'*64, reason='缺凭据', status='淘汰'))
        result = submit_r2(tmp_path, v['version'], 'conclusion', status='淘汰', reason='合成失败')
    assert result['progress']['second_topics'] == ['S10', 'S11', 'S04']
    assert result['counts']['淘汰'] == 8 and not result['waiting'] and '第二轮名额已满' in result['next']
    with pytest.raises(ValueError, match='顺序'):
        register_r2(tmp_path, 'S12')
    original, target = s02
    assert all(target.with_name(n).read_bytes() == original.with_name(n).read_bytes() for n in ('0001.json', '0002.json'))
    before = target.with_name('0002.json')
    before.write_bytes(before.read_bytes() + b' ')
    with pytest.raises(ValueError, match='摘要不符'):
        q.run(tmp_path, R2_DAY)


def test_signal_plan_before_results(tmp_path, round_two, dual):
    v = register_r2(tmp_path, 'S10')['attempts'][-1]
    version = v['version']
    days = [s['start'] for s in dual['signals']]
    for bad in ([], days[::-1], days*2, ['2025-01-01'], ['2026-12-21']):
        with pytest.raises(ValueError):
            submit_r2(tmp_path, version, 'history_plan', manifest={'signals': bad})
    result = submit_r2(tmp_path, version, 'history_plan', manifest={'signals': days})
    p = result['attempts'][-1]['history_plan']
    assert p == {'signals': dict(count=2, first='2025-01-06', last='2025-01-08', sha256=q.digest(days))}
    assert result['counts']['待历史验证'] == 1
    with pytest.raises(ValueError, match='不能替换'):
        submit_r2(tmp_path, version, 'history_plan', manifest={'signals': days[:1]})
    data = {k: x for k, x in dual.items() if k not in ('op', 'confirmed')}
    with pytest.raises(ValueError, match='封存的选股实现'):
        submit_r2(tmp_path, version, 'history', plan=p, **data)
    (tmp_path / 'x.py').write_bytes(b'select = 1')
    files = {'x.py': hashlib.sha256(b'select = 1').hexdigest()}
    engine = submit_r2(tmp_path, version, 'implementation', files=files)['attempts'][-1]['engine']
    data.update(engine=engine, plan=p)
    for change, error in [({'signals': dual['signals'][:1]}, '全量清单'),
                          ({'stress': dual['stress'][:1]}, '独立对账'),
                          ({'stress': dual['stress'][:1], 'checked_dates': dict(dual['checked_dates'],
                            stress=dual['checked_dates']['stress'][:1])}, '漏批'), ({'engine': '0'*64}, '选股实现')]:
        with pytest.raises(ValueError, match=error):
            submit_r2(tmp_path, version, 'history', **dict(data, **change))
    checked = submit_r2(tmp_path, version, 'history', **data)['attempts'][-1]
    assert checked['status'] == '待核' and checked['timelines']['normal']['后段']['n'] == 1
    assert checked['timelines']['stress']['后段']['n'] == 2
    with pytest.raises(ValueError, match='顺序'):
        register_r2(tmp_path, 'S11')
    submit_r2(tmp_path, version, 'conclusion', status='淘汰', reason='样本不足，合成结论')
    (tmp_path / 'x.py').write_bytes(b'select = 2')
    assert register_r2(tmp_path, 'S11')['progress']['total_attempts'] == 7


def test_two_full_segments_only_qualify_as_history(tmp_path, archive_root, round_two):
    path = tmp_path / q.CALENDAR
    path.parent.mkdir(parents=True)
    shutil.copyfile(archive_root / q.CALENDAR, path)
    version = register_r2(tmp_path, 'S10')['attempts'][-1]['version']
    first = json.loads(path.read_bytes())[:180]
    last = SESSIONS[:60]
    plan_days = first[::3] + last[::3]
    p = submit_r2(tmp_path, version, 'history_plan', manifest={'signals': plan_days})['attempts'][-1]['history_plan']
    (tmp_path / 'pick.py').write_bytes(b'picks = [1]')
    files = {'pick.py': hashlib.sha256(b'picks = [1]').hexdigest()}
    engine = submit_r2(tmp_path, version, 'implementation', files=files)['attempts'][-1]['engine']
    signals, normal, stress, checked = [], [], [], []
    for days in (first, last):
        for i in range(0, len(days), 3):
            start, buy, end = days[i:i+3]
            checked.append([start, end])
            # 容量恰好一手，毛利 10 元，费用 3/7 元；两个对照均未成交。
            pick = dict(code='sh600000', reason='可买', buy=10., sell=10.1, amount=100000., buy_factor=1.,
                        sell_factor=1., sell_day=end, adj_closes=[10.])
            signals.append(dict(start=start, days=[buy, end], candidates=['sh600000'], picks=[pick]))
            for rows, cost in ((normal, 3), (stress, 7)):
                equity = 20000 + (i//3)*(10-cost)
                common = dict(start=start, confirmed=True, settled=True, fee=cost/1000)
                control = dict(common, days=[buy, end], candidates=['sz000001'], end=buy,
                               picks=[dict(code='sz000001', reason='停牌')], lots=[0], gross_pnl=0,
                               cost=0, start_equity=20000, end_equity=20000, ret=0, nav=[1.])
                rows.append(dict(common, end=end, start_equity=equity, end_equity=equity+10-cost, lots=[1],
                                 gross_pnl=10, cost=cost, ret=(10-cost)/equity, base=control, market=control,
                                 nav=[1-cost/equity, 1+(10-cost)/equity]))
    payload = dict(mode='dual_lots', ruling=q.RULING, terms=q.TERMS, plan=p, engine=engine, complete_signals=True,
                   mechanism_passed=True, counter_checked=True, criteria_met=True, signals=signals,
                   normal=normal, stress=stress, checked_dates=dict(normal=checked, stress=checked))
    with pytest.raises(ValueError, match='漏批'):
        submit_r2(tmp_path, version, 'history', **dict(payload, normal=normal[:-1],
                  checked_dates=dict(normal=checked[:-1], stress=checked)))
    data = submit_r2(tmp_path, version, 'history', **payload)
    v = data['attempts'][-1]
    assert v['status'] == '历史候选' and not v['independent'] and not v['forward']
    assert v['timelines']['normal']['前段']['end_equity'] == pytest.approx(20420)
    assert v['timelines']['stress']['后段']['end_equity'] == pytest.approx(20060)
    assert data['progress']['next_topic'] == 'S11'
    with pytest.raises(ValueError, match='不接收配对或后续阶段'):
        submit_r2(tmp_path, version, 'signal', stage='independent', engine=engine)


def test_calendar_isolated_evidence(tmp_path, archive_root, trial, round_two):
    version = register_r2(tmp_path, 'S10')['attempts'][-1]['version']
    path = tmp_path / q.CALENDAR
    path.parent.mkdir(parents=True, exist_ok=True)
    dates = ['2018-01-02', '2024-01-08', '2024-01-09', '2024-12-31']
    with pytest.raises(ValueError, match='交易日未核实'):
        submit_r2(tmp_path, version, 'history_plan', manifest={'signals': dates})
    shutil.copyfile(archive_root / q.CALENDAR, path)
    v, send = trial
    send('history_plan', manifest=[['x', '2024-01-08', '2024-01-09']])
    assert v['history_plan']['count'] == 1
    with pytest.raises(ValueError, match='非交易日'):
        submit_r2(tmp_path, version, 'history_plan', manifest={'signals': ['2024-10-01']})
    result = submit_r2(tmp_path, version, 'history_plan', manifest={'signals': dates + ['2025-01-02']})
    assert result['attempts'][-1]['history_plan']['signals']['count'] == 5
    sessions = q.historical_sessions(tmp_path, dates)
    assert len(sessions) == 1699 and min(sessions) == '2018-01-02' and max(sessions) == '2024-12-31'
    row = dict(start='2024-12-31', days=['2025-01-02', '2025-01-03'], candidates=['sh600000'], picks=[{'code': 'sh600000'}])
    q.check_signal(row, DAY, sessions)
    with pytest.raises(ValueError, match='漏交易日'):
        q.check_signal(dict(row, days=['2025-01-03', '2025-01-06']), DAY, sessions)
    path.write_bytes(path.read_bytes() + b' ')
    with pytest.raises(ValueError, match='证据摘要不符'):
        q.run(tmp_path, R2_DAY)


@pytest.mark.parametrize('key,value,reason', [
    ('lots', [3], '容量手数'), ('start_equity', 20070.15, '开批权益'), ('gross_pnl', 101, '复权盈亏'),
    ('cost', 6, '费用'), ('ret', .004, '批收益'), ('nav', [1., 1.0043], '逐日净值'),
    ('fee', .003, '费率'), ('settled', False, '未结算'), ('end', '2025-01-09', '独立对账'),
])
def test_dual_errors(dual, key, value, reason):
    dual['stress'][1][key] = value
    with pytest.raises(ValueError, match=reason):
        q.audit_timelines(dual, DAY)


def test_cannot_trim_mismatched_dates(dual):
    dual['stress'].pop()
    dual['checked_dates']['stress'].pop()
    with pytest.raises(ValueError, match='漏批'):
        q.audit_timelines(dual, DAY)


def test_dual_controls_own_dates(dual):
    a, b = dual['signals']
    cash, filled = dual['stress']
    cash['base'] = dict(a, **cash)
    filled['base'] = dict(b, **filled)
    assert q.audit_timelines(dual, DAY)['stress']['后段']['base'] == pytest.approx(.43)
    filled['base']['start'] = a['start']
    with pytest.raises(ValueError, match='非同日'):
        q.audit_timelines(dual, DAY)


def test_ruling_only_checks_stress_compound():
    normal = dict(n=60, net=3., drawdown=10., trimmed=.1, base=2., market=1.)
    stress = dict(n=2, net=.01, drawdown=75., trimmed=-20., base=30., market=None)
    summary = {'normal': {'前段': normal, '后段': dict(normal, n=20)}, 'stress': {'前段': stress, '后段': stress}}
    assert q.historical_verdict(summary, q.gov.criteria())[0] == '历史候选'
    stress['net'] = 0
    assert q.historical_verdict(summary, q.gov.criteria()) == ('淘汰', '前段压力测试未过线')
