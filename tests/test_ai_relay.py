from datetime import datetime
from hashlib import sha256
import json
import os
import sys
import traceback
from unittest.mock import Mock

import pytest

from ashare import ai_relay as relay, evening, paper, paths
from ashare.lab import review


@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    monkeypatch.setattr(relay, 'PROFILE', tmp_path/'relay.json')
    relay.PROFILE.write_text(json.dumps(dict(relay='relay.example',requested_group='Test Group',
                                             model='test-model',reasoning_effort='high')), encoding='utf8')
    client = Mock()
    monkeypatch.setattr(relay.http.client, 'HTTPSConnection', client)
    client.return_value.getresponse.return_value.status = 200
    client.return_value.getresponse.return_value.getheaders.return_value = []
    return client


def test_setup_saves_before_network_and_can_replace(endpoint, monkeypatch, capsys):
    monkeypatch.setattr(sys, 'argv', ['ai_relay', 'setup'])
    monkeypatch.setattr(sys, 'stdin', Mock(isatty=lambda:True))
    monkeypatch.setattr(relay.getpass, 'getpass', Mock(side_effect=['fixture-one','fixture-two',' ']))
    endpoint.return_value.getresponse.side_effect = TimeoutError('fixture-one')
    with pytest.raises(ValueError, match='超时') as error:
        relay.main()
    config = relay.settings()
    assert relay._key(config) == 'fixture-one'
    assert 'fixture-one' not in ''.join(traceback.format_exception(error.value))
    if os.name == 'nt':
        assert b'fixture-one' not in relay._key_file(config).read_bytes()
    else:
        assert relay._key_file(config).stat().st_mode & 0o777 == 0o600
    endpoint.return_value.getresponse.side_effect = None
    reply = endpoint.return_value.getresponse.return_value
    reply.read.return_value = json.dumps(dict(model='test-model', choices=[
        dict(finish_reason='stop',message=dict(content='{"more":"上涨"}'))])).encode()
    relay.main()
    with pytest.raises(ValueError, match='为空'):
        relay.main()
    assert relay._key(config) == 'fixture-two' and endpoint.call_count == 2
    with pytest.raises(ValueError,match='setup'):
        relay._key(dict(config, relay='other.example'))
    output = capsys.readouterr()
    assert 'fixture-' not in output.out+output.err and '推理通过' in output.out


def test_relay_trace_preserves_both_request_ids_without_claiming_model_identity(endpoint):
    relay._save('fixture-key', relay.settings())
    reply = endpoint.return_value.getresponse.return_value
    reply.getheaders.return_value = [('X-Request-Id', 'gateway'), ('x-request-id', 'upstream'),
                                     ('Set-Cookie', 'private')]
    raw = b'{"model":"test-model","id":"response","choices":[{"finish_reason":"stop","message":{"content":"{}"}}]}'
    reply.read.return_value = raw
    proof = dict(model='test-model', reviewer='Birch')
    relay._ask('独立研究', {'x': 1}, reviewer='Birch', receipt=proof, timeout=20)
    payload = endpoint.return_value.request.call_args.args[2]
    assert proof['trace'] == dict(request_sha256=sha256(payload).hexdigest(), response_sha256=sha256(raw).hexdigest(),
                                  request_ids=[sha256(v).hexdigest() for v in (b'gateway', b'upstream')])
    assert proof['response_id'] == sha256(b'response').hexdigest()
    assert not proof['actual_model'] and not proof['version'] and not proof.get('context_id')


def test_decision_credentials_and_effort_are_bound_to_the_model(endpoint):
    models = {'Birch': 'gemini-test', 'Cedar': 'gpt-test', 'Maple': 'claude-test'}
    policy = dict(relay='relay.example', reasoning_effort='high', models=models)
    profile = relay.PROFILE.with_name('decision.json')
    relay._save('ordinary', relay.settings())
    with pytest.raises(ValueError, match='配置统一决策'):
        relay.ask_decision('Birch', '', {}, receipt={})
    profile.write_text(json.dumps(policy))
    with pytest.raises(ValueError, match='独立凭据'):
        relay.ask_decision('Cedar', '', {}, receipt={})
    endpoint.assert_not_called()
    for reviewer in models:
        relay._save('test-' + reviewer, relay.settings(reviewer=reviewer))
    assert relay._key(relay.settings()) == 'ordinary'
    for reviewer, model in models.items():
        reply = dict(model=model, id='response-' + reviewer)
        if reviewer == 'Maple':
            reply.update(stop_reason='end_turn', content=[dict(type='thinking'), dict(type='text', text='{"ok":true}')])
        else:
            reply.update(choices=[dict(finish_reason='stop', message=dict(content='{"ok":true}'))])
        endpoint.return_value.getresponse.return_value.read.return_value = json.dumps(reply).encode()
        receipt = {}
        assert relay.ask_decision(reviewer, '测试', {'day':1}, receipt=receipt) == {'ok': True}
        _, url, body, headers = endpoint.return_value.request.call_args.args
        request = json.loads(body)
        assert request['model'] == receipt['returned'] == model
        assert 'test-' + reviewer not in json.dumps(receipt) + body.decode()
        if reviewer == 'Maple':
            assert url == '/v1/messages' and headers['x-api-key'] == 'test-Maple'
            assert request['output_config']['effort'] == 'high' and request['thinking']['type'] == 'adaptive'
        else:
            assert url == '/v1/chat/completions' and headers['Authorization'] == 'Bearer test-' + reviewer
            assert request['reasoning_effort'] == 'high'
    profile.write_text(json.dumps(dict(policy, relay='elsewhere.example')))
    with pytest.raises(ValueError, match='统一决策模型配置无效'):
        relay.ask_decision('Maple', '', {}, receipt={})
    assert endpoint.call_count == 3


