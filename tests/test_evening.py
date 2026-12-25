from datetime import datetime
from io import BytesIO
import json
from unittest.mock import Mock

import pytest

from ashare import ai_relay, automation, deadlines, evening, paper, paths, study_models
from ashare.lab import blind, review
from test_online import site, remotes
from test_paper_a2 import DAY, CODES, market, proposal


@pytest.fixture
def independent(tmp_path,monkeypatch):
    monkeypatch.setattr(paths,'HOME',tmp_path)
    monkeypatch.setattr(paths,'DATA',tmp_path/'data')
    monkeypatch.setattr(paths,'PUSH_ENABLED',False)
    (tmp_path/'private_jobs_enabled').touch()
    paper._write(tmp_path/'inference.json',dict(port=1,models={x:'fixture' for x in ['A1','A2',*review.ROLES]}))
    return tmp_path


@pytest.mark.parametrize('job',list(review.ROLES))
def test_review_only_one_role_no_overwrite_no_late_write(independent,monkeypatch,job):
    now = datetime.fromisoformat(DAY+'T20:30:00+08:00')
    monkeypatch.setattr(paper,'_now',lambda:now)
    root = paths.DATA/'research/model-lab/blind'/DAY
    packets = review._packets({'a'*16:dict(date=DAY,horizon=3,facts={'r1':2.5})})
    for role in ('analyst','challenge'):
        paper._write(root/f'{role}.json',packets[role])
    assert '1 题' in evening.run('questions')
    def infer(name,day,config,instruction,packet, *, receipt):
        assert packet == packets[review.ROLES[job]] and job in instruction
        return [dict(packet['answers'][0],reviewer=job,evidence='r1 2.5%',risk='无法成交',invalidate='次日开盘涨停')]
    monkeypatch.setattr(evening,'_infer',infer)
    now = now.replace(hour=21)
    assert '隔离' in evening.run(job)
    assert not (root/'answers').exists()
    monkeypatch.setattr(evening,'_infer',lambda *a:pytest.fail('不重复推理'))
    assert '已有' in evening.run(job)
    now = now.replace(minute=38)
    with pytest.raises(ValueError,match='21:38'):
        evening.run(job)


@pytest.mark.parametrize('job',['A1','A2'])
def test_seal_trial_resume_and_submit_once(market,site,monkeypatch,job):
    monkeypatch.setattr(paths,'HOME',site)
    (site/'private_jobs_enabled').touch()
    paper._write(site/'inference.json',dict(port=1,models={job:'fixture'}))
    monkeypatch.setattr(automation,'_ready',lambda d:d == DAY)
    monkeypatch.setattr(paths,'PUSH_ENABLED',False)
    def infer(name,day,config,instruction,packet):
        if name == 'A2':
            assert set(packet['cards']) == set(CODES[1:])
            return proposal(note='只核首板，跌破前低失效')
        assert 'cards' not in packet
        return dict(action='none',buys=[],sells=[],stops=[],top5=CODES[:5],note='资金证据不足',signal_day=day)
    monkeypatch.setattr(evening,'_infer',infer)
    assert '隔离' in evening.run(job)
    assert '已有隔离' in evening.run(job)
    assert deadlines.order_status(DAY,job) == deadlines._NO_ORDER
    monkeypatch.setattr(paths,'PUSH_ENABLED',True)
    assert '已有隔离' in evening.run(job)
    (site/'paper_enabled').touch()
    monkeypatch.setattr(paths,'PUSH_ENABLED',False)
    with monkeypatch.context() as m:
        m.setattr(paper,'order',lambda *a,**kw: (_ for _ in ()).throw(InterruptedError()))
        with pytest.raises(InterruptedError):
            evening.run(job)
    monkeypatch.setattr(evening,'_infer',lambda *a:pytest.fail('中断后应复用已核草稿'))
    monkeypatch.setattr(paper.backup,'sync_paper',lambda *a:dict(pushed=True))
    assert '收下' in evening.run(job)
    assert deadlines.order_status(DAY,job) == '' and '无需重复' in evening.run(job)


def test_response_arriving_after_deadline_cannot_be_accepted(independent,monkeypatch):
    now = datetime.fromisoformat(DAY+'T21:37:58+08:00')
    monkeypatch.setattr(paper,'_now',lambda:now)
    root = paths.DATA/'research/model-lab/blind'/DAY
    packet = review._packets({'b'*16:dict(date=DAY,horizon=3,facts={'vx':1.5})})['analyst']
    paper._write(root/'analyst.json',packet)
    def infer(*args, **kwargs):
        nonlocal now
        now = now.replace(minute=38)
        return [dict(packet['answers'][0],reviewer='Birch',evidence='vx 1.5',risk='缩量',invalidate='量比低于1')]
    monkeypatch.setattr(evening,'_infer',infer)
    with pytest.raises(ValueError,match='21:38'):
        evening.run('Birch')
    out = paths.DATA/'ai-trial'/DAY
    assert not (out/'Birch.json').exists() and not (out/'Birch.receipt.json').exists()
    failure, = (out/'attempts/Birch').glob('1-*.json')
    assert '21:38' in paper._read(failure)['error']


