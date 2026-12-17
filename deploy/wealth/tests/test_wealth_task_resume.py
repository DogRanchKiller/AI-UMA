import json

from ashare import wealth_feed, wealth_tasks


def test_headless_failure_retries_same_step_after_restart(tmp_path, monkeypatch):
    now = '2026-12-17T10:00:00.000'
    monkeypatch.setattr(wealth_tasks, 'stamp', lambda: now)
    data = dict(batch='a', gaps=1, unanswered=0, exits=[{}])
    source = tmp_path/'office.json'
    source.write_text(json.dumps(data), encoding='utf8')
    path = tmp_path/'trial-state.json'
    app = wealth_tasks.Office(path, data)
    app.dispatch(dict(op='ask', question='研究止盈'))
    app.dispatch(dict(op='busy'))
    result = wealth_feed.run_once(tmp_path, None)
    assert result['steps']==3 and result['tasks']=={'gap':'等新档', 'study':'待重试'}
    app = wealth_tasks.Office(path, data)
    study = app.tasks['study']
    assert study['cursor']==1 and not study['success'] and study['next']=='2026-12-17T10:01:00.000'
    notices = app.dispatch(dict(op='state'))['notices']
    assert any('步骤 2 失败，KeyError' in n for n in notices)
    assert any('过期报价 1 条' in n for n in notices)
    assert wealth_feed.run_once(tmp_path, None)['steps']==0
    now = '2026-12-17T10:01:00.000'
    source.write_text(json.dumps(dict(data, exits=[])), encoding='utf8')
    assert wealth_feed.run_once(tmp_path, None)['steps']==1
    study = json.loads(path.read_bytes())['tasks']['study']
    assert study['cursor']==2 and study['state']=='等新档' and study['success']==now
    assert wealth_feed.run_once(tmp_path, None)['steps']==0


def test_due_review_with_broken_replay_leaves_worker_available(tmp_path, monkeypatch):
    due = '2026-12-17T14:30:04'
    data = dict(batch='a', gaps=1, unanswered=0, replay={'inputs':[]}, cards=[{'at':due}, {}])
    path = tmp_path/'tasks.json'
    app = wealth_tasks.Office(path, data)
    app.dispatch(dict(op='ask', question='下午复评'))
    assert app.step(due)
    review = app.tasks['review']
    assert review['state']=='待重试' and review['startedAt']==due and 'IndexError' in review['note']
    assert app.step(due) and app.tasks['gap']['state']=='等新档'
    assert not app.step(due)
    assert app.step('2026-12-17T14:31:04')
    app = wealth_tasks.Office(path, data)
    assert not app.step('2026-12-18T09:00:00')
    review = app.tasks['review']
    assert review['state']=='执行失败' and review['cursor']==0 and not review['success']
    assert any('手动恢复' in n for n in app.dispatch(dict(op='state'))['notices'])
    app.dispatch(dict(op='恢复', key='review'))
    monkeypatch.setattr(wealth_tasks, 'recalculate', lambda *_: dict(at=due,version=1,reason='样例',valuation={'risk':'待核'}))
    assert app.step('2026-12-18T09:00:00') and review['state']=='已完成' and review['cursor']==1


def test_legacy_failure_and_interrupted_work_resume_once(tmp_path):
    data = dict(batch='a', gaps=1, unanswered=0, exits=[])
    path = tmp_path/'tasks.json'
    app = wealth_tasks.Office(path, data)
    app.dispatch(dict(op='ask', question='研究止盈'))
    state = json.loads(path.read_bytes())
    state['tasks']['study'].update(state='等新档', note='输入或计算失败，KeyError', cursor=2)
    state['tasks']['gap'].update(state='执行中')
    path.write_text(json.dumps(state), encoding='utf8')
    app = wealth_tasks.Office(path, data)
    assert app.tasks['study']['cursor']==1 and app.tasks['gap']['cursor']==0
    assert app.step() and app.step() and not app.step()
    assert app.tasks['study']['cursor']==2 and app.tasks['study']['success']
    assert app.tasks['gap']['cursor']==1 and not app.tasks['gap']['success']
    before = path.read_bytes()
    assert not wealth_tasks.Office(path, data).step() and path.read_bytes()==before


def test_legacy_study_success_requires_matching_receipt(tmp_path):
    data = dict(batch='a', gaps=1, unanswered=2, scored=0, exits=[])
    path = tmp_path/'tasks.json'
    app = wealth_tasks.Office(path, data)
    app.dispatch(dict(op='ask', question='研究止盈'))
    while app.step():
        pass
    state = json.loads(path.read_bytes())
    state['tasks']['study']['success'] = ''
    receipt = state['log'][-1]
    assert receipt['key']=='study' and receipt['action']=='等新档 · '+state['tasks']['study']['note']
    path.write_text(json.dumps(state), encoding='utf8')
    app = wealth_tasks.Office(path, data)
    assert app.tasks['study']['success']==receipt['at'] and not app.step()
    assert not app.tasks['model']['success'] and not app.tasks['gap']['success']
    state['log'].pop()
    path.write_text(json.dumps(state), encoding='utf8')
    assert not wealth_tasks.Office(path, data).tasks['study']['success']