def test_review_uses_requested_relay_and_records_only_public_settings(endpoint, tmp_path, monkeypatch):
    day = '2026-12-15'
    monkeypatch.setattr(paths,'HOME',tmp_path)
    monkeypatch.setattr(paths,'PUSH_ENABLED',False)
    monkeypatch.setattr(paths,'DATA',tmp_path/'data')
    (tmp_path/'private_jobs_enabled').touch()
    (tmp_path/'relay_enabled').touch()
    monkeypatch.setattr(paper,'_now',lambda:datetime.fromisoformat(day+'T21:37:40+08:00'))
    packet = review._packets({'b'*16:dict(date=day,horizon=3,facts={'vx':1.5})})['analyst']
    paper._write(paths.DATA/'research/model-lab/blind'/day/'analyst.json',packet)
    with pytest.raises(ValueError,match='setup'):
        evening.run('Birch')
    endpoint.assert_not_called()
    relay._save('fixture-credential', relay.settings())
    rows = [dict(packet['answers'][0],reviewer='Birch',evidence='量比1.5',risk='缩量',invalidate='量比低于1')]
    reply = endpoint.return_value.getresponse.return_value
    reply.read.return_value = json.dumps(dict(model='test-model', choices=[
        dict(finish_reason='stop',message=dict(content=json.dumps(rows)))])).encode()
    assert '隔离' in evening.run('Birch')
    endpoint.assert_called_once_with('relay.example',timeout=20)
    method, url, body, headers = endpoint.return_value.request.call_args.args
    assert (method,url) == ('POST','/v1/chat/completions')
    assert headers['Authorization'] == 'Bearer fixture-credential'
    request = json.loads(body)
    assert request['model'] == 'test-model' and request['reasoning_effort'] == 'high'
    assert not request['stream'] and json.loads(request['messages'][1]['content']) == packet
    out = paths.DATA/'ai-trial'/day
    proof = paper._read(out/'Birch.receipt.json')
    assert proof['requested_group'] == 'Test Group' and proof['reasoning_effort'] == 'high'
    assert paper._read(out/'Birch.json') == rows
    assert all(b'fixture-credential' not in p.read_bytes() for p in out.rglob('*') if p.is_file())


@pytest.mark.parametrize('mapping', [{'A1':'other'}, {'Cedar':'  '}, {'Birch':{}}, ['unassigned']])
def test_invalid_blind_assignment_never_changes_default_or_calls_service(endpoint, mapping):
    config = relay.settings()
    paper._write(relay.PROFILE, dict(config, review_models=mapping))
    assert relay.settings() == config
    with pytest.raises(ValueError, match='盲评模型分配'):
        relay.settings(reviewer='Birch')
    endpoint.assert_not_called()


@pytest.mark.parametrize('status,body,expected', [
    (401,b'fixture-failure','HTTP 401'), (302,b'fixture-failure','HTTP 302'),
    (200,b'not-json','JSON'), (200,b'{"choices":[]}', 'JSON'),
    (200,b'{"model":"wrong","choices":[{"message":{"content":"[]"},"finish_reason":"stop"}]}','模型'),
    (200,b'{"model":"test-model","choices":[{"message":{"content":"[]"},"finish_reason":"length"}]}','截断'),
])
def test_bad_response_is_not_accepted_or_logged(endpoint,status,body,expected):
    relay._save('fixture-failure', relay.settings())
    reply = endpoint.return_value.getresponse.return_value
    reply.status, reply.read.return_value = status, body
    with pytest.raises(ValueError, match=expected) as error:
        relay.ask('test', {})
    assert 'fixture-failure' not in ''.join(traceback.format_exception(error.value))
    endpoint.return_value.close.assert_called_once()