@pytest.fixture
def sealed_review(independent, monkeypatch):
    day = '2026-12-17'
    root = paths.DATA/'research/model-lab/blind'/day
    cases = {review._case_id(day, code, 3): dict(code=code, date=day, horizon=3, facts={'r1':value})
             for code, value in (('sh600001', 2.5), ('sh600002', -1.5))}
    packets = review._packets(cases)
    blind.publish(root, dict(packets=packets, case_index=cases), 'fixture', datetime.fromisoformat(day+'T20:01+08:00'))
    monkeypatch.setattr(paper, '_now', lambda:datetime.fromisoformat(day+'T21:37+08:00'))
    (independent/'blind_enabled').touch()
    rows = [dict(r, reviewer='Cedar', evidence=f'r1={cases[r["case_id"]]["facts"]["r1"]}', risk='成交受阻',
                 invalidate='次日下跌', check=dict(field='r1', op='<', value=0)) for r in packets['analyst']['answers']]
    return root, rows, paths.DATA/'ai-runs'/day


@pytest.mark.parametrize('identity,distinct', [('different', True), ('alias', False), ('unknown', False)])
def test_explicit_review_assignment_and_verified_receipts(sealed_review, monkeypatch, identity, distinct):
    root, rows, out = sealed_review
    (paths.HOME/'inference.json').unlink()
    (paths.HOME/'relay_enabled').touch()
    monkeypatch.setattr(ai_relay, 'PROFILE', paths.HOME/'relay.json')
    paper._write(ai_relay.PROFILE, dict(relay='test.example', requested_group='fixture', model='default',
                                     reasoning_effort='high', review_models={'Cedar':'second', 'Maple':'third'}))
    monkeypatch.setattr(ai_relay, '_key', lambda config:'fixture-secret')
    endpoint = Mock()
    monkeypatch.setattr(ai_relay.http.client, 'HTTPSConnection', endpoint)
    reply = endpoint.return_value.getresponse.return_value
    reply.status = 200
    reply.getheaders.return_value = [('x-request-id', 'request-1')]
    for job, model in [('Birch','default'), ('Cedar','second'), ('Maple','third')]:
        answers = [dict(row, reviewer=job, role=review.ROLES[job], risk='风险'+job,
                        p_net_positive=None if job=='Maple' else .6) for row in rows]
        result = dict(model=model, id='response-'+job, context_id='context-'+job, model_version='v1',
                      usage=dict(total_tokens=123, cost_fen=3, other='fixture-secret'),
                      choices=[dict(finish_reason='stop', message=dict(content=json.dumps(answers)))])
        if identity != 'unknown':
            result['actual_model'] = 'shared' if identity == 'alias' else 'backend-'+model
        reply.read.return_value = json.dumps(result).encode()
        assert '已核' in evening.run(job)
        request = json.loads(endpoint.return_value.request.call_args.args[2])
        assert request['model'] == model
        assert json.loads(request['messages'][1]['content']) == paper._read(root/f'{review.ROLES[job]}.json')
        proof = paper._read(out/f'{job}.receipt.json')
        assert proof['reviewer'] == job and proof['role'] == review.ROLES[job]
        assert proof['returned'] == model and proof['total_tokens'] == 123 and proof['cost'] == 3
        assert proof['quality'] == dict(accepted_rows=2, estimates=0 if job=='Maple' else 2, corrected=False)
        assert 'fixture-secret' not in json.dumps(proof) and 'context-'+job not in json.dumps(proof)
        assert '已有' in evening.run(job)
    assert ai_relay.settings()['model'] == 'default' and endpoint.call_count == 3
    report = study_models.build(root.name)
    assert report['independent'] is distinct
    assert report['batches'][0]['calls'] == (0 if identity == 'unknown' else 3)
    assert '当日收卷 3/3' in report['summary']
    assert report['batches'][0]['slots']['Maple']['cost'] == 3


