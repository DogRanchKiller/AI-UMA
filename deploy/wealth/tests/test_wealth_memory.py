import http.client
import json
import threading

import pytest

from ashare import wealth_service, wealth_tasks


def test_expiry_restart_and_individual_removal(tmp_path, monkeypatch):
    now = '2026-12-17T22:00:00.000'
    monkeypatch.setattr(wealth_tasks, 'stamp', lambda: now)
    data = dict(gaps=0, unanswered=0, summary={'a':['甲','汽车',1,0]}, batch='d')
    path = tmp_path/'trial-state.json'
    office = wealth_tasks.Office(path, data, history=True)
    office.dispatch(dict(op='remember', kind='规则', value='先核对费用', page='首页'))
    office.dispatch(dict(op='remember', value='样例草稿', page='首页'))
    question = dict(op='ask', page='首页', question='我的规则')
    assert '暂无' in office.dispatch(question)['text']
    office.dispatch(dict(op='确认',key='m1'))
    office.dispatch(dict(op='ask', question='请长期跟踪汽车'))
    now = '2026-12-17T22:00:00.001'
    reply = office.dispatch(question)
    assert reply['text']=='先核对费用'
    now = '2027-01-16T21:59:59.999'
    assert len(office.history_request(dict(op='list'))['turns'])==3
    now = '2027-01-16T22:00:00.000'
    restarted = wealth_tasks.Office(path, data, history=True)
    assert [t['id'] for t in restarted.turns]==[reply['id']]
    assert '请长期跟踪汽车' not in restarted.history.read_text(encoding='utf8')
    assert '样例草稿' not in path.read_text(encoding='utf8')
    assert restarted.tasks['watch-汽车']['state']=='排队'
    now = '2027-01-16T22:00:00.001'
    restarted.expire()
    assert not json.loads(restarted.history.read_bytes())
    assert restarted.dispatch(question)['text']=='先核对费用'
    other = restarted.dispatch(dict(op='ask',question='未知跟踪项目'))
    assert len(restarted.history_request(dict(op='delete',id=other['id']))['turns'])==1
    restarted.dispatch(dict(op='删除任务',key='watch-汽车'))
    restarted.dispatch(dict(op='删除',key='m1'))
    final = wealth_tasks.Office(path, data, history=True)
    assert not final.tasks and not final.turns and not final.state['memories']
    assert '先核对费用' not in final.history.read_text(encoding='utf8')
    assert not final.step()


def test_chat_is_local_only(tmp_path):
    (tmp_path/'office.json').write_text(json.dumps(dict(cards=[dict(account='sample-office')],
        summary={},media=[],gaps=0,unanswered=0)))
    state = tmp_path/'trial-state.json'
    for private in (False, True, False):
        server = wealth_service.local_server(tmp_path,state,private=private)
        worker = threading.Thread(target=server.serve_forever)
        worker.start()
        try:
            def send(path, body=None, **headers):
                conn = http.client.HTTPConnection(server.host, timeout=5)
                conn.request('GET' if body is None else 'POST', path, body=json.dumps(body) if body else None, headers=headers)
                res = conn.getresponse()
                raw = res.read()
                conn.close()
                return res, raw
            login,_ = send(server.start_url.split(server.host)[1])
            headers = {'Cookie':login.getheader('Set-Cookie').split(';')[0], 'Origin':'http://'+server.host,
                       'Content-Type':'application/json'}
            for key,bad in [('Host','example.invalid'), ('Origin','https://example.invalid'), ('Cookie','')]:
                assert send('/memory',dict(op='list'),**{**headers,key:bad})[0].status==403
            assert send('/trial-state.chat.json',**headers)[0].status==404
            res, raw = send('/memory',dict(op='list'),**headers)
            if private:
                assert res.status==403
                assert not json.loads(send('/office',dict(op='state'),**headers)[1])['memories']
                assert send('/office',dict(op='ask',page='首页',question='我的偏好'),**headers)[0].status==200
                assert not list((tmp_path/'private-trial').glob('*.chat.json'))
            elif not state.exists():
                assert res.status==200 and res.getheader('Cache-Control')=='no-store'
                for body in [dict(op='remember',value='本地测试',page='首页'),dict(op='确认',key='m1'),
                             dict(op='ask',page='首页',question='我的偏好')]:
                    assert send('/office',body,**headers)[0].status==200
                assert '我的偏好' not in state.read_text(encoding='utf8')
            else:
                [turn] = json.loads(raw)['turns']
                assert turn['text']=='本地测试'
                assert json.loads(send('/memory',dict(op='delete',id=turn['id']),**headers)[1])=={'turns':[]}
        finally:
            server.shutdown()
            worker.join()
            server.server_close()
    with pytest.raises(ValueError):
        wealth_service.local_server(tmp_path,state,private=True,public_ai=True)