def test_close_keeps_original_and_only_checks_exact_next_session(endpoint, tmp_path, monkeypatch):
    from ashare import automation
    monkeypatch.setattr(paths, 'NOTES', tmp_path/'notes.json')
    day = '2026-12-16'
    monkeypatch.setattr(paths,'DATA',tmp_path)
    monkeypatch.setattr(paths,'DAILY',tmp_path/'daily')
    now = datetime.fromisoformat(day+'T16:05:00+08:00')
    monkeypatch.setattr(paper,'_now',lambda:now)
    paper._write(paths.day_dir(day)/'published.txt','已发布')
    monkeypatch.setattr(automation,'_text',lambda d,slot:'上涨 900 家，下跌 2000 家')
    monkeypatch.setattr(automation,'_ready',lambda d:(paths.day_dir(d)/'summary.json').exists())
    relay._save('fixture-credential',relay.settings())
    reply = endpoint.return_value.getresponse.return_value
    answer = dict(date=day,summary='跌多涨少',counter='缺行业分布',verify='下一交易日涨多于跌则失效',
                  invalidate=dict(op='>',value=0))
    reply.read.return_value = json.dumps(dict(model='test-model', choices=[
        dict(finish_reason='stop',message=dict(content=json.dumps(answer)))])).encode()
    relay._close()
    file, = (tmp_path/'ai-runs'/day).glob('close-*.json')
    doc = paper._read(file)
    assert doc['prospective'] and doc['answer']==answer and '900' in doc['packet']['facts']
    assert doc['packet'] == {'date': day, 'facts': '上涨 900 家，下跌 2000 家'}
    assert '只描述盘面' in doc['instruction'] and '不给买卖建议' in doc['instruction']
    assert not paths.NOTES.exists()
    assert b'fixture-credential' not in file.read_bytes()
    now = datetime.fromisoformat('2026-12-18T16:05:00+08:00')
    relay._close()
    paper._write(paths.day_dir('2026-12-18')/'summary.json',dict(up=300,down=2400))
    assert relay.review_close('2026-12-18') == ['2026-12-16 → 2026-12-17 缺次日收盘']
    paper._write(paths.day_dir('2026-12-17')/'summary.json',dict(up=2100,down=800))
    assert '触发失效' in relay.review_close('2026-12-18')[0]
    proof = file.with_suffix('.review')
    before = proof.read_bytes()
    assert paper._read(proof)['spread'] == 1300
    assert len(relay.review_close('2026-12-18')) == 1 and proof.read_bytes() == before
    assert endpoint.call_count == 2


def test_scheduled_close_only_current_session_and_retry_after_failure(endpoint, tmp_path, monkeypatch):
    from ashare import automation, daily
    day = '2026-12-16'
    now = datetime.fromisoformat(day+'T16:05:00+08:00')
    monkeypatch.setattr(paths,'HOME',tmp_path)
    monkeypatch.setattr(paths,'DATA',tmp_path/'data')
    monkeypatch.setattr(paths,'DAILY',tmp_path/'daily')
    monkeypatch.setattr(paths,'PUSH_ENABLED',True)
    monkeypatch.setattr(paper,'_now',lambda:now)
    monkeypatch.setattr(daily,'log',Mock())
    monkeypatch.setattr(automation,'_note',Mock())
    paper._write(paths.day_dir('2026-12-15')/'published.txt','已发布')
    automation.run('close',now)
    automation._note.assert_called_once_with(day,'close')
    relay._save('fixture-credential',relay.settings())
    automation.run('close',now)
    endpoint.assert_not_called()
    (tmp_path/'relay_enabled').touch()
    with pytest.raises(ValueError,match='收盘批次'):
        automation.run('close',now)
    monkeypatch.setattr(automation,'_text',lambda d,slot:'主板盘面' if d == day else '')
    monkeypatch.setattr(paths,'PUSH_ENABLED',False)
    (tmp_path/'relay_enabled').unlink()
    automation.run('close',now)
    (tmp_path/'relay_enabled').touch()
    endpoint.assert_not_called()
    reply = endpoint.return_value.getresponse.return_value
    reply.status = 503
    with pytest.raises(ValueError,match='HTTP 503'):
        automation.run('close',now)
    assert not (paths.DATA/'ai-runs').exists()
    now = now.replace(hour=19,minute=10)
    reply.status = 200
    answer = dict(date=day,summary='跌多涨少',counter='缺行业分布',verify='涨多于跌失效',
                  invalidate=dict(op='>',value=0))
    reply.read.return_value = json.dumps(dict(model='test-model',choices=[
        dict(finish_reason='stop',message=dict(content=json.dumps(answer)))])).encode()
    automation.run('close',now)
    automation.run('close',now)
    file, = (paths.DATA/'ai-runs'/day).glob('close-*.json')
    assert paper._read(file)['answer'] == answer and endpoint.call_count == 2
