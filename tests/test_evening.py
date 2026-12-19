from datetime import datetime

import pytest

from ashare import automation, deadlines, evening, paper, paths
from ashare.lab import review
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
    def infer(name,day,config,instruction,packet):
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
    def infer(*args):
        nonlocal now
        now = now.replace(minute=38)
        return [dict(packet['answers'][0],reviewer='Birch',evidence='vx 1.5',risk='缩量',invalidate='量比低于1')]
    monkeypatch.setattr(evening,'_infer',infer)
    with pytest.raises(ValueError,match='21:38'):
        evening.run('Birch')
    assert not (paths.DATA/'ai-trial').exists()
