import pytest

from scripts import camber_next_phase as phase


@pytest.fixture
def run(tmp_path, monkeypatch):
    note = tmp_path/'docs'/'handoff'/'stage.md'
    note.parent.mkdir(parents=True)
    note.write_text('进行中', encoding='utf-8')
    monkeypatch.setattr(phase, 'ROOT', tmp_path)
    monkeypatch.setattr(phase, 'TRACK', tmp_path/'state.json')
    monkeypatch.setattr(phase, 'find_cli', lambda: 'test')
    monkeypatch.setenv('OPENCODE_SESSION_ID', 'ses_current')
    active, messages, sent = {}, [], []

    def api(cli, method, route, body=None):
        if method == 'post':
            sent.append((route, body))
            return body
        if route == '/api/session/active':
            return active
        if '/message?' in route:
            return messages
        return {'location': {'directory': str(tmp_path)}, 'model': 'same'}

    monkeypatch.setattr(phase, 'api', api)
    phase.track(note, '本阶段', 'ses_report')
    messages.append(dict(type='idle', outcome='failed', error=dict(type='provider.invalid-output')))
    return note, active, messages, sent


def test_only_failed_inactive_owner_can_be_replaced(run, monkeypatch):
    note, active, messages, sent = run
    monkeypatch.setenv('OPENCODE_SESSION_ID', 'ses_takeover')
    active['ses_current'] = {'type': 'running'}
    with pytest.raises(ValueError):
        phase.track(note, '同阶段继续')
    active.clear()
    messages[0]['outcome'] = 'succeeded'
    with pytest.raises(ValueError):
        phase.track(note, '同阶段继续')
    messages[0]['outcome'] = 'failed'
    assert phase.track(note, '同阶段继续') == 'ses_takeover'
    assert phase._tracked()['report'] == 'ses_report'
    active['ses_takeover'] = {'type': 'running'}
    assert phase.watch() == '执行中 ses_takeover'
    assert not sent


@pytest.mark.parametrize(('outcome', 'error'), [('succeeded', None), ('failed', 'aborted'),
                                                ('interrupted', 'aborted'), ('interrupted', None)])
def test_no_recovery_for_stop_or_normal_exit(run, outcome, error):
    _, _, messages, sent = run
    messages[:] = [dict(type='idle', outcome=outcome), dict(type='assistant', error={'type': error})]
    phase.watch()
    assert not sent
    if error == 'aborted':
        assert phase._tracked()['watch'] is False


def test_duplicate_idle_does_not_mask_failed_turn(run):
    _, _, messages, sent = run
    messages.insert(0, dict(type='idle', outcome='succeeded'))
    assert phase.watch().startswith('已续接 ')
    assert len(sent) == 2


def test_compaction_recovery_and_failure_limit(run):
    note, _, messages, sent = run
    messages[:] = [dict(type='idle', outcome='interrupted'),
                   dict(type='compaction', error={'type': 'compaction.interrupted'})]
    assert phase.watch().startswith('已续接 ')
    assert phase._tracked()['retries'] == 1 and '前一执行会话 ses_current' in sent[-1][1]['text']
    assert phase.watch().startswith('已续接 ')
    assert phase._tracked()['retries'] == 2 and sent[0][1]['id'] != sent[2][1]['id']
    assert phase.watch().startswith('连续失败')
    assert len(sent) == 5 and sent[-1][0] == '/api/session/ses_report/prompt'
    assert phase.watch() == '未巡查'


def test_lost_receipt_resends_same_ids_and_does_not_open_second_line(run, monkeypatch):
    note, _, _, sent = run
    real = phase.api

    def lost(cli, method, route, body=None):
        result = real(cli, method, route, body)
        if route.endswith('/prompt'):
            raise ValueError('回执断线')
        return result

    monkeypatch.setattr(phase, 'api', lost)
    with pytest.raises(ValueError, match='断线'):
        phase.start_next_phase(note, '下一阶段')
    monkeypatch.setattr(phase, 'api', real)
    assert phase.watch().startswith('已补核接班')
    assert sent[:2] == sent[2:]
    assert phase.start_next_phase(note, '下一阶段') == phase._tracked()['session']
    assert len(sent) == 4
    with pytest.raises(ValueError):
        phase.start_next_phase(note, '另一个目标')
