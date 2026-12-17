from ashare import wealth_media, wealth_tasks


def test_price_is_not_reconstructed():
    assert wealth_media.candidate('代码零零二四七二卖出价格一二点零三成交二零零股') == dict(
        code='002472', side='卖出', price='12.03', qty='200')
    fields = wealth_media.candidate('证券代码 603926 买入 委托数量 300 成交价格 1230 成交数量 100')
    assert fields['price']=='' and fields['qty']=='100'


def test_memory_lifecycle(tmp_path):
    data = dict(gaps=0, unanswered=0, summary={})
    path = tmp_path/'local.json'
    app = wealth_tasks.Office(path, data)
    q = dict(op='ask',question='我的偏好',page='市场')
    app.dispatch(dict(op='remember',value='先说风险',page='投资'))
    assert '暂无' in app.dispatch(q)['text']
    app.dispatch(dict(op='确认',key='m1'))
    assert app.dispatch(q)['text']=='先说风险'
    app.dispatch(dict(op='暂停记忆',key='m1'))
    assert '暂无' in app.dispatch(q)['text']
    app.dispatch(dict(op='remember',key='m1',value='先看资金',page='市场'))
    assert '暂无' in app.dispatch(q)['text']
    app.dispatch(dict(op='确认',key='m1'))
    assert app.dispatch(q)['text']=='先看资金'
    app.dispatch(dict(op='删除',key='m1'))
    again = wealth_tasks.Office(path, data)
    assert '暂无' in again.dispatch(q)['text'] and '先看资金' not in path.read_text('utf8')
    assert again.dispatch(dict(op='busy'),'2026-12-17T10:00:00')['busy']
    assert not again.dispatch(dict(op='state'),'2026-12-17T10:15:00')['busy']


def test_event_merge_and_cancellation(tmp_path):
    data = dict(batch='a', gaps=3, unanswered=0, summary={'a':['甲','汽车',1,0]})
    app = wealth_tasks.Office(tmp_path/'events.json', data)
    for _ in range(2):
        app.dispatch(dict(op='ask',question='长期跟踪汽车'))
    assert len(app.tasks)==2
    app.step()
    assert app.tasks['gap']['state']=='等新档'
    app.dispatch(dict(op='取消', key='watch-汽车'))
    app.event(data)
    assert not app.step()
    app.event(dict(data, batch='b', gaps=0))
    assert app.step() and app.tasks['gap']['state']=='已完成'
    assert not app.step() and app.tasks['watch-汽车']['cursor']==0