@pytest.mark.parametrize('usage,expected', [({'cost_fen':2}, 5), ({'cost':2}, None)])
def test_local_correction_cost_includes_first_response(sealed_review, monkeypatch, usage, expected):
    root, rows, out = sealed_review
    def reply(answer, usage):
        result = dict(model='fixture', usage=dict(usage, total_tokens=101), choices=[dict(finish_reason='stop',
                      message=dict(content=json.dumps(answer)))])
        response = BytesIO(json.dumps(result).encode())
        response.status = 200
        return response
    endpoint = Mock()
    endpoint.return_value.getresponse.side_effect = [reply(rows[:1], usage), reply(rows, {'cost_fen':3})]
    monkeypatch.setattr(evening.http.client, 'HTTPConnection', endpoint)
    assert '已核' in evening.run('Cedar')
    proof = paper._read(out/'Cedar.receipt.json')
    assert proof['cost'] == expected and proof['quality']['corrected'] and proof['total_tokens'] == 202
    assert len(proof['calls']) == endpoint.call_count == 2
    assert not proof['actual_model'] and 'context_id' not in proof and 'response_id' not in proof
    failure, = (out/'attempts/Cedar').glob('1-*.json')
    assert paper._read(failure)['call'] == proof['calls'][0]


def test_corrects_once_with_same_packet_and_preserves_first_failure(sealed_review, monkeypatch):
    root, rows, out = sealed_review
    infer = Mock(side_effect=[[rows[0], rows[0]], rows])
    monkeypatch.setattr(evening, '_infer', infer)
    assert '已核 2 题' in evening.run('Cedar')
    first, second = (call.args for call in infer.call_args_list)
    assert first[-1] == second[-1] == paper._read(root/'analyst.json')
    assert '题号重复' in second[-2] and f'缺少题号 {rows[1]["case_id"]}' in second[-2]
    failure, = (out/'attempts/Cedar').glob('1-*.json')
    record = paper._read(failure)
    assert json.loads(record['response_json']) == [rows[0], rows[0]]
    assert record['instruction'] == first[-2] and record['input_sha256'] == paper._digest(root/'analyst.json')
    assert record['at'] == record['started_at'] == paper._now().isoformat()
    assert record['seal_sha256'] == paper._digest(root/'seal.json')
    assert paper._read(root/'answers/Cedar.json') == rows and (root/'receipts/Cedar.json').exists()
    assert '已有' in evening.run('Cedar') and infer.call_count == 2


def test_second_invalid_answer_keeps_both_failures_without_submission(sealed_review, monkeypatch):
    root, rows, out = sealed_review
    infer = Mock(side_effect=[[dict(r, horizon='3') for r in rows], [dict(r, risk='') for r in rows]])
    monkeypatch.setattr(evening, '_infer', infer)
    with pytest.raises(ValueError, match='risk'):
        evening.run('Cedar')
    failures = sorted((out/'attempts/Cedar').glob('[12]-*.json'))
    assert [paper._read(f)['attempt'] for f in failures] == [1, 2]
    assert 'horizon 须为整数' in paper._read(failures[1])['instruction']
    with pytest.raises(ValueError, match='已定向重问'):
        evening.run('Cedar')
    assert infer.call_count == 2 and not (root/'answers/Cedar.json').exists()
    assert not (out/'Cedar.receipt.json').exists() and not (root/'receipts/Cedar.json').exists()


@pytest.mark.parametrize('reason', ['case_id', 'date', 'horizon', 'role', 'reviewer', 'evidence', 'risk',
                                     'network', 'seal', 'source', 'config', 'private_jobs', 'blind', 'late'])
def test_ineligible_failure_never_reasks_or_submits(sealed_review, monkeypatch, reason):
    root, rows, out = sealed_review
    wrong = dict(case_id='c'*16, date='2026-12-16', horizon=5, role='challenge', reviewer='Birch',
                 evidence='r1=-1.5', risk='r1=0')
    def respond(*args, **kwargs):
        if reason in wrong:
            return [dict(rows[0], **{reason:wrong[reason]})]  # 同时缺行，也不能重问
        if reason == 'network':
            raise TimeoutError('连接超时')
        if reason in ('seal', 'source', 'config'):
            file = {'seal':root/'seal.json', 'source':root/'analyst.json', 'config':paths.HOME/'inference.json'}[reason]
            paper._write(file, dict(paper._read(file), changed=True))
        elif reason == 'late':
            monkeypatch.setattr(paper, '_now', lambda:datetime.fromisoformat(root.name+'T21:38+08:00'))
        else:
            (paths.HOME/f'{reason}_enabled').unlink()
        return [rows[0]]
    infer = Mock(side_effect=respond)
    monkeypatch.setattr(evening, '_infer', infer)
    with pytest.raises((ValueError, TimeoutError)):
        evening.run('Cedar')
    failure, = (out/'attempts/Cedar').glob('*.json')
    assert paper._read(failure)['attempt'] == infer.call_count == 1
    assert not (out/'Cedar.receipt.json').exists() and not (root/'answers/Cedar.json').exists()
