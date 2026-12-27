from datetime import datetime

from ashare import ai_relay, automation, daily, daily_picks, paper, paths, selection_study as study
from test_selection_study import DAY, home


def test_close_study_uses_separate_permissions_and_first_receipts(home,monkeypatch):
    monkeypatch.setattr(paths,'HOME',home.parent)
    monkeypatch.setattr(paths,'PUSH_ENABLED',False)
    monkeypatch.setattr(automation,'_note',lambda *_:None)
    monkeypatch.setattr(daily,'log',lambda *_:None)
    monkeypatch.setattr(ai_relay,'scheduled_close',lambda *_:'已完成')
    monkeypatch.setattr(daily_picks,'scheduled',lambda *_:'已完成')
    monkeypatch.setattr(ai_relay,'settings',lambda:dict(model='测试模型'))
    now = datetime.fromisoformat(DAY+'T19:10+08:00')
    monkeypatch.setattr(paper,'_now',lambda:now)
    folder = paths.DATA/'selection-study'/DAY
    automation.run('close',now)
    assert not folder.exists()
    (paths.HOME/'selection_study_enabled').touch()
    automation.run('close',now)
    assert study._record(folder,'rule')['eligible'] and study._record(folder,'ai')['status']=='缺单'
    sent = []
    def ask(instruction,packet):
        sent.append(packet['group'])
        assert ('ranking' in packet) == (packet['group']=='joint')
        return dict(decision='cash',codes=[],reason='没有合适候选')
    monkeypatch.setattr(ai_relay,'ask',ask)
    (paths.HOME/'selection_relay_enabled').touch()
    profile = paths.HOME/'test-profile.json'
    profile.touch()
    key_file = paths.HOME/'test-key'
    key_file.touch()
    monkeypatch.setattr(ai_relay,'PROFILE',profile)
    monkeypatch.setattr(ai_relay,'_key_file',lambda _:key_file)
    automation.run('close',now)
    assert not sent
    (paths.HOME/'relay_enabled').touch()
    local = paths.HOME/'inference.json'
    local.touch()
    automation.run('close',now)
    assert not sent and study._record(folder,'ai')['status']=='缺单'
    local.unlink()
    automation.run('close',now)
    automation.run('close',now)
    assert sent == ['ai','joint']
    assert all(study._record(folder,g)['status']=='主动空仓' for g in sent)
